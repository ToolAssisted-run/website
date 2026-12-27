// toolAssisted.run shared client runtime and compatibility entrypoint.
// A real file the generator ships verbatim, except two build-time
// substitutions (the accepted video platforms, host list and display
// names, both from archivist/providers.py).
// It talks to the backend (the archivist) only through its JSON API,
// and reads page data from embedded application/json blobs.
window.TARApp = window.TARApp || {};
var T = window.TAR || {};
export var api = T.api,
  rel = T.rel || '';
export var versionQuery = '?v=' + (T.v || '0');
export var MONTH_ABBR = (T && T.months) || [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
];
export function formatDate(s) {
  if (T && T.formatDate) {
    return T.formatDate(s);
  }
  if (!s) return '';
  var str = String(s).trim();
  if (str.indexOf('T') !== -1) str = str.split('T')[0];
  if (str.indexOf(' ') !== -1) str = str.split(' ')[0];
  var parts = str.split('-');
  if (parts.length === 3 && parts[0].length === 4) {
    var m = parseInt(parts[1], 10);
    if (m >= 1 && m <= 12) {
      var d = parts[2].length === 1 ? '0' + parts[2] : parts[2];
      return d + '-' + MONTH_ABBR[m - 1] + '-' + parts[0];
    }
  }
  return str;
}
export function safeSessionGet(key) {
  try {
    return typeof sessionStorage !== 'undefined'
      ? sessionStorage.getItem(key)
      : null;
  } catch (_e) {
    return null;
  }
}
export function safeSessionSet(key, val) {
  try {
    if (typeof sessionStorage !== 'undefined') sessionStorage.setItem(key, val);
    return true;
  } catch (_e) {
    return false;
  }
}
export function safeSessionRemove(key) {
  try {
    if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(key);
  } catch (_e) {}
}
export function parseJsonEl(idOrEl, fallback) {
  try {
    const node =
      typeof idOrEl === 'string' ? document.getElementById(idOrEl) : idOrEl;
    if (!node) return fallback;
    const parsed = JSON.parse(node.textContent);
    return parsed == null ? fallback : parsed;
  } catch (_e) {
    return fallback;
  }
}
export function fetchWithTimeout(url, opts, timeoutMs) {
  const ms = Math.max(500, Number(timeoutMs) || 10000);
  const reqOpts = Object.assign({}, opts || {});
  if (typeof AbortController === 'undefined' || reqOpts.signal) {
    return fetch(url, reqOpts);
  }
  const ac = new AbortController();
  reqOpts.signal = ac.signal;
  const timer = setTimeout(() => {
    try {
      ac.abort();
    } catch (_e) {}
  }, ms);
  if (timer && typeof timer.unref === 'function') timer.unref();
  return fetch(url, reqOpts).finally(() => {
    clearTimeout(timer);
  });
}
const _SLUG_FOLD = {
  ß: 'ss',
  æ: 'ae',
  œ: 'oe',
  ø: 'o',
  ł: 'l',
  đ: 'd',
  ð: 'd',
  þ: 'th',
  ı: 'i',
};
export function profileSlug(name) {
  const folded = String(name || '')
    .toLowerCase()
    .normalize('NFKD')
    .replace(/[ßæœøłđðþı]/g, (c) => _SLUG_FOLD[c] || c)
    .replace(/[\u0300-\u036f]/g, '');
  return (
    folded.replace(/[^a-z0-9._-]+/g, '-').replace(/^[-.]+|[-.]+$/g, '') ||
    'author'
  );
}
export var mePromise = fetchWithTimeout(
  `${api}/api/me`,
  { credentials: 'include' },
  8000
)
  .then((r) => {
    if (!r || !r.ok) {
      return { loggedIn: false, unreachable: true, status: r ? r.status : 0 };
    }
    return r.json().catch(() => ({
      loggedIn: false,
      unreachable: true,
      status: r.status,
    }));
  })
  .catch(() => ({ loggedIn: false, unreachable: true }));
// ---- view as: a Steering Committee member borrowing lesser eyes ----
// Presentation only, per tab, gone when the tab closes: the page reveals
// itself as if you held the chosen role and nothing more, while the
// archivist keeps treating every request as you. Modes: '' (yourself),
// expert (site-wide), member, out (signed out).
function viewAsMode() {
  try {
    return sessionStorage.getItem('tar-viewas') || '';
  } catch (e) {
    return '';
  }
}
var viewAsHonored = false; // the wrap below decides whether the key is honored
export function viewAsActive() {
  return viewAsHonored ? viewAsMode() : '';
}
// a page's covering-experts list, seen through the chosen eyes
export function viewAsCoverage(list, who) {
  var m = viewAsActive();
  if (!m) return list || [];
  var w = (who || '').toLowerCase();
  list = (list || []).filter(function (n) {
    return (n || '').toLowerCase() !== w;
  });
  if (m === 'expert') list = list.concat([who]); // site scope covers everything
  return list;
}
// resolve who I am, then apply the view-as mask to the page's role lists
mePromise = mePromise.then(function (d) {
  var T = window.TAR || {};
  if (!d.loggedIn) return d;
  var who = (d.user || '').toLowerCase();
  T.viewasEligible =
    (T.committee || [])
      .map(function (x) {
        return x.toLowerCase();
      })
      .indexOf(who) >= 0;
  var m = viewAsMode();
  if (!m) return d;
  if (!T.viewasEligible) {
    // a stale key on lesser accounts is noise
    try {
      sessionStorage.removeItem('tar-viewas');
    } catch (e) {}
    return d;
  }
  viewAsHonored = true;
  if (m === 'out') return { loggedIn: false, viewingAs: m };
  ['experts', 'committee', 'founders'].forEach(function (k) {
    T[k] = (T[k] || []).filter(function (n) {
      return n.toLowerCase() !== who;
    });
  });
  if (m === 'expert') T.experts = T.experts.concat([who]);
  d.viewingAs = m;
  return d;
});
// the pill that says whose eyes these are, and the way back to your own
mePromise.then(function () {
  var m = viewAsActive();
  if (!m) return;
  var labels = {
    expert: 'a site-wide expert',
    member: 'a plain member',
    out: 'signed out',
  };
  var pill = el(
    'button',
    'viewaspill',
    'Viewing as ' + (labels[m] || m) + ' · back to yourself'
  );
  pill.type = 'button';
  pill.addEventListener('click', function () {
    try {
      sessionStorage.removeItem('tar-viewas');
    } catch (e) {}
    location.reload();
  });
  document.body.appendChild(pill);
});

// shared by every page: the submit preview, the news feed, anything that
// puts text it did not write into the DOM
export function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#x27;');
}
// build an element with a class and text content
export function el(tag, cls, text) {
  var e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}
// ---- the mark beside a button: spinner while the archivist works, a
// green check when it is done, a red cross (with the error as tooltip)
// when it is not. Outcomes live next to the button that was pressed,
// never in a box somewhere else on the page. ----
function markOf(btn) {
  if (!btn) return null;
  var m = btn.nextElementSibling;
  if (!m || !m.classList.contains('bmark')) {
    m = el('span', 'bmark');
    m.setAttribute('role', 'status');
    btn.insertAdjacentElement('afterend', m);
  }
  return m;
}
export function setMark(btn, state, title) {
  var m = markOf(btn);
  if (!m) return false;
  m.className = 'bmark ' + state;
  m.title = title || '';
  m.setAttribute('aria-label', title || state);
  return true;
}
var lastBtn = null; // the button whose call is being answered
// a moved-out page module (the run page, the submit page) sets this
// when it starts a call of its own, so note()/noteBuilt() still land
// the outcome beside the button that was actually pressed
export function setLastBtn(btn) {
  lastBtn = btn;
}
export var fileRowsOf = {}; // form id -> its file-rows widget (validity check)
// a plain status line in a message box: for outcomes that carry more
// than yes or no (an id, a link); everything else goes on the mark
function noteText(box, text, good) {
  box.hidden = false;
  box.textContent = text;
  box.className = 'actmsg ' + (good ? 'good' : 'bad');
}
export function noteHtml(box, good, lines) {
  if (!box) return;
  box.hidden = false;
  box.innerHTML = (lines || []).filter(Boolean).join('<br>');
  box.className = 'actmsg ' + (good ? 'good' : 'bad');
}
function siteBaseUrl() {
  const defaultBaseUrl = 'https://toolassisted.run/';
  var href =
    (window.location && window.location.href) ||
    document.baseURI ||
    defaultBaseUrl;
  try {
    return new URL(T.rel || '.', href).href;
  } catch (e) {
    return defaultBaseUrl;
  }
}
export function runPageUrl(runId) {
  return new URL('runs/' + String(runId) + '/', siteBaseUrl()).href;
}
// an outcome: on the mark beside the button that asked, when there is
// one; in the box otherwise
export function note(box, text, good) {
  if (lastBtn && setMark(lastBtn, good ? 'ok' : 'bad', text)) {
    // success is the green check alone; a refusal also says why, in
    // words a reader sees without hovering (issue #62)
    if (good) {
      if (box) box.hidden = true;
      return;
    }
  }
  if (box) noteText(box, text, good);
}
// ---- lightweight cross-tab archive events & short-lived run mutation overlays ----
let archiveChannel = null;
function getArchiveChannel() {
  if (archiveChannel) return archiveChannel;
  if (
    typeof window !== 'undefined' &&
    typeof window.BroadcastChannel === 'function'
  ) {
    try {
      archiveChannel = new window.BroadcastChannel('tar-archive');
      if (typeof archiveChannel.unref === 'function') archiveChannel.unref();
    } catch (_e) {}
  }
  return archiveChannel;
}
export function broadcastArchive(msg) {
  const ch = getArchiveChannel();
  if (ch) {
    try {
      ch.postMessage(msg);
    } catch (_e) {}
  }
}
export function onArchiveBroadcast(fn) {
  const ch = getArchiveChannel();
  if (!ch || typeof fn !== 'function') return;
  ch.addEventListener('message', (ev) => {
    if (ev?.data) fn(ev.data);
  });
}
const MUT_TTL_MS = 90000;
export function recordRunMutation(runId, patch) {
  if (!runId) return;
  try {
    const cur = readRunMutation(runId) || {};
    for (const k of Object.keys(patch || {})) {
      cur[k] = patch[k];
    }
    cur._at = Date.now();
    safeSessionSet(`tar-mut-${runId}`, JSON.stringify(cur));
  } catch (_e) {}
}
export function readRunMutation(runId) {
  if (!runId) return null;
  try {
    const raw = safeSessionGet(`tar-mut-${runId}`);
    if (!raw) return null;
    const obj = JSON.parse(raw);
    if (
      !obj ||
      typeof obj !== 'object' ||
      Date.now() - (obj._at || 0) > MUT_TTL_MS
    ) {
      safeSessionRemove(`tar-mut-${runId}`);
      return null;
    }
    return obj;
  } catch (_e) {
    return null;
  }
}
export function clearRunMutation(runId, keys) {
  if (!runId) return;
  try {
    if (!keys) {
      safeSessionRemove(`tar-mut-${runId}`);
      return;
    }
    const cur = readRunMutation(runId);
    if (!cur) return;
    for (const k of keys) {
      delete cur[k];
    }
    const left = Object.keys(cur).filter((k) => k !== '_at');
    if (!left.length) safeSessionRemove(`tar-mut-${runId}`);
    else safeSessionSet(`tar-mut-${runId}`, JSON.stringify(cur));
  } catch (_e) {}
}

