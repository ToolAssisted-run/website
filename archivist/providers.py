"""Video platforms we accept an encode from.

One registry, read by everything: the archivist validates submissions and
fetches the run thumbnail through it, the generator renders the player and the
submit page's copy from it, and the client's live check gets its host list from
it. A platform added here appears everywhere at once, and nothing anywhere else
knows the name "YouTube".

Every entry answers four questions: which hosts are yours, how do I read the
video id out of a URL, how do I embed it, and where do I get a still frame.
The last one is the awkward one: some platforms publish an image URL you can
build, others make you ask an API first, so a provider may carry `thumbs`
(direct templates) or `thumb_api` (a request whose answer names the image), or
both.

Network access is funnelled through fetch_bytes/fetch_text so tests can point
every lookup at a local mock (PROVIDER_MOCK_BASE) instead of the real internet.
"""
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request

UA = 'toolAssisted.run archivist (encode thumbnail)'
TIMEOUT = 15
FETCH_TEXT_MAX_BYTES = 4 * 1024 * 1024
MAX_REDIRECTS = 5

# Tests set this to a local server; every outbound provider request is then
# rewritten to MOCK_BASE + the original URL, percent-encoded.
MOCK_BASE = os.environ.get('PROVIDER_MOCK_BASE', '')
# Kept separate and honoured for YouTube alone: it predates this module and
# several suites already point it at their own thumbnail server.
YT_THUMB_BASE = os.environ.get('THUMB_FETCH_BASE', 'https://img.youtube.com/vi/')

IMAGE_MAGIC = [(b'\xff\xd8\xff', '.jpg'), (b'\x89PNG\r\n\x1a\n', '.png'),
               (b'RIFF', '.webp')]

PROVIDERS = [
    {
        'kind': 'youtube',
        'name': 'YouTube',
        'hosts': ('youtube.com', 'm.youtube.com', 'youtu.be', 'youtube-nocookie.com'),
        'id': re.compile(r'(?:youtube\.com/watch\?(?:.*&)?v=|youtu\.be/|'
                         r'youtube\.com/shorts/|youtube\.com/live/|youtube\.com/embed/|'
                         r'youtube-nocookie\.com/embed/)([\w-]{6,20})'),
        'watch': 'https://youtu.be/{id}',
        'embed': 'https://www.youtube-nocookie.com/embed/{id}?enablejsapi=1',
        'thumbs': ('{ytbase}{id}/maxresdefault.jpg', '{ytbase}{id}/hqdefault.jpg'),
    },
    {
        'kind': 'niconico',
        'name': 'Niconico',
        'hosts': ('nicovideo.jp', 'sp.nicovideo.jp', 'embed.nicovideo.jp', 'nico.ms'),
        'id': re.compile(r'(?:nicovideo\.jp/watch/|nico\.ms/)((?:sm|so|nm|za)?\d{1,12})'),
        'watch': 'https://www.nicovideo.jp/watch/{id}',
        'embed': 'https://embed.nicovideo.jp/watch/{id}',
        'thumb_api': ('https://ext.nicovideo.jp/api/getthumbinfo/{id}',
                      'xml', 'thumbnail_url'),
    },
    {
        'kind': 'bilibili',
        'name': 'Bilibili',
        'hosts': ('bilibili.com', 'player.bilibili.com', 'b23.tv'),
        'id': re.compile(r'(?:bilibili\.com/video/|b23\.tv/|bvid=)(BV[0-9A-Za-z]{10})'),
        'watch': 'https://www.bilibili.com/video/{id}',
        'embed': 'https://player.bilibili.com/player.html?bvid={id}&high_quality=1',
        'thumb_api': ('https://api.bilibili.com/x/web-interface/view?bvid={id}',
                      'json', 'data.pic'),
    },
    {
        'kind': 'vimeo',
        'name': 'Vimeo',
        'hosts': ('vimeo.com', 'player.vimeo.com'),
        'id': re.compile(r'vimeo\.com/(?:video/)?(\d{6,12})'),
        'watch': 'https://vimeo.com/{id}',
        'embed': 'https://player.vimeo.com/video/{id}?api=1',
        'thumb_api': ('https://vimeo.com/api/oembed.json?url=https%3A//vimeo.com/{id}',
                      'json', 'thumbnail_url'),
    },
    {
        'kind': 'dailymotion',
        'name': 'Dailymotion',
        'hosts': ('dailymotion.com', 'dai.ly'),
        'id': re.compile(r'(?:dailymotion\.com/video/|dai\.ly/)([a-zA-Z0-9]{5,12})'),
        'watch': 'https://www.dailymotion.com/video/{id}',
        'embed': 'https://www.dailymotion.com/embed/video/{id}',
        'thumbs': ('https://www.dailymotion.com/thumbnail/video/{id}',),
    },
    {
        'kind': 'archive',
        'name': 'the Internet Archive',
        'hosts': ('archive.org',),
        'id': re.compile(r'archive\.org/(?:details|embed|download)/([A-Za-z0-9._-]{3,80})'),
        'watch': 'https://archive.org/details/{id}',
        'embed': 'https://archive.org/embed/{id}',
        'thumb_api': ('https://archive.org/metadata/{id}', 'archive', 'files'),
    },
]

