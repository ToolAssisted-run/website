#!/usr/bin/env python3
"""Run the emitted client scripts the way a browser would.

Syntax checks and per-function tests both passed while the news feed was dead
on the live site: `escapeHtml` (then `escH`) was declared inside the submit page's block, so on the
landing page the feed threw a ReferenceError, its error handler threw the same
way, and the panel sat on "Loading the latest posts…" for ever. Nothing static
catches that; only executing the script in a page context does.

So this loads the real, emitted ES modules under a small DOM stub, once per
page context — assets/app.js alone for a page with no module of its own,
and the real assets/page-*.js the generator wired to that page otherwise, the
same way a browser resolves its `import './app.js'` — and asserts each runs
clean and does what that page needs.

Needs node; skips without it.

Usage: tests/test_appjs_runtime.py
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import mkarchive  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent

# a DOM small enough to write down, big enough to run the script: elements
# exist only when the page under test declares them, which is the whole point
STUB = r"""
const ids = JSON.parse(process.argv[2]);
const calls = { fetched: [], errors: [], html: {} };
const docHandlers = {};

function makeEl(id) {
  const el = {
    id, hidden: true, textContent: '', value: '', checked: false,
    dataset: id === 'bskyfeed' ? { handle: 'toolassisted.run' } : {},
    style: {}, children: [], files: [],
    classList: { add(){}, remove(){}, toggle(){ return true; }, contains(){ return false; } },
    setAttribute(k, v){ this.dataset[k] = v; },
    getAttribute(k){ return this.dataset[k]; },
    addEventListener(){}, removeEventListener(){},
    appendChild(c){ this.children.push(c); return c; },
    prepend(){}, remove(){}, closest(){ return makeEl('closest'); },
    parentNode: { replaceChild(){}, insertBefore(){} },
    querySelector(){ return null; }, querySelectorAll(){ return []; },
    getBoundingClientRect(){ return { height: 500, width: 800, top: 0 }; },
    insertAdjacentHTML(){}, focus(){}, submit(){},
    get innerHTML(){ return calls.html[this.id] || ''; },
    set innerHTML(v){ calls.html[this.id] = v; },
  };
  return el;
}
const store = {};
for (const id of ids) store[id] = makeEl(id);

global.document = {
  documentElement: { dataset: {}, classList: { add(){}, remove(){} } },
  head: { appendChild(){} },
  body: { appendChild(){}, classList: { add(){}, remove(){} } },
  getElementById: (id) => store[id] || null,
  querySelector: (sel) => null,
  querySelectorAll: () => [],
  createElement: (tag) => makeEl('created:' + tag),
  createTextNode: () => makeEl('created:#text'),
  addEventListener(type, fn){ (docHandlers[type] ||= []).push(fn); },
  cookie: '',
};
global.window = {
  TAR: { api: 'https://forum.example/archivist', rel: '', v: 'test' },
  location: { pathname: '/', href: 'https://toolassisted.run/', search: '' },
  matchMedia: () => ({ matches: false, addEventListener(){} }),
  innerWidth: 1280,
  addEventListener(){},
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  sessionStorage: { getItem: () => null, setItem(){}, removeItem(){} },
};
global.localStorage = window.localStorage;
global.sessionStorage = window.sessionStorage;
// node 22 makes navigator a getter-only global
Object.defineProperty(global, 'navigator', { value: { userAgent: 'node' }, configurable: true });
Object.defineProperty(global, 'crypto', {   // node 20 exposes a getter-only crypto
  value: { subtle: { digest: async () => new ArrayBuffer(20) } }, configurable: true });
global.setTimeout = (fn) => 0;          // never fire deferred fallbacks
global.URLSearchParams = URLSearchParams;

global.fetch = (url, opts) => {
  calls.fetched.push(String(url));
  if (String(url).includes('bsky.app/xrpc')) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(FEED) });
  }
  return Promise.resolve({ ok: true, status: 200,
    json: () => Promise.resolve({ ok: true, loggedIn: false, user: null }) });
};

const FEED = { feed: [ { post: {
  uri: 'at://did/app.bsky.feed.post/abc123',
  likeCount: 3, repostCount: 1,
  record: { text: 'Hello from the archive', createdAt: new Date().toISOString() },
} } ] };

process.on('unhandledRejection', (e) => calls.errors.push('unhandledRejection: ' + (e && e.stack ? e.stack.split('\n').slice(0, 3).join(' | ') : e)));
try {
  // the real, emitted module (app.js, or a page's own module importing it),
  // resolved and executed exactly as a browser's <script type="module"> would
  await import(MODULE_URL_HERE);
} catch (e) {
  calls.errors.push('threw: ' + (e && e.stack ? e.stack.split('\n')[0] : e));
}
if (ids.includes('__row_navigation_test__')) {
  const visits = [];
  window.open = (href, target, features) => visits.push(['new', href, target, features]);
  window.location.assign = (href) => visits.push(['same', href]);
  const row = { dataset: { rowHref: '../runs/M900801/' }, contains: () => true };
  const target = { closest: (sel) => sel === 'tr[data-row-href]' ? row : null };
  const interactive = { closest: (sel) => sel === 'tr[data-row-href]' ? row : {} };
  function fire(type, options = {}) {
    const event = { type, target, button: 0, defaultPrevented: false,
      preventDefault(){ this.defaultPrevented = true; }, ...options };
    for (const fn of docHandlers[type] || []) fn(event);
    return event.defaultPrevented;
  }
  fire('click');
  fire('click', { ctrlKey: true });
  fire('click', { metaKey: true });
  fire('auxclick', { button: 1 });
  fire('auxclick', { button: 2 });
  fire('click', { target: interactive });
  fire('click', { defaultPrevented: true });
  window.getSelection = () => ({ isCollapsed: false, anchorNode: target });
  fire('click');
  // Firefox can leave a non-collapsed table-cell selection on Ctrl-click.
  fire('click', { ctrlKey: true });
  fire('click', { metaKey: true });
  fire('auxclick', { button: 1 });
  window.getSelection = () => ({ isCollapsed: true });
  row.dataset.rowHref = '../runs/M900802/';
  row.dataset.rowTarget = '_blank';
  fire('click');
  calls.rowNavigation = visits;
  calls.middleDefaultPrevented = fire('mousedown', { button: 1 });
  calls.linkDefaultPrevented = fire('mousedown', { button: 1, target: interactive });
  calls.ctrlDefaultPrevented = fire('mousedown', { ctrlKey: true });
  calls.metaDefaultPrevented = fire('mousedown', { metaKey: true });
  calls.plainDefaultPrevented = fire('mousedown');
  calls.ctrlLinkDefaultPrevented = fire('mousedown', { ctrlKey: true, target: interactive });
}
setImmediate(() => {
  setImmediate(() => console.log(JSON.stringify(calls)));
});
"""

failures = []


def ck(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))
    if not cond:
        failures.append(name)


def module_url(assets_dir, module):
    """A file:// URL for a real, emitted asset module (posix-safe on Windows)."""
    return pathlib.Path(assets_dir, module).resolve().as_uri()