// A write is only done, for the reader, once the site serves it. Every
// successful write answers with the archive revision it produced
// (serial). On the live server, /api/build/wait holds open until the
// site build finishes and swaps live (usually under a second); if that
// endpoint is busy, unavailable, or times out, fall back to polling
// assets/buildstamp.json with backoff up to 30 s total.
export function waitBuilt(serial, cb) {
  if (!serial) {
    cb(false);
    return;
  }
  const t0 = Date.now();
  const maxMs = 30000;
  let settled = false;
  function finish(live) {
    if (settled) return;
    settled = true;
    cb(live);
  }
  const numericSerial =
    typeof serial === 'number'
      ? serial
      : /^\d+$/.test(String(serial))
        ? parseInt(serial, 10)
        : 0;
  function pollStamp(delay) {
    fetchWithTimeout(
      `${rel}assets/buildstamp.json`,
      { cache: 'no-store' },
      5000
    )
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => {
        if (j?.serial && (numericSerial ? j.serial >= numericSerial : true)) {
          finish(true);
          return;
        }
        if (Date.now() - t0 > maxMs) {
          finish(false);
          return;
        }
        setTimeout(() => {
          pollStamp(Math.min(1000, Math.round(delay * 1.5)));
        }, delay);
      })
      .catch(() => {
        if (Date.now() - t0 > maxMs) finish(false);
        else
          setTimeout(
            () => {
              pollStamp(Math.min(1000, Math.round(delay * 1.5)));
            },
            Math.max(delay, 500)
          );
      });
  }
  if (api && numericSerial > 0) {
    const remSec = Math.max(
      1,
      Math.min(15, Math.ceil((maxMs - (Date.now() - t0)) / 1000))
    );
    fetchWithTimeout(
      `${api}/api/build/wait?serial=${encodeURIComponent(numericSerial)}&timeout=${remSec}`,
      { credentials: 'include', cache: 'no-store' },
      (remSec + 3) * 1000
    )
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => {
        if (j?.ok && (j.live === true || j.ready === true)) {
          finish(true);
          return;
        }
        if (Date.now() - t0 > maxMs) {
          finish(false);
          return;
        }
        pollStamp(250);
      })
      .catch(() => {
        if (Date.now() - t0 > maxMs) finish(false);
        else pollStamp(250);
      });
    return;
  }
  pollStamp(250);
}
// say a write is done, then say when the rebuilt site is serving it:
// the mark keeps spinning until the site serves the change, then checks;
// keepText also writes the sentence (for outcomes that carry a link)
export function noteBuilt(box, doneText, serial, liveText, keepText) {
  var btn = lastBtn;
  var onMark =
    btn && setMark(btn, 'spin', doneText + ' Publishing to the site…');
  if (!onMark || keepText)
    noteText(box, doneText + ' Publishing to the site…', true);
  else if (box) box.hidden = true;
  waitBuilt(serial, function (live) {
    var tail = live
      ? liveText || 'It is live on the site now.'
      : 'It will appear on the site shortly.';
    if (onMark) setMark(btn, 'ok', doneText + ' ' + tail);
    if (!onMark || keepText) noteText(box, doneText + ' ' + tail, true);
  });
}
// the busy state of the button that started an archivist call
export function busy(btn, on) {
  // archivist work takes time (git pushes, mail): the button that started
  // it goes flat and grey and cannot be pressed again, and the mark
  // beside it spins until the answer comes
  if (!btn) return;
  btn.disabled = on;
  btn.classList.toggle('busy', on);
  if (on) setMark(btn, 'spin', 'Working…');
}
// the form's real submit button (for the busy spinner)
// a checkbox that mirrors into a hidden field: forms whose answer must be
// yes or no even when the box is left empty (a plain checkbox sends nothing)
document.querySelectorAll('input.mirror').forEach(function (box) {
  var hidden =
    box.form && box.form.querySelector('input[type=hidden][name=value]');
  if (!hidden) return;
  box.addEventListener('change', function () {
    hidden.value = box.checked ? box.dataset.yes : box.dataset.no;
  });
});
export function actionBtn(form) {
  // the form's real submit button: never a chip's × or a helper button,
  // so the busy spinner lands on the button the member actually pressed
  return (
    form.querySelector('button:not([type=button])') ||
    form.querySelector('button')
  );
}
// what to say about an answer that arrived and was not JSON: something in
// front of the archivist answered for it (a proxy's own error page), or it
// failed with nothing to say. Either way a request got there and came back,
// so "unreachable" is the one thing it is not, and saying so sent people to
// look at a service that was up
export function unreadable(r) {
  return (
    'the archivist answered (HTTP ' +
    r.status +
    ') with nothing this page can read. It is reachable. Nothing is ' +
    'confirmed as written: reload to see what stands before trying again'
  );
}
function probeFile(file) {
  if (!file?.name) return Promise.resolve(true);
  try {
    const slice =
      typeof file.slice === 'function'
        ? file.size > 0
          ? file.slice(0, 1)
          : file
        : file;
    if (typeof slice.arrayBuffer === 'function') {
      return slice.arrayBuffer().then(
        () => true,
        () => false
      );
    }
    if (typeof FileReader !== 'undefined') {
      return new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(true);
        reader.onerror = () => resolve(false);
        try {
          reader.readAsArrayBuffer(slice);
        } catch {
          resolve(false);
        }
      });
    }
  } catch {
    return Promise.resolve(false);
  }
  return Promise.resolve(true);
}
function firstUnreadableFile(fd) {
  if (!fd || typeof fd.forEach !== 'function') return Promise.resolve(null);
  const items = [];
  fd.forEach((v, k) => {
    if (
      v &&
      typeof v === 'object' &&
      typeof v.name === 'string' &&
      v.name &&
      (typeof v.arrayBuffer === 'function' || typeof v.slice === 'function')
    ) {
      items.push({ key: k, file: v });
    }
  });
  let i = 0;
  function next() {
    if (i >= items.length) return Promise.resolve(null);
    const item = items[i++];
    return probeFile(item.file).then((ok) => (ok ? next() : item));
  }
  return next();
}
function fileUnreadableError(item) {
  const base = `could not read "${item.file.name}": the file changed, moved or was removed since you picked it. `;
  if (item.key === 'attachments') {
    return `${base}Remove it from the attachments list, add it again and retry`;
  }
  return `${base}Re-select it and try again`;
}
// POST a form to the archivist; resolves {ok, j} and never rejects
export function post(path, fd, btn) {
  busy(btn, true);
  return firstUnreadableFile(fd)
    .then((bad) => {
      if (bad) {
        return { ok: false, j: { error: fileUnreadableError(bad) } };
      }
      return fetchWithTimeout(
        api + path,
        {
          method: 'POST',
          body: fd,
          credentials: 'include',
        },
        45000
      )
        .then(function (r) {
          return r.json().then(
            function (j) {
              return { ok: r.ok, j: j || {} };
            },
            function () {
              return { ok: false, j: { error: unreadable(r) } };
            }
          );
        })
        .catch((err) =>
          firstUnreadableFile(fd).then((changed) => ({
            ok: false,
            j: {
              error: changed
                ? fileUnreadableError(changed)
                : err && err.name === 'AbortError'
                  ? 'request timed out waiting for the archivist; reload to check whether it landed before retrying'
                  : 'network error; the archivist may be unreachable',
            },
          }))
        );
    })
    .then(function (res) {
      busy(btn, false);
      lastBtn = btn;
      // the answer itself, on the mark; the caller's note() refines the
      // wording, and noteBuilt() keeps it spinning until the site serves it
      if (btn)
        setMark(
          btn,
          res.ok && res.j && res.j.ok ? 'ok' : 'bad',
          res.ok && res.j && res.j.ok
            ? 'Done'
            : (res.j && res.j.error) || 'something went wrong'
        );
      return res;
    });
}

// POST a form with optional XHR upload progress (for large movie/attachment uploads);
// falls back cleanly to post() when XMLHttpRequest or onProgress is unavailable.
export function postProgress(path, fd, btn, onProgress) {
  if (
    typeof XMLHttpRequest === 'undefined' ||
    typeof onProgress !== 'function'
  ) {
    return post(path, fd, btn);
  }
  busy(btn, true);
  return firstUnreadableFile(fd)
    .then((bad) => {
      if (bad) {
        return { ok: false, j: { error: fileUnreadableError(bad) } };
      }
      return new Promise((resolve) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', api + path, true);
        xhr.withCredentials = true;
        xhr.timeout = 180000;
        let done = false;
        const finish = (res) => {
          if (done) return;
          done = true;
          clearTimeout(stallTimer);
          resolve(res);
        };
        let stallTimer = setTimeout(() => {
          try {
            xhr.abort();
          } catch (_e) {}
          finish({
            ok: false,
            j: {
              error:
                'upload stalled before finishing; check your connection and try again',
            },
          });
        }, 60000);
        const bumpStall = () => {
          clearTimeout(stallTimer);
          stallTimer = setTimeout(() => {
            try {
              xhr.abort();
            } catch (_e) {}
            finish({
              ok: false,
              j: {
                error:
                  'upload stalled before finishing; check your connection and try again',
              },
            });
          }, 60000);
        };
        if (xhr.upload) {
          xhr.upload.onprogress = (ev) => {
            bumpStall();
            if (ev?.lengthComputable && ev.total > 0) {
              onProgress(
                Math.min(100, Math.round((ev.loaded / ev.total) * 100))
              );
            }
          };
          xhr.upload.onload = () => {
            // Upload finished; give server up to 120s to parse/validate/commit.
            clearTimeout(stallTimer);
            stallTimer = setTimeout(() => {
              try {
                xhr.abort();
              } catch (_e) {}
              finish({
                ok: false,
                j: {
                  error:
                    'timed out waiting for the archivist to confirm the upload; reload before retrying',
                },
              });
            }, 120000);
          };
        }
        xhr.onload = () => {
          const ok = xhr.status >= 200 && xhr.status < 300;
          try {
            const j = JSON.parse(xhr.responseText);
            finish({ ok, j: j || {} });
          } catch (_e) {
            finish({
              ok: false,
              j: { error: unreadable({ status: xhr.status }) },
            });
          }
        };
        xhr.ontimeout = () => {
          finish({
            ok: false,
            j: {
              error:
                'upload timed out waiting for the archivist; reload to see whether it landed before retrying',
            },
          });
        };
        xhr.onabort = () => {
          finish({
            ok: false,
            j: { error: 'upload was aborted before completing' },
          });
        };
        xhr.onerror = () => {
          firstUnreadableFile(fd).then((changed) => {
            finish({
              ok: false,
              j: {
                error: changed
                  ? fileUnreadableError(changed)
                  : 'network error; the archivist may be unreachable',
              },
            });
          });
        };
        xhr.send(fd);
      });
    })
    .then((res) => {
      busy(btn, false);
      lastBtn = btn;
      if (btn)
        setMark(
          btn,
          res.ok && res.j?.ok ? 'ok' : 'bad',
          res.ok && res.j?.ok ? 'Done' : res.j?.error || 'something went wrong'
        );
      return res;
    });
}

// ---- freshness: offer a refresh pill when returning to an older open tab ----
// Fresh navigations already fetch current HTML from the origin, so no
// uncached beacon fires on page load. When a reader returns to a tab
// that has been open for over a minute, check buildstamp.json once.
(() => {
  if (!T.v || T.v === '0' || typeof document === 'undefined') return;
  const loadedAt = Date.now();
  let lastChecked = loadedAt;
  let shown = false;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden || shown) return;
    const now = Date.now();
    if (now - loadedAt < 60000 || now - lastChecked < 60000) return;
    lastChecked = now;
    fetch(`${rel}assets/buildstamp.json`, { cache: 'no-store' })
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => {
        if (!j || !j.v || j.v === T.v || shown) return;
        shown = true;
        const pill = el(
          'button',
          'freshpill',
          'This page has been updated · Refresh'
        );
        pill.type = 'button';
        pill.addEventListener('click', () => {
          location.reload();
        });
        document.body.appendChild(pill);
      })
      .catch(() => {});
  });
})();

// ---- auth freshness: keep open tabs and bfcache restores in sync (#129) ----
// Re-verify /api/me on bfcache restore (pageshow), when returning to a tab
// after at least a minute (which also slides the session cookie on long-lived
// tabs), when connectivity returns after an unreachable check, and when
// another tab broadcasts a different login state. Reload cleanly when the auth
// state changed and no form holds unsaved input; otherwise show a refresh pill
// so in-progress drafts are never discarded.
(() => {
  if (typeof document === 'undefined' || typeof window === 'undefined') return;
  let authSnap = null;
  let lastAuthCheck = Date.now();
  let authBusy = false;
  let authPillShown = false;

  function hasUnsavedFormInput() {
    if (typeof document.querySelectorAll !== 'function') return false;
    const fields = document.querySelectorAll('main textarea, main input');
    for (let i = 0; i < fields.length; i++) {
      const f = fields[i];
      if (!f || f.disabled) continue;
      const t = String(f.type || '').toLowerCase();
      if (
        t === 'hidden' ||
        t === 'button' ||
        t === 'submit' ||
        t === 'reset' ||
        t === 'checkbox' ||
        t === 'radio'
      ) {
        continue;
      }
      if (t === 'file') {
        if (f.files && f.files.length > 0) return true;
        continue;
      }
      const val = typeof f.value === 'string' ? f.value.trim() : '';
      const def =
        typeof f.defaultValue === 'string' ? f.defaultValue.trim() : '';
      if (val && val !== def) return true;
    }
    return false;
  }

  function showAuthRefreshPill() {
    if (authPillShown || !document.body) return;
    authPillShown = true;
    const pill = el(
      'button',
      'freshpill',
      'Your login status changed · Refresh'
    );
    pill.type = 'button';
    pill.addEventListener('click', () => {
      if (
        typeof location !== 'undefined' &&
        typeof location.reload === 'function'
      ) {
        location.reload();
      }
    });
    document.body.appendChild(pill);
  }

  function recheckAuth(force) {
    if (!authSnap || authBusy || viewAsActive()) return;
    const now = Date.now();
    if (!force && now - lastAuthCheck < 60000) return;
    lastAuthCheck = now;
    authBusy = true;
    fetchWithTimeout(`${api}/api/me`, { credentials: 'include' }, 8000)
      .then((r) => (r && r.ok ? r.json().catch(() => null) : null))
      .then((fresh) => {
        if (!fresh || typeof fresh !== 'object') return;
        const nextLoggedIn = !!fresh.loggedIn;
        const nextUser = String(fresh.user || '').toLowerCase();
        if (nextLoggedIn && fresh.user) {
          safeSessionSet(
            'tar-me-nav',
            JSON.stringify({
              user: fresh.user,
              avatar: fresh.avatar || '',
              at: Date.now(),
            })
          );
        } else {
          safeSessionRemove('tar-me-nav');
        }
        const changed =
          authSnap.unreachable ||
          nextLoggedIn !== authSnap.loggedIn ||
          nextUser !== authSnap.user;
        if (!changed) return;
        authSnap = {
          loggedIn: nextLoggedIn,
          user: nextUser,
          unreachable: false,
        };
        if (
          !hasUnsavedFormInput() &&
          typeof location !== 'undefined' &&
          typeof location.reload === 'function'
        ) {
          location.reload();
        } else {
          showAuthRefreshPill();
        }
      })
      .catch(() => {})
      .finally(() => {
        authBusy = false;
      });
  }

  mePromise.then((d) => {
    lastAuthCheck = Date.now();
    if (!d || d.viewingAs || viewAsActive()) return;
    authSnap = {
      loggedIn: !!d.loggedIn,
      user: String(d.user || '').toLowerCase(),
      unreachable: !!d.unreachable,
    };
    if (!d.unreachable) {
      broadcastArchive({
        type: 'auth',
        loggedIn: authSnap.loggedIn,
        user: authSnap.user,
      });
    }
  });

  if (typeof window.addEventListener === 'function') {
    window.addEventListener('pageshow', (ev) => {
      if (ev && ev.persisted) recheckAuth(true);
    });
    window.addEventListener('online', () => {
      if (authSnap && authSnap.unreachable) recheckAuth(true);
    });
  }
  if (typeof document.addEventListener === 'function') {
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) recheckAuth(false);
    });
  }
  onArchiveBroadcast((msg) => {
    if (!msg || msg.type !== 'auth' || !authSnap) return;
    const msgLoggedIn = !!msg.loggedIn;
    const msgUser = String(msg.user || '').toLowerCase();
    if (
      authSnap.unreachable ||
      msgLoggedIn !== authSnap.loggedIn ||
      msgUser !== authSnap.user
    ) {
      recheckAuth(true);
    }
  });
})();

