const DESKTOP_QUERY = '(min-width: 901px)';
const PORTRAIT_QUERY = '(orientation: portrait)';
const MAX_DELTA = 200;
const MAX_SIZE_MULTIPLIER = 2;
const MIN_WIDTH = 220;
const FRAME_CHROME_HEIGHT = 30;

function initRunVideoFloat() {
  const stage = document.getElementById('run-stage-player');
  const player = document.getElementById('run-player');
  const frame = player && player.querySelector('iframe');
  if (!stage || !player || !frame) return;
  if (player.dataset?.floatInit) return;
  if (player.dataset) player.dataset.floatInit = '1';
  const inlineRect = player.getBoundingClientRect();
  const playerAspect =
    inlineRect.width > 0 && inlineRect.height > 0
      ? inlineRect.width / inlineRect.height
      : 16 / 9;

  // Adopt static wrapper elements rendered by run_pages.html so #run-player
  // and its <iframe> are never moved in the DOM (avoiding a double iframe load).
  let shell = player.closest ? player.closest('.run-video-float') : null;
  let anchor = shell?.previousElementSibling?.classList.contains(
    'run-video-anchor'
  )
    ? shell.previousElementSibling
    : document.getElementById('run-video-anchor');
  const adopted = Boolean(shell && anchor);
  if (!adopted) {
    anchor = document.createElement('div');
    shell = document.createElement('div');
    shell.className = 'run-video-float';
    anchor.className = 'run-video-anchor';
  }
  const bar = document.createElement('div');
  const title = document.createElement('span');
  const close = document.createElement('button');
  const grips = [
    ['top-left', { left: true, top: true }],
    ['top-right', { right: true, top: true }],
    ['bottom-left', { left: true, bottom: true }],
    ['bottom-right', { right: true, bottom: true }],
  ];
  const defaults = { width: 0, height: 0, right: 18, bottom: 18 };
  let floating = false;
  let activated = false;
  let closed = false;
  let provider = providerFor(frame.src);
  let pointerOverPlayer = false;
  let savedGeometry = null;

  shell.style.setProperty('--run-video-aspect', playerAspect);
  bar.className = 'run-video-float-bar';
  title.className = 'run-video-float-title';
  title.textContent = 'Run encode';
  close.className = 'run-video-float-close';
  close.type = 'button';
  close.setAttribute('aria-label', 'Close floating video');
  close.textContent = '×';
  bar.append(title, close);
  if (adopted) {
    shell.insertBefore(bar, player);
  } else {
    player.parentNode.insertBefore(anchor, player);
    player.parentNode.insertBefore(shell, player);
    shell.append(bar, player);
  }
  grips.forEach(function (item) {
    const grip = document.createElement('span');
    grip.className = 'run-video-float-grip ' + item[0];
    grip.addEventListener('pointerdown', function (ev) {
      resizeStart(ev, item[1]);
    });
    shell.appendChild(grip);
  });

  function isDesktop() {
    return window.matchMedia(DESKTOP_QUERY).matches;
  }

  function isPortrait() {
    return window.matchMedia(PORTRAIT_QUERY).matches;
  }

  function isLandscapeMobile() {
    return !isDesktop() && !isPortrait();
  }

  function defaultGeometry() {
    const aside = document.querySelector('.cols > aside');
    const width = aside ? aside.getBoundingClientRect().width : 290;
    defaults.width = Math.max(MIN_WIDTH, Math.round(width));
    defaults.height =
      Math.round(defaults.width / playerAspect) + FRAME_CHROME_HEIGHT;
  }

  function resetGeometry() {
    if (!isDesktop()) {
      clearGeometry();
      return;
    }
    defaultGeometry();
    shell.style.width = defaults.width + 'px';
    shell.style.height = defaults.height + 'px';
    shell.style.left = '';
    shell.style.top = '';
    shell.style.right = defaults.right + 'px';
    shell.style.bottom = defaults.bottom + 'px';
  }

  function clearGeometry() {
    shell.style.width = '';
    shell.style.height = '';
    shell.style.left = '';
    shell.style.top = '';
    shell.style.right = '';
    shell.style.bottom = '';
  }

  function saveGeometry() {
    if (!isDesktop()) return;
    savedGeometry = {
      width: shell.style.width,
      height: shell.style.height,
      left: shell.style.left,
      top: shell.style.top,
      right: shell.style.right,
      bottom: shell.style.bottom,
    };
  }

  function applySavedGeometry() {
    if (!isDesktop()) {
      clearGeometry();
      return;
    }
    if (!savedGeometry) {
      resetGeometry();
      return;
    }
    Object.keys(savedGeometry).forEach(function (key) {
      shell.style[key] = savedGeometry[key];
    });
  }

  function pause() {
    if (!frame?.contentWindow) return;
    let targetOrigin = '';
    try {
      targetOrigin = new URL(frame.src).origin;
    } catch (_e) {
      return;
    }
    if (!targetOrigin || targetOrigin === 'null') return;
    try {
      if (provider === 'youtube') {
        frame.contentWindow.postMessage(
          JSON.stringify({ event: 'command', func: 'pauseVideo', args: [] }),
          targetOrigin
        );
      } else if (provider === 'vimeo') {
        frame.contentWindow.postMessage({ method: 'pause' }, targetOrigin);
      } else if (provider === 'dailymotion') {
        frame.contentWindow.postMessage(
          JSON.stringify({ method: 'pause' }),
          targetOrigin
        );
      }
    } catch (_e) {}
  }

  function showFloat() {
    if (!floating) {
      const rect = shell.getBoundingClientRect();
      anchor.style.height = Math.round(rect.height) + 'px';
      floating = true;
      shell.classList.add('is-floating');
      applySavedGeometry();
    }
    shell.hidden = isLandscapeMobile();
  }

  function restoreInline(preserveGeometry) {
    if (!floating) {
      shell.hidden = false;
      return;
    }
    if (preserveGeometry !== false) saveGeometry();
    floating = false;
    shell.classList.remove('is-floating');
    clearGeometry();
    anchor.style.height = '';
    shell.hidden = false;
  }

  function onPlay() {
    const wasClosed = closed;
    if (closed) {
      closed = false;
      activated = true;
      savedGeometry = null;
    }
    activated = true;
    if (!isStageVisible()) {
      showFloat();
    } else {
      restoreInline(false);
    }
  }

  function isStageVisible() {
    const target = floating ? anchor : shell;
    const rect = target.getBoundingClientRect();
    return rect.bottom > 0 && rect.top < window.innerHeight;
  }

  function providerFor(url) {
    if (/youtube(-nocookie)?\.com|youtu\.be/.test(url)) return 'youtube';
    if (/vimeo\.com/.test(url)) return 'vimeo';
    if (/dailymotion\.com/.test(url)) return 'dailymotion';
    return '';
  }

  function messageIsPlay(data) {
    if (!data) return false;
    if (typeof data === 'string') {
      try {
        data = JSON.parse(data);
      } catch (e) {
        return /playing|play/i.test(data);
      }
    }
    if (!data || typeof data !== 'object') return false;
    return (
      data.event === 'play' ||
      data.event === 'playing' ||
      data.info === 1 ||
      data.method === 'playProgress' ||
      data.playerState === 1 ||
      data.event === 'video_play'
    );
  }

  function subscribeToProviderEvents() {
    if (!frame?.contentWindow) return;
    // the encode selector may have put another platform's video in the frame
    provider = providerFor(frame.src);
    let targetOrigin = '*';
    try {
      const parsed = new URL(frame.src).origin;
      if (parsed && parsed !== 'null') targetOrigin = parsed;
    } catch (_e) {}
    try {
      if (provider === 'youtube') {
        frame.contentWindow.postMessage(
          JSON.stringify({ event: 'listening', id: 'run-player' }),
          targetOrigin
        );
      } else if (provider === 'vimeo') {
        frame.contentWindow.postMessage(
          { method: 'addEventListener', value: 'play' },
          targetOrigin
        );
      }
    } catch (_e) {}
  }

  function activateFallback() {
    if (!activated || closed) {
      activated = true;
      closed = false;
      savedGeometry = null;
    }
    if (!isStageVisible()) {
      showFloat();
    }
  }

  function maybeFloat() {
    if (!activated || closed) {
      if (!floating) {
        shell.hidden = false;
      }
      return;
    }
    if (!isStageVisible()) {
      showFloat();
    } else if (floating) {
      restoreInline(true);
    }
  }

  function resizeStart(ev, edges) {
    if (!isDesktop() || !floating) return;
    ev.preventDefault();
    ev.stopPropagation();
    const rect = shell.getBoundingClientRect();
    const startX = ev.clientX;
    const startY = ev.clientY;
    const startWidth = rect.width;
    const startHeight = rect.height;
    const startLeft = rect.left;
    const startTop = rect.top;
    function move(moveEv) {
      const dx = moveEv.clientX - startX;
      const dy = moveEv.clientY - startY;
      const widthDelta = edges.left ? -dx : edges.right ? dx : 0;
      const heightWidthDelta = (edges.top ? -dy : dy) * playerAspect;
      const delta =
        Math.abs(widthDelta) >= Math.abs(heightWidthDelta)
          ? widthDelta
          : heightWidthDelta;
      const minWidth = Math.max(MIN_WIDTH, defaults.width - MAX_DELTA);
      const maxWidth = (defaults.width + MAX_DELTA) * MAX_SIZE_MULTIPLIER;
      const width = Math.max(minWidth, Math.min(maxWidth, startWidth + delta));
      const height = Math.round(width / playerAspect) + FRAME_CHROME_HEIGHT;
      shell.style.width = Math.round(width) + 'px';
      shell.style.height = Math.round(height) + 'px';
      if (edges.left)
        shell.style.left = Math.round(startLeft + startWidth - width) + 'px';
      if (edges.top)
        shell.style.top = Math.round(startTop + startHeight - height) + 'px';
      if (edges.left || edges.top) {
        shell.style.right = '';
        shell.style.bottom = '';
      }
    }
    function stop() {
      document.documentElement.classList.remove('is-dragging');
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
      window.removeEventListener('pointercancel', stop);
      window.removeEventListener('blur', stop);
    }
    document.documentElement.classList.add('is-dragging');
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop, { once: true });
    window.addEventListener('pointercancel', stop, { once: true });
    window.addEventListener('blur', stop, { once: true });
  }

  function dragStart(ev) {
    if (!isDesktop() || !floating || ev.target === close) return;
    ev.preventDefault();
    const rect = shell.getBoundingClientRect();
    const offsetX = ev.clientX - rect.left;
    const offsetY = ev.clientY - rect.top;
    function move(moveEv) {
      const left = Math.max(
        0,
        Math.min(window.innerWidth - rect.width, moveEv.clientX - offsetX)
      );
      const top = Math.max(
        0,
        Math.min(window.innerHeight - rect.height, moveEv.clientY - offsetY)
      );
      shell.style.left = Math.round(left) + 'px';
      shell.style.top = Math.round(top) + 'px';
      shell.style.right = '';
      shell.style.bottom = '';
    }
    function stop() {
      document.documentElement.classList.remove('is-dragging');
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
      window.removeEventListener('pointercancel', stop);
      window.removeEventListener('blur', stop);
    }
    document.documentElement.classList.add('is-dragging');
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop, { once: true });
    window.addEventListener('pointercancel', stop, { once: true });
    window.addEventListener('blur', stop, { once: true });
  }

  close.addEventListener('click', function () {
    pause();
    closed = true;
    savedGeometry = null;
    restoreInline(false);
  });
  bar.addEventListener('pointerdown', dragStart);
  frame.addEventListener('load', subscribeToProviderEvents);
  subscribeToProviderEvents();
  player.addEventListener('pointerenter', function () {
    pointerOverPlayer = true;
  });
  player.addEventListener('pointerleave', function () {
    pointerOverPlayer = false;
  });
  player.addEventListener('pointerdown', activateFallback);
  window.addEventListener('blur', function () {
    if (pointerOverPlayer || document.activeElement === frame)
      activateFallback();
  });
  window.addEventListener('message', function (ev) {
    if (ev.source === frame.contentWindow && messageIsPlay(ev.data)) onPlay();
  });
  window.addEventListener('scroll', maybeFloat, { passive: true });
  window.addEventListener('resize', function () {
    if (floating) {
      shell.hidden = isLandscapeMobile();
      if (isDesktop()) {
        applySavedGeometry();
      } else {
        clearGeometry();
      }
    } else {
      shell.hidden = false;
      defaultGeometry();
    }
    if (activated && !closed) {
      maybeFloat();
    }
  });
  const portraitMql = window.matchMedia(PORTRAIT_QUERY);
  portraitMql.addEventListener('change', function () {
    if (floating) {
      shell.hidden = isLandscapeMobile();
    }
    if (activated && !closed) {
      maybeFloat();
    }
  });
  defaultGeometry();
}

export { initRunVideoFloat };