BY_KIND = {p['kind']: p for p in PROVIDERS}
ALL_HOSTS = sorted({h for p in PROVIDERS for h in p['hosts']})


def names():
    """Human list for page copy: 'YouTube, Niconico, Bilibili, …'."""
    return [p['name'] for p in PROVIDERS]


def host_of(url):
    """Extract the normalized hostname from a video URL, rejecting userinfo."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return ''
    if parsed.username is not None or parsed.password is not None:
        return ''
    host = (parsed.hostname or '').lower()
    return host[4:] if host.startswith('www.') else host


def resolve(url):
    """The provider and video id behind a URL, or None.

    The host must belong to the provider whose pattern matched: a pattern
    alone would accept https://evil.example/?x=youtube.com/watch?v=abcdef.
    """
    url = (url or '').strip()
    if not url.lower().startswith(('http://', 'https://')):
        return None
    host = host_of(url)
    for p in PROVIDERS:
        if host not in p['hosts']:
            continue
        m = p['id'].search(url)
        if not m:
            continue
        vid = m.group(1)
        return {'kind': p['kind'], 'name': p['name'], 'id': vid,
                'watch': p['watch'].format(id=vid),
                'embed': p['embed'].format(id=vid)}
    return None


def embed_url(kind, vid):
    """Build a provider embed URL from its video id."""
    p = BY_KIND.get(kind)
    return p['embed'].format(id=vid) if p else None


def _is_public_ip(addr):
    """True only for globally routable public IP addresses (never loopback/private/link-local)."""
    ip = ipaddress.ip_address(addr)
    if getattr(ip, 'ipv4_mapped', None) is not None:
        ip = ip.ipv4_mapped
    return (ip.is_global and not ip.is_private and not ip.is_loopback
            and not ip.is_link_local and not ip.is_multicast
            and not ip.is_reserved and not ip.is_unspecified)


def _check_outbound_url(url):
    """Validate an outbound fetch URL against SSRF (scheme, userinfo, public DNS)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError('outbound URL may not carry userinfo')
    if MOCK_BASE:
        if parsed.scheme not in ('http', 'https'):
            raise ValueError('outbound URL must be http(s)')
        return
    # Allow explicit local test override for YouTube thumbnails only.
    if YT_THUMB_BASE != 'https://img.youtube.com/vi/' and url.startswith(YT_THUMB_BASE):
        if parsed.scheme not in ('http', 'https'):
            raise ValueError('outbound URL must be http(s)')
        return
    if parsed.scheme != 'https' or not parsed.hostname:
        raise ValueError('outbound URL must use https with a host')
    infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError('outbound host did not resolve')
    for _family, _type, _proto, _canon, sockaddr in infos:
        if not _is_public_ip(sockaddr[0]):
            raise ValueError(f'refusing non-public outbound address for {parsed.hostname}')


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every redirect target against SSRF and cap redirect hops."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hops = getattr(req, '_tar_redirects', 0) + 1
        if hops > MAX_REDIRECTS:
            raise ValueError('too many redirects')
        _check_outbound_url(newurl)
        nxt = super().redirect_request(req, fp, code, msg, headers, newurl)
        if nxt is not None:
            nxt._tar_redirects = hops
        return nxt


_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def _fetch(url, timeout=TIMEOUT, max_bytes=FETCH_TEXT_MAX_BYTES):
    """Fetch provider bytes with SSRF guards and a strict response byte cap."""
    _check_outbound_url(url)
    target = MOCK_BASE + urllib.parse.quote(url, safe='') if MOCK_BASE else url
    req = urllib.request.Request(target, headers={'User-Agent': UA})
    with _OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f'provider response exceeded {max_bytes} bytes')
    return raw


def fetch_bytes(url, timeout=TIMEOUT, max_bytes=FETCH_TEXT_MAX_BYTES):
    """Fetch provider bytes, returning None on network or safety failure."""
    try:
        return _fetch(url, timeout=timeout, max_bytes=max_bytes)
    except Exception:                                      # noqa: BLE001
        return None