// ---- roles need two-factor authentication ----
// A member who holds a role is told where they stand, on every page, until
// their forum account has a second factor: before the rule takes force, the
// day it does; after, that their roles are out of force and what puts them
// back. Members with no role, and role holders with it on, see nothing.
mePromise.then(function (d) {
  var rule = d && d.roles2fa;
  if (!rule || rule.state === 'on') return;
  var wrap = document.querySelector('.wrap');
  if (!wrap) return;
  var day = formatDate(rule.from);
  var bar = el('div', 'rolebar' + (rule.enforced ? ' off' : ''));
  var text,
    tail = '';
  if (rule.state === 'off') {
    text = rule.enforced
      ? 'Your roles here are out of force: they need two-factor ' +
        'authentication on your forum account, and it is off. '
      : 'From ' +
        day +
        ', your roles here need two-factor authentication on your forum ' +
        'account, and it is off. ';
    tail = rule.enforced
      ? ', and they are back within a minute.'
      : ' before then to keep them in force.';
  } else
    text = rule.enforced
      ? 'Your roles here are out of force for now: the forum could not be ' +
        'asked whether two-factor authentication is on for your account. ' +
        'This clears by itself once it answers.'
      : 'From ' +
        day +
        ', your roles here need two-factor authentication on your forum ' +
        'account. The forum could not be asked whether yours is on; if ' +
        'this notice stays, tell the staff.';
  bar.appendChild(document.createTextNode(text));
  if (rule.state === 'off') {
    var link = el('a', '', 'Turn it on in your forum preferences');
    link.href = 'https://forum.toolassisted.run/my/preferences/security';
    bar.appendChild(link);
    bar.appendChild(document.createTextNode(tail));
  }
  wrap.insertBefore(bar, wrap.firstChild);
});

// ---- nav auth: account menu (avatar dropdown) ----
function setTheme(t) {
  try {
    if (t === 'system') {
      localStorage.removeItem('tar-theme');
      delete document.documentElement.dataset.theme;
    } else {
      localStorage.setItem('tar-theme', t);
      document.documentElement.dataset.theme = t;
    }
  } catch (e) {}
  document.querySelectorAll('.am-theme button').forEach(function (b) {
    b.classList.toggle('on', b.dataset.theme === t);
  });
}
// Fast initial nav paint from short-lived sessionStorage cache so the
// header does not flash empty while /api/me verifies the live session.
(() => {
  const box = document.getElementById('navauth');
  if (!box) return;
  try {
    const raw = safeSessionGet('tar-me-nav');
    if (!raw) return;
    const cached = JSON.parse(raw);
    if (!cached?.user || Date.now() - (cached.at || 0) > 300000) return;
    if (viewAsMode()) return;
    const wrap = el('span', 'acctmenu');
    wrap.dataset.optimistic = '1';
    const btn = el('button', 'avatarbtn');
    btn.setAttribute('aria-label', 'Account menu');
    if (cached.avatar) {
      const img = el('img', 'avatar');
      img.src = cached.avatar;
      img.alt = cached.user;
      img.onerror = () => {
        img.replaceWith(
          el(
            'span',
            'avatar avatar-fallback',
            cached.user.charAt(0).toUpperCase()
          )
        );
      };
      btn.appendChild(img);
    } else {
      btn.appendChild(
        el(
          'span',
          'avatar avatar-fallback',
          cached.user.charAt(0).toUpperCase()
        )
      );
    }
    wrap.appendChild(btn);
    box.appendChild(wrap);
  } catch (_e) {}
})();

// the nav: offline retry, the login link, the bell, and the account menu
mePromise.then(function (d) {
  // An archivist we cannot reach used to leave the nav simply empty, which
  // looks exactly like a broken page: say so instead, and offer the retry.
  var offlineNote = document.getElementById('navoffline');
  if (offlineNote && d.unreachable) {
    offlineNote.hidden = false;
    let retrying = false;
    offlineNote.addEventListener('click', () => {
      if (retrying) return;
      retrying = true;
      offlineNote.disabled = true;
      offlineNote.textContent = 'retrying…';
      fetchWithTimeout(`${api}/api/me`, { credentials: 'include' }, 8000)
        .then((r) => {
          if (!r?.ok) throw new Error(`HTTP ${r ? r.status : 0}`);
          return r.json();
        })
        .then(() => {
          location.reload();
        })
        .catch(() => {
          retrying = false;
          offlineNote.disabled = false;
          offlineNote.textContent = 'still unreachable';
        });
    });
  }
  var box = document.getElementById('navauth');
  if (!box) return;
  if (box.innerHTML !== undefined) box.innerHTML = '';
  if (d.unreachable) {
    safeSessionRemove('tar-me-nav');
    return;
  }
  if (!d.loggedIn) {
    safeSessionRemove('tar-me-nav');
    var a = el('a', 'nl', 'Log in');
    a.href = api + '/login';
    box.appendChild(a);
    return;
  }
  if (!viewAsActive()) {
    safeSessionSet(
      'tar-me-nav',
      JSON.stringify({ user: d.user, avatar: d.avatar || '', at: Date.now() })
    );
  }
  // notification bell: news on your runs since your last profile visit
  const slug = profileSlug(d.user);
  const profileHref = `${rel}authors/${encodeURIComponent(slug)}/`;
  var bell = el('a', 'bell');
  bell.href = profileHref + '#news';
  bell.title = 'News on your runs';
  bell.setAttribute('aria-label', 'News on your runs');
  bell.innerHTML =
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22c1.1 0 2-.9 2-2h-4c0 1.1.9 2 2 2zm6-6v-5c0-3.07-1.63-5.64-4.5-6.32V4c0-.83-.67-1.5-1.5-1.5s-1.5.67-1.5 1.5v.68C7.64 5.36 6 7.92 6 11v5l-2 2v1h16v-1l-2-2z"/></svg>';
  box.appendChild(bell);
  var seenKey = 'tar-news-seen-' + d.user.toLowerCase();
  if (location.pathname.endsWith('/authors/' + slug + '/')) {
    try {
      localStorage.setItem(seenKey, new Date().toISOString().slice(0, 10));
    } catch (e) {}
  } else {
    fetchWithTimeout(rel + 'assets/news.json' + versionQuery, {}, 8000)
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (all) {
        if (!all || typeof all !== 'object') return;
        var dates = all[d.user.toLowerCase()] || [];
        var seen = '';
        try {
          seen = localStorage.getItem(seenKey) || '';
        } catch (e) {}
        var fresh = dates.filter(function (dt) {
          return dt > seen;
        }).length;
        if (fresh > 0) {
          var badge = el('span', 'bellbadge', fresh > 9 ? '9+' : String(fresh));
          bell.appendChild(badge);
        }
      })
      .catch(function () {});
  }
  var menuWrap = el('span', 'acctmenu');
  var avatarBtn = el('button', 'avatarbtn');
  avatarBtn.type = 'button';
  avatarBtn.setAttribute('aria-label', 'Account menu');
  avatarBtn.setAttribute('aria-haspopup', 'menu');
  avatarBtn.setAttribute('aria-expanded', 'false');
  if (d.avatar) {
    var img = el('img', 'avatar');
    img.src = d.avatar;
    img.alt = d.user;
    img.onerror = () => {
      img.replaceWith(
        el('span', 'avatar avatar-fallback', d.user.charAt(0).toUpperCase())
      );
    };
    avatarBtn.appendChild(img);
  } else {
    avatarBtn.appendChild(
      el('span', 'avatar avatar-fallback', d.user.charAt(0).toUpperCase())
    );
  }
  var menu = el('div', 'am-drop');
  menu.hidden = true;
  function item(label, href) {
    var a = el('a', 'am-item', label);
    a.href = href;
    return a;
  }
  menu.appendChild(el('div', 'am-user', d.user));
  var statsRow = el('div', 'am-stats', 'loading…');
  menu.appendChild(statsRow);
  let statsLoaded = false;
  function loadAccountStats() {
    if (statsLoaded) return;
    statsLoaded = true;
    fetchWithTimeout(`${rel}assets/authorstats.json${versionQuery}`, {}, 8000)
      .then((r) => {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then((all) => {
        const s = (all && all[d.user.toLowerCase()]) || {
          runs: 0,
          likes: 0,
          points: 0,
        };
        statsRow.innerHTML = '';
        for (const pair of [
          [String(s.points), 'tAr points', ''],
          [String(s.runs), 'runs', ''],
          [`<span class="starglyph">★</span>${s.likes}`, 'stars', ''],
        ]) {
          const sbox = el('span', 'am-stat');
          const b = el('b', pair[2]);
          b.innerHTML = pair[0];
          sbox.appendChild(b);
          sbox.appendChild(el('span', '', pair[1]));
          statsRow.appendChild(sbox);
        }
      })
      .catch(() => {
        statsLoaded = false;
        statsRow.textContent = 'Stats unavailable';
      });
  }
  menu.appendChild(item('My profile', profileHref));
  menu.appendChild(item('Submit a run', rel + 'submit/'));
  menu.appendChild(
    item('Account settings', 'https://forum.toolassisted.run/my/preferences')
  );
  var theme = el('div', 'am-theme');
  theme.appendChild(el('span', 'am-label', 'Color scheme'));
  ['system', 'light', 'dark'].forEach(function (t) {
    var b = el('button', '', t === 'system' ? 'auto' : t);
    b.type = 'button';
    b.dataset.theme = t;
    b.addEventListener('click', function () {
      setTheme(t);
      theme.querySelectorAll('button').forEach((btn) => {
        btn.setAttribute(
          'aria-pressed',
          btn.dataset.theme === t ? 'true' : 'false'
        );
      });
    });
    theme.appendChild(b);
  });
  menu.appendChild(theme);
  if (T.viewasEligible) {
    var viewAsBox = el('div', 'am-theme am-viewas');
    viewAsBox.appendChild(el('span', 'am-label', 'View as'));
    var viewAsSelect = document.createElement('select');
    viewAsSelect.setAttribute('aria-label', 'View as role');
    [
      ['', 'yourself'],
      ['expert', 'site-wide expert'],
      ['member', 'plain member'],
      ['out', 'signed out'],
    ].forEach(function (p) {
      var o = document.createElement('option');
      o.value = p[0];
      o.textContent = p[1];
      viewAsSelect.appendChild(o);
    });
    viewAsSelect.value = viewAsMode();
    viewAsSelect.addEventListener('click', function (ev) {
      ev.stopPropagation();
    });
    viewAsSelect.addEventListener('change', function () {
      try {
        if (viewAsSelect.value)
          sessionStorage.setItem('tar-viewas', viewAsSelect.value);
        else sessionStorage.removeItem('tar-viewas');
      } catch (e) {}
      location.reload();
    });
    viewAsBox.appendChild(viewAsSelect);
    menu.appendChild(viewAsBox);
  }
  if ((T.experts || []).indexOf((d.user || '').toLowerCase()) >= 0) {
    menu.appendChild(item('Expert panel', rel + 'expert/'));
  }
  if ((T.committee || []).indexOf((d.user || '').toLowerCase()) >= 0) {
    menu.appendChild(item('Steering Committee', rel + 'committee/'));
  }
  if ((T.founders || []).indexOf((d.user || '').toLowerCase()) >= 0) {
    menu.appendChild(item('Founder panel', rel + 'founder/'));
  }
  const logoutItem = item('Log out', `${api}/logout`);
  logoutItem.addEventListener('click', () => {
    try {
      sessionStorage.removeItem('tar-me-nav');
    } catch (_e) {}
    broadcastArchive({ type: 'auth', loggedIn: false, user: '' });
  });
  menu.appendChild(logoutItem);
  avatarBtn.addEventListener('click', function (ev) {
    ev.stopPropagation();
    menu.hidden = !menu.hidden;
    avatarBtn.setAttribute('aria-expanded', menu.hidden ? 'false' : 'true');
    if (!menu.hidden) loadAccountStats();
  });
  document.addEventListener('click', function () {
    menu.hidden = true;
    avatarBtn.setAttribute('aria-expanded', 'false');
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && !menu.hidden) {
      menu.hidden = true;
      avatarBtn.setAttribute('aria-expanded', 'false');
      avatarBtn.focus();
    }
  });
  menuWrap.appendChild(avatarBtn);
  menuWrap.appendChild(menu);
  box.appendChild(menuWrap);
  var currentTheme = 'system';
  try {
    currentTheme = localStorage.getItem('tar-theme') || 'system';
  } catch (e) {}
  theme.querySelectorAll('button').forEach(function (b) {
    const on = b.dataset.theme === currentTheme;
    b.classList.toggle('on', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
});

// ---- multi-pick: several registered things, chosen one at a time ----
// The pattern everywhere: a registered game/member/group is picked from a
// list you can type into, never typed blind. For multi-valued fields a
// datalist alone cannot do it (picking replaces the whole value), so the
// real input goes hidden and chips carry the choices.
// ---- the type-to-find picker (issue #56) ----
// Replaces a <select> or an <input> in place with a search box that asks
// the archivist as you type (debounced), or a local list, and shows the
// matches to click. The original element's name travels on a hidden
// input, so forms post exactly what they did. `opts.source(q)` returns a
// promise of items ({value, label}) or an array; `opts.filter(item)`
// drops what the page knows would be refused; `opts.onPick(item)`.
var searchCache = {};
export function searchArchive(kind, q) {
  var key = kind + '\u0000' + q.toLowerCase();
  if (searchCache[key]) return Promise.resolve(searchCache[key]);
  return fetchWithTimeout(
    api +
      '/api/search?kind=' +
      kind +
      '&q=' +
      encodeURIComponent(q) +
      '&limit=40',
    { credentials: 'include' },
    8000
  )
    .then((r) => {
      if (!r?.ok) throw new Error(`HTTP ${r ? r.status : 0}`);
      return r.json();
    })
    .then((j) => {
      if (!j?.ok || !Array.isArray(j.items)) return [];
      const items = j.items.map((it) =>
        typeof it === 'string'
          ? { value: it, label: it }
          : { value: it.key, label: `${it.title} (${it.key})`, item: it }
      );
      searchCache[key] = items;
      return items;
    })
    .catch(function () {
      return [];
    });
}
function localSource(items) {
  return function (q) {
    var low = q.toLowerCase();
    return items.filter(function (it) {
      return (
        it.label.toLowerCase().indexOf(low) >= 0 ||
        String(it.value).toLowerCase().indexOf(low) >= 0
      );
    });
  };
}
export function armPicker(field, opts) {
  if (!field || !field.parentNode || field.dataset.picker) return null;
  field.dataset.picker = '1';
  var hidden = document.createElement('input');
  hidden.type = 'hidden';
  hidden.name = field.name;
  hidden.required = field.required;
  var wrap = el('div', 'gamepick pickwrap');
  var search = document.createElement('input');
  search.className = 'gamesearch';
  search.autocomplete = 'off';
  search.placeholder = opts.placeholder || 'Type to find…';
  if (field.required) search.required = true;
  var list = el('div', 'gamelist');
  list.hidden = true;
  wrap.appendChild(search);
  wrap.appendChild(list);
  wrap.appendChild(hidden);
  field.parentNode.replaceChild(wrap, field);
  var timer = null,
    serial = 0,
    picked = null;
  function choose(it) {
    picked = it;
    hidden.value = it.value;
    search.value = it.label;
    list.hidden = true;
    if (opts.onPick) opts.onPick(it);
  }
  function show(items) {
    list.innerHTML = '';
    items = items
      .filter(function (it) {
        return !opts.filter || opts.filter(it);
      })
      .slice(0, 12);
    if (!items.length) {
      list.appendChild(
        el('div', 'authopt authnone', opts.empty || 'nothing matches')
      );
    }
    items.forEach(function (it) {
      var row = el('div', 'authopt', it.label);
      row.addEventListener('mousedown', function (ev) {
        ev.preventDefault();
        choose(it);
      });
      list.appendChild(row);
    });
    list.hidden = false;
  }
  function lookup() {
    var q = search.value.trim();
    if (picked && search.value !== picked.label) {
      picked = null;
      hidden.value = '';
    }
    if (!q) {
      list.hidden = true;
      return;
    }
    var mine = ++serial;
    Promise.resolve(opts.source(q)).then(function (items) {
      if (mine === serial) show(items);
    });
  }
  search.addEventListener('input', function () {
    clearTimeout(timer);
    timer = setTimeout(lookup, 180);
  });
  search.addEventListener('focus', lookup);
  search.addEventListener('blur', function () {
    setTimeout(function () {
      list.hidden = true;
    }, 150);
  });
  search.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !list.hidden) {
      var first = list.querySelector('.authopt:not(.authnone)');
      if (first && !picked) {
        e.preventDefault();
        first.dispatchEvent(new MouseEvent('mousedown'));
      }
    }
  });
  var form = wrap.closest('form');
  if (form)
    form.addEventListener('reset', function () {
      picked = null;
      hidden.value = '';
      search.value = '';
    });
  return {
    input: hidden,
    search: search,
    value: function () {
      return hidden.value;
    },
    picked: function () {
      return picked;
    },
    set: choose,
    clear: function () {
      picked = null;
      hidden.value = '';
      search.value = '';
    },
  };
}

