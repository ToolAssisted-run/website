"""Fast Blurhash encoder based on Uploadcare optimizations:
https://uploadcare.com/blog/faster-blurhash/

Optimizations applied:
1. Direct raw pixel byte buffer from Pillow via .tobytes().
2. Precomputed and cached 256-entry sRGBToLinear lookup table.
3. Precomputed cosine basis matrices (cosX and cosY).
4. Fast single-pass 2D DCT vectorized using NumPy BLAS/SIMD with pure-Python fallback.
5. In-memory and disk cache keyed by (file_path, mtime, size).
6. Graceful handling of corrupt, missing, or mock test fixture images.
"""
import atexit
import base64
import hashlib
import io
import math
import os
import pathlib
import tempfile

MAX_IMAGE_PIXELS = 25_000_000

try:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False

# Base83 character set per Wolt Blurhash specification
BASE83_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz#$%*+,-.:;=?@[]^_{|}~"

# Precompute sRGB to Linear LUT (0..255)
# sRGBToLinear(v): v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4)
SRGB_TO_LINEAR_LUT_PY = [
    (i / 255.0) / 12.92 if (i / 255.0) <= 0.04045 else ((i / 255.0 + 0.055) / 1.055) ** 2.4
    for i in range(256)
]

if HAS_NUMPY:
    SRGB_TO_LINEAR_LUT_NP = np.array(SRGB_TO_LINEAR_LUT_PY, dtype=np.float32)
else:
    SRGB_TO_LINEAR_LUT_NP = None