def fetch_text(url, timeout=TIMEOUT, max_bytes=FETCH_TEXT_MAX_BYTES):
    """Decode provider response bytes as UTF-8 text."""
    data = fetch_bytes(url, timeout=timeout, max_bytes=max_bytes)
    return data.decode('utf-8', 'replace') if data else None


def _dig(obj, path):
    """Read a nested string field from provider JSON."""
    for part in path.split('.'):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj if isinstance(obj, str) else None


def duration_seconds(kind, vid):
    """How long the video runs, asked from the platform, for the submit
    form's Import from... time source. None when the platform will not say
    (Twitch and the Internet Archive have no anonymous answer)."""
    try:
        if kind == 'youtube':
            page = fetch_text(f'https://www.youtube.com/watch?v={vid}')
            m = re.search(r'"lengthSeconds"\s*:\s*"(\d+)"', page or '')
            return int(m.group(1)) if m else None
        if kind == 'niconico':
            xml_text = fetch_text(f'https://ext.nicovideo.jp/api/getthumbinfo/{vid}')
            m = re.search(r'<length>(?:(\d+):)?(\d+):(\d+)</length>', xml_text or '')
            if m:
                h, mnt, sec = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
                return h * 3600 + mnt * 60 + sec
            return None
        return _json_duration(kind, vid)
    except Exception:                                      # noqa: BLE001
        return None


def _json_duration(kind, vid):
    """Read a platform's positive duration field from its metadata endpoint."""
    sources = {
        'bilibili': (f'https://api.bilibili.com/x/web-interface/view?bvid={vid}', 'data'),
        'vimeo': (f'https://vimeo.com/api/oembed.json?url=https%3A//vimeo.com/{vid}', None),
        'dailymotion': (f'https://api.dailymotion.com/video/{vid}?fields=duration', None),
    }
    if kind not in sources:
        return None
    url, field = sources[kind]
    body = fetch_text(url)
    doc = json.loads(body) if body else {}
    dur = (doc.get(field) or {}).get('duration') if field else doc.get('duration')
    return int(dur) if isinstance(dur, (int, float)) and dur > 0 else None


def _archive_thumb_urls(vid, body, max_bytes=256 * 1024):
    """Candidate thumbnail URLs from an Internet Archive /metadata/{id} payload.

    Prefer derived video frames (frame 2 first like IA's embed poster, then
    frame 1), falling back to the item tile (__ia_thumb.jpg), keeping entries
    whose stated size fits within max_bytes ahead of any oversized ones.
    """
    try:
        doc = json.loads(body)
    except ValueError:
        return []
    if not isinstance(doc, dict):
        return []
    files = doc.get('files')
    if not isinstance(files, list):
        return []
    thumbs = sorted(
        (f for f in files
         if isinstance(f, dict) and f.get('format') == 'Thumbnail'
         and isinstance(f.get('name'), str) and f['name']),
        key=lambda f: f['name'])
    tiles = [
        f for f in files
        if isinstance(f, dict)
        and (f.get('format') == 'Item Tile' or f.get('name') == '__ia_thumb.jpg')
        and isinstance(f.get('name'), str) and f['name']]
    ordered = []
    if len(thumbs) >= 2:
        ordered.extend([thumbs[1], thumbs[0]])
    elif thumbs:
        ordered.append(thumbs[0])
    ordered.extend(tiles)

    fits, rest = [], []
    for entry in ordered:
        raw_size = entry.get('size')
        if raw_size is None or isinstance(raw_size, bool):
            fits.append(entry)
            continue
        try:
            (fits if int(raw_size) <= max_bytes else rest).append(entry)
        except (TypeError, ValueError):
            fits.append(entry)

    urls, seen = [], set()
    for entry in fits + rest:
        name = entry['name'].lstrip('/')
        if not name or name in seen:
            continue
        seen.add(name)
        urls.append(f'https://archive.org/download/{vid}/{urllib.parse.quote(name, safe="/")}')
    return urls


def thumbnail_url(kind, vid, max_bytes=256 * 1024):
    """Where the still frame lives, asking the platform's API when needed."""
    p = BY_KIND.get(kind)
    if not p:
        return None
    api = p.get('thumb_api')
    if not api:
        return None
    tmpl, fmt, path = api
    body = fetch_text(tmpl.format(id=vid))
    if not body:
        return None
    if fmt == 'archive':
        urls = _archive_thumb_urls(vid, body, max_bytes)
        return urls[0] if urls else None
    found = _thumbnail_field(body, fmt, path)
    if not found:
        return None
    # Provider CDNs support HTTPS; never embed mixed-content images.
    if found.startswith('//'):
        found = 'https:' + found
    elif found.startswith('http://'):
        found = 'https://' + found[7:]
    return found if found.startswith('https://') else None