export function armMultiPick(form, name, listId, allowed, fill) {
  var input = form && form.querySelector('[name=' + name + ']');
  if (!input || !input.parentNode) return null;
  input.type = 'hidden';
  var pickInput = el('input', 'pickbox');
  pickInput.setAttribute('list', listId);
  pickInput.placeholder = 'type to find; picking adds it';
  if (fill) {
    var fillTimer = null;
    pickInput.addEventListener('input', function () {
      clearTimeout(fillTimer);
      var q = pickInput.value.trim();
      if (q)
        fillTimer = setTimeout(function () {
          fill(q);
        }, 180);
    });
  }
  var chipsBox = el('span', 'picked');
  var chosen = [];
  function sync() {
    input.value = chosen.join(' ');
    chipsBox.innerHTML = '';
    chosen.forEach(function (k) {
      var c = el('span', 'chip', k + ' ');
      var x = el('button', 'chipx', '×');
      x.type = 'button';
      x.setAttribute('aria-label', 'remove ' + k);
      x.addEventListener('click', function () {
        chosen.splice(chosen.indexOf(k), 1);
        sync();
      });
      c.appendChild(x);
      chipsBox.appendChild(c);
    });
  }
  function add() {
    var v = pickInput.value.trim();
    if (!v) return;
    var ok = allowed ? allowed().indexOf(v) >= 0 : true;
    if (ok && chosen.indexOf(v) < 0) chosen.push(v);
    if (ok) pickInput.value = '';
    sync();
  }
  pickInput.addEventListener('change', add);
  pickInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      e.preventDefault();
      add();
    }
  });
  input.parentNode.insertBefore(pickInput, input);
  input.parentNode.insertBefore(chipsBox, input);
  form.addEventListener('reset', function () {
    chosen.length = 0;
    sync();
  });
  return {
    reset: function () {
      chosen.length = 0;
      sync();
    },
    set: function (vs) {
      chosen.length = 0;
      (vs || []).forEach(function (v) {
        chosen.push(v);
      });
      sync();
    },
  };
}
// any form input marked data-pick becomes one, with that datalist
document.querySelectorAll('input[data-pick]').forEach(function (inp) {
  armMultiPick(inp.form, inp.name, inp.getAttribute('data-pick'), null);
});

// ---- file rows: the files a movie was made against (ROMs, discs,
// sources), one row each with a picker that hashes locally ----
function sha1Hex(file) {
  return file
    .arrayBuffer()
    .then(function (buf) {
      return crypto.subtle.digest('SHA-1', buf);
    })
    .then(function (hash) {
      return Array.prototype.map
        .call(new Uint8Array(hash), function (b) {
          return b.toString(16).padStart(2, '0');
        })
        .join('');
    });
}
function initFileRows(box) {
  if (!box || box.dataset.armed) return null;
  box.dataset.armed = '1';
  var list = box.querySelector('.filerow-list');
  var tpl = box.querySelector('.filerow-tpl');
  function addRow(entry) {
    var row = tpl.content.firstElementChild.cloneNode(true);
    var nameIn = row.querySelector('input[name=file_name]');
    var shaIn = row.querySelector('input[name=file_sha1]');
    var picker = row.querySelector('input[type=file]');
    if (entry) {
      nameIn.value = entry.name || '';
      shaIn.value = entry.sha1 || '';
    }
    picker.addEventListener('change', function () {
      var file = picker.files && picker.files[0];
      if (!file) return;
      nameIn.value = file.name;
      shaIn.value = '';
      shaIn.placeholder = 'hashing…';
      sha1Hex(file)
        .then(function (hex) {
          shaIn.value = hex;
          shaIn.placeholder = 'SHA1 (40 hex), optional';
          checkSha();
        })
        .catch(function () {
          shaIn.placeholder = 'could not hash; type the SHA1';
        });
    });
    function checkSha() {
      var v = shaIn.value.trim();
      var ok = v === '' || /^[0-9a-fA-F]{40}$/.test(v);
      shaIn.classList.toggle('bad', !ok);
      shaIn.title = ok
        ? ''
        : 'a SHA1 is exactly 40 hexadecimal characters (' +
          v.length +
          ' so far)';
      return ok;
    }
    shaIn.addEventListener('input', checkSha);
    row.querySelector('.rmfile').addEventListener('click', function () {
      row.remove();
    });
    list.appendChild(row);
    return row;
  }
  var seed = [];
  try {
    seed = JSON.parse(box.dataset.files || '[]');
  } catch (e) {}
  seed.forEach(addRow);
  // always show at least one row so file_name / file_sha1 are immediately visible
  if (!seed.length) addRow();
  box.querySelector('.addfile').addEventListener('click', function () {
    var row = addRow();
    row.querySelector('input[name=file_name]').focus();
  });
  // every row's sha1 must be well-formed, or the form does not go
  return {
    valid: function () {
      var bad = list.querySelector('input[name=file_sha1].bad');
      if (bad) {
        bad.focus();
        return false;
      }
      return true;
    },
    // rows offered from elsewhere (a movie that lists its own files): a
    // file already there is left as it is, one named without its SHA1
    // gains it, an empty row is used before a new one is made. Answers
    // how many rows it wrote.
    fill: function (entries) {
      var wrote = 0;
      (entries || []).forEach(function (entry) {
        var name = (entry.name || '').trim();
        var sha1 = (entry.sha1 || '').trim().toLowerCase();
        if (!name) return;
        var rows = Array.prototype.map.call(
          list.querySelectorAll('.filerow'),
          function (row) {
            return {
              name: row.querySelector('input[name=file_name]'),
              sha1: row.querySelector('input[name=file_sha1]'),
            };
          }
        );
        var there = rows.some(function (row) {
          var has = row.sha1.value.trim().toLowerCase();
          return has ? has === sha1 : !sha1 && row.name.value.trim() === name;
        });
        if (there) return;
        var bare = rows.filter(function (row) {
          return !row.sha1.value.trim() && row.name.value.trim() === name;
        })[0];
        var blank = rows.filter(function (row) {
          return !row.sha1.value.trim() && !row.name.value.trim();
        })[0];
        var into = bare || blank;
        if (into) {
          into.name.value = name;
          into.sha1.value = sha1;
          into.sha1.classList.remove('bad');
        } else addRow({ name: name, sha1: sha1 });
        wrote++;
      });
      if (wrote) list.dispatchEvent(new Event('input', { bubbles: true }));
      return wrote;
    },
    // the rows that say something, as {name, sha1}, in order
    entries: function () {
      var out = [];
      list.querySelectorAll('.filerow').forEach(function (row) {
        var name = row.querySelector('input[name=file_name]').value.trim();
        var sha1 = row
          .querySelector('input[name=file_sha1]')
          .value.trim()
          .toLowerCase();
        if (name || sha1) out.push({ name: name, sha1: sha1 });
      });
      return out;
    },
    // back to one empty row
    clear: function () {
      list.innerHTML = '';
      addRow();
      list.dispatchEvent(new Event('input', { bubbles: true }));
    },
  };
}
document.querySelectorAll('.filerows').forEach(function (box) {
  var form = box.closest('form');
  var widget = initFileRows(box);
  if (form && widget) fileRowsOf[form.id] = widget;
});