def encode_83(value: int, length: int) -> str:
    """Encode an integer into Base83 string of specified length."""
    res = []
    divisor = 83 ** (length - 1)
    for _ in range(length):
        digit = (value // divisor) % 83
        res.append(BASE83_CHARS[digit])
        divisor //= 83
    return "".join(res)


def linear_to_srgb(value: float) -> int:
    v = max(0.0, min(1.0, value))
    if v <= 0.0031308:
        return int(v * 12.92 * 255.0 + 0.5)
    return int((1.055 * (v ** (1.0 / 2.4)) - 0.055) * 255.0 + 0.5)


def sign_pow(val: float, exp: float) -> float:
    return math.copysign(abs(val) ** exp, val)


def encode_blurhash_from_image(img, x_comp: int = 4, y_comp: int = 3) -> str:
    """Encode an opened PIL Image into a Blurhash string."""
    if img.mode != "RGB":
        img = img.convert("RGB")

    w, h = img.size
    # Downscale large images for blazing fast hashing while preserving aspect ratio
    max_dim = 64
    if w > max_dim or h > max_dim:
        scale = max_dim / max(w, h)
        w = max(x_comp, int(w * scale))
        h = max(y_comp, int(h * scale))
        img = img.resize((w, h), Image.Resampling.BILINEAR)

    if HAS_NUMPY:
        return _encode_numpy(img, w, h, x_comp, y_comp)
    return _encode_pure_python(img, w, h, x_comp, y_comp)


def _encode_numpy(img, w: int, h: int, x_comp: int, y_comp: int) -> str:
    # 1. Direct bytes from Pillow: .tobytes()
    arr = np.frombuffer(img.tobytes(), dtype=np.uint8).reshape((h, w, 3))
    # 2. LUT lookup for sRGB -> linear
    linear = SRGB_TO_LINEAR_LUT_NP[arr]  # (h, w, 3)

    # 3. Precomputed cosine basis matrices
    x = np.arange(w, dtype=np.float32)
    y = np.arange(h, dtype=np.float32)
    cos_x = np.cos(np.pi * np.outer(np.arange(x_comp, dtype=np.float32), x) / w)  # (x_comp, w)
    cos_y = np.cos(np.pi * np.outer(np.arange(y_comp, dtype=np.float32), y) / h)  # (y_comp, h)

    # 4. Fast single-pass 2D DCT via matrix multiplication
    # linear.transpose(2, 0, 1) has shape (3, h, w)
    # temp: (y_comp, h) @ (3, h, w) -> (3, y_comp, w)
    temp = np.matmul(cos_y, linear.transpose(2, 0, 1))
    # factors: (3, y_comp, w) @ (w, x_comp) -> (3, y_comp, x_comp)
    factors = np.matmul(temp, cos_x.T)

    norm = np.ones((y_comp, x_comp), dtype=np.float32) * 2.0
    norm[0, 0] = 1.0
    factors *= norm / (w * h)
    factors = factors.transpose(1, 2, 0)  # (y_comp, x_comp, 3)

    dc = factors[0, 0]
    ac = factors.reshape(-1, 3)[1:]

    size_flag = (x_comp - 1) + (y_comp - 1) * 9
    result = [encode_83(size_flag, 1)]

    if len(ac) > 0:
        actual_max = float(np.max(np.abs(ac)))
        quant_max = int(max(0, min(82, math.floor(actual_max * 166.0 - 0.5))))
        max_val = (quant_max + 1) / 166.0
        result.append(encode_83(quant_max, 1))
    else:
        max_val = 1.0
        result.append(encode_83(0, 1))

    dc_r = linear_to_srgb(float(dc[0]))
    dc_g = linear_to_srgb(float(dc[1]))
    dc_b = linear_to_srgb(float(dc[2]))
    result.append(encode_83((dc_r << 16) + (dc_g << 8) + dc_b, 4))

    for comp in ac:
        qr = int(max(0, min(18, math.floor(sign_pow(float(comp[0]) / max_val, 0.5) * 9.0 + 9.5))))
        qg = int(max(0, min(18, math.floor(sign_pow(float(comp[1]) / max_val, 0.5) * 9.0 + 9.5))))
        qb = int(max(0, min(18, math.floor(sign_pow(float(comp[2]) / max_val, 0.5) * 9.0 + 9.5))))
        result.append(encode_83(qr * 19 * 19 + qg * 19 + qb, 2))

    return "".join(result)


def _encode_pure_python(img, w: int, h: int, x_comp: int, y_comp: int) -> str:
    raw_bytes = img.tobytes()
    # Precomputed cosine tables
    cos_x = [
        [math.cos(math.pi * i * x / w) for x in range(w)]
        for i in range(x_comp)
    ]
    cos_y = [
        [math.cos(math.pi * j * y / h) for y in range(h)]
        for j in range(y_comp)
    ]

    factors = []
    for j in range(y_comp):
        cy = cos_y[j]
        for i in range(x_comp):
            cx = cos_x[i]
            r = g = b = 0.0
            norm = 1.0 if (i == 0 and j == 0) else 2.0
            idx = 0
            for y in range(h):
                basis_y = cy[y]
                for x in range(w):
                    basis = basis_y * cx[x]
                    r += basis * SRGB_TO_LINEAR_LUT_PY[raw_bytes[idx]]
                    g += basis * SRGB_TO_LINEAR_LUT_PY[raw_bytes[idx + 1]]
                    b += basis * SRGB_TO_LINEAR_LUT_PY[raw_bytes[idx + 2]]
                    idx += 3
            scale = norm / (w * h)
            factors.append((r * scale, g * scale, b * scale))

    dc = factors[0]
    ac = factors[1:]

    size_flag = (x_comp - 1) + (y_comp - 1) * 9
    result = [encode_83(size_flag, 1)]

    if ac:
        actual_max = max(max(abs(c[0]), abs(c[1]), abs(c[2])) for c in ac)
        quant_max = int(max(0, min(82, math.floor(actual_max * 166.0 - 0.5))))
        max_val = (quant_max + 1) / 166.0
        result.append(encode_83(quant_max, 1))
    else:
        max_val = 1.0
        result.append(encode_83(0, 1))

    dc_r = linear_to_srgb(dc[0])
    dc_g = linear_to_srgb(dc[1])
    dc_b = linear_to_srgb(dc[2])
    result.append(encode_83((dc_r << 16) + (dc_g << 8) + dc_b, 4))

    for comp in ac:
        qr = int(max(0, min(18, math.floor(sign_pow(comp[0] / max_val, 0.5) * 9.0 + 9.5))))
        qg = int(max(0, min(18, math.floor(sign_pow(comp[1] / max_val, 0.5) * 9.0 + 9.5))))
        qb = int(max(0, min(18, math.floor(sign_pow(comp[2] / max_val, 0.5) * 9.0 + 9.5))))
        result.append(encode_83(qr * 19 * 19 + qg * 19 + qb, 2))

    return "".join(result)


# Default persistent disk cache locations
DEFAULT_CACHE_PATH = pathlib.Path(__file__).resolve().parent.parent / ".cache" / "blurhash.json"
CACHE_PATH = pathlib.Path(os.environ.get("BLURHASH_CACHE_PATH", str(DEFAULT_CACHE_PATH)))

def _safe_home() -> pathlib.Path | None:
    try:
        home = pathlib.Path.home()
        return home if home.is_dir() else None
    except Exception:
        return None


_HOME = _safe_home()
USER_CACHE_PATH = (_HOME / ".cache" / "toolassisted" / "blurhash.json") if _HOME else None
SYSTEM_CACHE_PATH = pathlib.Path("/opt/archivist/.cache/blurhash.json")

_DISK_CACHE: dict[str, dict[str, str]] = {}
_DISK_CACHE_LOADED = False
_DISK_CACHE_LOADED_PATH: str | None = None
_DISK_CACHE_DIRTY = False
_STAT_CACHE: dict[tuple[str, int, int], str] = {}
_MAX_STAT_CACHE = 16000
_MAX_DATA_URL_CACHE = 16000


def _active_cache_path() -> pathlib.Path:
    env = os.environ.get("BLURHASH_CACHE_PATH", "").strip()
    return pathlib.Path(env) if env else DEFAULT_CACHE_PATH


def load_disk_cache():
    global _DISK_CACHE, _DISK_CACHE_LOADED, _DISK_CACHE_LOADED_PATH, CACHE_PATH
    active = _active_cache_path()
    CACHE_PATH = active
    if _DISK_CACHE_LOADED and _DISK_CACHE_LOADED_PATH == str(active):
        return
    _DISK_CACHE_LOADED = True
    _DISK_CACHE_LOADED_PATH = str(active)
    import json

    for p in (SYSTEM_CACHE_PATH, USER_CACHE_PATH, active):
        if p is not None and p.is_file():
            try:
                data = json.loads(p.read_text("utf-8"))
                if isinstance(data, dict):
                    for k, v in data.items():
                        if isinstance(k, str) and isinstance(v, dict):
                            _DISK_CACHE[k] = v
            except Exception:
                pass


def prune_disk_cache(active_chashes: set[str]):
    """Drop stale content hashes no longer referenced by the current archive."""
    global _DISK_CACHE_DIRTY
    if not active_chashes or not _DISK_CACHE:
        return
    # Only prune when stale entries exceed 20% of active hashes to avoid churn.
    stale = [k for k in _DISK_CACHE if k not in active_chashes]
    if len(stale) > max(64, len(active_chashes) // 5):
        for k in stale:
            _DISK_CACHE.pop(k, None)
        _DISK_CACHE_DIRTY = True


def save_disk_cache():
    global _DISK_CACHE_DIRTY
    if not _DISK_CACHE_DIRTY:
        return
    import json

    active = _active_cache_path()
    blob = json.dumps(_DISK_CACHE, separators=(",", ":"))
    targets = [active] if os.environ.get("BLURHASH_CACHE_PATH", "").strip() else [active, USER_CACHE_PATH, SYSTEM_CACHE_PATH]
    saved = False
    for p in targets:
        if p is None:
            continue
        tmp_path = None
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".blurhash-", suffix=".tmp", dir=str(p.parent))
            tmp_path = pathlib.Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(blob)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp_path, p)
            tmp_path = None
            saved = True
            break
        except Exception:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
    if saved:
        _DISK_CACHE_DIRTY = False