def run_page(node, assets_dir, td, label, ids, module='app.js'):
    script = td / f'run-{label}.mjs'
    script.write_text(STUB.replace('MODULE_URL_HERE', json.dumps(module_url(assets_dir, module))), encoding='utf-8')
    r = subprocess.run([node, str(script), json.dumps(ids)],
                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
    if r.returncode != 0:
        return None, r.stderr[-500:]
    try:
        return json.loads(r.stdout.strip().splitlines()[-1]), ''
    except Exception as e:                                     # noqa: BLE001
        return None, f'{e}: {r.stdout[-300:]}'



# A second, richer harness: instead of a hand-listed set of ids, it mirrors a
# page the generator actually produced (every element carrying an id, a name or
# a button class, in document order) and resolves the simple selectors app.js
# uses. That is what it takes to catch a selector picking the WRONG element:
# `submitForm.querySelector('button.btn')` matched Preview, so page init disabled
# Preview and left Submit ungated. A stub that returns a fresh fake for every
# query cannot see that.
PAGE_STUB = r"""
import { readFileSync } from 'node:fs';
const spec = JSON.parse(readFileSync(process.argv[2], 'utf8'));
const session = JSON.parse(process.argv[3]);
const calls = { errors: [], html: {}, fetched: [] };
const els = [];
let focusedElement = null;
const nativeUndo = [];
const nativeRedo = [];

function makeEl(s) {
  const e = {
    id: s.id || '', tag: s.tag, className: s.className || '', name: s.name || '',
    disabled: false, hidden: true, value: '', checked: false, files: [],
    textContent: s.text || (s.tag === 'script' ? '{}' : ''), style: {},
    dataset: Object.assign({}, s.dataset || {}), options: [],
    selectedIndex: -1, selectionStart: 0, selectionEnd: 0, handlers: {}, children: [],
    classList: {
      _set(){ return new Set(e.className.split(/\s+/).filter(Boolean)); },
      add(...cs){ const set = this._set(); cs.forEach((c) => set.add(c)); e.className = [...set].join(' '); },
      remove(...cs){ const set = this._set(); cs.forEach((c) => set.delete(c)); e.className = [...set].join(' '); },
      toggle(c, force){
        const set = this._set();
        const has = set.has(c);
        const on = force === undefined ? !has : !!force;
        if (on) set.add(c); else set.delete(c);
        e.className = [...set].join(' ');
        return on;
      },
      contains(c){ return this._set().has(c); },
    },
    addEventListener(type, fn){ (this.handlers[type] = this.handlers[type] || []).push(fn); },
    removeEventListener(){}, setAttribute(k, v){ this.dataset[k] = v; },
    getAttribute(k){ return this.dataset[k]; }, removeAttribute(){},
    appendChild(c){ this.children.push(c); return c; }, prepend(){}, remove(){}, insertAdjacentHTML(){}, insertAdjacentElement(){},
    dispatchEvent(ev){
      const t = ev && ev.type;
      if (t && this.handlers[t]) this.handlers[t].forEach((fn) => fn(ev));
    },
    parentNode: { replaceChild(){}, insertBefore(){} },
    closest(){ return null; }, focus(){ focusedElement = this; }, select(){}, submit(){}, scrollIntoView(){},
    setSelectionRange(start, end){ this.selectionStart = start; this.selectionEnd = end; },
    getBoundingClientRect(){ return { height: 400, width: 800, top: 0 }; },
    querySelector(sel){ return find(sel); }, querySelectorAll(sel){ return findAll(sel); },
    get innerHTML(){ return calls.html[this.id || this.name] || ''; },
    set innerHTML(v){ calls.html[this.id || this.name] = v; if (!v) this.children = []; },
  };
  return e;
}
function matches(e, sel) {
  sel = sel.trim();
  let m;
  if ((m = /^#([\w-]+)$/.exec(sel))) return e.id === m[1];
  if ((m = /^\[name=["']?([\w-]+)["']?\]$/.exec(sel))) return e.name === m[1];
  if ((m = /^(\w*)\.([\w-]+)$/.exec(sel)))
    return (!m[1] || e.tag === m[1]) && e.className.split(/\s+/).includes(m[2]);
  if ((m = /^(\w+)$/.exec(sel))) return e.tag === m[1];
  return false;
}
const find = (sel) => els.find((e) => matches(e, sel)) || null;
const findAll = (sel) => els.filter((e) => matches(e, sel));
const snapshot = (e) => ({
  value: e.value, selectionStart: e.selectionStart, selectionEnd: e.selectionEnd,
});
function restore(e, state) {
  e.value = state.value;
  e.setSelectionRange(state.selectionStart, state.selectionEnd);
}
function saveNativeEdit(e, before) {
  nativeUndo.push({ element: e, before });
  nativeRedo.length = 0;
}
for (const s of spec) els.push(makeEl(s));
const byId = {};
for (const e of els) if (e.id) byId[e.id] = e;
if (byId['s-notes']) {
  byId['s-notes'].value = (session && session.__notes) || '';
  byId['s-notes'].selectionStart = (session && session.__selectionStart) || 0;
  byId['s-notes'].selectionEnd = (session && session.__selectionEnd) || 0;
}
Object.entries((session && session.__values) || {}).forEach(([id, value]) => {
  if (byId[id]) byId[id].value = String(value);
});
Object.entries((session && session.__classes) || {}).forEach(([id, cls]) => {
  if (byId[id]) byId[id].className = String(cls);
});
Object.entries((session && session.__byName) || {}).forEach(([name, value]) => {
  const target = els.find((el) => el.name === name);
  if (target) target.value = String(value);
});

global.document = {
  documentElement: { dataset: {}, classList: { add(){}, remove(){} } },
  head: { appendChild(){} },
  body: { appendChild(){}, classList: { add(){}, remove(){} } },
  getElementById: (id) => byId[id] || null,
  querySelector: (sel) => find(sel),
  querySelectorAll: (sel) => findAll(sel),
  createElement: (tag) => makeEl({ tag }),
  createTextNode: (text) => makeEl({ tag: '#text', text: String(text) }),
  execCommand(command, _ui, text) {
    if (command !== 'insertText' || !focusedElement) return false;
    const e = focusedElement;
    const before = snapshot(e);
    e.value = e.value.slice(0, e.selectionStart) + text + e.value.slice(e.selectionEnd);
    const caret = before.selectionStart + String(text).length;
    e.setSelectionRange(caret, caret);
    saveNativeEdit(e, before);
    e.dispatchEvent({ type: 'input', bubbles: true });
    return true;
  },
  addEventListener(){}, cookie: '',
};
const winHandlers = {};
const lsMap = Object.assign({}, (session && session.__localStorage) || {});
if (byId['submitform']) {
  byId['submitform'].elements = els.filter((x) =>
    x.tag === 'input' || x.tag === 'textarea' || x.tag === 'select' || x.tag === 'button');
}
global.window = {
  TAR: Object.assign({ api: 'https://forum.example/archivist', rel: '../', v: 'test' },
                     (session && session.__tar) || {}),
  location: { pathname: '/submit/', href: 'https://toolassisted.run/submit/' + ((session && session.__search) || ''),
              search: (session && session.__search) || '', reload(){ calls.reloaded = (calls.reloaded || 0) + 1; } },
  matchMedia: () => ({ matches: false, addEventListener(){} }),
  innerWidth: 1280,
  addEventListener(type, fn){ (winHandlers[type] = winHandlers[type] || []).push(fn); },
  confirm: () => true,
  localStorage: {
    getItem: (k) => (Object.hasOwn(lsMap, k) ? lsMap[k] : null),
    setItem(k, v){ lsMap[k] = String(v); },
    removeItem(k){ delete lsMap[k]; },
  },
  sessionStorage: { getItem: (k) => (k === 'tar-viewas' && session && session.__viewas) || null,
                    setItem(){}, removeItem(){} },
};
global.localStorage = window.localStorage;
global.sessionStorage = window.sessionStorage;
global.location = window.location;      // a browser has it bare, not only on window
global.history = { replaceState(_s, _t, u){ calls.replacedUrl = u; }, pushState(){} };
global.alert = () => {};
if (session && Object.hasOwn(session, '__submitResp')) {
  global.FormData = class { append(){} delete(){} };
}
// node 22 exposes navigator and crypto as getter-only globals
Object.defineProperty(global, 'navigator', { value: { userAgent: 'node' }, configurable: true });
Object.defineProperty(global, 'crypto', {
  value: { subtle: { digest: async () => new ArrayBuffer(20) } }, configurable: true });
global.fetch = (url) => {
  calls.fetched.push(String(url));
  if (session && session.__blocked) return Promise.reject(new Error('blocked'));
  if (session && session.__runRecord && String(url).includes('/api/run/record'))
    return Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(session.__runRecord) });
  if (session && Object.hasOwn(session, '__submitResp') && String(url).includes('/api/submit'))
    return Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(session.__submitResp) });
  if (session && Object.hasOwn(session, '__encodeCheck') && String(url).includes('/api/encode/check')) {
    if (session.__encodeCheck === 'pending') return new Promise(() => {});
    return Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(session.__encodeCheck) });
  }
  if (session && Object.hasOwn(session, '__inspect') && String(url).includes('/api/movie/inspect')) {
    if (session.__inspect === 'pending') return new Promise(() => {});
    return Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(session.__inspect) });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(session) });
};
const realTimeout = setTimeout;
let nextTid = 0;
const pendingTimers = new Map();
global.setTimeout = (fn) => {
  const id = ++nextTid;
  pendingTimers.set(id, fn);
  return id;
};          // never fire debounced work on its own
global.clearTimeout = (id) => { pendingTimers.delete(id); };
global.URLSearchParams = URLSearchParams;

process.on('unhandledRejection', (e) => calls.errors.push('unhandledRejection: ' + (e && e.stack ? e.stack.split('\n').slice(0, 3).join(' | ') : e)));
try {
  // the real, emitted module the generator wired to this page (or app.js
  // alone, for a page with none of its own), resolved and executed exactly
  // as a browser's <script type="module"> would
  await import(MODULE_URL_HERE);
} catch (e) {
  calls.errors.push('threw: ' + (e && e.stack ? e.stack.split('\n')[0] : e));
}
realTimeout(() => {                     // the page wires itself after the session probe
  const fire = (id, type, props = {}) => {
    if (id === '__timers' && type === 'flush') {
      const fns = [...pendingTimers.values()];
      pendingTimers.clear();
      fns.forEach((fn) => { try { fn(); } catch (e) { calls.errors.push('timer: ' + e.message); } });
      return;
    }
    if (id === 'window') {
      const ev = Object.assign({ type }, props);
      (winHandlers[type] || []).forEach((fn) => {
        try { fn(ev); } catch (e) { calls.errors.push('window ' + type + ': ' + e.message); }
      });
      return;
    }
    const el = byId[id] || els.find((x) => x.name === id);
    if (!el) { calls.errors.push('no element ' + id); return; }
    if (props.nativeEdit) saveNativeEdit(el, snapshot(el));
    if (Object.hasOwn(props, 'value')) el.value = props.value;
    if (Object.hasOwn(props, 'checked')) el.checked = props.checked;
    if (Object.hasOwn(props, 'files')) el.files = props.files;
    if (Object.hasOwn(props, 'selectionStart')) el.selectionStart = props.selectionStart;
    if (Object.hasOwn(props, 'selectionEnd')) el.selectionEnd = props.selectionEnd;
    if (!el.handlers[type]) {
      if (type !== 'input' && type !== 'change') calls.errors.push('no ' + type + ' handler on ' + id);
      return;
    }
    const event = Object.assign({ key: '', ctrlKey: false, metaKey: false,
      shiftKey: false, altKey: false, target: el,
      preventDefault(){ this.defaultPrevented = true; } }, props);
    if (Object.hasOwn(props, 'clipboardText')) {
      event.clipboardData = { getData: () => props.clipboardText };
      delete event.clipboardText;
    }
    event.target = el;
    try {
      el.handlers[type].forEach((fn) => fn(event));
      if (type === 'change' && el !== byId['submitform'] && byId['submitform'] && byId['submitform'].handlers.change) {
        byId['submitform'].handlers.change.forEach((fn) => fn(event));
      }
      if (type === 'input' && el !== byId['submitform'] && byId['submitform'] && byId['submitform'].handlers.input) {
        byId['submitform'].handlers.input.forEach((fn) => fn(event));
      }
    }
    catch (e) { calls.errors.push('handler ' + id + ': ' + e.message); }
    if (event.defaultPrevented) calls.prevented = (calls.prevented || []).concat(id + ':' + type);
    if (type === 'keydown' && !event.defaultPrevented &&
        (event.metaKey || event.ctrlKey) && el === byId['s-notes']) {
      const key = event.key.toLowerCase();
      if (key === 'z' && event.shiftKey) {
        const action = nativeRedo.pop();
        if (action) {
          nativeUndo.push({ element: action.element, before: snapshot(action.element) });
          restore(action.element, action.state);
        }
      } else if (key === 'z') {
        const action = nativeUndo.pop();
        if (action) {
          nativeRedo.push({ element: action.element, state: snapshot(action.element) });
          restore(action.element, action.before);
        }
      } else if (key === 'y') {
        const action = nativeRedo.pop();
        if (action) {
          nativeUndo.push({ element: action.element, before: snapshot(action.element) });
          restore(action.element, action.state);
        }
      }
    }
  };
  (async () => {
    for (const [id, type, props] of JSON.parse(process.argv[4] || '[]')) {
      if (id === '__tick' && type === 'await') {
        await new Promise((r) => realTimeout(r, 20));
        continue;
      }
      fire(id, type, props || {});
    }
    const emit = () => {
      calls.state = {};
      for (const e of els) if (e.id) calls.state[e.id] = {
        disabled: e.disabled, hidden: e.hidden, textContent: e.textContent,
        className: e.className, value: e.value, checked: e.checked,
        selectionStart: e.selectionStart, selectionEnd: e.selectionEnd
      };
      calls.localStorage = Object.assign({}, lsMap);
      const mv = els.find((e) => e.name === 'movie');
      calls.movieFilesLen = mv ? (mv.files || []).length : 0;
      console.log(JSON.stringify(calls));
    };
    realTimeout(emit, 50);
  })();
}, 200);
"""


def dom_of(html):
    """Every element the stub needs to know about, in document order.

    The embedded JSON blobs (#actdata, #gamedata, …) carry their real content:
    the page drives itself from them, and feeding it a placeholder would test
    a page no member ever sees.
    """
    blobs = dict(re.findall(
        r'<script type="application/json" id="([^"]+)">(.*?)</script>', html, re.S))
    out = []
    for m in re.finditer(r'<(\w+)([^>]*)>', html):
        tag, attrs = m.group(1), m.group(2)
        gid = re.search(r'\bid="([^"]*)"', attrs)
        cls = re.search(r'\bclass="([^"]*)"', attrs)
        nam = re.search(r'\bname="([^"]*)"', attrs)
        if gid or nam or (cls and tag == 'button'):
            key = gid.group(1) if gid else ''
            step = re.search(r'\bdata-step="([^"]*)"', attrs)
            out.append({'id': key, 'tag': tag,
                        'className': cls.group(1) if cls else '',
                        'name': nam.group(1) if nam else '',
                        'dataset': {'step': step.group(1)} if step else {},
                        'text': blobs.get(key, '')})
    return out


def run_real_page(node, assets_dir, td, label, html, session, events=(), module='app.js'):
    script = td / f'page-{label}.mjs'
    script.write_text(PAGE_STUB.replace('MODULE_URL_HERE', json.dumps(module_url(assets_dir, module))), encoding='utf-8')
    dom = td / f'dom-{label}.json'
    dom.write_text(json.dumps(dom_of(html)), encoding='utf-8')
    r = subprocess.run([node, str(script), str(dom), json.dumps(session),
                        json.dumps([list(e) for e in events])],
                       capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
    if r.returncode != 0:
        return None, r.stderr[-500:]
    try:
        return json.loads(r.stdout.strip().splitlines()[-1]), ''
    except Exception as e:                                     # noqa: BLE001
        return None, f'{e}: {r.stdout[-300:]}'


def main():
    node = shutil.which('node')
    with mkarchive.temp_dir() as td:
        td = pathlib.Path(td)
        arch = mkarchive.make_archive(td / 'a', [
            mkarchive.run_spec('M900801', frames=1000, authors=['Ada'],
                               status={'reproduced': 'community', 'verified': 'none'},
                               reproductions=[{'user': 'Helper', 'date': '2026-08-01'},
                                              {'user': 'ObsUser', 'date': '2026-07-01',
                                               'screenshot': 'reproductions/2-ObsUser.png',
                                               'invalidated': {'by': 'Ada', 'date': '2026-08-01', 'cause': 'edit', 'reason': 'movie replaced'}}],
                               verifications=[{'user': 'ObsUser', 'date': '2026-07-01',
                                               'invalidated': {'by': 'Ada', 'date': '2026-08-01', 'cause': 'edit', 'reason': 'movie replaced'}}],
                               reports=[{'id': 1, 'kind': 'spam-malicious', 'by': 'Fan',
                                         'date': '2026-08-02', 'details': 'Test report.',
                                         'status': 'open'}])],
            experts=[{'user': 'Root', 'scope': 'site'},
                     {'user': 'GameExpert', 'scope': 'nes/testgame'}],
            role_events=[{'user': 'Ada', 'role': 'committee', 'action': 'granted',
                          'by': 'founder', 'date': '2026-01-01',
                          'reason': 'fixture: a sitting committee member'}])
        out = td / 'o'
        r = subprocess.run([sys.executable, str(REPO / 'generator/build.py'),
                            str(arch), str(out)], capture_output=True, text=True)
        ck('build succeeds', r.returncode == 0, r.stderr[-300:])
        if r.returncode:
            sys.exit(1)
        assets_dir = out / 'assets'
        # Node picks ES-module vs CommonJS from the extension and the
        # nearest package.json; the emitted assets are .js files a browser
        # only ever loads through <script type="module">, so say as much
        # here or every `import` in them reads as a syntax error.
        (assets_dir / 'package.json').write_text('{"type": "module"}\n')

        if not node:
            print('SKIP runtime checks (node not installed)')
            print('---', len(failures), 'failures')
            sys.exit(1 if failures else 0)

        # the landing page: nav, account probe, news feed. No submit form, no
        # run page, no import page: exactly the context that broke. Its own
        # module (page-home.js) is what the generator wires to home.py.
        home, err = run_page(node, assets_dir, td, 'home',
                              ['navauth', 'navtoggle', 'navlinks', 'bskyfeed'],
                              module='page-home.js')
        ck('the script runs on the landing page', home is not None, err)
        if home:
            ck('no exception on the landing page', not home['errors'], str(home['errors'][:2]))
            ck('the news feed is requested',
               any('app.bsky.feed.getAuthorFeed' in u for u in home['fetched']),
               str(home['fetched']))
            rendered = home['html'].get('bskyfeed', '')
            ck('the feed replaces the loading note', 'Hello from the archive' in rendered,
               rendered[:160])
            ck('the rendered post links back to Bluesky', 'bsky.app/profile/' in rendered)

        # a bare page with nothing but the nav: app.js alone (shared-only;
        # no page module of its own), nothing may throw
        bare, err = run_page(node, assets_dir, td, 'bare', ['navauth'])
        ck('the script runs on a page with only the nav', bare is not None, err)
        if bare:
            ck('no exception on a bare page', not bare['errors'], str(bare['errors'][:2]))

        row_nav, err = run_page(node, assets_dir, td, 'row-navigation',
                                ['__row_navigation_test__'])
        ck('row navigation runs without exceptions', row_nav is not None and not row_nav['errors'], err)
        if row_nav:
            first = '../runs/M900801/'
            new = ['new', first, '_blank', 'noopener']
            ck('row navigation handles plain, modified and middle clicks, preserves controls and selection',
               row_nav['rowNavigation'] == [['same', first], new, new, new,
                                            new, new, new,
                                            ['new', '../runs/M900802/', '_blank', 'noopener']],
               str(row_nav['rowNavigation']))
            ck('middle-click suppresses autoscroll only on non-link cells',
               row_nav['middleDefaultPrevented'] and not row_nav['linkDefaultPrevented'])
            ck('Ctrl/Cmd-click suppresses Firefox cell selection only on non-link cells',
               row_nav['ctrlDefaultPrevented'] and row_nav['metaDefaultPrevented']
               and not row_nav['plainDefaultPrevented']
               and not row_nav['ctrlLinkDefaultPrevented'])

        # the submit page, wired as a logged-in member sees it (page-submit.js,
        # the module submit.py wires). Preview must be usable and Submit must
        # be the button the encode check gates.
        sub_html = (out / 'submit' / 'index.html').read_text()
        formatting_html = (out / 'formatting' / 'index.html').read_text()
        ck('submit page offers the common Markdown toolbar',
           all(f'id="nf-{action}"' in sub_html for action in
               ('bold', 'italic', 'strike', 'code', 'heading', 'bullets',
                'numbers', 'quote', 'link', 'table')))
        ck('heading control offers levels 1 through 6',
           'id="nf-heading-level"' in sub_html and
           all(f'<option value="{level}"' in sub_html for level in range(1, 7)))
        ck('link and table dialogs are available below notes',
           'id="nf-link-dialog"' in sub_html and 'id="nf-table-dialog"' in sub_html)
        ck('formatting guide includes common hotkeys',
           '<th>Hotkeys</th>' in formatting_html and 'Ctrl/Cmd+B' in formatting_html
           and 'Ctrl/Cmd+I' in formatting_html and 'Ctrl/Cmd+K' in formatting_html)
        session = {'ok': True, 'loggedIn': True, 'user': 'Ada', 'claimed': True,
                   'notifications': 0}
        sub, err = run_real_page(node, assets_dir, td, 'submit', sub_html, session,
                                  module='page-submit.js')
        ck('the script runs on the submit page', sub is not None, err)
        if sub:
            ck('no exception on the submit page', not sub['errors'], str(sub['errors'][:2]))
            st = sub['state']
            ck('Preview is usable as soon as the page loads',
               st.get('s-preview-btn', {}).get('disabled') is False,
               str(st.get('s-preview-btn')))
            ck('Submit is the button the encode check gates',
               st.get('s-submit', {}).get('disabled') is True, str(st.get('s-submit')))
            ck('the form is shown to a logged-in member',
               st.get('submitform', {}).get('hidden') is False, str(st.get('submitform')))
        bold, err = run_real_page(
            node, assets_dir, td, 'notes-bold', sub_html,
            dict(session, __notes='fast run', __selectionStart=0, __selectionEnd=9),
            events=[('nf-bold', 'click')], module='page-submit.js')
        ck('toolbar bold wraps the selected notes text',
           bold is not None and bold['state'].get('s-notes', {}).get('value') == '**fast run**',
           err or str((bold or {}).get('state', {}).get('s-notes')))
        undo_click, err = run_real_page(
            node, assets_dir, td, 'notes-undo-click', sub_html,
            dict(session, __notes='fast run', __selectionStart=0, __selectionEnd=9),
            events=[('nf-bold', 'click'),
                    ('s-notes', 'keydown', {'key': 'z', 'metaKey': True})],
            module='page-submit.js')
        ck('Cmd/Ctrl+Z undoes formatting applied by a toolbar click',
           undo_click is not None and
           undo_click['state'].get('s-notes', {}).get('value') == 'fast run'
           and 's-notes:keydown' not in undo_click.get('prevented', []),
           err or str((undo_click or {}).get('state', {}).get('s-notes')))
        undo_typed_between, err = run_real_page(
            node, assets_dir, td, 'notes-undo-interleaved-typing', sub_html,
            dict(session, __notes='fast run', __selectionStart=0, __selectionEnd=9),
            events=[('nf-bold', 'click'),
                    ('s-notes', 'input', {'nativeEdit': True, 'value': '**fast run** more',
                                          'selectionStart': 17, 'selectionEnd': 17}),
                    ('s-notes', 'keydown', {'key': 'z', 'ctrlKey': True}),
                    ('s-notes', 'keydown', {'key': 'z', 'ctrlKey': True})],
            module='page-submit.js')
        ck('Ctrl+Z undoes interleaved typing before undoing toolbar formatting',
           undo_typed_between is not None and
           undo_typed_between['state'].get('s-notes', {}).get('value') == 'fast run',
           err or str((undo_typed_between or {}).get('state', {}).get('s-notes')))
        undo_after_move, err = run_real_page(
            node, assets_dir, td, 'notes-undo-after-caret-move', sub_html,
            dict(session, __notes='fast run', __selectionStart=0, __selectionEnd=9),
            events=[('nf-bold', 'click'),
                    ('s-notes', 'input', {'selectionStart': 11, 'selectionEnd': 11}),
                    ('s-notes', 'keydown', {'key': 'z', 'ctrlKey': True})],
            module='page-submit.js')
        ck('undo still works after moving the notes caret',
           undo_after_move is not None and
           undo_after_move['state'].get('s-notes', {}).get('value') == 'fast run',
           err or str((undo_after_move or {}).get('state', {}).get('s-notes')))
        redo_click, err = run_real_page(
            node, assets_dir, td, 'notes-redo-click', sub_html,
            dict(session, __notes='fast run', __selectionStart=0, __selectionEnd=9),
            events=[('nf-bold', 'click'),
                    ('s-notes', 'keydown', {'key': 'z', 'ctrlKey': True}),
                    ('s-notes', 'keydown',
                     {'key': 'z', 'ctrlKey': True, 'shiftKey': True})],
            module='page-submit.js')
        ck('Ctrl+Shift+Z redoes the toolbar formatting action',
           redo_click is not None and
           redo_click['state'].get('s-notes', {}).get('value') == '**fast run**'
           and 's-notes:keydown' not in redo_click.get('prevented', []),
           err or str((redo_click or {}).get('state', {}).get('s-notes')))
        edit_page, err = run_real_page(
            node, assets_dir, td, 'notes-edit-mode', sub_html,
            dict(session, __search='?edit=M900801',
                 __runRecord={'ok': False, 'error': 'test edit record unavailable'},
                 __notes='edit notes', __selectionStart=0, __selectionEnd=10),
            events=[('nf-bold', 'click')],
            module='page-submit.js')
        ck('the same toolbar action works in the submit edit route',
           edit_page is not None and
           edit_page['state'].get('s-notes', {}).get('value') == '**edit notes**',
           err or str((edit_page or {}).get('state', {}).get('s-notes')))
        shortcut, err = run_real_page(
            node, assets_dir, td, 'notes-shortcut', sub_html,
            dict(session, __notes='fast run', __selectionStart=0, __selectionEnd=8),
            events=[('s-notes', 'keydown', {'key': 'i', 'metaKey': True})],
            module='page-submit.js')
        ck('the macOS Command shortcut applies italic',
           shortcut is not None and shortcut['state'].get('s-notes', {}).get('value') == '*fast run*',
           err or str((shortcut or {}).get('state', {}).get('s-notes')))
        windows_shortcut, err = run_real_page(
            node, assets_dir, td, 'notes-windows-shortcut', sub_html,
            dict(session, __notes='fast', __selectionStart=0, __selectionEnd=4),
            events=[('s-notes', 'keydown', {'key': 'b', 'ctrlKey': True})],
            module='page-submit.js')
        ck('the Windows/Linux Control shortcut applies bold',
           windows_shortcut is not None and
           windows_shortcut['state'].get('s-notes', {}).get('value') == '**fast**',
           err or str((windows_shortcut or {}).get('state', {}).get('s-notes')))
        undo_shortcut, err = run_real_page(
            node, assets_dir, td, 'notes-undo-shortcut', sub_html,
            dict(session, __notes='fast', __selectionStart=0, __selectionEnd=4),
            events=[('s-notes', 'keydown', {'key': 'b', 'metaKey': True}),
                    ('s-notes', 'keydown', {'key': 'z', 'metaKey': True})],
            module='page-submit.js')
        ck('Cmd/Ctrl+Z undoes formatting applied by a keyboard shortcut',
           undo_shortcut is not None and
           undo_shortcut['state'].get('s-notes', {}).get('value') == 'fast',
           err or str((undo_shortcut or {}).get('state', {}).get('s-notes')))
        numbered, err = run_real_page(
            node, assets_dir, td, 'notes-numbered-list', sub_html,
            dict(session, __notes='first\nsecond', __selectionStart=0, __selectionEnd=12),
            events=[('nf-numbers', 'click')],
            module='page-submit.js')
        ck('numbered-list action prefixes each selected line',
           numbered is not None and
           numbered['state'].get('s-notes', {}).get('value') == '1. first\n2. second',
           err or str((numbered or {}).get('state', {}).get('s-notes')))
        heading_level, err = run_real_page(
            node, assets_dir, td, 'notes-heading-level', sub_html,
            dict(session, __notes='## Existing heading', __selectionStart=0,
                 __selectionEnd=20),
            events=[('nf-heading-level', 'change', {'value': '4'}),
                    ('nf-heading', 'click')],
            module='page-submit.js')
        ck('selected heading level replaces the existing heading level',
           heading_level is not None and
           heading_level['state'].get('s-notes', {}).get('value') == '#### Existing heading',
           err or str((heading_level or {}).get('state', {}).get('s-notes')))
        heading_undo, err = run_real_page(
            node, assets_dir, td, 'notes-heading-undo', sub_html,
            dict(session, __notes='## Existing heading', __selectionStart=0,
                 __selectionEnd=20),
            events=[('nf-heading-level', 'change', {'value': '4'}),
                    ('nf-heading', 'click'),
                    ('s-notes', 'keydown', {'key': 'z', 'ctrlKey': True})],
            module='page-submit.js')
        ck('heading level selection adds no separate undo step',
           heading_undo is not None and
           heading_undo['state'].get('s-notes', {}).get('value') == '## Existing heading'
           and 's-notes:keydown' not in heading_undo.get('prevented', []),
           err or str((heading_undo or {}).get('state', {}).get('s-notes')))
        table, err = run_real_page(
            node, assets_dir, td, 'notes-table', sub_html,
            dict(session, __notes=''),
            events=[('nf-table', 'click'),
                    ('nf-table-columns', 'input', {'value': '2'}),
                    ('nf-table-ok', 'click')],
            module='page-submit.js')
        ck('table dialog inserts the chosen Markdown dimensions',
           table is not None and table['state'].get('nf-table-dialog', {}).get('hidden') is True
           and table['state'].get('s-notes', {}).get('value') ==
           '| Header 1 | Header 2 |\n| --- | --- |\n| Cell | Cell |\n| Cell | Cell |',
           err or str((table or {}).get('state', {}).get('s-notes')))
        table_in_text, err = run_real_page(
            node, assets_dir, td, 'notes-table-in-text', sub_html,
            dict(session, __notes='BeforeAfter', __selectionStart=6, __selectionEnd=6),
            events=[('nf-table', 'click'), ('nf-table-ok', 'click')],
            module='page-submit.js')
        ck('table insertion keeps the block separated from surrounding prose',
           table_in_text is not None and
           table_in_text['state'].get('s-notes', {}).get('value') ==
           'Before\n\n| Header 1 | Header 2 | Header 3 |\n| --- | --- | --- |\n'
           '| Cell | Cell | Cell |\n| Cell | Cell | Cell |\n\nAfter',
           err or str((table_in_text or {}).get('state', {}).get('s-notes')))
        larger_table, err = run_real_page(
            node, assets_dir, td, 'notes-large-table', sub_html,
            dict(session, __notes=''),
            events=[('nf-table', 'click'),
                    ('nf-table-rows', 'input', {'value': '12'}),
                    ('nf-table-columns', 'input', {'value': '9'}),
                    ('nf-table-ok', 'click')],
            module='page-submit.js')
        larger_value = (larger_table or {}).get('state', {}).get('s-notes', {}).get('value', '')
        ck('table dimensions allow more than nine rows and up to nine columns',
           larger_table is not None and len(larger_value.split('\n')) == 13
           and '| Header 9 |' in larger_value,
           err or str(larger_value[:100]))
        plain_paste, err = run_real_page(
            node, assets_dir, td, 'notes-plain-paste', sub_html,
            dict(session, __notes='selected', __selectionStart=0, __selectionEnd=8),
            events=[('s-notes', 'paste', {'clipboardText': 'ordinary text'})],
            module='page-submit.js')
        ck('non-URL paste is left to the browser',
           plain_paste is not None and 's-notes:paste' not in plain_paste.get('prevented', [])
           and plain_paste['state'].get('nf-link-dialog', {}).get('hidden') is True,
           err or str((plain_paste or {}).get('state', {}).get('nf-link-dialog')))
        pasted, err = run_real_page(
            node, assets_dir, td, 'notes-paste-link', sub_html,
            dict(session, __notes='watch this', __selectionStart=0, __selectionEnd=10),
            events=[('s-notes', 'paste', {'clipboardText': 'https://example.com/path'}),
                    ('nf-link-url', 'keydown', {'key': 'Enter'})],
            module='page-submit.js')
        ck('pasting an HTTP(S) URL over selected text opens and confirms a link',
           pasted is not None and pasted['state'].get('s-notes', {}).get('value') ==
           '[watch this](https://example.com/path)'
           and 's-notes:paste' in pasted.get('prevented', []),
           err or str((pasted or {}).get('state', {}).get('s-notes')))
        edited_link, err = run_real_page(
            node, assets_dir, td, 'notes-edit-link', sub_html,
            dict(session, __notes='https://old.example', __selectionStart=8, __selectionEnd=8),
            events=[('nf-link', 'click'),
                    ('nf-link-url', 'keydown', {'key': 'Enter', 'value': 'https://new.example'})],
            module='page-submit.js')
        ck('Link edits the bare URL at the cursor and Enter confirms',
           edited_link is not None and
           edited_link['state'].get('s-notes', {}).get('value') ==
           '[https://old.example](https://new.example)',
           err or str((edited_link or {}).get('state', {}).get('s-notes')))
        edited_markdown, err = run_real_page(
            node, assets_dir, td, 'notes-edit-markdown-link', sub_html,
            dict(session, __notes='[old](https://old.example)',
                 __selectionStart=3, __selectionEnd=3),
            events=[('nf-link', 'click'),
                    ('nf-link-text', 'input', {'value': 'new'}),
                    ('nf-link-url', 'keydown',
                     {'key': 'Enter', 'value': 'https://new.example'})],
            module='page-submit.js')
        ck('Link edits an existing Markdown link at the cursor',
           edited_markdown is not None and
           edited_markdown['state'].get('s-notes', {}).get('value') ==
           '[new](https://new.example)',
           err or str((edited_markdown or {}).get('state', {}).get('s-notes')))

        move_session = dict(session, __search='?move=M900801',
                            __runRecord={
                                'ok': True,
                                'run': {'id': 'M900801',
                                        'authors': [{'user': 'Ada'}],
                                        'category': {'goal': 'fastest'}},
                                'game': {'key': 'nes/testgame',
                                         'title': 'Testgame', 'system': 'nes'},
                                'may': {'author': True, 'expert': True}})
        moving, err = run_real_page(node, assets_dir, td, 'move', sub_html,
                                    move_session, module='page-submit.js')
        ck('the script runs in submit move mode', moving is not None, err)
        if moving:
            ck('move mode initializes without an exception',
               not moving['errors'], str(moving['errors'][:2]))
            mst = moving['state']
            ck('move mode shows the reused form and Back to the run',
               mst.get('submitform', {}).get('hidden') is False
               and mst.get('s-editback', {}).get('hidden') is False,
               str({k: mst.get(k) for k in ('submitform', 's-editback')}))
            ck('move mode shows its refresh hint and waits to enable Move',
               mst.get('s-moverefresh', {}).get('hidden') is False
               and mst.get('s-submit', {}).get('disabled') is True,
               str({k: mst.get(k) for k in ('s-moverefresh', 's-submit')}))
            ck('move mode uses the required heading and run context subtitle',
               mst.get('s-title', {}).get('textContent') ==
               'Move the run to a different game'
               and 'M900801 \u00b7 Testgame \u00b7 by Ada \u00b7 expert mode'
               in mst.get('s-subtitle', {}).get('textContent', ''),
               str({k: mst.get(k) for k in ('s-title', 's-subtitle')}))

        # and Preview actually renders something when pressed
        pressed, err = run_real_page(node, assets_dir, td, 'preview', sub_html, session,
                                     events=[('s-preview-btn', 'click')], module='page-submit.js')
        ck('pressing Preview runs its handler', pressed is not None, err)
        if pressed:
            ck('pressing Preview raises no error', not pressed['errors'],
               str(pressed['errors'][:2]))
            ck('pressing Preview reveals the preview panel',
               pressed['state'].get('s-preview', {}).get('hidden') is False,
               str(pressed['state'].get('s-preview')))

        # #124: uploading a movie file in step 3 must not mark the step broken
        # (bright red badge) while /api/movie/inspect is still in flight
        ready_steps = dict(
            session,
            __values={'s-game': 'nes/testgame', 's-goal': 'fastest',
                      's-encode': 'https://youtu.be/dQw4w9WgXcQ'},
            __encodeCheck={'ok': True, 'name': 'YouTube'},
        )
        setup_events = [('authors', 'change', {'value': 'Ada'}),
                        ('submitform', 'input')]
        uploading, err = run_real_page(
            node, assets_dir, td, 'movie-uploading', sub_html,
            dict(ready_steps, __inspect='pending'),
            events=setup_events + [
                ('movie', 'change', {'files': [{'name': 'run.bk2', 'size': 1234}]})],
            module='page-submit.js')
        ck('uploading a movie file runs without error',
           uploading is not None and not uploading['errors'],
           err or str((uploading or {}).get('errors')))
        if uploading:
            repro_cls = uploading['state'].get('p-repro', {}).get('className', '').split()
            mark_cls = uploading['state'].get('s-moviemark', {}).get('className', '').split()
            need_st = uploading['state'].get('s-need', {})
            ck('step 3 does not turn red (broken) while movie inspection is in flight',
               'broken' not in repro_cls and 'spin' in mark_cls,
               str({'p-repro': repro_cls, 's-moviemark': mark_cls}))
            ck('step 3 waiting notice is muted rather than an error',
               'waiting' in need_st.get('className', '').split()
               and 'reading the movie' in need_st.get('textContent', ''),
               str(need_st))

        parsed_movie, err = run_real_page(
            node, assets_dir, td, 'movie-parsed', sub_html,
            dict(ready_steps, __inspect={'ok': True, 'format': 'bk2', 'known': True,
                                         'parsed': True, 'frames': 60, 'seconds': 1.0}),
            events=setup_events + [
                ('movie', 'change', {'files': [{'name': 'run.bk2', 'size': 1234}]})],
            module='page-submit.js')
        if parsed_movie:
            repro_cls = parsed_movie['state'].get('p-repro', {}).get('className', '').split()
            ck('step 3 becomes done once movie inspection succeeds',
               'done' in repro_cls and 'broken' not in repro_cls, str(repro_cls))

        bad_movie, err = run_real_page(
            node, assets_dir, td, 'movie-bad', sub_html,
            dict(ready_steps, __inspect={'ok': False, 'error': 'movie file is empty'}),
            events=setup_events + [
                ('movie', 'change', {'files': [{'name': 'empty.bk2', 'size': 0}]})],
            module='page-submit.js')
        if bad_movie:
            repro_cls = bad_movie['state'].get('p-repro', {}).get('className', '').split()
            need_st = bad_movie['state'].get('s-need', {})
            ck('step 3 turns broken when movie inspection actually rejects the file',
               'broken' in repro_cls and 'waiting' not in need_st.get('className', '').split()
               and 'movie file is empty' in need_st.get('textContent', ''),
               str({'p-repro': repro_cls, 's-need': need_st}))

        # Untouched submit page must never create a phantom draft from auto-seeded
        # defaults (current user in authors, today's completion date).
        fresh_draft, err = run_real_page(
            node, assets_dir, td, 'fresh-no-draft', sub_html, session,
            events=[('__timers', 'flush'), ('window', 'pagehide')],
            module='page-submit.js')
        ck('fresh submit page saves no phantom draft when timers flush or page hides',
           fresh_draft is not None and not fresh_draft['errors']
           and 'tar-submit-draft' not in fresh_draft.get('localStorage', {}),
           err or str((fresh_draft or {}).get('localStorage')))

        # "Clear the form" resets every control in place, clears localStorage,
        # cancels any pending draftTimer, and prevents pagehide from re-saving.
        existing_draft = json.dumps({
            't': '2026-12-27T12:00:00.000Z',
            'game': 'nes/testgame',
            'goal': 'fastest',
            'sub': '',
            'fields': {
                'encode': 'https://youtu.be/dQw4w9WgXcQ',
                'notes': 'stale notes',
                'emulator': 'BizHawk 2.11',
                'derived_from': 'Built upon https://tasvideos.org/1234M',
            },
        })
        cleared, err = run_real_page(
            node, assets_dir, td, 'clear-form', sub_html,
            dict(
                ready_steps,
                __search='?game=nes/testgame',
                __notes='stale notes',
                __values={
                    's-game': 'nes/testgame',
                    's-gamesearch': 'NES · Test Game',
                    's-encode': 'https://youtu.be/dQw4w9WgXcQ',
                    's-emulator': 'BizHawk 2.11',
                    's-derived': 'Built upon https://tasvideos.org/1234M',
                    's-time': '01:02.345',
                    't-m': '1',
                    't-s': '2',
                    't-ms': '345',
                },
                __localStorage={'tar-submit-draft': existing_draft},
            ),
            events=[
                ('s-derived-toggle', 'change', {'checked': True}),
                ('movie', 'change', {'files': [{'name': 'old.bk2', 'size': 1234}]}),
                ('s-notes', 'input', {'value': 'edited just before clear'}),
                ('s-clear', 'click'),
                ('window', 'pagehide'),
                ('__timers', 'flush'),
            ],
            module='page-submit.js')
        ck('Clear the form runs without error',
           cleared is not None and not cleared['errors'],
           err or str((cleared or {}).get('errors')))
        if cleared:
            cst = cleared['state']
            ck('Clear the form discards draft and blocks pagehide resurrection',
               'tar-submit-draft' not in cleared.get('localStorage', {})
               and cst.get('s-draftnote', {}).get('hidden') is True,
               str({'ls': cleared.get('localStorage'), 'note': cst.get('s-draftnote')}))
            ck('Clear the form wipes all inputs, movie file, derived work, and folds step 2',
               cst.get('s-game', {}).get('value') == ''
               and cst.get('s-gamesearch', {}).get('value') == ''
               and cst.get('s-encode', {}).get('value') == ''
               and cst.get('s-notes', {}).get('value') == ''
               and cst.get('s-emulator', {}).get('value') == ''
               and cst.get('s-derived', {}).get('value') == ''
               and cst.get('s-derived-toggle', {}).get('checked') is False
               and cst.get('s-time', {}).get('value') == ''
               and cst.get('t-s', {}).get('value') == ''
               and cleared.get('movieFilesLen') == 0
               and 'folded' in cst.get('p-run', {}).get('className', '').split(),
               str({k: cst.get(k) for k in ('s-game', 's-encode', 's-notes', 's-derived', 'p-run')}))

        # Successful submit resets the form, drops the draft, and prevents
        # pagehide/timers from persisting the submitted movie; bfcache back
        # restores a fresh blank form.
        submitted_res, err = run_real_page(
            node, assets_dir, td, 'submit-clears-form', sub_html,
            dict(
                ready_steps,
                __notes='submitted run notes',
                __values={
                    's-game': 'nes/testgame',
                    's-encode': 'https://youtu.be/dQw4w9WgXcQ',
                    's-emulator': 'BizHawk 2.11',
                    's-time': '00:10.000',
                    't-s': '10',
                },
                __localStorage={'tar-submit-draft': existing_draft},
                __submitResp={'ok': True, 'id': 'M900999', 'serial': 1},
            ),
            events=[
                ('movie', 'change', {'files': [{'name': 'submitted.bk2', 'size': 42}]}),
                ('consent', 'change', {'checked': True}),
                ('submitform', 'submit'),
                ('__tick', 'await'),
                ('window', 'pagehide'),
                ('__timers', 'flush'),
            ],
            module='page-submit.js')
        ck('successful submit runs without error',
           submitted_res is not None and not submitted_res['errors'],
           err or str((submitted_res or {}).get('errors')))
        if submitted_res:
            sst = submitted_res['state']
            ck('successful submit wipes draft, form fields, and movie file without pagehide resurrection',
               'tar-submit-draft' not in submitted_res.get('localStorage', {})
               and sst.get('submitform', {}).get('hidden') is True
               and sst.get('s-encode', {}).get('value') == ''
               and sst.get('s-notes', {}).get('value') == ''
               and sst.get('s-emulator', {}).get('value') == ''
               and sst.get('s-time', {}).get('value') == ''
               and submitted_res.get('movieFilesLen') == 0,
               str({'ls': submitted_res.get('localStorage'), 'encode': sst.get('s-encode'),
                    'notes': sst.get('s-notes'), 'mv': submitted_res.get('movieFilesLen')}))

        bfcache_back, err = run_real_page(
            node, assets_dir, td, 'submit-bfcache-back', sub_html,
            dict(
                ready_steps,
                __notes='submitted run notes',
                __values={'s-game': 'nes/testgame', 's-encode': 'https://youtu.be/dQw4w9WgXcQ'},
                __submitResp={'ok': True, 'id': 'M900999', 'serial': 1},
            ),
            events=[
                ('submitform', 'submit'),
                ('__tick', 'await'),
                ('window', 'pageshow', {'persisted': True}),
            ],
            module='page-submit.js')
        ck('bfcache Back after submit unhides a clean blank form',
           bfcache_back is not None and not bfcache_back['errors']
           and bfcache_back['state'].get('submitform', {}).get('hidden') is False
           and bfcache_back['state'].get('s-encode', {}).get('value') == ''
           and bfcache_back['state'].get('s-notes', {}).get('value') == '',
           err or str((bfcache_back or {}).get('errors') or (bfcache_back or {}).get('state', {}).get('submitform')))

        # a run page seen by a member who may contribute (page-run.js, the
        # module run_pages.py wires): the acts are folded away so the
        # discussion is reachable, but arming them must still reveal their
        # wrapper, or the act is simply unavailable
        run_html = (out / 'runs' / 'M900801' / 'index.html').read_text()
        member = {'ok': True, 'loggedIn': True, 'user': 'Zed', 'claimed': True,
                  'notifications': 0}
        act, err = run_real_page(node, assets_dir, td, 'acts', run_html, member,
                                  module='page-run.js')
        ck('the script runs on a run page for a member', act is not None, err)
        if act:
            ck('no exception arming the acts', not act['errors'], str(act['errors'][:2]))
            st = act['state']
            for wrap in ('f-repro-wrap', 'f-verify-wrap'):
                ck(f'{wrap} is revealed for a member who has not acted',
                   st.get(wrap, {}).get('hidden') is False, str(st.get(wrap)))
            ck('the act zone itself is shown',
               st.get('actzone', {}).get('hidden') is False, str(st.get('actzone')))

        # a member whose prior verification/reproduction was obsoleted (invalidated)
        # can contribute again
        obs_member = {'ok': True, 'loggedIn': True, 'user': 'ObsUser', 'claimed': True,
                      'notifications': 0}
        obs_act, err = run_real_page(node, assets_dir, td, 'obs-acts', run_html, obs_member,
                                     module='page-run.js')
        ck('the script runs for member with obsoleted contribution', obs_act is not None, err)
        if obs_act:
            ck('no exception for member with obsoleted contribution', not obs_act['errors'], str(obs_act['errors'][:2]))
            st = obs_act['state']
            for wrap in ('f-repro-wrap', 'f-verify-wrap'):
                ck(f'{wrap} is revealed for a member with obsoleted contribution',
                   st.get(wrap, {}).get('hidden') is False, str(st.get(wrap)))

        # an expert on a run page: the powers that only existed server-side
        expert_session = {'ok': True, 'loggedIn': True, 'user': 'Root',
                          'claimed': True, 'notifications': 0}
        exp, err = run_real_page(node, assets_dir, td, 'expert', run_html, expert_session,
                                  module='page-run.js')
        ck('the script runs for an expert', exp is not None, err)
        if exp:
            ck('no exception arming the expert powers', not exp['errors'],
               str(exp['errors'][:2]))
            st = exp['state']
            ck('a site expert can invalidate a contribution',
               st.get('f-invalidate-wrap', {}).get('hidden') is False,
               str(st.get('f-invalidate-wrap')))
            ck('a site expert can mark a run unverified',
               st.get('f-unverify-wrap', {}).get('hidden') is False,
               str(st.get('f-unverify-wrap')))
            ck('a site expert can close an open report',
               st.get('f-resolve-wrap', {}).get('hidden') is False,
               str(st.get('f-resolve-wrap')))
            ck('withdrawal stays with the authors: even a site expert never '
               'sees it', st.get('f-withdraw-wrap', {}).get('hidden') is True,
               str(st.get('f-withdraw-wrap')))

        # view-as: a Committee seat borrowing lesser eyes (presentation only)
        demoted = dict(expert_session, __tar={'committee': ['root']},
                       __viewas='member')
        dem, err = run_real_page(node, assets_dir, td, 'viewas-member', run_html, demoted,
                                  module='page-run.js')
        ck('the script runs viewing as a plain member', dem is not None, err)
        if dem:
            ck('no exception under borrowed eyes', not dem['errors'],
               str(dem['errors'][:2]))
            ck('viewing as a member, the expert powers stay hidden',
               dem['state'].get('f-invalidate-wrap', {}).get('hidden') is True
               and dem['state'].get('f-unverify-wrap', {}).get('hidden') is True,
               str(dem['state'].get('f-invalidate-wrap')))
        lifted = {'ok': True, 'loggedIn': True, 'user': 'Ada', 'claimed': True,
                  'notifications': 0, '__tar': {'committee': ['ada']},
                  '__viewas': 'expert'}
        lif, err = run_real_page(node, assets_dir, td, 'viewas-expert', run_html, lifted,
                                  module='page-run.js')
        ck('the script runs viewing as a site-wide expert', lif is not None, err)
        if lif:
            ck('viewing as a site-wide expert opens the expert powers',
               lif['state'].get('f-invalidate-wrap', {}).get('hidden') is False,
               str(lif['state'].get('f-invalidate-wrap')))
        stale = dict(expert_session, __viewas='member')   # no Committee seat
        stl, err = run_real_page(node, assets_dir, td, 'viewas-stale', run_html, stale,
                                  module='page-run.js')
        ck('the script runs with a stale view-as key', stl is not None, err)
        if stl:
            ck('a view-as key on a non-Committee account changes nothing',
               stl['state'].get('f-invalidate-wrap', {}).get('hidden') is False,
               str(stl['state'].get('f-invalidate-wrap')))

        # a blocked archivist: an empty nav is indistinguishable from a broken
        # page, and that is exactly how this was reported
        blocked, err = run_real_page(node, assets_dir, td, 'blocked', run_html,
                                      {'__blocked': True}, module='page-run.js')
        ck('the script survives an unreachable archivist', blocked is not None, err)
        if blocked:
            ck('no exception when the archivist cannot be reached',
               not blocked['errors'], str(blocked['errors'][:2]))
            ck('the nav says the archivist is unreachable',
               blocked['state'].get('navoffline', {}).get('hidden') is False,
               str(blocked['state'].get('navoffline')))
        if act:
            ck('and says nothing of the sort when it is reachable',
               act['state'].get('navoffline', {}).get('hidden') is not False,
               str(act['state'].get('navoffline')))

        # the expert panel: the powers are real, so the gate is the whole point
        panel_html = (out / 'expert' / 'index.html').read_text()
        root_session = {'ok': True, 'loggedIn': True, 'user': 'Root', 'claimed': True,
                        'notifications': 0}
        pan, err = run_real_page(node, assets_dir, td, 'panel', panel_html, root_session,
                                  module='page-panels.js')
        ck('the script runs on the expert panel', pan is not None, err)
        if pan:
            ck('no exception on the panel', not pan['errors'], str(pan['errors'][:2]))
            st = pan['state']
            ck('an expert is let into the panel',
               st.get('panel', {}).get('hidden') is False, str(st.get('panel')))
            ck('and the annul form waits for the Committee',
               st.get('panel-annul-wrap', {}).get('hidden') is not False,
               'Root is an expert but not on the Committee')
        pan2, err = run_real_page(node, assets_dir, td, 'panel-plain', panel_html, member,
                                   module='page-panels.js')
        ck('the script runs on the panel for a member', pan2 is not None, err)
        if pan2:
            ck('a member who holds no scope is kept out',
               pan2['state'].get('panel', {}).get('hidden') is not False,
               str(pan2['state'].get('panel')))
        pan3, err = run_real_page(node, assets_dir, td, 'panel-committee', panel_html,
                                  {'ok': True, 'loggedIn': True, 'user': 'Ada',
                                   'claimed': True, 'notifications': 0},
                                  module='page-panels.js')
        if pan3:
            # any single Committee member may appoint an expert (2.5.3), so a
            # committee seat opens the panel even with no expert scope
            ck('the panel opens for a Committee member with no scope',
               pan3['state'].get('panel', {}).get('hidden') is False,
               str(pan3['state'].get('panel')))
            ck('no exception for the committee member', not pan3['errors'],
               str(pan3['errors'][:2]))

        # recording a Committee decision lives in the Committee panel now:
        # governance tools live in panels, the members page is about the movies
        members_html = (out / 'authors' / 'index.html').read_text()
        cpanel_html = (out / 'committee' / 'index.html').read_text()
        ck('the decision form left the members page',
           'rolezone' not in members_html
           and 'Record a Committee decision' not in members_html)
        ck('and lives in the committee panel', 'f-role' in cpanel_html
           and 'Record a Committee decision' in cpanel_html)
        comm_session = {'ok': True, 'loggedIn': True, 'user': 'Ada', 'claimed': True,
                        'notifications': 0}
        mem, err = run_real_page(node, assets_dir, td, 'roles', cpanel_html, comm_session,
                                  module='page-panels.js')
        ck('the script runs on the committee panel', mem is not None, err)
        if mem:
            ck('a committee member is offered the panel, decision form included',
               mem['state'].get('cpanel', {}).get('hidden') is False,
               str(mem['state'].get('cpanel')))
        out_, err = run_real_page(node, assets_dir, td, 'roles-plain', cpanel_html, member,
                                   module='page-panels.js')
        ck('the script runs on the committee panel for a member', out_ is not None, err)
        if out_:
            ck('everybody else sees no panel',
               out_['state'].get('cpanel', {}).get('hidden') is not False,
               str(out_['state'].get('cpanel')))

        # a member who is not an expert sees none of it
        plain, err = run_real_page(node, assets_dir, td, 'plain', run_html, member,
                                    module='page-run.js')
        ck('the script runs for a plain member', plain is not None, err)
        if plain:
            for wrap in ('f-invalidate-wrap', 'f-resolve-wrap'):
                ck(f'{wrap} stays hidden from a member',
                   plain['state'].get(wrap, {}).get('hidden') is True,
                   str(plain['state'].get(wrap)))

        # a run page: app.js alone (shared-only) never fetches the feed that
        # is now page-home.js's alone to fetch
        runpage, err = run_page(node, assets_dir, td, 'run',
                                ['navauth', 'act-login', 'likebtn', 'likecount'])
        ck('the script runs on a run page', runpage is not None, err)
        if runpage:
            ck('no exception on a run page', not runpage['errors'], str(runpage['errors'][:2]))
            ck('a run page does not fetch the news feed',
               not any('bsky' in u for u in runpage['fetched']), str(runpage['fetched']))

        # sortable table sorting under node
        sort_test = td / 'test-sorting.mjs'
        sort_test.write_text(r"""
global.window = {
  TAR: { api: 'https://forum.example/archivist', rel: '', v: 'test' },
  location: { pathname: '/', href: 'https://toolassisted.run/', search: '' },
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  sessionStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  addEventListener(){},
};
global.localStorage = window.localStorage;
global.sessionStorage = window.sessionStorage;
global.document = {
  documentElement: { dataset: {}, classList: { add(){}, remove(){} } },
  head: { appendChild(){} },
  body: { appendChild(){}, classList: { add(){}, remove(){} } },
  getElementById: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener(){},
  createElement: (tag) => ({
    tagName: tag.toUpperCase(),
    className: '',
    textContent: '',
    children: [],
    dataset: {},
    classList: { add(){}, remove(){}, contains: () => false },
    setAttribute(){},
    getAttribute: () => null,
    appendChild(){},
    addEventListener(){}
  }),
  cookie: '',
};
global.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, loggedIn: false }) });

const { armSortableTable } = await import(""" + json.dumps(module_url(assets_dir, 'app.js')) + r""");

function makeCell(text, isNum) {
  return {
    textContent: text,
    dataset: {},
    children: [],
    classList: { contains: (c) => isNum && c === 'num' },
    querySelector: () => null
  };
}

const ths = [
  { textContent: 'Member', dataset: {}, classes: new Set(), _attrs: {},
    setAttribute(k, v){ this._attrs[k] = v; }, getAttribute(k){ return this._attrs[k] || null; },
    classList: { add(...c){ c.forEach(x => ths[0].classes.add(x)); }, remove(...c){ c.forEach(x => ths[0].classes.delete(x)); }, contains(c){ return ths[0].classes.has(c); } },
    _handlers: {}, addEventListener(t, f){ (this._handlers[t] = this._handlers[t] || []).push(f); },
    click(){ (this._handlers['click'] || []).forEach(f => f({ preventDefault(){} })); }
  },
  { textContent: 'tAr points', dataset: {}, classes: new Set(['num', 'sort-desc']), _attrs: {},
    setAttribute(k, v){ this._attrs[k] = v; }, getAttribute(k){ return this._attrs[k] || null; },
    classList: { add(...c){ c.forEach(x => ths[1].classes.add(x)); }, remove(...c){ c.forEach(x => ths[1].classes.delete(x)); }, contains(c){ return ths[1].classes.has(c); } },
    _handlers: {}, addEventListener(t, f){ (this._handlers[t] = this._handlers[t] || []).push(f); },
    click(){ (this._handlers['click'] || []).forEach(f => f({ preventDefault(){} })); }
  },
  { textContent: 'Runs', dataset: {}, classes: new Set(['num']), _attrs: {},
    setAttribute(k, v){ this._attrs[k] = v; }, getAttribute(k){ return this._attrs[k] || null; },
    classList: { add(...c){ c.forEach(x => ths[2].classes.add(x)); }, remove(...c){ c.forEach(x => ths[2].classes.delete(x)); }, contains(c){ return ths[2].classes.has(c); } },
    _handlers: {}, addEventListener(t, f){ (this._handlers[t] = this._handlers[t] || []).push(f); },
    click(){ (this._handlers['click'] || []).forEach(f => f({ preventDefault(){} })); }
  }
];

const rows = [
  { cells: [makeCell('Charlie', false), makeCell('★10', true), makeCell('2', true)], id: 'row-C' },
  { cells: [makeCell('Alice', false), makeCell('★50', true), makeCell('5', true)], id: 'row-A' },
  { cells: [makeCell('Bob', false), makeCell('★20', true), makeCell('1', true)], id: 'row-B' },
  { cells: [makeCell('Dana', false), makeCell('—', true), makeCell('0', true)], id: 'row-D' },
];

const tbody = {
  rows: [...rows],
  appendChild(r){
    const idx = this.rows.indexOf(r);
    if (idx >= 0) this.rows.splice(idx, 1);
    this.rows.push(r);
  }
};

const table = {
  dataset: {},
  tHead: { querySelectorAll: () => ths },
  tBodies: [tbody],
  closest: () => null,
  classList: { contains: () => false, add(){}, remove(){} }
};

armSortableTable(table);

const results = {};
results.initArmed = ths[0].classes.has('sorth') && ths[1].classes.has('sorth');
results.initAria = ths[1]._attrs['aria-sort'] === 'descending';

ths[0].click();
results.memberAsc = tbody.rows.map(r => r.id).join(',');
results.memberAscClass = ths[0].classes.has('sort-asc') && !ths[1].classes.has('sort-desc');

ths[0].click();
results.memberDesc = tbody.rows.map(r => r.id).join(',');
results.memberDescClass = ths[0].classes.has('sort-desc');

ths[1].click();
results.scoreDesc = tbody.rows.map(r => r.id).join(',');
results.scoreDescClass = ths[1].classes.has('sort-desc');

ths[1].click();
results.scoreAsc = tbody.rows.map(r => r.id).join(',');
results.scoreAscClass = ths[1].classes.has('sort-asc');

console.log(JSON.stringify(results));
""", encoding='utf-8')
        sr = subprocess.run([node, str(sort_test)], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=30)
        ck('table sorting script runs under node', sr.returncode == 0, sr.stderr[-300:])
        if sr.returncode == 0:
            sres = json.loads(sr.stdout.strip().splitlines()[-1])
            ck('sortable table headers are armed with sorth and aria-sort',
               sres.get('initArmed') and sres.get('initAria'), str(sres))
            ck('clicking text column sorts ascending A to Z',
               sres.get('memberAsc') == 'row-A,row-B,row-C,row-D' and sres.get('memberAscClass'),
               str(sres))
            ck('clicking text column again sorts descending Z to A',
               sres.get('memberDesc') == 'row-D,row-C,row-B,row-A' and sres.get('memberDescClass'),
               str(sres))
            ck('clicking numeric column sorts descending with missing values last',
               sres.get('scoreDesc') == 'row-A,row-B,row-C,row-D' and sres.get('scoreDescClass'),
               str(sres))
            ck('clicking numeric column again sorts ascending with missing values last',
               sres.get('scoreAsc') == 'row-C,row-B,row-A,row-D' and sres.get('scoreAscClass'),
               str(sres))

        # ---- what the page says about an answer it cannot read ----
        # post() parses every answer as JSON. An HTML error page (a proxy's
        # own, or a failure the archivist had no words for) used to land in
        # the same catch as a request that never left, so a service that was
        # up and had just answered was reported "unreachable", and people
        # went looking in the wrong place. The two are told apart now.
        post_test = td / 'test-post.mjs'
        post_test.write_text(r"""
global.window = {
  TAR: { api: 'https://forum.example/archivist', rel: '', v: 'test' },
  location: { pathname: '/', href: 'https://toolassisted.run/', search: '' },
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  sessionStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  addEventListener(){},
};
global.localStorage = window.localStorage;
global.sessionStorage = window.sessionStorage;
global.document = {
  documentElement: { dataset: {}, classList: { add(){}, remove(){} } },
  head: { appendChild(){} },
  body: { appendChild(){}, classList: { add(){}, remove(){} } },
  getElementById: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  addEventListener(){},
  createElement: (tag) => ({
    tagName: tag.toUpperCase(), className: '', textContent: '', children: [],
    dataset: {}, classList: { add(){}, remove(){}, contains: () => false },
    setAttribute(){}, getAttribute: () => null, appendChild(){}, addEventListener(){}
  }),
  cookie: '',
};
global.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, loggedIn: false }) });

const { post } = await import(""" + json.dumps(module_url(assets_dir, 'app.js')) + r""");

const results = {};
const asked = [];
function answering(make) {
  global.fetch = (url, opts) => { asked.push([String(url), opts && opts.method]); return make(); };
}

answering(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, key: 'nes' }) }));
results.good = await post('/api/system/create', null, null);

answering(() => Promise.resolve({ ok: false, status: 409, json: () => Promise.resolve({ ok: false, error: 'already here' }) }));
results.refused = await post('/api/system/create', null, null);

// Flask's own page for a failure it had no handler for: not JSON
answering(() => Promise.resolve({ ok: false, status: 500, json: () => Promise.reject(new SyntaxError('Unexpected token <')) }));
results.crashed = await post('/api/system/create', null, null);

// a proxy's page for a body it would not carry
answering(() => Promise.resolve({ ok: false, status: 413, json: () => Promise.reject(new SyntaxError('Unexpected token <')) }));
results.proxied = await post('/api/submit', null, null);

// the request never left, or never came back
answering(() => Promise.reject(new TypeError('Failed to fetch')));
results.offline = await post('/api/system/create', null, null);

function fakeForm(entries) {
  return {
    forEach(cb) {
      entries.forEach(([k, v]) => cb(v, k));
    },
  };
}

let beforeMovie = asked.length;
results.changedMovie = await post(
  '/api/submit',
  fakeForm([['movie', {
    name: 'run.chimeraProject',
    size: 100,
    slice() {
      return { arrayBuffer: () => Promise.reject(new Error('NotReadableError')) };
    },
  }]]),
  null
);
results.changedMovieAsked = asked.length - beforeMovie;

let beforeAtt = asked.length;
results.changedAttachment = await post(
  '/api/submit',
  fakeForm([['attachments', {
    name: 'extra.chimeraProject',
    size: 50,
    slice() {
      return { arrayBuffer: () => Promise.reject(new Error('NotReadableError')) };
    },
  }]]),
  null
);
results.changedAttachmentAsked = asked.length - beforeAtt;

answering(() => Promise.reject(new TypeError('Failed to fetch')));
let beforeReadableOffline = asked.length;
results.readableOffline = await post(
  '/api/submit',
  fakeForm([['movie', {
    name: 'ok.bk2',
    size: 10,
    slice() {
      return { arrayBuffer: () => Promise.resolve(new ArrayBuffer(1)) };
    },
  }]]),
  null
);
results.readableOfflineAsked = asked.length - beforeReadableOffline;

let midReads = 0;
answering(() => Promise.reject(new TypeError('Failed to fetch')));
let beforeMid = asked.length;
results.changedMidUpload = await post(
  '/api/submit',
  fakeForm([['movie', {
    name: 'mid.bk2',
    size: 10,
    slice() {
      return {
        arrayBuffer: () => (++midReads === 1
          ? Promise.resolve(new ArrayBuffer(1))
          : Promise.reject(new Error('NotReadableError'))),
      };
    },
  }]]),
  null
);
results.changedMidUploadAsked = asked.length - beforeMid;

answering(() => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true }) }));
let beforeEmpty = asked.length;
results.emptyFileInput = await post(
  '/api/submit',
  fakeForm([['movie', {
    name: '',
    size: 0,
    arrayBuffer: () => Promise.reject(new Error('should not read empty input')),
  }]]),
  null
);
results.emptyFileInputAsked = asked.length - beforeEmpty;

results.asked = asked;
console.log(JSON.stringify(results));
""", encoding='utf-8')
        pr = subprocess.run([node, str(post_test)], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=30)
        ck('the posting script runs under node', pr.returncode == 0, pr.stderr[-300:])
        if pr.returncode == 0:
            pres = json.loads(pr.stdout.strip().splitlines()[-1])
            ck('a form is posted to the archivist the page was built for',
               pres['asked'][0] == ['https://forum.example/archivist/api/system/create', 'POST'],
               str(pres['asked'][:1]))
            ck('an answer that says yes is a yes',
               pres['good']['ok'] is True and pres['good']['j'].get('key') == 'nes', str(pres['good']))
            ck('a refusal carries the archivist\'s own words',
               pres['refused']['ok'] is False and pres['refused']['j'].get('error') == 'already here',
               str(pres['refused']))
            crashed = str(pres['crashed']['j'].get('error', ''))
            ck('an answer the page cannot read is a failure, with its status',
               pres['crashed']['ok'] is False and 'HTTP 500' in crashed, crashed)
            ck('and is never called unreachable: something did answer',
               'unreachable' not in crashed and 'network error' not in crashed, crashed)
            ck('and says nothing is confirmed, rather than that nothing happened',
               'confirmed' in crashed and 'reload' in crashed, crashed)
            ck('a proxy\'s error page is told the same way, by its own status',
               'HTTP 413' in str(pres['proxied']['j'].get('error', '')), str(pres['proxied']))
            ck('a request that never came back is still the network\'s failure',
               pres['offline']['ok'] is False
               and 'network error' in str(pres['offline']['j'].get('error', '')),
               str(pres['offline']))
            cm_err = str(pres['changedMovie']['j'].get('error', ''))
            ck('an unreadable movie skips fetch and names the file',
               pres['changedMovieAsked'] == 0 and pres['changedMovie']['ok'] is False
               and 'run.chimeraProject' in cm_err and 'Re-select' in cm_err
               and 'unreachable' not in cm_err and 'network error' not in cm_err
               and 'attachment' not in cm_err,
               str(pres['changedMovie']))
            ca_err = str(pres['changedAttachment']['j'].get('error', ''))
            ck('an unreadable attachment skips fetch, names the file, and mentions attachments',
               pres['changedAttachmentAsked'] == 0 and pres['changedAttachment']['ok'] is False
               and 'extra.chimeraProject' in ca_err and 'attachments' in ca_err
               and 'unreachable' not in ca_err,
               str(pres['changedAttachment']))
            ro_err = str(pres['readableOffline']['j'].get('error', ''))
            ck('a readable movie with a failed fetch still reports network error',
               pres['readableOfflineAsked'] == 1 and pres['readableOffline']['ok'] is False
               and 'network error' in ro_err,
               str(pres['readableOffline']))
            cmu_err = str(pres['changedMidUpload']['j'].get('error', ''))
            ck('a movie changed mid-upload reports the file change instead of unreachable',
               pres['changedMidUploadAsked'] == 1 and pres['changedMidUpload']['ok'] is False
               and 'mid.bk2' in cmu_err and 'unreachable' not in cmu_err,
               str(pres['changedMidUpload']))
            ck('an unselected empty file input is ignored and posts normally',
               pres['emptyFileInputAsked'] == 1 and pres['emptyFileInput']['ok'] is True,
               str(pres['emptyFileInput']))

        # ---- Wave 3: waitBuilt long-poll + fallback, and static run-video-float ----
        ck('run page renders static .run-video-anchor and .run-video-float around #run-player',
           'class="run-video-anchor"' in run_html
           and 'class="run-video-float"' in run_html
           and 'id="run-player"' in run_html)
        wb_test = td / 'test-waitbuilt.mjs'
        wb_test.write_text(r"""
global.window = {
  TAR: { api: 'https://forum.example/archivist', rel: '../', v: 'test' },
  location: { pathname: '/', href: 'https://toolassisted.run/', search: '' },
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  sessionStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  addEventListener(){},
};
global.localStorage = window.localStorage;
global.sessionStorage = window.sessionStorage;
global.document = {
  documentElement: { dataset: {}, classList: { add(){}, remove(){} } },
  head: { appendChild(){} },
  body: { appendChild(){}, classList: { add(){}, remove(){} } },
  getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
  addEventListener(){}, createElement: (tag) => ({
    tagName: tag.toUpperCase(), className: '', textContent: '', children: [],
    dataset: {}, classList: { add(){}, remove(){}, contains: () => false },
    setAttribute(){}, getAttribute: () => null, appendChild(){}, addEventListener(){}
  }),
  cookie: '',
};
global.fetch = () => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, loggedIn: false }) });

const { waitBuilt } = await import(""" + json.dumps(module_url(assets_dir, 'app.js')) + r""");

const calls1 = [];
global.fetch = (url) => {
  calls1.push(String(url));
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, live: true, serial: 42 }) });
};
const live1 = await new Promise((resolve) => waitBuilt(42, resolve));

const calls2 = [];
global.fetch = (url) => {
  calls2.push(String(url));
  if (String(url).includes('/api/build/wait')) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, live: false, busy: true }) });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ serial: 43 }) });
};
const live2 = await new Promise((resolve) => waitBuilt(43, resolve));
console.log(JSON.stringify({ live1, calls1, live2, calls2 }));
""", encoding='utf-8')
        wbr = subprocess.run([node, str(wb_test)], capture_output=True, text=True,
                             encoding='utf-8', errors='replace', timeout=30)
        ck('waitBuilt test script runs under node', wbr.returncode == 0, wbr.stderr[-300:])
        if wbr.returncode == 0:
            wbres = json.loads(wbr.stdout.strip().splitlines()[-1])
            ck('waitBuilt resolves immediately via /api/build/wait without polling buildstamp.json',
               wbres['live1'] is True
               and len(wbres['calls1']) == 1
               and '/api/build/wait?serial=42' in wbres['calls1'][0],
               str(wbres))
            ck('waitBuilt falls back cleanly to buildstamp.json when /api/build/wait reports busy',
               wbres['live2'] is True
               and any('/api/build/wait?serial=43' in u for u in wbres['calls2'])
               and any('assets/buildstamp.json' in u for u in wbres['calls2']),
               str(wbres))

        # --- Wave 3 resilience checks: storage SecurityError, non-2xx /api/me,
        # searchArchive non-poisoning, profileSlug accent folding, waitBuilt strict bool ---
        res_test = td / 'resilience_test.mjs'
        res_test.write_text(r"""
global.window = {
  TAR: { api: 'https://archivist.test', rel: '../', v: 'testv' },
  TARApp: {},
  addEventListener() {},
};
// Simulate a privacy-hardened browser where touching sessionStorage throws SecurityError.
Object.defineProperty(global, 'sessionStorage', {
  get() { throw new Error('SecurityError: storage blocked'); },
  configurable: true,
});
global.location = { pathname: '/runs/M1/', search: '', hash: '', origin: 'https://toolassisted.run', href: 'https://toolassisted.run/runs/M1/' };
global.document = {
  readyState: 'complete',
  body: { appendChild() {} },
  documentElement: { setAttribute() {}, removeAttribute() {} },
  getElementById() { return null; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  createElement(tag) { return { tagName: tag.toUpperCase(), className: '', style: {}, dataset: {}, classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } }, setAttribute() {}, addEventListener() {}, appendChild() {} }; },
  addEventListener() {},
};
// /api/me returning HTTP 500 JSON must be classified as unreachable, NOT clean logged-out.
global.fetch = () => Promise.resolve({
  ok: false,
  status: 500,
  json: () => Promise.resolve({ ok: false, error: 'internal error' }),
});

const mod = await import(""" + json.dumps(module_url(assets_dir, 'app.js')) + r""");
const me = await mod.mePromise;

// searchArchive must not cache empty results on transient 500 errors.
let searchCalls = 0;
global.fetch = () => {
  searchCalls += 1;
  if (searchCalls === 1) {
    return Promise.resolve({ ok: false, status: 500, json: () => Promise.resolve({ ok: false }) });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, items: ['Alice'] }) });
};
const s1 = await mod.searchArchive('members', 'ali');
const s2 = await mod.searchArchive('members', 'ali');

// waitBuilt must NOT treat a truthy non-boolean live value (e.g. [44, false]) as live.
const wbCalls = [];
global.fetch = (url) => {
  wbCalls.push(String(url));
  if (String(url).includes('/api/build/wait')) {
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, live: [44, false] }) });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ serial: 44 }) });
};
const wbOk = await new Promise((resolve) => mod.waitBuilt(44, resolve));

// armSortableTable sorts timestamped moment() dates chronologically (not alphabetically by day).
let sortClick = null;
const makeCell = (text) => ({ textContent: text, dataset: {}, children: [] });
const rows = [
  { cells: [makeCell('26-Dec-2026 03:37:41')] },
  { cells: [makeCell('02-Dec-2026 23:59:59')] },
  { cells: [makeCell('15-Nov-2026 10:00:00')] },
  { cells: [makeCell('26-Dec-2026 01:11:40')] },
];
const tbody = {
  rows,
  querySelectorAll() { return rows; },
  appendChild(r) {
    const idx = rows.indexOf(r);
    if (idx !== -1) rows.splice(idx, 1);
    rows.push(r);
  },
};
const thClasses = new Set();
const th = {
  dataset: {},
  classList: {
    add(...cs) { cs.forEach((c) => thClasses.add(c)); },
    remove(...cs) { cs.forEach((c) => thClasses.delete(c)); },
    contains(c) { return thClasses.has(c); },
  },
  getAttribute() { return null; },
  setAttribute() {},
  removeAttribute() {},
  addEventListener(ev, fn) { if (ev === 'click') sortClick = fn; },
};
const table = {
  dataset: {},
  tHead: { querySelectorAll() { return [th]; } },
  tBodies: [tbody],
};
mod.armSortableTable(table);
sortClick({ target: th });
const sortedAsc = rows.map((r) => r.cells[0].textContent);

console.log(JSON.stringify({
  meUnreachable: me.unreachable === true && me.loggedIn === false,
  s1Len: s1.length,
  s2Len: s2.length,
  searchCalls,
  slug: mod.profileSlug('Zoë Müller'),
  wbOk,
  wbFellBack: wbCalls.some((u) => u.includes('assets/buildstamp.json')),
  sortedAsc,
}));
""", encoding='utf-8')
        rr = subprocess.run([node, str(res_test)], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=30)
        ck('frontend resilience checks run cleanly when sessionStorage throws SecurityError',
           rr.returncode == 0, rr.stderr[-300:])
        if rr.returncode == 0:
            rres = json.loads(rr.stdout.strip().splitlines()[-1])
            ck('mePromise classifies HTTP 500 JSON as unreachable rather than logged-out',
               rres['meUnreachable'] is True, str(rres))
            ck('searchArchive does not poison cache on HTTP 500 and retries cleanly',
               rres['s1Len'] == 0 and rres['s2Len'] == 1 and rres['searchCalls'] == 2, str(rres))
            ck('profileSlug folds accented usernames matching Python generator',
               rres['slug'] == 'zoe-muller', str(rres))
            ck('waitBuilt requires strict boolean live=true before skipping buildstamp fallback',
               rres['wbOk'] is True and rres['wbFellBack'] is True, str(rres))
            ck('armSortableTable sorts timestamped moment() dates chronologically',
               rres['sortedAsc'] == [
                   '15-Nov-2026 10:00:00',
                   '02-Dec-2026 23:59:59',
                   '26-Dec-2026 01:11:40',
                   '26-Dec-2026 03:37:41',
               ], str(rres['sortedAsc']))

        # --- Auth freshness checks (#129): bfcache restore, cross-tab sync, draft safety ---
        auth_test = td / 'auth_sync_test.mjs'
        auth_test.write_text(r"""
const winHandlers = {};
const docHandlers = {};
const channels = [];
class FakeBroadcastChannel {
  constructor(name) {
    this.name = name;
    this.listeners = [];
    channels.push(this);
  }
  addEventListener(ev, fn) { if (ev === 'message') this.listeners.push(fn); }
  postMessage(data) {
    for (const ch of channels) {
      if (ch !== this && ch.name === this.name) {
        for (const fn of ch.listeners) fn({ data });
      }
    }
  }
}
const appended = [];
let reloads = 0;
let dirtyFields = [];
const storage = new Map();
global.sessionStorage = {
  getItem(k) { return storage.has(k) ? storage.get(k) : null; },
  setItem(k, v) { storage.set(k, String(v)); },
  removeItem(k) { storage.delete(k); },
};
global.window = {
  TAR: { api: 'https://archivist.test', rel: '../', v: 'testv' },
  TARApp: {},
  BroadcastChannel: FakeBroadcastChannel,
  addEventListener(ev, fn) { (winHandlers[ev] ||= []).push(fn); },
};
global.location = {
  pathname: '/runs/M1/',
  search: '',
  hash: '',
  origin: 'https://toolassisted.run',
  href: 'https://toolassisted.run/runs/M1/',
  reload() { reloads += 1; },
};
global.document = {
  hidden: false,
  readyState: 'complete',
  body: { appendChild(n) { appended.push(n); } },
  documentElement: { setAttribute() {}, removeAttribute() {} },
  getElementById() { return null; },
  querySelector() { return null; },
  querySelectorAll(sel) { return sel === 'main textarea, main input' ? dirtyFields : []; },
  createElement(tag) {
    return {
      tagName: tag.toUpperCase(),
      className: '',
      textContent: '',
      style: {},
      dataset: {},
      classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute() {},
      addEventListener() {},
      appendChild() {},
    };
  },
  addEventListener(ev, fn) { (docHandlers[ev] ||= []).push(fn); },
};

let serverAuth = { ok: true, loggedIn: false, user: null, avatar: null };
let meCalls = 0;
global.fetch = (url) => {
  if (String(url).endsWith('/api/me')) {
    meCalls += 1;
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(serverAuth) });
  }
  return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
};

const mod = await import(""" + json.dumps(module_url(assets_dir, 'app.js')) + r""");
await mod.mePromise;
await new Promise((r) => setTimeout(r, 20));

// 1) A matching broadcast from another tab must NOT re-fetch or reload.
const peer = new FakeBroadcastChannel('tar-archive');
peer.postMessage({ type: 'auth', loggedIn: false, user: '' });
await new Promise((r) => setTimeout(r, 20));
const callsAfterMatchingBroadcast = meCalls;
const reloadsAfterMatchingBroadcast = reloads;

// 2) bfcache restore (pageshow persisted=true) after login reloads cleanly when no form is dirty.
serverAuth = { ok: true, loggedIn: true, user: 'Alice', avatar: 'https://a.test/1.png' };
for (const fn of (winHandlers.pageshow || [])) fn({ persisted: true });
await new Promise((r) => setTimeout(r, 20));
const reloadsAfterPageshow = reloads;
const cachedUser = JSON.parse(storage.get('tar-me-nav') || '{}').user || '';

// 3) Cross-tab logout while a form holds unsaved input shows a refresh pill instead of wiping it.
dirtyFields = [{ type: 'textarea', value: 'unsaved reply draft', defaultValue: '', disabled: false }];
serverAuth = { ok: true, loggedIn: false, user: null, avatar: null };
peer.postMessage({ type: 'auth', loggedIn: false, user: '' });
await new Promise((r) => setTimeout(r, 20));
const reloadsAfterDirtyLogout = reloads;
const pillTexts = appended.map((n) => n.textContent || '');

console.log(JSON.stringify({
  callsAfterMatchingBroadcast,
  reloadsAfterMatchingBroadcast,
  reloadsAfterPageshow,
  cachedUser,
  reloadsAfterDirtyLogout,
  pillTexts,
}));
""", encoding='utf-8')
        ar = subprocess.run([node, str(auth_test)], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', timeout=30)
        ck('auth freshness checks run cleanly (#129)',
           ar.returncode == 0, ar.stderr[-300:])
        if ar.returncode == 0:
            ares = json.loads(ar.stdout.strip().splitlines()[-1])
            ck('matching cross-tab auth broadcast causes no extra /api/me or reload (#129)',
               ares['callsAfterMatchingBroadcast'] == 1
               and ares['reloadsAfterMatchingBroadcast'] == 0, str(ares))
            ck('bfcache pageshow after login reloads cleanly and refreshes nav cache (#129)',
               ares['reloadsAfterPageshow'] == 1 and ares['cachedUser'] == 'Alice', str(ares))
            ck('cross-tab auth change with an unsaved draft shows a refresh pill instead of reloading (#129)',
               ares['reloadsAfterDirtyLogout'] == 1
               and any('login status changed' in t.lower() for t in ares['pillTexts']), str(ares))

    print('---', len(failures), 'failures')
    sys.exit(1 if failures else 0)


if __name__ == '__main__':
    main()