// ---- create-game / create-category pages ----
// The metrics editor both forms share: up to 4 rows, order = tie-break
// hierarchy; time is a row like any other (a row labeled Time is the
// run's classic time). An empty array `[]` (via the No metric checkbox)
// means purely artistic: verifiable, ranked by stars alone.
export function initMetricsEd(root, initial) {
  const rowsEl = root.querySelector('.mrows');
  const addBtn = root.querySelector('.med-add');
  const noneBox = root.querySelector('.med-none');
  const metricsField = root.querySelector('[name=metrics]');
  let noMetric = Array.isArray(initial) && initial.length === 0;
  let rows = []; // {label,type,better,unit,badge,updateTimeLock}; time is a metric like any other
  function serialize() {
    if (noMetric) {
      metricsField.value = '[]';
      return;
    }
    var arr = rows
      .map(function (row) {
        var isTime = (row.label.value || '').trim().toLowerCase() === 'time';
        return {
          label: isTime ? 'Time' : row.label.value.trim(),
          type: isTime ? 'time' : row.type.value,
          better: isTime ? 'lower' : row.better.value,
          unit:
            !isTime && row.type.value === 'number' && row.unit.value.trim()
              ? row.unit.value.trim()
              : undefined,
        };
      })
      .filter(function (m) {
        return m.label;
      });
    metricsField.value = arr.length ? JSON.stringify(arr) : '';
  }
  function paint() {
    if (noneBox) noneBox.checked = noMetric;
    rowsEl.hidden = noMetric;
    addBtn.hidden = noMetric;
    if (noMetric) {
      addBtn.disabled = true;
      serialize();
      return;
    }
    rowsEl.innerHTML = '';
    rows.forEach(function (row, i) {
      row.updateTimeLock();
      var isTime = (row.label.value || '').trim().toLowerCase() === 'time';
      var div = el('div', 'mrow' + (isTime ? ' mrow-time' : ''));
      var fields = el('div', 'mfields');
      fields.appendChild(row.label);
      fields.appendChild(row.type);
      fields.appendChild(row.better);
      fields.appendChild(row.unit);
      div.appendChild(fields);
      div.appendChild(row.badge);
      [
        ['↑', -1],
        ['↓', 1],
      ].forEach(function (move) {
        var b = el('button', 'btn quiet mmove', move[0]);
        b.type = 'button';
        b.disabled = i + move[1] < 0 || i + move[1] >= rows.length;
        b.addEventListener('click', function () {
          rows.splice(i + move[1], 0, rows.splice(i, 1)[0]);
          paint();
        });
        div.appendChild(b);
      });
      var removeBtn = el('button', 'btn quiet mmove', '×');
      removeBtn.type = 'button';
      removeBtn.addEventListener('click', function () {
        rows.splice(i, 1);
        paint();
      });
      div.appendChild(removeBtn);
      rowsEl.appendChild(div);
    });
    addBtn.disabled = rows.length >= 4;
    serialize();
  }
  function makeRow(def) {
    var badge = el('span', 'mtime-chip', 'reserved: classic time');
    badge.title = "Reserved label for the run's classic time (lower is better)";
    var row = {
      label: el('input', 'mlabel'),
      type: el('select', 'mselect mtype'),
      better: el('select', 'mselect mbetter'),
      unit: el('input', 'munit'),
      badge: badge,
      updateTimeLock: function () {
        var isTime = (row.label.value || '').trim().toLowerCase() === 'time';
        if (isTime) {
          row.type.value = 'time';
          row.better.value = 'lower';
          row.type.disabled = true;
          row.better.disabled = true;
          row.unit.hidden = true;
          row.badge.hidden = false;
          row.label.title =
            "Reserved label for the run's classic time (lower is better)";
        } else {
          row.type.disabled = false;
          row.better.disabled = false;
          row.unit.hidden = row.type.value === 'time';
          row.badge.hidden = true;
          row.label.title = '';
        }
      },
    };
    row.label.placeholder = 'Name (e.g., Score)';
    row.label.setAttribute('aria-label', 'Metric name');
    row.type.setAttribute('aria-label', 'Metric type');
    row.better.setAttribute('aria-label', 'Ranking direction');
    [
      ['number', 'number'],
      ['time', 'time (h:mm:ss)'],
    ].forEach(function (o) {
      var op = document.createElement('option');
      op.value = o[0];
      op.textContent = o[1];
      row.type.appendChild(op);
    });
    [
      ['higher', 'higher is better'],
      ['lower', 'lower is better'],
    ].forEach(function (o) {
      var op = document.createElement('option');
      op.value = o[0];
      op.textContent = o[1];
      row.better.appendChild(op);
    });
    row.unit.placeholder = 'Unit (e.g., pts)';
    row.unit.setAttribute('aria-label', 'Metric unit');
    if (def) {
      row.label.value = def.label || (def.key === 'time' ? 'Time' : '');
      row.type.value = def.type || 'number';
      row.better.value = def.better || 'lower';
      row.unit.value = def.unit || '';
    }
    row.updateTimeLock();
    row.label.addEventListener('input', function () {
      row.updateTimeLock();
      serialize();
    });
    row.type.addEventListener('change', function () {
      row.unit.hidden = row.type.value === 'time';
      serialize();
    });
    row.better.addEventListener('change', serialize);
    row.unit.addEventListener('input', serialize);
    return row;
  }
  if (noneBox) {
    noneBox.addEventListener('change', () => {
      noMetric = noneBox.checked;
      paint();
    });
  }
  addBtn.addEventListener('click', () => {
    if (noMetric || rows.length >= 4) return;
    rows.push(makeRow(null));
    paint();
  });
  const ownerForm = root.closest('form');
  if (ownerForm) {
    ownerForm.addEventListener('reset', () => {
      noMetric = false;
      rows = [];
      setTimeout(paint, 0);
    });
  }
  (initial || []).forEach(function (def) {
    // the stored reserved form {key:'time'} is just a Time row here: the
    // label Time slugifies back to the same key on save
    if (def.key === 'time')
      rows.push(
        makeRow({
          label: def.label || 'Time',
          type: 'time',
          better: 'lower',
        })
      );
    else rows.push(makeRow(def));
  });
  paint();
  return {
    value: function () {
      return metricsField.value;
    },
    sync: paint,
  };
}
// ---- mobile navigation ----
var navToggle = document.getElementById('navtoggle');
if (navToggle) {
  var navEl = navToggle.closest('.nav');
  navToggle.addEventListener('click', function () {
    var open = navEl.classList.toggle('open');
    navToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    navToggle.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
  });
  // a tap outside, Escape, or following a link, closes it again
  document.addEventListener('click', function (e) {
    if (navEl.classList.contains('open') && !navEl.contains(e.target)) {
      navEl.classList.remove('open');
      navToggle.setAttribute('aria-expanded', 'false');
      navToggle.setAttribute('aria-label', 'Open menu');
    }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && navEl.classList.contains('open')) {
      navEl.classList.remove('open');
      navToggle.setAttribute('aria-expanded', 'false');
      navToggle.setAttribute('aria-label', 'Open menu');
      navToggle.focus();
    }
  });
}

// ---- sortable tables: click any column header to re-sort ----
function cellValue(td) {
  if (!td) return { type: 'empty', val: null };
  if (td.dataset && td.dataset.sort !== undefined) {
    var sv = td.dataset.sort;
    var num = Number(sv);
    return isNaN(num)
      ? { type: 'text', val: sv.toLowerCase() }
      : { type: 'num', val: num };
  }
  var raw = td.textContent.trim();
  if (raw === '' || raw === '—' || raw === '·' || raw === '-') {
    return { type: 'empty', val: null };
  }
  var mainChild = td.querySelector ? td.querySelector('b, a') : null;
  var primaryText =
    mainChild && td.children && td.children[0] === mainChild
      ? mainChild.textContent.trim()
      : raw;

  var dateMatch = raw.match(
    /^(\d{1,2})-(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-(\d{4})(?:\s+(\d{2}:\d{2}(?::\d{2})?))?$/i
  );
  if (dateMatch) {
    var mIdx = -1;
    for (var mi = 0; mi < MONTH_ABBR.length; mi++) {
      if (MONTH_ABBR[mi].toLowerCase() === dateMatch[2].toLowerCase()) {
        mIdx = mi;
        break;
      }
    }
    if (mIdx !== -1) {
      var dStr = dateMatch[1].length === 1 ? '0' + dateMatch[1] : dateMatch[1];
      var mStr = mIdx + 1 < 10 ? '0' + (mIdx + 1) : String(mIdx + 1);
      const tPart = dateMatch[4] ? ` ${dateMatch[4]}` : '';
      return { type: 'text', val: `${dateMatch[3]}-${mStr}-${dStr}${tPart}` };
    }
  }

  var timeMatch = raw.match(/^(?:(\d+):)?(\d{1,2}):(\d{2}(?:\.\d+)?)$/);
  if (timeMatch) {
    var h = timeMatch[1] ? parseFloat(timeMatch[1]) : 0;
    var m = parseFloat(timeMatch[2]);
    var s = parseFloat(timeMatch[3]);
    return { type: 'num', val: h * 3600 + m * 60 + s };
  }
  var numStr = raw.replace(/[★+,\s]/g, '').replace(/f$/i, '');
  if (/^-?\d+(?:\.\d+)?$/.test(numStr)) {
    return { type: 'num', val: parseFloat(numStr) };
  }
  return { type: 'text', val: primaryText.toLowerCase() };
}

function compareCellValues(a, b, asc) {
  if (a.type === 'empty' && b.type === 'empty') return 0;
  if (a.type === 'empty') return 1;
  if (b.type === 'empty') return -1;

  var res = 0;
  if (a.type === 'num' && b.type === 'num') {
    res = a.val - b.val;
  } else {
    var aStr = a.val !== null ? String(a.val) : '';
    var bStr = b.val !== null ? String(b.val) : '';
    res = aStr.localeCompare(bStr, undefined, {
      numeric: true,
      sensitivity: 'base',
    });
  }
  return asc ? res : -res;
}

export function armSortableTable(table) {
  if (!table || table.dataset.sortArmed) return;
  table.dataset.sortArmed = '1';
  var thead = table.tHead || table.querySelector('thead');
  if (!thead) return;
  var ths = Array.prototype.slice.call(thead.querySelectorAll('th'));
  if (!ths.length) return;
  var tbody =
    table.tBodies && table.tBodies[0]
      ? table.tBodies[0]
      : table.querySelector('tbody');
  if (!tbody) return;

  ths.forEach(function (th, colIdx) {
    th.classList.add('sorth');
    if (!th.getAttribute('role')) th.setAttribute('role', 'columnheader');
    if (!th.getAttribute('tabindex')) th.setAttribute('tabindex', '0');

    var isAsc = th.classList.contains('sort-asc');
    var isDesc = th.classList.contains('sort-desc');
    if (isAsc) th.setAttribute('aria-sort', 'ascending');
    else if (isDesc) th.setAttribute('aria-sort', 'descending');
    else th.setAttribute('aria-sort', 'none');

    function sortCol() {
      var asc;
      if (th.classList.contains('sort-desc')) {
        asc = true;
      } else if (th.classList.contains('sort-asc')) {
        asc = false;
      } else {
        asc = !th.classList.contains('num') && th.dataset.type !== 'num';
      }

      ths.forEach(function (otherTh) {
        otherTh.classList.remove('sort-asc');
        otherTh.classList.remove('sort-desc');
        otherTh.setAttribute('aria-sort', 'none');
      });
      th.classList.add(asc ? 'sort-asc' : 'sort-desc');
      th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');

      var rows = Array.prototype.slice
        .call(tbody.rows)
        .map(function (row, idx) {
          return { row: row, val: cellValue(row.cells[colIdx]), idx: idx };
        });
      rows.sort(function (a, b) {
        return compareCellValues(a.val, b.val, asc) || a.idx - b.idx;
      });
      if (
        typeof document !== 'undefined' &&
        typeof document.createDocumentFragment === 'function' &&
        typeof Node !== 'undefined' &&
        tbody instanceof Node
      ) {
        const frag = document.createDocumentFragment();
        for (const item of rows) frag.appendChild(item.row);
        tbody.appendChild(frag);
      } else {
        for (const item of rows) tbody.appendChild(item.row);
      }
      if (table._paginator) {
        table._paginator.update();
      }
    }

    th.addEventListener('click', sortCol);
    th.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        sortCol();
      }
    });
  });

  var wrap =
    (typeof table.closest === 'function' ? table.closest('.tblwrap') : null) ||
    table;
  var key =
    (table.dataset && table.dataset.pagesizeKey) ||
    (wrap && wrap.dataset && wrap.dataset.pagesizeKey);
  if (
    (table.classList &&
      typeof table.classList.contains === 'function' &&
      table.classList.contains('paginated')) ||
    key
  ) {
    var existingPag = wrap.nextElementSibling;
    var pagBox =
      existingPag &&
      existingPag.classList &&
      existingPag.classList.contains('pag-wrap')
        ? existingPag
        : el('div', 'pag-wrap');
    if (
      !pagBox.parentNode &&
      wrap.parentNode &&
      typeof wrap.parentNode.insertBefore === 'function'
    ) {
      wrap.parentNode.insertBefore(pagBox, wrap.nextSibling);
    }
    var itemLabel =
      (table.dataset && table.dataset.itemLabel) ||
      (wrap && wrap.dataset && wrap.dataset.itemLabel) ||
      'row';
    table._paginator = paginateElements(
      function () {
        return Array.prototype.slice.call(tbody.rows).filter(function (r) {
          return !r.dataset || !r.dataset.filtered;
        });
      },
      {
        key: key || 'table',
        container: pagBox,
        itemLabel: itemLabel,
      }
    );
  }
}