atexit.register(save_disk_cache)


def get_file_content_hash(path: pathlib.Path | str) -> str | None:
    """Compute a fast content hash (blake2b 16 bytes) of an image file, cached by stat."""
    try:
        pstr = str(path)
        st = os.stat(pstr)
        stat_key = (pstr, st.st_mtime_ns, st.st_size)
        cached = _STAT_CACHE.get(stat_key)
        if cached is not None:
            return cached
        with open(pstr, "rb") as fh:
            h = hashlib.blake2b(fh.read(), digest_size=16).hexdigest()
        if len(_STAT_CACHE) >= _MAX_STAT_CACHE:
            for k in list(_STAT_CACHE)[:_MAX_STAT_CACHE // 2]:
                _STAT_CACHE.pop(k, None)
        _STAT_CACHE[stat_key] = h
        return h
    except OSError:
        return None


def get_blurhash_and_data_url(path, x_comp: int = 4, y_comp: int = 3,
                              chash_hint: str | None = None) -> tuple[str | None, str | None, str | None]:
    """Return (blurhash, data_url, chash) in one lookup, avoiding duplicate stat/hash calls."""
    global _DISK_CACHE_DIRTY
    try:
        load_disk_cache()
        chash = chash_hint
        if chash and chash in _DISK_CACHE:
            entry = _DISK_CACHE[chash]
            if isinstance(entry, dict):
                bh = entry.get("bh")
                durl = entry.get("durl")
                if isinstance(bh, str) and isinstance(durl, str) and bh and durl:
                    return bh, durl, chash
            else:
                _DISK_CACHE.pop(chash, None)
                _DISK_CACHE_DIRTY = True
        if not chash:
            chash = get_file_content_hash(path)
        if chash and chash in _DISK_CACHE:
            entry = _DISK_CACHE[chash]
            if not isinstance(entry, dict):
                _DISK_CACHE.pop(chash, None)
                _DISK_CACHE_DIRTY = True
            else:
                bh = entry.get("bh")
                durl = entry.get("durl")
                if isinstance(bh, str) and isinstance(durl, str) and bh and durl:
                    return bh, durl, chash
                if isinstance(bh, str) and bh and not durl:
                    durl = blurhash_to_data_url(bh)
                    if durl:
                        entry["durl"] = durl
                        _DISK_CACHE_DIRTY = True
                    return bh, durl, chash
                _DISK_CACHE.pop(chash, None)
                _DISK_CACHE_DIRTY = True
        bh = encode_blurhash_file(path, x_comp, y_comp, _chash=chash)
        if not bh:
            return None, None, chash
        entry = _DISK_CACHE.get(chash) if chash else None
        durl = entry.get("durl") if isinstance(entry, dict) else blurhash_to_data_url(bh)
        return bh, durl, chash
    except Exception:
        return None, None, None


def encode_blurhash_file(path, x_comp: int = 4, y_comp: int = 3, _chash: str | None = None) -> str | None:
    """Encode an image file path to Blurhash, cached by the file's content hash."""
    try:
        load_disk_cache()
        chash = _chash or get_file_content_hash(path)
        if chash and chash in _DISK_CACHE:
            entry = _DISK_CACHE[chash]
            if isinstance(entry, dict) and isinstance(entry.get("bh"), str):
                return entry["bh"]
            _DISK_CACHE.pop(chash, None)

        if not HAS_PIL:
            return None

        p = pathlib.Path(path)
        if not p.is_file():
            return None

        with Image.open(p) as img:
            if img.width * img.height > MAX_IMAGE_PIXELS:
                return None
            bh = encode_blurhash_from_image(img, x_comp, y_comp)

        if bh and chash:
            global _DISK_CACHE_DIRTY
            if chash not in _DISK_CACHE:
                _DISK_CACHE[chash] = {}
            _DISK_CACHE[chash]["bh"] = bh
            if "durl" not in _DISK_CACHE[chash]:
                durl = blurhash_to_data_url(bh)
                if durl:
                    _DISK_CACHE[chash]["durl"] = durl
            _DISK_CACHE_DIRTY = True
        return bh
    except Exception:
        # Gracefully tolerate mock bytes (e.g. tests/mkarchive.py synthetic PNGs) or unreadable images
        return None


def get_data_url_for_file(path, bh: str | None = None) -> str | None:
    """Get or compute 16x9 WebP Data URL for an image file, cached by content hash."""
    try:
        load_disk_cache()
        chash = get_file_content_hash(path)
        if chash and chash in _DISK_CACHE and "durl" in _DISK_CACHE[chash]:
            return _DISK_CACHE[chash]["durl"]

        if not bh:
            bh = encode_blurhash_file(path)
        if not bh:
            return None

        durl = blurhash_to_data_url(bh)
        if durl and chash:
            global _DISK_CACHE_DIRTY
            if chash not in _DISK_CACHE:
                _DISK_CACHE[chash] = {}
            _DISK_CACHE[chash]["durl"] = durl
            if "bh" not in _DISK_CACHE[chash]:
                _DISK_CACHE[chash]["bh"] = bh
            _DISK_CACHE_DIRTY = True
        return durl
    except Exception:
        return None


BASE83_REV = {c: i for i, c in enumerate(BASE83_CHARS)}


def decode_83(s: str) -> int:
    """Decode a Base83 string into an integer."""
    val = 0
    for char in s:
        val = val * 83 + BASE83_REV.get(char, 0)
    return val


# In-memory cache for pre-rendered data URLs
_DATA_URL_CACHE: dict[tuple[str, int, int], str] = {}


def _rgb_to_png_data_url(w: int, h: int, rgb_bytes: bytes) -> str:
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + rgb_bytes[y * w * 3 : (y + 1) * w * 3] for y in range(h))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def blurhash_to_data_url(bh: str | None, width: int = 16, height: int = 9) -> str | None:
    """Decode a Blurhash string into a compact data URL (16x9 WebP/PNG) for instant first-paint placeholders."""
    if not bh or not isinstance(bh, str) or len(bh) < 6:
        return None
    cache_key = (bh, width, height)
    if cache_key in _DATA_URL_CACHE:
        return _DATA_URL_CACHE[cache_key]
    if len(_DATA_URL_CACHE) >= _MAX_DATA_URL_CACHE:
        for k in list(_DATA_URL_CACHE)[:_MAX_DATA_URL_CACHE // 2]:
            _DATA_URL_CACHE.pop(k, None)

    try:
        size_flag = decode_83(bh[0])
        x_comp = (size_flag % 9) + 1
        y_comp = (size_flag // 9) + 1
        expected_len = 4 + 2 * x_comp * y_comp
        if len(bh) != expected_len:
            return None

        quant_max = decode_83(bh[1])
        max_val = (quant_max + 1) / 166.0

        dc_val = decode_83(bh[2:6])
        dc_r = SRGB_TO_LINEAR_LUT_PY[dc_val >> 16]
        dc_g = SRGB_TO_LINEAR_LUT_PY[(dc_val >> 8) & 255]
        dc_b = SRGB_TO_LINEAR_LUT_PY[dc_val & 255]

        if HAS_NUMPY:
            factors = np.zeros((y_comp, x_comp, 3), dtype=np.float32)
            factors[0, 0, 0] = dc_r
            factors[0, 0, 1] = dc_g
            factors[0, 0, 2] = dc_b

            pos = 6
            for j in range(y_comp):
                for i in range(x_comp):
                    if i == 0 and j == 0:
                        continue
                    ac_val = decode_83(bh[pos : pos + 2])
                    pos += 2
                    qr = ac_val // (19 * 19)
                    qg = (ac_val // 19) % 19
                    qb = ac_val % 19
                    factors[j, i, 0] = sign_pow((qr - 9) / 9.0, 2.0) * max_val
                    factors[j, i, 1] = sign_pow((qg - 9) / 9.0, 2.0) * max_val
                    factors[j, i, 2] = sign_pow((qb - 9) / 9.0, 2.0) * max_val

            x = np.arange(width, dtype=np.float32)
            y = np.arange(height, dtype=np.float32)
            cos_x = np.cos(np.pi * np.outer(np.arange(x_comp, dtype=np.float32), x) / width)
            cos_y = np.cos(np.pi * np.outer(np.arange(y_comp, dtype=np.float32), y) / height)

            pixels = np.einsum("jy,ix,jic->yxc", cos_y, cos_x, factors)
            v = np.clip(pixels, 0.0, 1.0)
            srgb = np.where(v <= 0.0031308, v * 12.92, 1.055 * (v ** (1.0 / 2.4)) - 0.055)
            srgb = (srgb * 255.0 + 0.5).astype(np.uint8)
            raw_bytes = srgb.tobytes()
        else:
            factors = [[(0.0, 0.0, 0.0) for _ in range(x_comp)] for _ in range(y_comp)]
            factors[0][0] = (dc_r, dc_g, dc_b)
            pos = 6
            for j in range(y_comp):
                for i in range(x_comp):
                    if i == 0 and j == 0:
                        continue
                    ac_val = decode_83(bh[pos : pos + 2])
                    pos += 2
                    qr = ac_val // (19 * 19)
                    qg = (ac_val // 19) % 19
                    qb = ac_val % 19
                    factors[j][i] = (
                        sign_pow((qr - 9) / 9.0, 2.0) * max_val,
                        sign_pow((qg - 9) / 9.0, 2.0) * max_val,
                        sign_pow((qb - 9) / 9.0, 2.0) * max_val,
                    )

            cos_x = [[math.cos(math.pi * i * x / width) for x in range(width)] for i in range(x_comp)]
            cos_y = [[math.cos(math.pi * j * y / height) for y in range(height)] for j in range(y_comp)]

            raw = bytearray(width * height * 3)
            idx = 0
            for y in range(height):
                for x in range(width):
                    r = g = b = 0.0
                    for j in range(y_comp):
                        cy = cos_y[j][y]
                        for i in range(x_comp):
                            basis = cy * cos_x[i][x]
                            f = factors[j][i]
                            r += basis * f[0]
                            g += basis * f[1]
                            b += basis * f[2]
                    raw[idx] = linear_to_srgb(r)
                    raw[idx + 1] = linear_to_srgb(g)
                    raw[idx + 2] = linear_to_srgb(b)
                    idx += 3
            raw_bytes = bytes(raw)

        if HAS_PIL:
            try:
                img = Image.frombytes("RGB", (width, height), raw_bytes)
                buf = io.BytesIO()
                img.save(buf, format="WEBP", quality=50)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                durl = f"data:image/webp;base64,{b64}"
                _DATA_URL_CACHE[cache_key] = durl
                return durl
            except Exception:
                pass

        # Zero-dependency pure Python PNG fallback
        durl = _rgb_to_png_data_url(width, height, raw_bytes)
        _DATA_URL_CACHE[cache_key] = durl
        return durl
    except Exception:
        return None