def _thumbnail_field(body, fmt, path):
    """Extract the provider's still-image URL from JSON or XML metadata."""
    if fmt == 'json':
        try:
            return _dig(json.loads(body), path)
        except ValueError:
            return None
    match = re.search(rf'<{path}>(.*?)</{path}>', body, re.S)
    return match.group(1).strip() if match else None


_THUMB_CACHE = {}   # (mock_base, yt_base, kind, vid, max_bytes) -> (ts, data, ext, url)
_THUMB_CACHE_LOCK = threading.Lock()
_THUMB_CACHE_MAX = 256
_THUMB_CACHE_TTL = 900
_THUMB_NEG_TTL = 30
_THUMB_BUDGET_SECONDS = 12.0


def _is_youtube_stub(data):
    """Detect YouTube's 120x90 grey deleted-video placeholder JPEG when Pillow
    is available, while allowing synthetic header-only test fixtures through."""
    try:
        import io
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            return im.size == (120, 90)
    except Exception:                                          # noqa: BLE001
        return False


def _cache_thumb(ckey, now, data, ext, url, kind, vid):
    with _THUMB_CACHE_LOCK:
        if len(_THUMB_CACHE) >= _THUMB_CACHE_MAX and ckey not in _THUMB_CACHE:
            oldest = min(_THUMB_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _THUMB_CACHE.pop(oldest, None)
        _THUMB_CACHE[ckey] = (now, data, ext, url)
        if url:
            if len(LAST_THUMB_URL) >= _THUMB_CACHE_MAX and (kind, vid) not in LAST_THUMB_URL:
                LAST_THUMB_URL.pop(next(iter(LAST_THUMB_URL)), None)
            LAST_THUMB_URL[(kind, vid)] = url


def thumbnail(kind, vid, max_bytes=256 * 1024):
    """The still frame itself: (bytes, extension), or (None, None).

    Direct templates are tried in order first (they cost one request), then the
    API lookup. Whatever comes back must actually be an image of a size we are
    willing to keep in the archive. Both successes (15m) and failures (30s) are
    cached in a bounded LRU so pre-lock prewarming never times out a second time
    inside gitstore.lock, and candidate attempts share a 12s wall-clock budget.
    """
    p = BY_KIND.get(kind)
    if not p:
        return None, None
    ckey = (MOCK_BASE, YT_THUMB_BASE, kind, vid, max_bytes)
    now = time.monotonic()
    with _THUMB_CACHE_LOCK:
        hit = _THUMB_CACHE.get(ckey)
        if hit:
            ttl = _THUMB_CACHE_TTL if hit[1] is not None else _THUMB_NEG_TTL
            if now - hit[0] < ttl:
                if hit[3]:
                    LAST_THUMB_URL[(kind, vid)] = hit[3]
                return hit[1], hit[2]
    deadline = now + _THUMB_BUDGET_SECONDS
    candidates = [t.format(id=vid, ytbase=YT_THUMB_BASE) for t in p.get('thumbs', ())]
    api = p.get('thumb_api')
    if api and time.monotonic() < deadline:
        if api[1] == 'archive':
            body = fetch_text(api[0].format(id=vid))
            if body:
                candidates.extend(_archive_thumb_urls(vid, body, max_bytes)[:4])
        else:
            found = thumbnail_url(kind, vid)
            if found:
                candidates.append(found)
    for url in candidates:
        if time.monotonic() >= deadline:
            break
        data = fetch_bytes(url, max_bytes=max_bytes)
        if not data or len(data) > max_bytes:
            continue
        if kind == 'youtube' and _is_youtube_stub(data):
            continue
        for magic, ext in IMAGE_MAGIC:
            if data.startswith(magic):
                _cache_thumb(ckey, time.monotonic(), data, ext, url, kind, vid)
                return data, ext
    _cache_thumb(ckey, time.monotonic(), None, None, None, kind, vid)
    return None, None

# which candidate actually answered, per video: bounded by _THUMB_CACHE_MAX
# and guarded by _THUMB_CACHE_LOCK so concurrent /api/encode/check or edit
# prewarms never leak memory or race.
LAST_THUMB_URL = {}

def thumbnail_source(kind, vid, max_bytes=256 * 1024):
    """The URL of the still frame that really exists, fetching to find out."""
    key = (kind, vid)
    with _THUMB_CACHE_LOCK:
        hit = LAST_THUMB_URL.get(key)
    if hit is None:
        thumbnail(kind, vid, max_bytes)
        with _THUMB_CACHE_LOCK:
            hit = LAST_THUMB_URL.get(key)
    return hit