// ---- client-side pagination helper ----
// Reusable pagination helper for tables, lists, and element grids.
// Every item is in the page already and pagination only hides the rest, so
// a page holds plenty: a phone renders a few hundred rows without effort,
// and card thumbnails load lazily as they come into view.
export var TABLE_PAGE_SIZES = [50, 100, 250, 500]; // rows; default 100
export var GRID_PAGE_SIZES = [48, 96, 192, 384]; // cards; default 96
// Manages:
// - pageSize options: TABLE_PAGE_SIZES unless given, default 100
// - remembering pageSize per listKey in localStorage ('tar-pagesize-' + listKey)
// - current page navigation (prev, next, direct page, total pages)
// - rendering the .pag-bar UI with accessible controls
// - calling onChange(page, pageSize)
export function createPaginator(opts) {
  var listKey = opts.key || 'default';
  var storageKey = 'tar-pagesize-' + listKey;
  var sizes = opts.sizes || TABLE_PAGE_SIZES;
  var defaultSize = opts.defaultSize || 100;
  var pageSize = defaultSize;
  try {
    var saved = parseInt(localStorage.getItem(storageKey), 10);
    if (sizes.indexOf(saved) >= 0) pageSize = saved;
  } catch (e) {}

  var currentPage = opts.initialPage || 1;
  var totalItems = opts.total !== undefined ? opts.total : 0;
  var container = opts.container;
  var onChange = opts.onChange;
  var itemLabel = opts.itemLabel || 'item';

  function totalPages() {
    return Math.max(1, Math.ceil(totalItems / pageSize));
  }

  function renderControls() {
    if (!container) return;
    container.innerHTML = '';
    if (totalItems <= 0 && !opts.showEmpty) return;
    var maxP = totalPages();
    if (currentPage > maxP) currentPage = maxP;
    if (currentPage < 1) currentPage = 1;

    var bar = el('nav', 'pag-bar');
    bar.setAttribute('aria-label', 'Pagination');

    var startIdx = totalItems === 0 ? 0 : (currentPage - 1) * pageSize + 1;
    var endIdx = Math.min(currentPage * pageSize, totalItems);
    var info = el(
      'div',
      'pag-info',
      'Showing ' +
        startIdx +
        '\u2013' +
        endIdx +
        ' of ' +
        totalItems +
        ' ' +
        (totalItems === 1
          ? itemLabel
          : itemLabel.replace(/([^aeiou])y$/, '$1ie') + 's')
    );
    bar.appendChild(info);

    var nav = el('div', 'pag-nav');
    var prevBtn = el('button', 'pag-btn', '\u2190 Prev');
    prevBtn.type = 'button';
    prevBtn.disabled = currentPage <= 1;
    prevBtn.addEventListener('click', function () {
      if (currentPage > 1) {
        setPage(currentPage - 1);
      }
    });
    nav.appendChild(prevBtn);

    var pageIndicator = el(
      'span',
      'pag-cur',
      'Page ' + currentPage + ' of ' + maxP
    );
    nav.appendChild(pageIndicator);

    var nextBtn = el('button', 'pag-btn', 'Next \u2192');
    nextBtn.type = 'button';
    nextBtn.disabled = currentPage >= maxP;
    nextBtn.addEventListener('click', function () {
      if (currentPage < maxP) {
        setPage(currentPage + 1);
      }
    });
    nav.appendChild(nextBtn);
    bar.appendChild(nav);

    var sizeWrap = el('label', 'pag-size');
    sizeWrap.appendChild(document.createTextNode('Per page: '));
    var select = document.createElement('select');
    sizes.forEach(function (s) {
      var opt = document.createElement('option');
      opt.value = s;
      opt.textContent = s;
      if (s === pageSize) opt.selected = true;
      select.appendChild(opt);
    });
    select.addEventListener('change', function () {
      var newSize = parseInt(select.value, 10);
      if (sizes.indexOf(newSize) >= 0) {
        pageSize = newSize;
        try {
          localStorage.setItem(storageKey, String(pageSize));
        } catch (e) {}
        currentPage = 1;
        trigger();
      }
    });
    sizeWrap.appendChild(select);
    bar.appendChild(sizeWrap);

    container.appendChild(bar);
  }

  function trigger() {
    renderControls();
    if (typeof onChange === 'function') onChange(currentPage, pageSize);
  }

  function setPage(p) {
    currentPage = Math.max(1, Math.min(p, totalPages()));
    trigger();
  }

  function setTotal(n) {
    totalItems = n;
    var maxP = totalPages();
    if (currentPage > maxP) currentPage = maxP;
    renderControls();
  }

  renderControls();

  return {
    setPage: setPage,
    setTotal: setTotal,
    getPage: function () {
      return currentPage;
    },
    getPageSize: function () {
      return pageSize;
    },
    update: trigger,
  };
}

export function paginateElements(elements, opts) {
  var listKey = opts.key || 'default';
  var container = opts.container;
  var getItems =
    typeof elements === 'function'
      ? elements
      : function () {
          return Array.prototype.slice.call(elements);
        };
  var itemLabel = opts.itemLabel || 'item';

  var pag = createPaginator({
    key: listKey,
    total: getItems().length,
    container: container,
    itemLabel: itemLabel,
    onChange: function (page, size) {
      var items = getItems();
      var start = (page - 1) * size;
      var end = start + size;
      items.forEach(function (item, idx) {
        item.hidden = !(idx >= start && idx < end);
      });
      if (typeof opts.onPage === 'function') opts.onPage(page, size);
    },
  });

  var initialItems = getItems();
  var p0 = pag.getPage(),
    s0 = pag.getPageSize();
  var start0 = (p0 - 1) * s0,
    end0 = start0 + s0;
  initialItems.forEach(function (item, idx) {
    item.hidden = !(idx >= start0 && idx < end0);
  });

  return pag;
}

// Match scoring helper: ranks search hits by strength of match.
// Prioritizes: exact match > word exact match > starts-with > word starts-with > substring.
export function scoreString(target, needle) {
  if (!target || !needle) return 0;
  var t = target.toLowerCase();
  var n = needle.toLowerCase();
  if (t === n) return 1000;
  var idx = t.indexOf(n);
  if (idx === -1) return 0;

  var words = t.split(/[\s\-_/:]+/);
  if (idx === 0) {
    if (words[0] === n) return 900;
    return 750;
  }

  for (var i = 0; i < words.length; i++) {
    if (words[i] === n) return Math.max(700, 850 - i * 10);
  }

  for (var j = 0; j < words.length; j++) {
    if (words[j].indexOf(n) === 0) return Math.max(500, 700 - j * 10);
  }

  return Math.max(10, 300 - idx * 5 - Math.min(50, t.length));
}

// ---- site-wide navbar search ----
var searchIndexCache = null;
var searchIndexPromise = null;

export function loadSearchIndex() {
  if (searchIndexCache) return Promise.resolve(searchIndexCache);
  if (!searchIndexPromise) {
    var url = (rel || '') + 'assets/search-index.json' + (versionQuery || '');
    searchIndexPromise = fetchWithTimeout(url, {}, 10000)
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (data) {
        searchIndexCache = data;
        return data;
      })
      .catch(function (err) {
        searchIndexPromise = null;
        throw err;
      });
  }
  return searchIndexPromise;
}

export function initNavSearch() {
  if (typeof document === 'undefined') return;
  var form = document.getElementById('navsearch');
  var input = document.getElementById('navsearch-input');
  var pop = document.getElementById('navsearch-pop');
  if (!form || !input || !pop) return;

  var activeIdx = -1;

  function getItems() {
    return Array.prototype.slice.call(pop.querySelectorAll('.navsearch-item'));
  }

  function setActive(idx) {
    var items = getItems();
    items.forEach(function (el, i) {
      el.classList.toggle('active', i === idx);
      if (i === idx && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ block: 'nearest' });
      }
    });
    activeIdx = idx;
  }

  function closePop() {
    pop.hidden = true;
    pop.innerHTML = '';
    activeIdx = -1;
  }

  function doSearch() {
    var q = input.value.trim();
    if (!q) {
      closePop();
      return;
    }
    var needle = q.toLowerCase();
    loadSearchIndex()
      .then(function (data) {
        if (input.value.trim() !== q) return;

        var systems = (data.systems || [])
          .map(function (sys) {
            var sName = scoreString(sys.n, needle);
            var sKey = scoreString(sys.k, needle) * 1.2;
            return { item: sys, score: Math.max(sName, sKey) };
          })
          .filter(function (x) {
            return x.score > 0;
          })
          .sort(function (a, b) {
            return b.score - a.score || a.item.n.localeCompare(b.item.n);
          })
          .map(function (x) {
            return x.item;
          })
          .slice(0, 3);

        var groups = (data.groups || [])
          .map(function (gr) {
            var sTitle = scoreString(gr.t, needle);
            var sMembers = 0;
            if (gr.gt && gr.gt.length) {
              for (var i = 0; i < gr.gt.length; i++) {
                var sm = scoreString(gr.gt[i], needle);
                if (sm > sMembers) sMembers = sm;
              }
            }
            var sKey = scoreString(gr.k, needle);
            return {
              item: gr,
              score: Math.max(sTitle, sMembers * 0.75, sKey * 0.8),
            };
          })
          .filter(function (x) {
            return x.score > 0;
          })
          .sort(function (a, b) {
            return (
              b.score - a.score ||
              (b.item.gc || b.item.c || 0) - (a.item.gc || a.item.c || 0) ||
              a.item.t.localeCompare(b.item.t)
            );
          })
          .map(function (x) {
            return x.item;
          })
          .slice(0, 3);

        var games = (data.games || [])
          .map(function (g) {
            var sTitle = scoreString(g.t, needle);
            var sGroups = 0;
            if (g.g && g.g.length) {
              for (var i = 0; i < g.g.length; i++) {
                var sg = scoreString(g.g[i], needle);
                if (sg > sGroups) sGroups = sg;
              }
            }
            var sKey = scoreString(g.k, needle);
            return {
              item: g,
              score: Math.max(sTitle, sGroups * 0.75, sKey * 0.8),
            };
          })
          .filter(function (x) {
            return x.score > 0;
          })
          .sort(function (a, b) {
            return b.score - a.score || a.item.t.localeCompare(b.item.t);
          })
          .map(function (x) {
            return x.item;
          })
          .slice(0, 4);

        var authors = (data.authors || [])
          .map(function (a) {
            return { item: a, score: scoreString(a.u, needle) };
          })
          .filter(function (x) {
            return x.score > 0;
          })
          .sort(function (a, b) {
            return (
              b.score - a.score ||
              (b.item.r || 0) - (a.item.r || 0) ||
              a.item.u.localeCompare(b.item.u)
            );
          })
          .map(function (x) {
            return x.item;
          })
          .slice(0, 3);

        var runs = (data.runs || [])
          .map(function (r) {
            var sTitle = scoreString(r.t, needle);
            var sCat = scoreString(r.c, needle);
            var sAuthors = 0;
            if (r.a && r.a.length) {
              for (var i = 0; i < r.a.length; i++) {
                var sa = scoreString(r.a[i], needle);
                if (sa > sAuthors) sAuthors = sa;
              }
            }
            var sId =
              r.id && r.id.toLowerCase() === needle
                ? 1000
                : r.id && r.id.toLowerCase().indexOf(needle) === 0
                  ? 600
                  : 0;
            return {
              item: r,
              score: Math.max(sTitle, sCat * 0.8, sAuthors * 0.85, sId),
            };
          })
          .filter(function (x) {
            return x.score > 0;
          })
          .sort(function (a, b) {
            return (
              b.score - a.score ||
              (b.item.stars || 0) - (a.item.stars || 0) ||
              String(b.item.d).localeCompare(String(a.item.d))
            );
          })
          .map(function (x) {
            return x.item;
          })
          .slice(0, 4);

        var total =
          systems.length +
          groups.length +
          games.length +
          authors.length +
          runs.length;
        if (total === 0) {
          pop.innerHTML =
            '<div class="navsearch-empty">No results for "' +
            escapeHtml(q) +
            '"</div>';
          pop.hidden = false;
          activeIdx = -1;
          return;
        }

        var html = '';
        if (systems.length) {
          html +=
            '<div class="navsearch-group"><div class="navsearch-cat">Systems</div>';
          systems.forEach(function (sys) {
            const sysHref =
              sys.pg === false
                ? `${rel || ''}systems/?q=${encodeURIComponent(sys.k)}`
                : `${rel || ''}systems/${escapeHtml(sys.k)}/`;
            html +=
              '<a class="navsearch-item" href="' +
              sysHref +
              '">' +
              '<span class="navsearch-badge">System</span>' +
              '<span class="navsearch-title">' +
              escapeHtml(sys.n) +
              '</span>' +
              '<span class="navsearch-sub">' +
              (sys.gc || 0) +
              ' game' +
              (sys.gc === 1 ? '' : 's') +
              ' · ' +
              (sys.rc || 0) +
              ' run' +
              (sys.rc === 1 ? '' : 's') +
              '</span>' +
              '</a>';
          });
          html += '</div>';
        }

        if (groups.length) {
          html +=
            '<div class="navsearch-group"><div class="navsearch-cat">Game Groups</div>';
          groups.forEach(function (gr) {
            html +=
              '<a class="navsearch-item" href="' +
              (rel || '') +
              'groups/' +
              escapeHtml(gr.k) +
              '/">' +
              '<span class="navsearch-badge">Group</span>' +
              '<span class="navsearch-title">' +
              escapeHtml(gr.t) +
              '</span>' +
              '<span class="navsearch-sub">' +
              (gr.gc || gr.c || 0) +
              ' game' +
              ((gr.gc || gr.c) === 1 ? '' : 's') +
              ' · ' +
              (gr.rc || 0) +
              ' run' +
              (gr.rc === 1 ? '' : 's') +
              '</span>' +
              '</a>';
          });
          html += '</div>';
        }

        if (games.length) {
          html +=
            '<div class="navsearch-group"><div class="navsearch-cat">Games</div>';
          games.forEach(function (g) {
            var grp =
              g.g && g.g.length ? ' · part of ' + escapeHtml(g.g[0]) : '';
            html +=
              '<a class="navsearch-item" href="' +
              (rel || '') +
              'games/' +
              escapeHtml(g.k) +
              '/">' +
              '<span class="navsearch-badge">Game</span>' +
              '<span class="navsearch-title">' +
              escapeHtml(g.t) +
              '</span>' +
              '<span class="navsearch-sub">' +
              escapeHtml(g.sn) +
              grp +
              '</span>' +
              '</a>';
          });
          html += '</div>';
        }

        if (authors.length) {
          html +=
            '<div class="navsearch-group"><div class="navsearch-cat">Authors</div>';
          authors.forEach(function (a) {
            html +=
              '<a class="navsearch-item" href="' +
              (rel || '') +
              'authors/' +
              escapeHtml(a.p) +
              '/">' +
              '<span class="navsearch-badge">Author</span>' +
              '<span class="navsearch-title">@' +
              escapeHtml(a.u) +
              '</span>' +
              '<span class="navsearch-sub">' +
              a.r +
              ' run' +
              (a.r === 1 ? '' : 's') +
              '</span>' +
              '</a>';
          });
          html += '</div>';
        }

        if (runs.length) {
          html +=
            '<div class="navsearch-group"><div class="navsearch-cat">Runs</div>';
          runs.forEach(function (r) {
            html +=
              '<a class="navsearch-item" href="' +
              (rel || '') +
              'runs/' +
              escapeHtml(r.id) +
              '/">' +
              '<span class="navsearch-badge">Run</span>' +
              '<span class="navsearch-title">' +
              escapeHtml(r.t) +
              ' <span class="bcat">' +
              escapeHtml(r.c) +
              '</span></span>' +
              '<span class="navsearch-sub">' +
              escapeHtml(r.a.join(', ')) +
              '</span>' +
              '</a>';
          });
          html += '</div>';
        }

        html +=
          '<div class="navsearch-foot"><a class="navsearch-all" href="' +
          (rel || '') +
          'search/?q=' +
          encodeURIComponent(q) +
          '">View all matching results →</a></div>';

        pop.innerHTML = html;
        pop.hidden = false;
        activeIdx = -1;
      })
      .catch(function () {});
  }

  let navSearchTimer = null;
  input.addEventListener('focus', () => {
    loadSearchIndex().catch(() => {});
    if (input.value.trim()) doSearch();
  });

  input.addEventListener('input', () => {
    clearTimeout(navSearchTimer);
    if (!input.value.trim()) {
      closePop();
      return;
    }
    navSearchTimer = setTimeout(doSearch, 120);
  });

  input.addEventListener('keydown', function (ev) {
    if (pop.hidden) return;
    var items = getItems();
    if (!items.length) return;

    if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      var next = activeIdx + 1;
      if (next >= items.length) next = 0;
      setActive(next);
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      var prev = activeIdx - 1;
      if (prev < 0) prev = items.length - 1;
      setActive(prev);
    } else if (ev.key === 'Enter') {
      if (activeIdx >= 0 && items[activeIdx]) {
        ev.preventDefault();
        items[activeIdx].click();
      }
    } else if (ev.key === 'Escape') {
      closePop();
    }
  });

  document.addEventListener('click', function (ev) {
    if (!form.contains(ev.target)) {
      closePop();
    }
  });
}

export function initSortableTables() {
  if (typeof document === 'undefined') return;
  document
    .querySelectorAll(
      'table.sortable, table.paginated, .tblwrap[data-pagesize-key] table, table[data-pagesize-key]'
    )
    .forEach(armSortableTable);
}

// ---- Blurhash image placeholder rendering ----
var B83 =
  '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz#$%*+,-.:;=?@[]^_{|}~';

function decode83(str) {
  var val = 0;
  for (var i = 0; i < str.length; i++) {
    val = val * 83 + B83.indexOf(str[i]);
  }
  return val;
}

function sRGBToLinear(v) {
  v = v / 255;
  return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
}

function linearTosRGB(v) {
  v = Math.max(0, Math.min(1, v));
  return v <= 0.0031308
    ? Math.round(v * 12.92 * 255)
    : Math.round((1.055 * Math.pow(v, 1 / 2.4) - 0.055) * 255);
}

function signPow(v, exp) {
  return Math.sign(v) * Math.pow(Math.abs(v), exp);
}

export function decodeBlurHashToCanvas(blurhash, canvas) {
  if (!blurhash || blurhash.length < 6) return;
  var sizeFlag = decode83(blurhash[0]);
  var numY = Math.floor(sizeFlag / 9) + 1;
  var numX = (sizeFlag % 9) + 1;
  var quantisedMaxValue = decode83(blurhash[1]);
  var maxValue = (quantisedMaxValue + 1) / 166;

  var colors = new Array(numX * numY);
  var dcVal = decode83(blurhash.substring(2, 6));
  colors[0] = [
    sRGBToLinear(dcVal >> 16),
    sRGBToLinear((dcVal >> 8) & 255),
    sRGBToLinear(dcVal & 255),
  ];

  for (var i = 1; i < numX * numY; i++) {
    var val = decode83(blurhash.substring(4 + i * 2, 6 + i * 2));
    var qr = Math.floor(val / (19 * 19));
    var qg = Math.floor(val / 19) % 19;
    var qb = val % 19;
    colors[i] = [
      signPow((qr - 9) / 9, 2.0) * maxValue,
      signPow((qg - 9) / 9, 2.0) * maxValue,
      signPow((qb - 9) / 9, 2.0) * maxValue,
    ];
  }

  var width = canvas.width;
  var height = canvas.height;
  var ctx = canvas.getContext ? canvas.getContext('2d') : null;
  if (!ctx) return;
  var imageData = ctx.createImageData(width, height);
  var pixels = imageData.data;

  for (var y = 0; y < height; y++) {
    for (var x = 0; x < width; x++) {
      var r = 0,
        g = 0,
        b = 0;
      for (var j = 0; j < numY; j++) {
        for (var ci = 0; ci < numX; ci++) {
          var basis =
            Math.cos((Math.PI * x * ci) / width) *
            Math.cos((Math.PI * y * j) / height);
          var color = colors[ci + j * numX];
          r += color[0] * basis;
          g += color[1] * basis;
          b += color[2] * basis;
        }
      }
      var idx = (y * width + x) * 4;
      pixels[idx] = linearTosRGB(r);
      pixels[idx + 1] = linearTosRGB(g);
      pixels[idx + 2] = linearTosRGB(b);
      pixels[idx + 3] = 255;
    }
  }
  ctx.putImageData(imageData, 0, 0);
}

export function setupBlurhash(img) {
  if (img.dataset && img.dataset.bhInit) return;
  if (img.dataset) img.dataset.bhInit = '1';

  var hash = img.getAttribute('data-blurhash');
  if (!hash) return;

  if (img.complete && img.naturalWidth > 0) {
    img.classList.add('blurhash-loaded');
    return;
  }

  function onLoad() {
    img.removeEventListener('load', onLoad);
    img.removeEventListener('error', onError);
    img.classList.remove('blurhash-loading');
    img.classList.add('blurhash-loaded');
  }

  function onError() {
    // If a <picture> WebP <source> failed (404/503), drop the <source> once
    // so the browser cleanly falls back to the original <img src>.
    if (img.parentNode?.tagName === 'PICTURE' && !img.dataset.webpFallback) {
      const sources = img.parentNode.querySelectorAll('source');
      if (sources.length) {
        img.dataset.webpFallback = '1';
        for (const s of sources) s.remove();
        const fallbackSrc = img.getAttribute('src');
        if (fallbackSrc) {
          img.src = fallbackSrc;
          return;
        }
      }
    }
    // Final image error: keep the blurhash / system placeholder visible
    // instead of stamping a broken-image icon over the card.
    img.removeEventListener('load', onLoad);
    img.removeEventListener('error', onError);
    img.classList.remove('blurhash-loading');
    img.classList.remove('blurhash-loaded');
  }

  img.addEventListener('load', onLoad);
  img.addEventListener('error', onError);

  // Deferred <script type="module"> may run after an eager image already errored.
  if (img.complete && img.naturalWidth === 0 && img.currentSrc) {
    onError();
    return;
  }

  // If container or img already has pre-rendered background data URL, skip canvas
  const holder =
    img.parentNode?.tagName === 'PICTURE'
      ? img.parentNode.parentNode
      : img.parentNode;
  var parentStyle =
    holder && typeof holder.getAttribute === 'function'
      ? holder.getAttribute('style') || ''
      : '';
  var imgStyle =
    typeof img.getAttribute === 'function'
      ? img.getAttribute('style') || ''
      : '';
  if (
    parentStyle.indexOf('data:image') !== -1 ||
    imgStyle.indexOf('data:image') !== -1
  ) {
    return;
  }

  var canvas = document.createElement('canvas');
  canvas.width = 32;
  canvas.height = 18;
  var extraClass = '';
  if (img.classList.contains('gface')) {
    extraClass += ' gface';
    if (img.classList.contains('gface-desk')) extraClass += ' gface-desk';
    if (img.classList.contains('gface-mob')) extraClass += ' gface-mob';
  }
  canvas.className = 'blurhash-canvas' + extraClass;
  try {
    decodeBlurHashToCanvas(hash, canvas);
  } catch (e) {
    return;
  }

  if (img.parentNode) {
    img.parentNode.insertBefore(canvas, img);
  }
  img.classList.add('blurhash-loading');

  function onCanvasLoad() {
    img.removeEventListener('load', onCanvasLoad);
    canvas.classList.add('is-hidden');
    setTimeout(function () {
      if (canvas.parentNode) canvas.parentNode.removeChild(canvas);
    }, 150);
  }

  img.addEventListener('load', onCanvasLoad);
}

export function initBlurhashes(root) {
  if (typeof document === 'undefined') return;
  var imgs = (root || document).querySelectorAll('img[data-blurhash]');
  for (var i = 0; i < imgs.length; i++) {
    setupBlurhash(imgs[i]);
  }
}

function parseMonth(val) {
  if (!val) return null;
  val = val.trim();
  var num = parseInt(val, 10);
  if (!isNaN(num) && num >= 1 && num <= 12) {
    return { num: num, name: MONTH_ABBR[num - 1] };
  }
  var low = val.toLowerCase();
  for (var i = 0; i < MONTH_ABBR.length; i++) {
    if (MONTH_ABBR[i].toLowerCase().startsWith(low)) {
      return { num: i + 1, name: MONTH_ABBR[i] };
    }
  }
  return null;
}

// Segmented military date picker (dd-mmm-yyyy)
export function armDatePicker(target, opts) {
  opts = opts || {};
  if (!target || target.dataset.datepickArmed) return null;
  target.dataset.datepickArmed = '1';

  var wrap, hidden, maxDate, name;
  if (target.tagName === 'INPUT' && target.type === 'date') {
    if (target.closest && target.closest('.datepick')) return null;
    name = target.name;
    maxDate = target.max || '';
    wrap = document.createElement('div');
    wrap.className =
      'datepick' + (target.className ? ' ' + target.className : '');
    target.parentNode.insertBefore(wrap, target);
    hidden = document.createElement('input');
    hidden.type = 'hidden';
    hidden.name = name;
    if (target.id) hidden.id = target.id;
    wrap.appendChild(hidden);
    target.remove();
  } else {
    wrap = target;
    hidden = opts.hidden || wrap.querySelector('input[type=hidden]');
    maxDate = opts.max || wrap.dataset.max || '';
    name = hidden ? hidden.name : '';
  }

  if (!hidden) return null;

  var dayInp = document.createElement('input');
  dayInp.className = 'date-seg date-seg-d';
  dayInp.placeholder = 'dd';
  dayInp.maxLength = 2;
  dayInp.inputMode = 'numeric';
  dayInp.setAttribute('aria-label', 'Day');
  wrap.appendChild(dayInp);

  var sep1 = document.createElement('span');
  sep1.className = 'date-sep';
  sep1.textContent = '-';
  wrap.appendChild(sep1);

  var monthInp = document.createElement('input');
  monthInp.className = 'date-seg date-seg-m';
  monthInp.placeholder = 'mmm';
  monthInp.maxLength = 3;
  monthInp.setAttribute('aria-label', 'Month');
  wrap.appendChild(monthInp);

  var sep2 = document.createElement('span');
  sep2.className = 'date-sep';
  sep2.textContent = '-';
  wrap.appendChild(sep2);

  var yearInp = document.createElement('input');
  yearInp.className = 'date-seg date-seg-y';
  yearInp.placeholder = 'yyyy';
  yearInp.maxLength = 4;
  yearInp.inputMode = 'numeric';
  yearInp.setAttribute('aria-label', 'Year');
  wrap.appendChild(yearInp);

  var fillSpan = document.createElement('span');
  fillSpan.className = 'date-fill';
  wrap.appendChild(fillSpan);

  var btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'datepick-btn';
  btn.setAttribute('aria-label', 'Choose date');
  btn.setAttribute('title', 'Choose date');
  wrap.appendChild(btn);

  var nativeInp = document.createElement('input');
  nativeInp.type = 'date';
  nativeInp.className = 'datepick-native';
  nativeInp.tabIndex = -1;
  nativeInp.setAttribute('aria-hidden', 'true');
  if (maxDate) nativeInp.max = maxDate;
  wrap.appendChild(nativeInp);

  var nativeDescriptor =
    typeof HTMLInputElement !== 'undefined' && HTMLInputElement.prototype
      ? Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
      : null;

  function setNativeValue(el, val) {
    if (nativeDescriptor && nativeDescriptor.set) {
      nativeDescriptor.set.call(el, val);
    } else {
      el.value = val;
    }
  }

  function getNativeValue(el) {
    if (nativeDescriptor && nativeDescriptor.get) {
      return nativeDescriptor.get.call(el);
    }
    return el.value;
  }

  function fillFromIso(iso) {
    if (!iso || typeof iso !== 'string' || !iso.includes('-')) {
      dayInp.value = '';
      monthInp.value = '';
      yearInp.value = '';
      setNativeValue(hidden, '');
      hidden.setAttribute('value', '');
      nativeInp.value = '';
      return;
    }
    var bits = iso.split('-');
    if (bits.length === 3) {
      var y = bits[0];
      var mNum = parseInt(bits[1], 10);
      var d = bits[2];
      yearInp.value = y;
      monthInp.value = mNum >= 1 && mNum <= 12 ? MONTH_ABBR[mNum - 1] : bits[1];
      dayInp.value = d;
      setNativeValue(hidden, iso);
      hidden.setAttribute('value', iso);
      nativeInp.value = iso;
    }
  }

  try {
    Object.defineProperty(hidden, 'value', {
      get: function () {
        return getNativeValue(this);
      },
      set: function (v) {
        fillFromIso(v);
      },
      configurable: true,
    });
  } catch (e) {}

  hidden.fill = fillFromIso;

  function compose() {
    var d = dayInp.value.trim();
    var m = monthInp.value.trim();
    var y = yearInp.value.trim();

    if (!d && !m && !y) {
      setNativeValue(hidden, '');
      hidden.setAttribute('value', '');
      nativeInp.value = '';
    } else {
      var pm = parseMonth(m);
      if (d && pm && y && y.length === 4) {
        var dNum = Math.min(31, Math.max(1, parseInt(d, 10) || 1));
        var mNum = pm.num;
        var iso =
          String(y).padStart(4, '0') +
          '-' +
          String(mNum).padStart(2, '0') +
          '-' +
          String(dNum).padStart(2, '0');
        setNativeValue(hidden, iso);
        hidden.setAttribute('value', iso);
        nativeInp.value = iso;
      } else {
        setNativeValue(hidden, '');
        hidden.setAttribute('value', '');
        nativeInp.value = '';
      }
    }
    hidden.dispatchEvent(new Event('input', { bubbles: true }));
    hidden.dispatchEvent(new Event('change', { bubbles: true }));
  }

  dayInp.addEventListener('input', function () {
    this.value = this.value.replace(/\D/g, '');
    if (this.value.length >= 2) {
      monthInp.focus();
      monthInp.select();
    }
    compose();
  });

  dayInp.addEventListener('blur', function () {
    if (this.value && this.value.length === 1) {
      this.value = '0' + this.value;
      compose();
    }
  });

  dayInp.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowRight') {
      if (this.selectionEnd === this.value.length) {
        monthInp.focus();
        e.preventDefault();
      }
    } else if (e.key === 'ArrowUp') {
      var cur = parseInt(this.value, 10);
      var next = isNaN(cur) ? 1 : cur >= 31 ? 1 : cur + 1;
      this.value = String(next).padStart(2, '0');
      compose();
      this.select();
      e.preventDefault();
    } else if (e.key === 'ArrowDown') {
      var cur = parseInt(this.value, 10);
      var prev = isNaN(cur) ? 31 : cur <= 1 ? 31 : cur - 1;
      this.value = String(prev).padStart(2, '0');
      compose();
      this.select();
      e.preventDefault();
    }
  });

  monthInp.addEventListener('input', function () {
    var val = this.value;
    if (/^\d+$/.test(val)) {
      if (val.length >= 2) {
        var pm = parseMonth(val);
        if (pm) this.value = pm.name;
        yearInp.focus();
        yearInp.select();
      }
    } else {
      this.value = val.replace(/[^a-zA-Z]/g, '');
      if (this.value.length >= 3) {
        var pm = parseMonth(this.value);
        if (pm) this.value = pm.name;
        yearInp.focus();
        yearInp.select();
      }
    }
    compose();
  });

  monthInp.addEventListener('blur', function () {
    var pm = parseMonth(this.value);
    if (pm) {
      this.value = pm.name;
    } else if (this.value) {
      this.value = '';
    }
    compose();
  });

  monthInp.addEventListener('keydown', function (e) {
    if (e.key === 'Backspace' && !this.value) {
      dayInp.focus();
    } else if (e.key === 'ArrowLeft') {
      if (this.selectionStart === 0) {
        dayInp.focus();
        e.preventDefault();
      }
    } else if (e.key === 'ArrowRight') {
      if (this.selectionEnd === this.value.length) {
        yearInp.focus();
        e.preventDefault();
      }
    } else if (e.key === 'ArrowUp') {
      var pm = parseMonth(this.value);
      var idx = pm ? pm.num % 12 : 0;
      this.value = MONTH_ABBR[idx];
      compose();
      this.select();
      e.preventDefault();
    } else if (e.key === 'ArrowDown') {
      var pm = parseMonth(this.value);
      var idx = pm ? (pm.num - 2 + 12) % 12 : 11;
      this.value = MONTH_ABBR[idx];
      compose();
      this.select();
      e.preventDefault();
    }
  });

  yearInp.addEventListener('input', function () {
    this.value = this.value.replace(/\D/g, '');
    compose();
  });

  yearInp.addEventListener('keydown', function (e) {
    if (e.key === 'Backspace' && !this.value) {
      monthInp.focus();
    } else if (e.key === 'ArrowLeft') {
      if (this.selectionStart === 0) {
        monthInp.focus();
        e.preventDefault();
      }
    } else if (e.key === 'ArrowUp') {
      var cur = parseInt(this.value, 10);
      var thisYear = new Date().getFullYear();
      this.value = String(isNaN(cur) ? thisYear : cur + 1);
      compose();
      this.select();
      e.preventDefault();
    } else if (e.key === 'ArrowDown') {
      var cur = parseInt(this.value, 10);
      var thisYear = new Date().getFullYear();
      this.value = String(isNaN(cur) ? thisYear : cur - 1);
      compose();
      this.select();
      e.preventDefault();
    }
  });

  btn.addEventListener('click', function () {
    if (hidden.value) nativeInp.value = hidden.value;
    if (typeof nativeInp.showPicker === 'function') {
      try {
        nativeInp.showPicker();
      } catch (e) {
        dayInp.focus();
      }
    } else {
      dayInp.focus();
    }
  });

  function onNativeChange() {
    fillFromIso(nativeInp.value || '');
    hidden.dispatchEvent(new Event('input', { bubbles: true }));
    hidden.dispatchEvent(new Event('change', { bubbles: true }));
  }
  nativeInp.addEventListener('change', onNativeChange);
  nativeInp.addEventListener('input', onNativeChange);

  wrap.addEventListener('click', function (e) {
    if (e.target === wrap || e.target.classList.contains('date-fill')) {
      if (!dayInp.value) dayInp.focus();
      else if (!monthInp.value) monthInp.focus();
      else if (!yearInp.value) yearInp.focus();
      else dayInp.focus();
    }
  });

  if (hidden.value) {
    fillFromIso(hidden.value);
  }

  return {
    wrap: wrap,
    hidden: hidden,
    fill: fillFromIso,
  };
}

export function initDatePickers(root) {
  if (typeof document === 'undefined') return;
  var scope = root || document;
  var picks = scope.querySelectorAll('.datepick');
  for (var i = 0; i < picks.length; i++) {
    armDatePicker(picks[i]);
  }
  var dateInputs = scope.querySelectorAll(
    'input[type=date]:not(.datepick-native)'
  );
  for (var j = 0; j < dateInputs.length; j++) {
    armDatePicker(dateInputs[j]);
  }
}

// Delegate so filtered, sorted and paginated rows work without rebinding.
function rowLink(event) {
  if (event.defaultPrevented || !event.target.closest) return null;
  if (
    event.target.closest(
      'a, button, input, select, textarea, label, summary, [contenteditable], [role="button"], [role="link"]'
    )
  )
    return null;
  return event.target.closest('tr[data-row-href]');
}

function navigateRow(event) {
  if (event.type === 'auxclick' ? event.button !== 1 : event.button !== 0)
    return;
  var row = rowLink(event);
  if (!row) return;
  var explicitNewTab = event.button === 1 || event.ctrlKey || event.metaKey;
  // Ordinary text selection is not navigation. Explicit new-tab gestures
  // still work when Firefox has selected table cells or text is already selected.
  var selection = window.getSelection && window.getSelection();
  if (
    !explicitNewTab &&
    selection &&
    !selection.isCollapsed &&
    selection.anchorNode &&
    row.contains(selection.anchorNode)
  )
    return;
  event.preventDefault();
  var href = row.dataset.rowHref;
  if (explicitNewTab || event.shiftKey || row.dataset.rowTarget === '_blank') {
    window.open(href, '_blank', 'noopener');
  } else {
    window.location.assign(href);
  }
}

function initRowNavigation() {
  document.addEventListener('click', navigateRow);
  document.addEventListener('auxclick', navigateRow);
  // Firefox uses Ctrl/Cmd+mousedown on a table cell to select cells.
  // Reserve that gesture for row navigation, and suppress middle-button
  // autoscroll/paste. Leave native links, controls and ordinary selection alone.
  document.addEventListener('mousedown', function (event) {
    if (
      (event.button === 1 ||
        (event.button === 0 && (event.ctrlKey || event.metaKey))) &&
      rowLink(event)
    )
      event.preventDefault();
  });
}

function initRedirectPreserver() {
  if (!location.search && !location.hash) return;
  const meta = document.querySelector('meta[http-equiv="refresh"]');
  if (!meta) return;
  const m = (meta.getAttribute('content') || '').match(/url\s*=\s*(.+)$/i);
  if (!m) return;
  const target = m[1].trim().replace(/^['"]|['"]$/g, '');
  if (!target || /^(?:javascript|data):/i.test(target)) return;
  try {
    const dest = new URL(target, location.href);
    if (dest.origin !== location.origin) return;
    if (!dest.search && location.search) dest.search = location.search;
    if (!dest.hash && location.hash) dest.hash = location.hash;
    location.replace(dest.toString());
  } catch (_e) {}
}

function initApp() {
  for (const fn of [
    initRedirectPreserver,
    initRowNavigation,
    initSortableTables,
    initNavSearch,
    initBlurhashes,
    initDatePickers,
  ]) {
    try {
      fn();
    } catch (_e) {}
  }
}

if (typeof document !== 'undefined') {
  if (document.body) {
    try {
      initBlurhashes();
    } catch (_e) {}
    try {
      initDatePickers();
    } catch (_e) {}
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initApp);
  } else {
    initApp();
  }
}
