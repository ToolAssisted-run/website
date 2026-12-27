// toolAssisted.run — the submit page (also /submit/?edit=M1234, the
// same form editing a run in place): the author picker, the movie
// inspector, the stated-metrics fields, the preview, and the archive
// (or save) itself. Moved out of app.js: these ids exist only here.
import {
  api,
  rel,
  versionQuery,
  mePromise,
  escapeHtml,
  el,
  setMark,
  waitBuilt,
  fileRowsOf,
  note,
  noteHtml,
  runPageUrl,
  post,
  postProgress,
  setLastBtn,
  armMultiPick,
  searchArchive,
  onArchiveBroadcast,
  parseJsonEl,
  fetchWithTimeout,
} from './app.js';
import { initNotesFormatting } from './notes-formatting.js';

var authorNamesPromise = null;
// the registered member names: use the inline #authordata blob shipped in
// submit.html when present, falling back to assets/authornames.json otherwise
function authorNames() {
  if (!authorNamesPromise) {
    const inline = document.getElementById('authordata');
    if (inline?.textContent?.trim()) {
      try {
        const parsed = JSON.parse(inline.textContent);
        if (Array.isArray(parsed)) {
          authorNamesPromise = Promise.resolve(parsed);
          return authorNamesPromise;
        }
      } catch (_e) {}
    }
    authorNamesPromise = fetchWithTimeout(
      `${rel}assets/authornames.json${versionQuery}`,
      {},
      10000
    )
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .catch(() => {
        authorNamesPromise = null;
        return [];
      });
  }
  return authorNamesPromise;
}
// the author chips picker: type to find a member, add the unknown as new
function initAuthorPick(pick, initial) {
  if (!pick || pick.dataset.armed) return;
  pick.dataset.armed = '1';
  var chipsBox = pick.querySelector('.authchips');
  var search = pick.querySelector('.authsearch');
  var list = pick.querySelector('.authlist');
  var field = pick.querySelector('input[name=authors]');
  var selected = (initial || []).slice();
  var KNOWN = [];
  authorNames().then(function (n) {
    KNOWN = n;
  });
  // the co-author policy link beside the picker appears with the second author
  var coauthNote =
    pick.parentNode && pick.parentNode.querySelector('.coauthnote');
  function sync() {
    field.value = selected.join(',');
    if (coauthNote) coauthNote.hidden = selected.length < 2;
    chipsBox.innerHTML = '';
    selected.forEach(function (name) {
      var c = el('span', 'authchip', name);
      var x = el('button', 'authx', '×');
      x.type = 'button';
      x.addEventListener('click', function () {
        selected = selected.filter(function (n) {
          return n !== name;
        });
        sync();
      });
      c.appendChild(x);
      chipsBox.appendChild(c);
    });
  }
  function add(name) {
    if (name && selected.indexOf(name) < 0) selected.push(name);
    search.value = '';
    list.hidden = true;
    sync();
  }
  // a restored draft sets the whole list at once
  pick.setAuthors = function (names) {
    selected = names.slice();
    sync();
  };
  // the hidden field changes without a browser event: say so for listeners
  var sync0 = sync;
  sync = function () {
    sync0();
    field.dispatchEvent(new Event('change', { bubbles: true }));
  };
  function fill() {
    var q = search.value.trim().toLowerCase();
    list.innerHTML = '';
    KNOWN.filter(function (n) {
      return n.toLowerCase().indexOf(q) >= 0 && selected.indexOf(n) < 0;
    })
      .slice(0, 8)
      .forEach(function (n) {
        var o = el('div', 'authopt', n);
        o.addEventListener('click', function () {
          add(n);
        });
        list.appendChild(o);
      });
    if (
      q &&
      !KNOWN.some(function (n) {
        return n.toLowerCase() === q;
      })
    ) {
      var o = el('div', 'authopt authnew', 'add “' + search.value.trim() + '”');
      o.addEventListener('click', function () {
        add(search.value.trim());
      });
      list.appendChild(o);
    }
    list.hidden = list.children.length === 0;
  }
  search.addEventListener('input', fill);
  search.addEventListener('focus', fill);
  // Enter picks the first match (or adds the typed name); it never submits
  // the form the picker sits in
  search.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    var first = list.querySelector('.authopt');
    if (first) first.click();
  });
  document.addEventListener('click', function (ev) {
    if (!pick.contains(ev.target)) list.hidden = true;
  });
  sync();
}

// ---- submit page ----
var submitForm = document.getElementById('submitform');
// the same page edits or moves a run: /submit/?edit=M1234 or ?move=M1234
var editRunId = null;
var moveRunId = null;
try {
  var _params = new URLSearchParams(location.search);
  var _e = _params.get('edit'),
    _m = _params.get('move');
  if (_e && /^M\d+$/.test(_e)) editRunId = _e;
  if (!editRunId && _m && /^M\d+$/.test(_m)) moveRunId = _m;
} catch (e) {}

function enterMoveMode(gameData, form) {
  var msg = document.getElementById('s-msg');
  var title = document.getElementById('s-title');
  var subtitle = document.getElementById('s-subtitle');
  var back = document.getElementById('s-editback');
  var backLink = document.getElementById('s-editback-link');
  var gamePanel = document.getElementById('p-game');
  var agreePanel = document.getElementById('p-agree');
  var submitBtn = document.getElementById('s-submit');
  title.textContent = 'Move the run to a different game';
  subtitle.textContent = 'Loading ' + moveRunId + '\u2026';
  document.getElementById('s-policy').hidden = true;
  document.getElementById('s-moverefresh').hidden = false;
  back.hidden = false;
  backLink.href = '../runs/' + moveRunId + '/';
  ['p-run', 'p-repro', 'p-score', 'p-notes'].forEach(function (id) {
    var panel = document.getElementById(id);
    panel.hidden = true;
    panel
      .querySelectorAll('input, select, textarea, button')
      .forEach(function (control) {
        control.disabled = true;
      });
  });
  document.getElementById('s-draftbar').hidden = true;
  document.getElementById('s-uncldesc').hidden = true;
  document.getElementById('p-game-title').innerHTML =
    '<span class="pnum">1</span> Game and category';
  agreePanel.dataset.step = '2';
  document.getElementById('p-agree-title').innerHTML =
    '<span class="pnum">2</span> Agreement';
  document.getElementById('p-agree-waits').textContent =
    'After you pick a different game and its category';
  var consent = form.querySelector('[name=consent]');
  var consentLabel = consent.closest('label');
  if (consentLabel) consentLabel.hidden = true;
  consent.checked = true;
  var why = form.querySelector('[name=reason]');
  document.getElementById('s-why').hidden = false;
  why.required = true;
  submitBtn.textContent = 'Move';
  submitBtn.disabled = true;

  fetch(api + '/api/run/record?run=' + encodeURIComponent(moveRunId), {
    credentials: 'include',
  })
    .then(function (response) {
      return response.json();
    })
    .then(function (record) {
      if (!record.ok) {
        subtitle.textContent = record.error || 'could not load the run';
        form.hidden = true;
        return;
      }
      if (!record.may.expert) {
        subtitle.textContent =
          'Only an expert covering ' +
          record.game.title +
          ' may move this run to a different game.';
        form.hidden = true;
        return;
      }
      var run = record.run;
      subtitle.textContent =
        moveRunId +
        ' \u00b7 ' +
        record.game.title +
        ' \u00b7 by ' +
        run.authors
          .map(function (author) {
            return author.user;
          })
          .join(', ') +
        ' \u00b7 expert mode';

      var gameTitles = gameData.games;
      var gameKeys = Object.keys(gameTitles);
      var gameField = document.getElementById('s-game');
      var gameSearch = document.getElementById('s-gamesearch');
      var gameList = document.getElementById('s-gamelist');
      var goal = document.getElementById('s-goal');
      var sub = document.getElementById('s-sub');
      var subWrap = document.getElementById('s-subwrap');
      var createCategory = document.getElementById('s-createcat');
      var goalCache = {};

      function destinationReady() {
        return (
          !!gameField.value &&
          gameField.value !== record.game.key &&
          !!goal.value &&
          (subWrap.hidden || !!sub.value)
        );
      }
      function paint() {
        var ready = destinationReady();
        gamePanel.classList.toggle('done', ready);
        agreePanel.classList.toggle('folded', !ready);
        agreePanel.classList.toggle(
          'done',
          ready && why.value.trim().length >= 2
        );
        submitBtn.disabled = !(ready && why.value.trim().length >= 2);
      }
      function fillGoals(items) {
        goal.innerHTML = '';
        (items || []).forEach(function (item) {
          var option = document.createElement('option');
          option.value = item.key;
          option.textContent = item.label;
          goal.appendChild(option);
        });
        var uncl = document.createElement('option');
        uncl.value = 'unclassified';
        uncl.textContent = 'Unclassified (no goal; ranked by likes)';
        goal.appendChild(uncl);
        paintCategory();
      }
      function paintCategory() {
        var picked = (goalCache[gameField.value] || []).filter(function (item) {
          return item.key === goal.value;
        })[0];
        var subs = (picked && picked.subcategories) || [];
        sub.innerHTML = '';
        subs.forEach(function (item) {
          var option = document.createElement('option');
          option.value = item.key;
          option.textContent = item.label;
          sub.appendChild(option);
        });
        subWrap.hidden = !subs.length;
        sub.disabled = !subs.length;
        paint();
      }
      function loadGoals() {
        createCategory.href =
          '../create-category/?game=' + encodeURIComponent(gameField.value);
        createCategory.removeAttribute('aria-disabled');
        var key = gameField.value;
        goal.innerHTML = '';
        subWrap.hidden = true;
        fetchWithTimeout(
          `${api}/api/categories?game=${encodeURIComponent(key)}`,
          {},
          8000
        )
          .then((response) => {
            if (response.ok) return response.json();
            return Promise.reject(new Error(`HTTP ${response.status}`));
          })
          .catch(() =>
            fetchWithTimeout(
              `${gameData.raw}/games/${key}/categories.json`,
              {},
              8000
            ).then((raw) => (raw.ok ? raw.json() : null))
          )
          .then(function (categories) {
            if (!categories || gameField.value !== key) return;
            var items = [];
            (categories.dimensions || []).forEach(function (dimension) {
              (dimension.options || []).forEach(function (option) {
                items.push({
                  key: option.key,
                  label: option.label,
                  subcategories: option.subcategories || [],
                });
              });
            });
            goalCache[key] = items;
            fillGoals(items);
          })
          .catch(function () {
            note(msg, 'Could not load that game\u2019s categories.', false);
          });
      }
      function pickGame(key) {
        gameField.value = key;
        gameSearch.value = gameTitles[key];
        gameList.hidden = true;
        loadGoals();
      }
      function fillGameList() {
        var query = gameSearch.value.trim().toLowerCase();
        gameList.innerHTML = '';
        gameKeys
          .filter(function (key) {
            return (
              key !== record.game.key &&
              query &&
              (gameTitles[key].toLowerCase().indexOf(query) >= 0 ||
                key.indexOf(query) >= 0)
            );
          })
          .slice(0, 12)
          .forEach(function (key) {
            var row = el('div', 'authopt', gameTitles[key]);
            row.addEventListener('mousedown', function (event) {
              event.preventDefault();
              pickGame(key);
            });
            gameList.appendChild(row);
          });
        gameList.hidden = false;
      }
      gameSearch.addEventListener('input', function () {
        gameField.value = '';
        fillGameList();
        paint();
      });
      gameSearch.addEventListener('focus', fillGameList);
      gameSearch.addEventListener('blur', function () {
        setTimeout(function () {
          gameList.hidden = true;
        }, 150);
      });
      goal.addEventListener('change', paintCategory);
      sub.addEventListener('change', paint);
      why.addEventListener('input', paint);
      fillGoals([]);

      form.addEventListener('submit', function (event) {
        event.preventDefault();
        if (submitBtn.disabled) return;
        var fd = new FormData();
        fd.append('run', moveRunId);
        fd.append('game', gameField.value);
        fd.append('goal', goal.value);
        if (!subWrap.hidden) fd.append('sub', sub.value);
        fd.append('reason', why.value.trim());
        post('/api/run/move', fd, submitBtn).then(function (result) {
          if (!result.ok || !result.j.ok) {
            note(msg, result.j.error || 'something went wrong', false);
            return;
          }
          setMark(submitBtn, 'spin', 'Moved. Publishing to the site\u2026');
          waitBuilt(result.j.serial, function () {
            form.hidden = true;
            location.href = runPageUrl(moveRunId);
          });
        });
      });
      form.hidden = false;
      paint();
    })
    .catch(function () {
      subtitle.textContent = 'could not reach the archivist';
      form.hidden = true;
    });
}

if (submitForm) {
  var gameData = parseJsonEl('gamedata', { games: {}, raw: '' });
  var gameTitles = gameData.games || {};
  mePromise.then(function (d) {
    var msg = document.getElementById('s-msg');
    if (d.unreachable) {
      let offlineMsg =
        'The archivist is not reachable right now; try again later.';
      try {
        const savedRaw = localStorage.getItem('tar-submit-draft');
        if (savedRaw) {
          offlineMsg +=
            ' Your saved submission draft is still kept safely in this browser.';
        }
      } catch (_e) {}
      note(msg, offlineMsg, false);
      return;
    }
    if (!d.loggedIn) {
      document.getElementById('s-login').hidden = false;
      return;
    }
    if (moveRunId) {
      enterMoveMode(gameData, submitForm);
      return;
    }
    submitForm.hidden = false;
    initNotesFormatting();
    // half-written submissions are easy to lose to a stray click: once
    // anything in the form changes, leaving asks the standard are-you-sure
    var submitFormDirty = false;
    // Avoid warning when the first step has no meaningful edits.
    function noteMeaningfulFormChange(ev) {
      var t = ev && ev.target;
      if (ev && ev.isTrusted === false) return;
      if (!t) {
        submitFormDirty = true;
        return;
      }
      if (t.id === 's-gamesearch' || (t.closest && t.closest('#s-uncldesc'))) {
        if (!(t.value || '').trim()) return;
      }
      submitFormDirty = true;
    }
    submitForm.addEventListener('input', noteMeaningfulFormChange);
    submitForm.addEventListener('change', noteMeaningfulFormChange);
    window.addEventListener('beforeunload', function (ev) {
      if (!submitFormDirty) return;
      ev.preventDefault();
      ev.returnValue = '';
    });
    // the movie file is optional; without one the run is video-only

    var movieWrap = document.getElementById('s-moviewrap');
    var movieLabel = document.getElementById('s-movielabel');
    var timeWrap = document.getElementById('s-timewrap');
    // the stated time is four number boxes (h m s ms): a format mistake is
    // impossible, and the canonical [h:]mm:ss.mmm value is composed here
    var timeSegments = ['t-h', 't-m', 't-s', 't-ms'].map(function (id) {
      return document.getElementById(id);
    });
    var timeField = document.getElementById('s-time');
    // a restored draft hands back seconds through the hidden field; the
    // segments have to show them, or composeTime wipes the value
    timeField.fill = function (v) {
      var m = /^(?:(\d+):)?(\d+):(\d+)(?:\.(\d+))?$/.exec(
        String(v || '').trim()
      );
      if (!m) return;
      var sec =
        +(m[1] || 0) * 3600 +
        +m[2] * 60 +
        +m[3] +
        (+(m[4] || '').padEnd(3, '0') / 1000 || 0);
      setTime(sec);
    };
    // A time reaches the picker in whole milliseconds, because that is all
    // the picker can say: the record's own duration, an import from the
    // movie, an import from the encode, a restored draft. Rounding the
    // total (rather than the fraction on its own) keeps a value like
    // 12.9996 s out of an impossible ".1000" the archivist would reject.
    function setTime(sec) {
      var ms = Math.round(sec * 1000);
      byIdS('t-h').value = Math.floor(ms / 3600000) || '';
      byIdS('t-m').value = Math.floor(ms / 60000) % 60;
      byIdS('t-s').value = Math.floor(ms / 1000) % 60;
      byIdS('t-ms').value = String(ms % 1000).padStart(3, '0');
      msUserEdited = false;
      hideMsPopup();
    }
    function pad2(n) {
      return (n < 10 ? '0' : '') + n;
    }
    function composeTime() {
      if (!timeField) return;
      var v = timeSegments.map(function (seg) {
        if (!seg || seg.value === '') return 0;
        var n = parseInt(seg.value, 10) || 0;
        var max = parseInt(
          seg.getAttribute('max') || seg.dataset.max || '999',
          10
        );
        n = Math.max(0, Math.min(max, n));
        if (seg.id === 't-ms') {
          if (n > max || n < 0)
            seg.value = String(Math.max(0, Math.min(max, n))).padStart(3, '0');
        } else {
          if (String(n) !== seg.value) seg.value = n;
        }
        return n;
      });
      var h = v[0],
        m = v[1],
        s = v[2],
        ms = v[3];
      var body = pad2(m) + ':' + pad2(s) + '.' + ('00' + ms).slice(-3);
      timeField.value =
        h + m + s + ms === 0 ? '' : (h > 0 ? h + ':' : '') + body;
      if (msPop && !msPop.hidden && msActiveLead && msActiveTrail) {
        msOptLead.textContent = formatTimeOpt(msActiveLead);
        msOptTrail.textContent = formatTimeOpt(msActiveTrail);
      }
    }
    function markTimeManual() {
      var sel = document.getElementById('s-timeimport');
      var warn = document.getElementById('s-enc-timewarn');
      if (warn) warn.hidden = true;
      if (sel) {
        var hasAny = timeSegments.some(function (s) {
          return s && s.value.trim() !== '';
        });
        sel.value = hasAny ? 'manual' : '';
      }
    }
    timeSegments.forEach(function (seg) {
      if (seg)
        seg.addEventListener('input', function () {
          markTimeManual();
          composeTime();
        });
    });

    var tMsInput = byIdS('t-ms');
    var msPop = document.getElementById('ms-confirm-pop');
    var msOptLead = document.getElementById('ms-opt-lead');
    var msOptTrail = document.getElementById('ms-opt-trail');
    var msUserEdited = false;
    var msActiveLead = '';
    var msActiveTrail = '';

    function formatTimeOpt(msStr) {
      var h = parseInt(byIdS('t-h') ? byIdS('t-h').value : 0, 10) || 0;
      var m = parseInt(byIdS('t-m') ? byIdS('t-m').value : 0, 10) || 0;
      var s = parseInt(byIdS('t-s') ? byIdS('t-s').value : 0, 10) || 0;
      var str = pad2(m) + 'm ' + pad2(s) + 's ' + msStr + 'ms';
      if (h > 0) str = (h < 10 ? '0' + h : h) + 'h ' + str;
      return str;
    }

    function showMsPopup(raw) {
      if (!msPop || !msOptLead || !msOptTrail) return;
      var r = String(raw || '').trim();
      if (!/^\d{1,2}$/.test(r)) return;
      msActiveLead = r.padStart(3, '0');
      msActiveTrail = r.padEnd(3, '0');
      if (msActiveLead === msActiveTrail) {
        hideMsPopup();
        return;
      }
      msOptLead.textContent = formatTimeOpt(msActiveLead);
      msOptTrail.textContent = formatTimeOpt(msActiveTrail);
      msPop.hidden = false;
    }

    function hideMsPopup() {
      if (msPop) msPop.hidden = true;
    }

    if (tMsInput) {
      tMsInput.addEventListener('input', function () {
        msUserEdited = true;
        var raw = tMsInput.value.trim();
        if (!/^\d{1,2}$/.test(raw) || raw === '0' || raw === '00') {
          hideMsPopup();
          return;
        }
        showMsPopup(raw);
      });

      tMsInput.addEventListener('blur', function () {
        if (!msUserEdited) return;
        var raw = tMsInput.value.trim();
        if (/^\d{1,2}$/.test(raw)) {
          var lead = raw.padStart(3, '0');
          var trail = raw.padEnd(3, '0');
          if (lead !== trail) {
            tMsInput.value = lead;
            markTimeManual();
            composeTime();
            showMsPopup(raw);
          } else {
            tMsInput.value = '000';
            markTimeManual();
            composeTime();
            hideMsPopup();
          }
        }
        msUserEdited = false;
      });
    }

    if (msOptLead) {
      msOptLead.addEventListener('mousedown', function (e) {
        e.preventDefault();
      });
      msOptLead.addEventListener('click', function (e) {
        e.stopPropagation();
        if (tMsInput && msActiveLead) {
          tMsInput.value = msActiveLead;
          markTimeManual();
          composeTime();
        }
        msUserEdited = false;
        hideMsPopup();
      });
    }

    if (msOptTrail) {
      msOptTrail.addEventListener('mousedown', function (e) {
        e.preventDefault();
      });
      msOptTrail.addEventListener('click', function (e) {
        e.stopPropagation();
        if (tMsInput && msActiveTrail) {
          tMsInput.value = msActiveTrail;
          markTimeManual();
          composeTime();
        }
        msUserEdited = false;
        hideMsPopup();
      });
    }

    document.addEventListener('click', function (e) {
      if (!msPop || msPop.hidden) return;
      if (msPop.contains(e.target) || e.target === tMsInput) return;
      hideMsPopup();
    });

    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && msPop && !msPop.hidden) {
        hideMsPopup();
      }
    });
    var gameSelect = document.getElementById('s-game'),
      goalSelect = document.getElementById('s-goal');
    // the category's stated metrics: fields appear on category pick, in
    // the dashed box; every value is the author's to state, time included
    var metricFields = document.getElementById('s-mfields');
    var curMetrics = null; // null = classic (real time, lower is better)
    function wantsTime() {
      if (goalSelect.value === 'unclassified') return true;
      return (
        !curMetrics ||
        curMetrics.some(function (m) {
          return m.key === 'time';
        })
      );
    }
    function statedDefs() {
      if (goalSelect.value === 'unclassified') return [];
      return (curMetrics || []).filter(function (m) {
        return m.key !== 'time';
      });
    }
    function secsOf(v) {
      return v === '' ? 0 : parseFloat(v) || 0;
    }
    function buildMetricFields() {
      metricFields.innerHTML = '';
      statedDefs().forEach(function (m) {
        var lab = document.createElement('label');
        lab.textContent =
          m.label +
          (m.unit ? ' (' + m.unit + ')' : '') +
          ' · ' +
          (m.better === 'higher' ? 'higher' : 'lower') +
          ' is better';
        metricFields.appendChild(lab);
        var hiddenField = document.createElement('input');
        hiddenField.type = 'hidden';
        hiddenField.name = 'metric_' + m.key;
        if (m.type === 'time') {
          // segmented h/m/s/ms, composed into seconds
          var wrap = document.createElement('div');
          wrap.className = 'timepick';
          var segs = [
            ['h', 999],
            ['m', 59],
            ['s', 59],
            ['ms', 999],
          ].map(function (segSpec) {
            var span = document.createElement('span');
            span.className = 'tseg';
            var inp = document.createElement('input');
            inp.type = 'number';
            inp.inputMode = 'numeric';
            inp.min = 0;
            inp.max = segSpec[1];
            inp.placeholder = segSpec[0] === 'h' ? '0' : '00';
            var segLabel = document.createElement('label');
            segLabel.textContent = segSpec[0];
            span.appendChild(inp);
            span.appendChild(segLabel);
            wrap.appendChild(span);
            return inp;
          });
          function compose() {
            var v = segs.map(function (seg) {
              return Math.max(0, parseInt(seg.value, 10) || 0);
            });
            hiddenField.value = String(
              v[0] * 3600 + v[1] * 60 + v[2] + v[3] / 1000
            );
          }
          segs.forEach(function (seg) {
            seg.addEventListener('input', compose);
          });
          segs[2].required = true;
          compose();
          // the record (edit mode) or a draft sets the value in seconds; the
          // segments have to show it, or the empty seconds box blocks Save
          hiddenField.fill = function (secs) {
            var t = Math.max(0, parseFloat(secs) || 0);
            var h = Math.floor(t / 3600),
              mnt = Math.floor((t % 3600) / 60),
              sec = Math.floor(t % 60);
            var ms = Math.round((t - Math.floor(t)) * 1000);
            segs[0].value = h || '';
            segs[1].value = mnt;
            segs[2].value = sec;
            segs[3].value =
              typeof ms === 'number' && !isNaN(ms)
                ? String(ms).padStart(3, '0')
                : '';
            compose();
          };
          hiddenField.blank = function () {
            return !segs.some(function (seg) {
              return seg.value.trim() !== '';
            });
          };
          // a time metric can take the game's own timer, when the movie
          // carries one (a game core's, through Chimera's GameTimeMs);
          // never automatic
          var timeRow = document.createElement('div');
          timeRow.className = 'timerow';
          var igtBtn = document.createElement('button');
          igtBtn.type = 'button';
          igtBtn.className = 'btn quiet mfromigt';
          igtBtn.disabled = true;
          igtBtn.textContent = 'From movie';
          igtBtn.addEventListener('click', function () {
            if (!(movieInfo && movieInfo.parsed && movieInfo.igt != null))
              return;
            hiddenField.fill(movieInfo.igt);
            paintPanels();
          });
          timeRow.appendChild(wrap);
          timeRow.appendChild(igtBtn);
          metricFields.appendChild(timeRow);
        } else {
          var numberInput = document.createElement('input');
          numberInput.type = 'number';
          numberInput.min = 0;
          numberInput.step = 'any';
          numberInput.required = true;
          numberInput.inputMode = 'decimal';
          numberInput.addEventListener('input', function () {
            hiddenField.value = String(secsOf(numberInput.value));
          });
          hiddenField.fill = function (v) {
            numberInput.value = v;
            hiddenField.value = String(secsOf(numberInput.value));
          };
          hiddenField.blank = function () {
            return numberInput.value.trim() === '';
          };
          // a numeric metric can take the movie's frame or step count (for
          // categories that rank by frames, steps, ticks); never automatic
          var numberRow = document.createElement('div');
          numberRow.className = 'timerow';
          var fromBtn = document.createElement('button');
          fromBtn.type = 'button';
          fromBtn.className = 'btn quiet mfrom';
          fromBtn.disabled = true;
          fromBtn.textContent = 'From movie';
          fromBtn.addEventListener('click', function () {
            if (!(movieInfo && movieInfo.parsed && movieInfo.frames)) return;
            numberInput.value = movieInfo.frames;
            numberInput.dispatchEvent(new Event('input'));
            paintPanels();
          });
          numberRow.appendChild(numberInput);
          numberRow.appendChild(fromBtn);
          metricFields.appendChild(numberRow);
        }
        metricFields.appendChild(hiddenField);
      });
      paintTimeImport();
    }
    // what the archivist read from the picked movie (see /api/movie/inspect):
    // null until a file is picked; parsed=false for a known format it
    // cannot read, in which case the time is stated by hand. movieChecking is
    // true while the inspect upload is in flight so Step 3 never flashes red.
    var movieInfo = null;
    var movieChecking = false;
    var movieReq = 0;
    var movieInput = movieWrap.querySelector('[name=movie]');
    var movieNote = document.getElementById('s-movienote');
    var movieMark = document.getElementById('s-moviemark');
    function setMovieMark(state, title) {
      if (!movieMark) return;
      movieMark.className = 'bmark' + (state ? ' ' + state : '');
      movieMark.title = title || '';
    }
    movieInput.addEventListener('change', function () {
      var file = movieInput.files && movieInput.files[0];
      var req = ++movieReq;
      movieInfo = null;
      autoFrom = null;
      if (!file) {
        movieChecking = false;
        movieNote.hidden = true;
        setMovieMark('', '');
        paintKind();
        paintPanels();
        return;
      }
      movieChecking = true;
      movieNote.hidden = false;
      movieNote.className = 'rules fullw';
      movieNote.textContent = 'reading ' + file.name + '…';
      setMovieMark('spin', 'reading the movie…');
      paintPanels();
      var fd = new FormData();
      fd.append('movie', file);
      fd.append('game', gameSelect.value);
      fetch(api + '/api/movie/inspect', {
        method: 'POST',
        body: fd,
        credentials: 'include',
      })
        .then(function (r) {
          return r.json();
        })
        .then(function (j) {
          if (req !== movieReq) return;
          movieChecking = false;
          if (!j.ok) {
            movieInfo = { error: j.error || 'not a movie file' };
            movieNote.textContent = '✗ ' + movieInfo.error;
            movieNote.className = 'rules fullw enc-bad';
            setMovieMark('bad', movieInfo.error);
          } else {
            movieInfo = j;
            movieInfo._file = file;
            movieInfo._at = Date.now();
            autoFrom = j.parsed && j.format === 'chimeraproject' ? j : null;
            // an unreadable or unknown file is a warning, never a stop: the
            // archive keeps the file as it is and the author states the values
            if (j.parsed) {
              movieNote.className = 'rules fullw';
              movieNote.textContent =
                '✓ .' +
                j.format +
                ': ' +
                (j.frames || 0).toLocaleString() +
                ' frames' +
                (j.seconds ? ', ' + secClock(j.seconds) : '') +
                (j.rerecords
                  ? ', ' + j.rerecords.toLocaleString() + ' rerecords'
                  : '') +
                (j.igt != null ? ', in-game time ' + secClock(j.igt) : '');
              setMovieMark(
                'ok',
                'movie read: ' + (j.frames || 0).toLocaleString() + ' frames'
              );
            } else {
              var why = j.known
                ? '.' +
                  j.format +
                  ' is a known format the archive could not read' +
                  (j.error ? ' (' + j.error + ')' : '')
                : '.' + j.format + ' is not a format the archive can read';
              movieNote.className = 'rules fullw notewarn';
              movieNote.textContent =
                '! ' +
                why +
                '. You can continue: the file is archived exactly as it is, ' +
                'but nothing could be parsed, so nothing is importable from the movie.';
              setMovieMark('warn', why);
            }
          }
          paintKind();
          var filled = autoFill();
          if (filled.length) {
            movieNote.textContent +=
              '. Filled in from the project: ' + filled.join(', ') + '.';
            // what was filled belongs in the draft like anything typed
            submitForm.dispatchEvent(new Event('change'));
          }
          paintPanels();
        })
        .catch(function () {
          if (req !== movieReq) return;
          movieChecking = false;
          movieInfo = {
            error: 'could not reach the archivist to read the movie',
          };
          movieNote.textContent = '✗ ' + movieInfo.error;
          movieNote.className = 'rules fullw enc-bad';
          setMovieMark('bad', movieInfo.error);
          paintKind();
          paintPanels();
        });
    });
    function secClock(sec) {
      var h = Math.floor(sec / 3600),
        m = Math.floor(sec / 60) % 60,
        s2 = Math.floor(sec) % 60,
        ms = Math.round((sec % 1) * 1000);
      var body =
        String(m).padStart(2, '0') +
        ':' +
        String(s2).padStart(2, '0') +
        '.' +
        String(ms).padStart(3, '0');
      return h ? h + ':' + body : body;
    }

    // ---- Supplementary files (attachments): staged list, add, delete, replace ----
    var ATTACH_TEXT_EXTS = new Set([
      'ahk',
      'asm',
      'ass',
      'avs',
      'bat',
      'bpt',
      'c',
      'cfg',
      'cht',
      'clt',
      'conf',
      'cpp',
      'cs',
      'csv',
      'dbg',
      'diff',
      'gdb',
      'h',
      'htm',
      'html',
      'ini',
      'java',
      'js',
      'json',
      'lay',
      'log',
      'lst',
      'lua',
      'map',
      'md',
      'nl',
      'patch',
      'pat',
      'pl',
      'properties',
      'ps1',
      'py',
      'rb',
      'sh',
      'srt',
      'ssa',
      'sym',
      'sync',
      'tcl',
      'toml',
      'ts',
      'txt',
      'uae',
      'vbs',
      'watch',
      'wch',
      'xml',
      'yaml',
      'yml',
      'ytt',
    ]);
    var ATTACH_MOVIE_EXTS = new Set([
      '3ct',
      'bk2',
      'bkm',
      'chimeraproject',
      'ctas',
      'ctm',
      'dft',
      'dof',
      'dsm',
      'dtm',
      'fbm',
      'fcm',
      'fm2',
      'fm3',
      'fmv',
      'gbmv',
      'gmtas',
      'gmv',
      'gzm',
      'hltas',
      'htas',
      'inputs',
      'itf',
      'jrsr',
      'kbm',
      'llm',
      'lmp',
      'lsmv',
      'ltm',
      'm64',
      'mar',
      'mc2',
      'mcm',
      'mctas',
      'mmv',
      'nmv',
      'omr',
      'otts',
      'p2m2',
      'p2tas',
      'pjm',
      'pxm',
      'qtas',
      'rec',
      'replay',
      'ronr',
      'smv',
      'srctas',
      'tas',
      'tasproj',
      'vbm',
      'vmv',
      'wbm',
      'wtf',
      'ymv',
      'zmv',
    ]);
    // Save files and memory cards (what emulators write for a save a run
    // starts from), and the .zip that may hold them. The archive's
    // validate.py is the authority; the service reads its list from there.
    var ATTACH_SAVE_EXTS = new Set([
      'dsv',
      'eep',
      'fla',
      'gci',
      'mc',
      'mcd',
      'mcr',
      'ps2',
      'raw',
      'sav',
      'sra',
      'srm',
    ]);
    var ATTACH_SAVE_ARCHIVE_EXTS = new Set(['zip']);
    // one save file: a larger PS2 card is 17,301,504 bytes, a GameCube card 16 MiB
    var SAVE_MAX_EACH = 32 * 1024 * 1024;
    // all the save files of one run
    var SAVE_MAX_TOTAL = 64 * 1024 * 1024;
    function isSaveExt(e) {
      return ATTACH_SAVE_EXTS.has(e) || ATTACH_SAVE_ARCHIVE_EXTS.has(e);
    }
    function extOf(fn) {
      var p = (fn || '').split('.');
      return p.length > 1 ? p.pop().toLowerCase() : '';
    }
    // the archivist refuses a longer name: it is kept as given, under a
    // path the archive decides, and Windows cannot copy a path over 260
    var ATTACH_NAME_MAX = 80;
    function attachNameTooLong(fn) {
      return (
        fn.slice(0, 40) +
        '\u2026 has a name of ' +
        fn.length +
        ' characters and ' +
        ATTACH_NAME_MAX +
        ' is the most a name may be: give the file a shorter name'
      );
    }
    function isAttachExt(fn) {
      var e = extOf(fn);
      return (
        ATTACH_TEXT_EXTS.has(e) || ATTACH_MOVIE_EXTS.has(e) || isSaveExt(e)
      );
    }
    // why this one file is too big for its kind, or ''
    function attachSizeProblem(file) {
      var e = extOf(file.name);
      if (ATTACH_MOVIE_EXTS.has(e)) {
        return file.size > 95 * 1024 * 1024 ? file.name + ' exceeds 95 MB' : '';
      }
      if (isSaveExt(e)) {
        if (file.size > SAVE_MAX_EACH) return file.name + ' exceeds 32 MiB';
        return '';
      }
      return file.size > 128 * 1024 ? file.name + ' exceeds 128 KB' : '';
    }
    function fmtFileSize(bytes) {
      if (!bytes && bytes !== 0) return '';
      if (bytes < 1024) return bytes + ' B';
      if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
      return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
    }

    var stagedAttachments = []; // newly added File objects
    var existingAttachments = []; // { name, file, role }
    var deletedAttachments = new Set(); // set of filenames marked for deletion
    var replacedAttachments = new Map(); // existingName -> File object
    var replaceTargetName = null;

    var attWidget = document.getElementById('s-att-widget');
    var attList = document.getElementById('s-att-list');
    var attInput = document.getElementById('s-att-input');
    var attReplaceInput = document.getElementById('s-att-replace-input');
    var attAddBtn = document.getElementById('s-att-add-btn');
    var attHint = document.getElementById('s-att-hint');
    var attMsg = document.getElementById('s-att-msg');

    if (attAddBtn) {
      attAddBtn.addEventListener('click', function () {
        if (attInput) {
          attInput.value = '';
          attInput.click();
        }
      });
    }

    function setAttError(errText) {
      if (!attMsg) return;
      if (!errText) {
        attMsg.hidden = true;
        attMsg.textContent = '';
        return;
      }
      attMsg.hidden = false;
      attMsg.className = 'rules fullw enc-bad att-msg';
      attMsg.textContent = '✗ ' + errText;
    }

    function renderAttachments() {
      if (!attList) return;
      attList.innerHTML = '';
      var canEdit = !editRunId || (editMay && editMay.author);

      existingAttachments.forEach(function (att) {
        var row = document.createElement('div');
        var isDeleted = deletedAttachments.has(att.name);
        var repFile = replacedAttachments.get(att.name);
        row.className = 'att-row' + (isDeleted ? ' deleted' : '');

        var left = document.createElement('div');
        left.className = 'att-row-left';

        var nameSpan = document.createElement('span');
        nameSpan.className = 'att-name';
        nameSpan.textContent = att.name;
        nameSpan.title = att.name;
        left.appendChild(nameSpan);

        var badge = document.createElement('span');
        badge.className = 'att-badge att-badge-existing';
        badge.textContent = att.role || 'supplementary';
        left.appendChild(badge);

        if (isDeleted) {
          var delBadge = document.createElement('span');
          delBadge.className = 'att-badge';
          delBadge.style.color = '#DC2626';
          delBadge.style.borderColor = '#DC2626';
          delBadge.textContent = repFile
            ? 'will be replaced'
            : 'will be deleted';
          left.appendChild(delBadge);
        }
        row.appendChild(left);

        if (canEdit) {
          var actions = document.createElement('div');
          actions.className = 'att-row-actions';
          if (isDeleted) {
            var undoBtn = document.createElement('button');
            undoBtn.type = 'button';
            undoBtn.className = 'att-btn att-undo';
            undoBtn.textContent = 'Undo';
            undoBtn.addEventListener('click', function () {
              deletedAttachments.delete(att.name);
              replacedAttachments.delete(att.name);
              setAttError(null);
              renderAttachments();
            });
            actions.appendChild(undoBtn);
          } else {
            var repBtn = document.createElement('button');
            repBtn.type = 'button';
            repBtn.className = 'att-btn att-rep';
            repBtn.textContent = 'Replace';
            repBtn.addEventListener('click', function () {
              replaceTargetName = att.name;
              if (attReplaceInput) {
                attReplaceInput.value = '';
                attReplaceInput.click();
              }
            });
            actions.appendChild(repBtn);

            var delBtn = document.createElement('button');
            delBtn.type = 'button';
            delBtn.className = 'att-btn att-del';
            delBtn.textContent = 'Delete';
            delBtn.addEventListener('click', function () {
              deletedAttachments.add(att.name);
              replacedAttachments.delete(att.name);
              setAttError(null);
              renderAttachments();
            });
            actions.appendChild(delBtn);
          }
          row.appendChild(actions);
        }
        attList.appendChild(row);

        if (repFile) {
          var repRow = document.createElement('div');
          repRow.className = 'att-row';

          var repLeft = document.createElement('div');
          repLeft.className = 'att-row-left';

          var repNameSpan = document.createElement('span');
          repNameSpan.className = 'att-name';
          repNameSpan.textContent = repFile.name;
          repNameSpan.title = repFile.name;
          repLeft.appendChild(repNameSpan);

          var repSizeSpan = document.createElement('span');
          repSizeSpan.className = 'att-size';
          repSizeSpan.textContent = fmtFileSize(repFile.size);
          repLeft.appendChild(repSizeSpan);

          var repBadge = document.createElement('span');
          repBadge.className = 'att-badge att-badge-replaced';
          repBadge.textContent =
            repFile.name === att.name
              ? 'replaces existing file'
              : 'replaces ' + att.name;
          repLeft.appendChild(repBadge);

          repRow.appendChild(repLeft);

          if (canEdit) {
            var repActions = document.createElement('div');
            repActions.className = 'att-row-actions';

            var rmRepBtn = document.createElement('button');
            rmRepBtn.type = 'button';
            rmRepBtn.className = 'authx att-del';
            rmRepBtn.title = 'Cancel replacement of ' + att.name;
            rmRepBtn.textContent = '×';
            rmRepBtn.addEventListener('click', function () {
              replacedAttachments.delete(att.name);
              deletedAttachments.delete(att.name);
              setAttError(null);
              renderAttachments();
            });
            repActions.appendChild(rmRepBtn);
            repRow.appendChild(repActions);
          }
          attList.appendChild(repRow);
        }
      });

      stagedAttachments.forEach(function (file, idx) {
        var row = document.createElement('div');
        row.className = 'att-row';

        var left = document.createElement('div');
        left.className = 'att-row-left';

        var nameSpan = document.createElement('span');
        nameSpan.className = 'att-name';
        nameSpan.textContent = file.name;
        nameSpan.title = file.name;
        left.appendChild(nameSpan);

        var sizeSpan = document.createElement('span');
        sizeSpan.className = 'att-size';
        sizeSpan.textContent = fmtFileSize(file.size);
        left.appendChild(sizeSpan);

        var badge = document.createElement('span');
        badge.className = 'att-badge att-badge-new';
        badge.textContent = 'new';
        left.appendChild(badge);

        row.appendChild(left);

        if (canEdit) {
          var actions = document.createElement('div');
          actions.className = 'att-row-actions';

          var rmBtn = document.createElement('button');
          rmBtn.type = 'button';
          rmBtn.className = 'authx att-del';
          rmBtn.title = 'Remove ' + file.name;
          rmBtn.textContent = '×';
          rmBtn.addEventListener('click', function () {
            stagedAttachments.splice(idx, 1);
            setAttError(null);
            renderAttachments();
          });
          actions.appendChild(rmBtn);
          row.appendChild(actions);
        }
        attList.appendChild(row);
      });

      if (editRunId && editMay && !editMay.author) {
        if (attAddBtn) attAddBtn.hidden = true;
        if (attHint)
          attHint.textContent =
            'Supplementary files are editable by authors only.';
      }
    }

    function stageFiles(fileList) {
      if (!fileList || !fileList.length) return;
      var errs = [];
      var activeCount =
        existingAttachments.filter(function (a) {
          return !deletedAttachments.has(a.name);
        }).length + stagedAttachments.length;
      var movieCount =
        existingAttachments.filter(function (a) {
          if (deletedAttachments.has(a.name)) return false;
          var rep = replacedAttachments.get(a.name);
          var fn = rep ? rep.name : a.name;
          return ATTACH_MOVIE_EXTS.has(extOf(fn));
        }).length +
        stagedAttachments.filter(function (f) {
          return ATTACH_MOVIE_EXTS.has(extOf(f.name));
        }).length;

      // what the save files staged so far weigh (a .zip by its own size here;
      // the service counts what is inside it)
      var saveBytes = 0;
      stagedAttachments.forEach(function (f) {
        if (isSaveExt(extOf(f.name))) saveBytes += f.size;
      });
      replacedAttachments.forEach(function (f) {
        if (isSaveExt(extOf(f.name))) saveBytes += f.size;
      });

      Array.prototype.forEach.call(fileList, function (file) {
        if (!isAttachExt(file.name)) {
          errs.push(file.name + ': unsupported extension');
          return;
        }
        if (file.name.length > ATTACH_NAME_MAX) {
          errs.push(attachNameTooLong(file.name));
          return;
        }
        var isMovie = ATTACH_MOVIE_EXTS.has(extOf(file.name));
        var sizeProblem = attachSizeProblem(file);
        if (sizeProblem) {
          errs.push(sizeProblem);
          return;
        }
        var isSave = isSaveExt(extOf(file.name));
        if (isSave && saveBytes + file.size > SAVE_MAX_TOTAL) {
          errs.push('Save files exceed 64 MiB in total');
          return;
        }
        var inReplaced = false;
        replacedAttachments.forEach(function (rf) {
          if (rf.name === file.name) inReplaced = true;
        });
        var duplicate =
          stagedAttachments.some(function (f) {
            return f.name === file.name;
          }) ||
          inReplaced ||
          (!deletedAttachments.has(file.name) &&
            existingAttachments.some(function (a) {
              return a.name === file.name;
            }));
        if (duplicate) {
          errs.push(file.name + ' is already added');
          return;
        }
        if (activeCount + 1 > 8) {
          errs.push('Too many attachments (maximum 8)');
          return;
        }
        if (isMovie && movieCount + 1 > 4) {
          errs.push('Too many movie attachments (maximum 4)');
          return;
        }
        activeCount++;
        if (isMovie) movieCount++;
        if (isSave) saveBytes += file.size;
        stagedAttachments.push(file);
      });
      if (errs.length) {
        setAttError(errs.join('; '));
      } else {
        setAttError(null);
      }
      renderAttachments();
    }

    if (attInput) {
      attInput.addEventListener('change', function () {
        stageFiles(attInput.files);
        attInput.value = '';
      });
    }
    if (attReplaceInput) {
      attReplaceInput.addEventListener('change', function () {
        var file = attReplaceInput.files && attReplaceInput.files[0];
        attReplaceInput.value = '';
        if (!file || !replaceTargetName) return;
        if (!isAttachExt(file.name)) {
          setAttError(file.name + ': unsupported extension');
          return;
        }
        if (file.name.length > ATTACH_NAME_MAX) {
          setAttError(attachNameTooLong(file.name));
          return;
        }
        var isMovie = ATTACH_MOVIE_EXTS.has(extOf(file.name));
        var sizeProblem = attachSizeProblem(file);
        if (sizeProblem) {
          setAttError(sizeProblem);
          return;
        }
        var alreadyStaged = stagedAttachments.some(function (f) {
          return f.name === file.name;
        });
        var alreadyExisting = existingAttachments.some(function (a) {
          return (
            a.name === file.name &&
            !deletedAttachments.has(a.name) &&
            a.name !== replaceTargetName
          );
        });
        var alreadyReplaced = false;
        replacedAttachments.forEach(function (rf, target) {
          if (target !== replaceTargetName && rf.name === file.name)
            alreadyReplaced = true;
        });
        if (alreadyStaged || alreadyExisting || alreadyReplaced) {
          setAttError(file.name + ' is already added');
          return;
        }
        var wasMovie = ATTACH_MOVIE_EXTS.has(extOf(replaceTargetName));
        if (!wasMovie && isMovie) {
          var currentMovies =
            existingAttachments.filter(function (a) {
              if (
                deletedAttachments.has(a.name) &&
                a.name !== replaceTargetName
              )
                return false;
              if (a.name === replaceTargetName) return false;
              var rep = replacedAttachments.get(a.name);
              var fn = rep ? rep.name : a.name;
              return ATTACH_MOVIE_EXTS.has(extOf(fn));
            }).length +
            stagedAttachments.filter(function (f) {
              return ATTACH_MOVIE_EXTS.has(extOf(f.name));
            }).length;
          if (currentMovies + 1 > 4) {
            setAttError('Too many movie attachments (maximum 4)');
            return;
          }
        }
        setAttError(null);
        replacedAttachments.set(replaceTargetName, file);
        deletedAttachments.add(replaceTargetName);
        renderAttachments();
      });
    }

    // ---- Emulator preset assistant: context-aware presets, version chips,
    // core selection, and quick chips for the reproduction tool field ----
    var EMULATOR_PRESETS = [];
    var QUICK_CHIPS = {};

    function loadAuthoritativeEmulators() {
      function ingest(data) {
        if (!data) return;
        if (data.systems && typeof data.systems === 'object') {
          var sysMap = data.systems;
          var catalog = data.catalog || data.presets || [];
          var catMap = {};
          catalog.forEach(function (c) {
            catMap[c.id] = c;
          });

          QUICK_CHIPS = {};
          var presetMap = {};

          for (var skey in sysMap) {
            var sdata = sysMap[skey];
            if (sdata.quick_chips) QUICK_CHIPS[skey] = sdata.quick_chips;
            (sdata.tools || []).forEach(function (t) {
              var tid = t.id;
              var catTool = catMap[tid] || {
                id: tid,
                name: tid,
                kind: 'emulator',
              };
              if (!presetMap[tid]) {
                presetMap[tid] = {
                  id: tid,
                  name: catTool.name || tid,
                  kind: catTool.kind || 'emulator',
                  game: catTool.game || '',
                  multi: !!catTool.multi,
                  has_cores: !!catTool.has_cores,
                  aliases: catTool.aliases || [],
                  systems: [],
                  versions: t.versions || catTool.versions || [],
                  system_versions: {},
                  cores: {},
                };
              }
              var p = presetMap[tid];
              if (p.systems.indexOf(skey) < 0) p.systems.push(skey);
              if (t.versions && t.versions.length)
                p.system_versions[skey] = t.versions;
              if (t.cores && t.cores.length) p.cores[skey] = t.cores;
            });
          }

          catalog.forEach(function (c) {
            if (!presetMap[c.id]) {
              presetMap[c.id] = {
                id: c.id,
                name: c.name || c.id,
                kind: c.kind || 'emulator',
                game: c.game || '',
                multi: !!c.multi,
                has_cores: !!c.has_cores,
                aliases: c.aliases || [],
                systems: c.systems || [],
                versions: c.versions || [],
                system_versions: {},
                cores: c.cores || {},
              };
            }
          });

          EMULATOR_PRESETS = Object.values(presetMap);
        } else if (data.presets && Array.isArray(data.presets)) {
          EMULATOR_PRESETS = data.presets;
          if (data.quick_chips) QUICK_CHIPS = data.quick_chips;
        }
      }

      const elData = document.getElementById('s-emulatordata');
      let loadedInline = false;
      if (elData?.textContent.trim()) {
        try {
          const parsedEmu = JSON.parse(elData.textContent);
          if (
            parsedEmu &&
            (parsedEmu.systems || parsedEmu.catalog || parsedEmu.presets)
          ) {
            ingest(parsedEmu);
            loadedInline = true;
          }
        } catch (_e) {}
      }
      if (!loadedInline && typeof fetch === 'function') {
        const vq = typeof versionQuery !== 'undefined' ? versionQuery : '';
        fetchWithTimeout(`${rel}assets/emulators.json${vq}`, {}, 10000)
          .then((res) => (res.ok ? res.json() : null))
          .then((data) => {
            if (data) {
              ingest(data);
              updateEmulatorAssistant();
            }
          })
          .catch(() => {});
      }
    }
    loadAuthoritativeEmulators();

    var emuPresetSel = document.getElementById('s-emu-preset');
    var emuVersionsBox = document.getElementById('s-emu-versions');
    var emuQuickBox = document.getElementById('s-emu-quick');
    var emuInput =
      document.getElementById('s-emulator') ||
      submitForm.querySelector('[name=emulator]');

    function escapeRegex(s) {
      return (s || '').replace(/[-\/\\^$*+?.()|[\]{}]/g, '\\$&');
    }

    function getCurrentSystem() {
      if (gameSelect && gameSelect.value) return systemOf(gameSelect.value);
      if (systemSelect && systemSelect.value) return systemSelect.value;
      return '';
    }

    function findPresetMatch(str) {
      if (!str) return null;
      var s = str.trim().toLowerCase();
      for (var i = 0; i < EMULATOR_PRESETS.length; i++) {
        var p = EMULATOR_PRESETS[i];
        if (s === p.name.toLowerCase() || s.indexOf(p.name.toLowerCase()) === 0)
          return p;
        for (var j = 0; j < (p.aliases || []).length; j++) {
          var a = p.aliases[j].toLowerCase();
          if (s === a || s.indexOf(a) === 0) return p;
        }
      }
      return null;
    }

    function getCoresForPreset(preset, sys) {
      if (!preset || !preset.cores) return [];
      if (Array.isArray(preset.cores)) return preset.cores;
      if (sys && preset.cores[sys]) return preset.cores[sys];
      return [];
    }

    function extractVersionFromInput(preset, str) {
      if (!preset || !str) return '';
      var cur = str.trim();
      var matched = findPresetMatch(cur);
      if (!matched || matched.id !== preset.id) return '';
      var names = [matched.name].concat(matched.aliases || []);
      for (var i = 0; i < names.length; i++) {
        var nm = names[i];
        var verRegex = new RegExp(
          '^(' + escapeRegex(nm) + '[\\s\\-_]+)([^\\s\\(\\+]+)',
          'i'
        );
        var m = verRegex.exec(cur);
        if (m) return m[2].trim();
      }
      return '';
    }

    function applyVersionToInput(preset, ver) {
      if (!emuInput) return;
      var cur = emuInput.value.trim();
      ver = (ver || '').trim();
      if (!cur) {
        emuInput.value = ver ? preset.name + ' ' + ver : preset.name;
      } else {
        var matched = findPresetMatch(cur);
        if (matched && matched.id === preset.id) {
          var verRegex = new RegExp(
            '^(' +
              escapeRegex(matched.name) +
              '[\\s\\-_]+)([^\\s\\(\\+]+)(.*)$',
            'i'
          );
          var m = verRegex.exec(cur);
          if (m) {
            var tail = m[3] ? m[3].trim() : '';
            emuInput.value = (
              matched.name +
              (ver ? ' ' + ver : '') +
              (tail ? ' ' + tail : '')
            ).trim();
          } else {
            var nameOnlyRegex = new RegExp(
              '^' + escapeRegex(matched.name) + '([\\s\\-_]*)(.*)$',
              'i'
            );
            var m2 = nameOnlyRegex.exec(cur);
            if (m2) {
              var rest = m2[2] ? m2[2].trim() : '';
              emuInput.value = (
                matched.name +
                (ver ? ' ' + ver : '') +
                (rest ? ' ' + rest : '')
              ).trim();
            } else {
              emuInput.value = (preset.name + (ver ? ' ' + ver : '')).trim();
            }
          }
        } else {
          emuInput.value = (preset.name + (ver ? ' ' + ver : '')).trim();
        }
      }
      syncPresetFromInput();
      emuInput.dispatchEvent(new Event('input', { bubbles: true }));
      emuInput.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function extractCoreFromInput(str) {
      if (!str) return '';
      var m = /\s*\((?:Core:\s*)?([^\)]+)\)/i.exec(str);
      return m ? m[1].trim() : '';
    }

    function applyCoreToInput(preset, core) {
      if (!emuInput) return;
      var cur = emuInput.value.trim();
      var corePattern = /\s*\((?:Core:\s*)?([^\)]+)\)/i;
      var m = corePattern.exec(cur);
      if (m) {
        var existingCore = m[1].trim();
        if (existingCore.toLowerCase() === core.toLowerCase()) {
          emuInput.value = cur.replace(corePattern, '').trim();
        } else {
          emuInput.value = cur
            .replace(corePattern, ' (Core: ' + core + ')')
            .trim();
        }
      } else {
        if (!cur) {
          emuInput.value =
            (preset ? preset.name : '') + ' (Core: ' + core + ')';
          emuInput.value = emuInput.value.trim();
        } else {
          emuInput.value = cur + ' (Core: ' + core + ')';
        }
      }
      syncPresetFromInput();
      emuInput.dispatchEvent(new Event('input', { bubbles: true }));
      emuInput.dispatchEvent(new Event('change', { bubbles: true }));
    }

    function updateActiveChips(preset) {
      if (!emuVersionsBox || !emuInput) return;
      var cur = emuInput.value.trim();
      var activeCoreName = extractCoreFromInput(cur).toLowerCase();
      var activeVer = extractVersionFromInput(preset, cur);

      var verInp = emuVersionsBox.querySelector('.emu-version-input');
      if (verInp && document.activeElement !== verInp) {
        verInp.value = activeVer || '';
      }

      emuVersionsBox
        .querySelectorAll(
          '.emu-chip:not(.emu-chip-core):not(.emu-chip-add-core):not(.emu-chip-add-ver)'
        )
        .forEach(function (btn) {
          var v = btn.dataset.ver;
          var isMatch = false;
          if (activeVer && v && activeVer.toLowerCase() === v.toLowerCase()) {
            isMatch = true;
          } else if (v && cur) {
            var regex = new RegExp(
              '(?:^|[\\s\\-_])' + escapeRegex(v) + '(?:[\\s\\-_\\(]|$)',
              'i'
            );
            isMatch = regex.test(cur);
          }
          btn.classList.toggle('active', isMatch);
        });

      emuVersionsBox.querySelectorAll('.emu-chip-core').forEach(function (btn) {
        var c = (btn.dataset.core || '').toLowerCase();
        var isMatch = activeCoreName && activeCoreName === c;
        btn.classList.toggle('active', !!isMatch);
      });
    }

    function renderVersionsAndCores(preset) {
      if (!emuVersionsBox) return;
      emuVersionsBox.innerHTML = '';
      var curVal = emuInput ? emuInput.value.trim() : '';
      if (
        !preset &&
        !curVal &&
        (!emuPresetSel || emuPresetSel.value !== '__custom__')
      ) {
        emuVersionsBox.hidden = true;
        return;
      }

      var curSys = getCurrentSystem();
      var rawCores = getCoresForPreset(preset, curSys);
      var cores = rawCores.slice();
      var activeCore = extractCoreFromInput(curVal);
      if (activeCore) {
        var exists = cores.some(function (c) {
          return c.toLowerCase() === activeCore.toLowerCase();
        });
        if (!exists) {
          cores.push(activeCore);
        }
      }

      var activeVer = extractVersionFromInput(preset, curVal);

      var sysVers =
        (preset &&
          preset.system_versions &&
          curSys &&
          preset.system_versions[curSys]) ||
        (preset && preset.versions) ||
        [];
      if (sysVers && sysVers.length) {
        sysVers.forEach(function (ver) {
          var chip = document.createElement('button');
          chip.type = 'button';
          chip.className = 'emu-chip';
          chip.textContent = ver;
          chip.dataset.ver = ver;
          chip.addEventListener('click', function (ev) {
            ev.preventDefault();
            var curActive = extractVersionFromInput(
              preset,
              emuInput ? emuInput.value : ''
            );
            if (curActive && curActive.toLowerCase() === ver.toLowerCase()) {
              applyVersionToInput(preset, '');
            } else {
              applyVersionToInput(preset, ver);
            }
          });
          emuVersionsBox.appendChild(chip);
        });

        // Add "+ Version…" chip to specify custom version
        var addVerBtn = document.createElement('button');
        addVerBtn.type = 'button';
        addVerBtn.className = 'emu-chip emu-chip-add-core emu-chip-add-ver';
        addVerBtn.textContent = '+ Version…';
        addVerBtn.title = 'Specify version';
        addVerBtn.addEventListener('click', function (ev) {
          ev.preventDefault();
          var inp = document.createElement('input');
          inp.type = 'text';
          inp.className = 'emu-core-input emu-version-input';
          inp.placeholder = 'Version…';
          if (activeVer) inp.value = activeVer;

          var committed = false;
          function commit() {
            if (committed) return;
            committed = true;
            var val = inp.value.trim();
            if (val) {
              applyVersionToInput(preset, val);
            } else {
              renderVersionsAndCores(preset);
            }
          }

          inp.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') {
              e.preventDefault();
              commit();
            } else if (e.key === 'Escape') {
              e.preventDefault();
              committed = true;
              renderVersionsAndCores(preset);
            }
          });
          inp.addEventListener('blur', function () {
            commit();
          });

          emuVersionsBox.replaceChild(inp, addVerBtn);
          inp.focus();
          if (inp.select) inp.select();
        });
        emuVersionsBox.appendChild(addVerBtn);
      } else if (preset) {
        // No version presets configured for this system: render text box directly
        var verInp = document.createElement('input');
        verInp.type = 'text';
        verInp.className = 'emu-core-input emu-version-input';
        verInp.placeholder = 'Version…';
        if (activeVer) verInp.value = activeVer;

        var committed = false;
        function commit() {
          if (committed) return;
          committed = true;
          var val = verInp.value.trim();
          applyVersionToInput(preset, val);
        }

        verInp.addEventListener('keydown', function (e) {
          if (e.key === 'Enter') {
            e.preventDefault();
            commit();
          } else if (e.key === 'Escape') {
            e.preventDefault();
            committed = true;
            verInp.value = activeVer || '';
            renderVersionsAndCores(preset);
          }
        });
        verInp.addEventListener('blur', function () {
          commit();
        });
        emuVersionsBox.appendChild(verInp);
      }

      // Only multi-core emulators (e.g. BizHawk, Chimera) receive core options
      var supportsCores =
        preset &&
        (preset.has_cores ||
          (preset.cores && Object.keys(preset.cores).length > 0));
      if (supportsCores) {
        cores.forEach(function (core) {
          var chip = document.createElement('button');
          chip.type = 'button';
          chip.className = 'emu-chip emu-chip-core';
          chip.textContent = core;
          chip.title = 'Core: ' + core;
          chip.dataset.core = core;
          chip.addEventListener('click', function (ev) {
            ev.preventDefault();
            applyCoreToInput(preset, core);
          });
          emuVersionsBox.appendChild(chip);
        });

        // Add "+ Core…" chip to specify custom core
        var addCoreBtn = document.createElement('button');
        addCoreBtn.type = 'button';
        addCoreBtn.className = 'emu-chip emu-chip-add-core';
        addCoreBtn.textContent = '+ Core…';
        addCoreBtn.title = 'Specify core';
        addCoreBtn.addEventListener('click', function (ev) {
          ev.preventDefault();
          var inp = document.createElement('input');
          inp.type = 'text';
          inp.className = 'emu-core-input';
          inp.placeholder = 'Core name…';
          if (activeCore) inp.value = activeCore;

          var committed = false;
          function commit() {
            if (committed) return;
            committed = true;
            var val = inp.value.trim();
            if (val) {
              applyCoreToInput(preset, val);
            } else if (activeCore) {
              applyCoreToInput(preset, activeCore);
            } else {
              renderVersionsAndCores(preset);
            }
          }

          inp.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') {
              e.preventDefault();
              commit();
            } else if (e.key === 'Escape') {
              e.preventDefault();
              committed = true;
              renderVersionsAndCores(preset);
            }
          });
          inp.addEventListener('blur', function () {
            commit();
          });

          emuVersionsBox.replaceChild(inp, addCoreBtn);
          inp.focus();
          if (inp.select) inp.select();
        });
        emuVersionsBox.appendChild(addCoreBtn);
      }

      if (!emuVersionsBox.children.length) {
        emuVersionsBox.hidden = true;
      } else {
        emuVersionsBox.hidden = false;
        updateActiveChips(preset);
      }
    }

    function updateQuickChipsActive(val) {
      if (!emuQuickBox) return;
      var normVal = (val || '').trim().toLowerCase();
      emuQuickBox.querySelectorAll('.emu-chip').forEach(function (btn) {
        var txt = (btn.dataset.val || btn.textContent || '')
          .trim()
          .toLowerCase();
        btn.classList.toggle('active', !!normVal && normVal === txt);
      });
    }

    function syncPresetFromInput() {
      if (!emuInput || !emuPresetSel) return;
      var val = emuInput.value.trim();
      if (!val) {
        emuPresetSel.value = '';
        if (emuVersionsBox) emuVersionsBox.hidden = true;
        updateQuickChipsActive('');
        return;
      }
      var match = findPresetMatch(val);
      if (match) {
        emuPresetSel.value = match.id;
        renderVersionsAndCores(match);
      } else {
        emuPresetSel.value = '__custom__';
        renderVersionsAndCores(null);
      }
      updateQuickChipsActive(val);
    }

    function updateEmulatorAssistant(systemKey) {
      if (!emuPresetSel) return;
      var sys = systemKey || getCurrentSystem();
      var sysName =
        (systemNames && systemNames[sys]) || (sys ? sys.toUpperCase() : '');

      emuPresetSel.innerHTML = '';

      var defOpt = document.createElement('option');
      defOpt.value = '';
      defOpt.textContent = 'Choose an emulator preset…';
      emuPresetSel.appendChild(defOpt);

      var recPresets = [];
      var multiPresets = [];
      var otherPresets = [];
      var gameToolPresets = [];

      EMULATOR_PRESETS.forEach(function (p) {
        if (p.kind === 'game_tool') {
          gameToolPresets.push(p);
          return;
        }
        var isSys = sys && (p.systems || []).indexOf(sys) >= 0;
        if (isSys) {
          recPresets.push(p);
        } else if (p.multi) {
          multiPresets.push(p);
        } else {
          otherPresets.push(p);
        }
      });

      if (recPresets.length && sys) {
        var grpRec = document.createElement('optgroup');
        grpRec.label = (sysName || sys.toUpperCase()) + ' Emulators';
        recPresets.forEach(function (p) {
          var opt = document.createElement('option');
          opt.value = p.id;
          opt.textContent = p.name;
          grpRec.appendChild(opt);
        });
        emuPresetSel.appendChild(grpRec);
      }

      if (multiPresets.length) {
        var grpMulti = document.createElement('optgroup');
        grpMulti.label = 'Multi-system';
        var multiCount = 0;
        multiPresets.forEach(function (p) {
          if (recPresets.indexOf(p) >= 0) return;
          var opt = document.createElement('option');
          opt.value = p.id;
          opt.textContent = p.name;
          grpMulti.appendChild(opt);
          multiCount++;
        });
        if (multiCount > 0) emuPresetSel.appendChild(grpMulti);
      }

      if (otherPresets.length) {
        var grpOther = document.createElement('optgroup');
        grpOther.label = 'Other Emulators';
        var otherCount = 0;
        otherPresets.forEach(function (p) {
          if (recPresets.indexOf(p) >= 0 || multiPresets.indexOf(p) >= 0)
            return;
          var opt = document.createElement('option');
          opt.value = p.id;
          opt.textContent = p.name;
          grpOther.appendChild(opt);
          otherCount++;
        });
        if (otherCount > 0) emuPresetSel.appendChild(grpOther);
      }

      if (gameToolPresets.length) {
        var grpGame = document.createElement('optgroup');
        grpGame.label = 'Game-specific TAS tools';
        var gameCount = 0;
        gameToolPresets.sort(function (a, b) {
          return a.name.localeCompare(b.name);
        });
        gameToolPresets.forEach(function (p) {
          var opt = document.createElement('option');
          opt.value = p.id;
          opt.textContent = p.name + (p.game ? ' (' + p.game + ')' : '');
          grpGame.appendChild(opt);
          gameCount++;
        });
        if (gameCount > 0) emuPresetSel.appendChild(grpGame);
      }

      var custOpt = document.createElement('option');
      custOpt.value = '__custom__';
      custOpt.textContent = 'Custom / unlisted emulator…';
      emuPresetSel.appendChild(custOpt);

      if (emuQuickBox) {
        emuQuickBox.innerHTML = '';
        var chips =
          sys && QUICK_CHIPS[sys] ? QUICK_CHIPS[sys] : QUICK_CHIPS['default'];
        if (chips && chips.length) {
          var lbl = document.createElement('span');
          lbl.className = 'emu-quick-label';
          lbl.textContent = 'Quick:';
          emuQuickBox.appendChild(lbl);

          chips.forEach(function (chipVal) {
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'emu-chip';
            btn.textContent = chipVal;
            btn.dataset.val = chipVal;
            btn.addEventListener('click', function (ev) {
              ev.preventDefault();
              if (emuInput) {
                emuInput.value = chipVal;
                syncPresetFromInput();
                emuInput.dispatchEvent(new Event('input', { bubbles: true }));
                emuInput.dispatchEvent(new Event('change', { bubbles: true }));
              }
            });
            emuQuickBox.appendChild(btn);
          });
          emuQuickBox.hidden = false;
        } else {
          emuQuickBox.hidden = true;
        }
      }

      var emuManageLink = document.getElementById('s-emu-manage');
      if (emuManageLink) {
        mePromise.then(function (d) {
          if (!d || !d.loggedIn) {
            emuManageLink.hidden = true;
            return;
          }
          var who = (d.user || '').toLowerCase();
          var T = window.TAR || {};
          var isCurator =
            (T.experts || [])
              .map(function (x) {
                return x.toLowerCase();
              })
              .indexOf(who) >= 0 ||
            (T.committee || [])
              .map(function (x) {
                return x.toLowerCase();
              })
              .indexOf(who) >= 0;
          emuManageLink.hidden = !isCurator;
          if (isCurator) {
            emuManageLink.href = sys
              ? rel + 'systems/' + sys + '/#sys-emu-curate'
              : rel + 'tools/';
          }
        });
      }

      syncPresetFromInput();
    }

    function initEmulatorAssistant() {
      if (!emuPresetSel || !emuInput) return;

      emuPresetSel.addEventListener('change', function () {
        var val = emuPresetSel.value;
        if (!val) {
          if (emuVersionsBox) emuVersionsBox.hidden = true;
          return;
        }
        if (val === '__custom__') {
          renderVersionsAndCores(null);
          emuInput.focus();
          return;
        }
        var preset = null;
        for (var i = 0; i < EMULATOR_PRESETS.length; i++) {
          if (EMULATOR_PRESETS[i].id === val) {
            preset = EMULATOR_PRESETS[i];
            break;
          }
        }
        if (!preset) return;

        renderVersionsAndCores(preset);

        var cur = emuInput.value.trim();
        var matched = findPresetMatch(cur);
        var curSys = getCurrentSystem();
        var sysVers =
          (preset.system_versions &&
            curSys &&
            preset.system_versions[curSys]) ||
          preset.versions ||
          [];
        var firstVer = sysVers[0] || '';
        if (!cur || !matched || matched.id !== preset.id) {
          emuInput.value = preset.name + (firstVer ? ' ' + firstVer : '');
          emuInput.dispatchEvent(new Event('input', { bubbles: true }));
          emuInput.dispatchEvent(new Event('change', { bubbles: true }));
        }
        if (!firstVer) {
          var verInp = emuVersionsBox
            ? emuVersionsBox.querySelector('.emu-version-input')
            : null;
          if (verInp) {
            verInp.focus();
            if (verInp.select) verInp.select();
          }
        }
        updateActiveChips(preset);
      });

      emuInput.addEventListener('input', function () {
        syncPresetFromInput();
      });

      updateEmulatorAssistant();
    }

    var scoreNote = document.getElementById('s-scorenote');
    // the run's time is the one the author states, always: never filled in
    // for them. Import from movie reads it out of a parsed file on demand.
    function timeStatedNeeded() {
      return wantsTime() && goalSelect.value !== 'unclassified';
    }
    // one Import from… selector for the time: its options are the sources
    // the form has actually seen (a parsed movie, a checked encode)
    var timeImportSel = document.getElementById('s-timeimport');
    var encodeSeconds = null; // from /api/encode/check, when the platform says
    var recordSeconds = null; // from /api/run/record in edit mode (backend-computed)
    var recordSecondsSource = null;
    function importSources() {
      return {
        movie: (movieInfo && movieInfo.parsed && movieInfo.seconds) || null,
        encode: encodeSeconds || null,
        record: recordSeconds || null,
      };
    }
    function paintTimeImport() {
      if (timeImportSel) {
        var src = importSources();
        var any = false;
        Array.prototype.forEach.call(timeImportSel.options, function (o) {
          if (!o.value || o.value === 'manual') return;
          var sec = src[o.value];
          o.disabled = !sec;
          o.hidden = !sec; // a removed movie takes its option away entirely
          var label =
            o.value === 'movie'
              ? 'the movie file'
              : o.value === 'encode'
                ? 'the verification encode'
                : recordSecondsSource === 'movie'
                  ? 'the archived movie'
                  : 'the archived record';
          o.textContent = label + (sec ? ' · ' + secClock(sec) : '');
          if (sec) any = true;
        });
        timeImportSel.disabled = !any;
        timeImportSel.title = any
          ? 'Fill the time from a source the form has checked'
          : 'Enabled when the movie file parses, or the encode names its length';
      }
      // the numeric metrics' own import: the movie's frame or step count
      var canFrames = !!(movieInfo && movieInfo.parsed && movieInfo.frames);
      submitForm.querySelectorAll('.mfrom').forEach(function (btn) {
        btn.disabled = !canFrames;
        btn.title = canFrames
          ? 'Fill with the movie\u2019s frame count: ' +
            movieInfo.frames.toLocaleString()
          : 'Enabled when the movie file could be parsed';
      });
      // a time metric's own import: the game's timer, which only a movie made
      // on a game core carries
      var igt =
        movieInfo && movieInfo.parsed && movieInfo.igt != null
          ? movieInfo.igt
          : null;
      submitForm.querySelectorAll('.mfromigt').forEach(function (btn) {
        btn.disabled = igt === null;
        btn.title =
          igt === null
            ? 'Enabled when the movie carries the game\u2019s own timer'
            : 'Fill with the game\u2019s own timer in the movie: ' +
              secClock(igt);
      });
      // what the movie says it was made with: the tool, and the files
      var tool = madeTool();
      var toolFrom = document.getElementById('s-emu-from');
      if (toolFrom) {
        toolFrom.disabled = !tool;
        toolFrom.title = tool
          ? 'Fill with the tool the movie names: ' + tool
          : 'Enabled when the movie names the tool it was made with';
      }
      var files = madeFiles();
      var filesFrom = submitForm.querySelector('.filefrom');
      if (filesFrom) {
        filesFrom.disabled = !files.length;
        filesFrom.title = files.length
          ? 'Fill with the ' +
            (files.length === 1 ? 'file' : files.length + ' files') +
            ' the movie lists, with the SHA1 it gives for each: ' +
            files
              .map(function (f) {
                return f.name;
              })
              .join(', ')
          : 'Enabled when the movie lists the files it was made against';
      }
    }
    // A movie may say what it was made with (a Chimera project names its
    // own version, the core and its version, and each file with its SHA1).
    // Offered beside the fields it answers; a Chimera project also fills
    // them by itself (autoFill, below).
    function madeOf() {
      return movieInfo && movieInfo.parsed && movieInfo.made
        ? movieInfo.made
        : null;
    }
    function madeTool() {
      var made = madeOf();
      if (!made || !made.tool) return '';
      var core = made.core
        ? ' (Core: ' +
          made.core +
          (made.coreVersion ? ' ' + made.coreVersion.slice(0, 8) : '') +
          ')'
        : '';
      return made.tool + (made.version ? ' ' + made.version : '') + core;
    }
    function madeFiles() {
      var made = madeOf();
      return (made && made.files) || [];
    }
    function fillTool(tool) {
      emuInput.value = tool;
      emuInput.dispatchEvent(new Event('input', { bubbles: true }));
      emuInput.dispatchEvent(new Event('change', { bubbles: true }));
    }
    var toolFromBtn = document.getElementById('s-emu-from');
    if (toolFromBtn)
      toolFromBtn.addEventListener('click', function () {
        var tool = madeTool();
        if (tool && emuInput) fillTool(tool);
      });
    var filesFromBtn = submitForm.querySelector('.filefrom');
    if (filesFromBtn)
      filesFromBtn.addEventListener('click', function () {
        var rows = fileRowsOf.submitform;
        if (rows && rows.fill) rows.fill(madeFiles());
      });
    var encTimeWarn = document.getElementById('s-enc-timewarn');
    // fill the time from one of the sources the selector lists
    function importTime(srcKey) {
      var sec = importSources()[srcKey];
      if (!sec) {
        timeImportSel.value = '';
        return;
      }
      if (encTimeWarn) {
        encTimeWarn.hidden = srcKey !== 'encode';
      }
      timeImportSel.value = srcKey;
      setTime(sec);
      composeTime();
    }
    if (timeImportSel)
      timeImportSel.addEventListener('change', function () {
        var srcKey = timeImportSel.value;
        if (!srcKey || srcKey === 'manual') return;
        importTime(srcKey);
        paintPanels();
      });
    // A Chimera project picked here fills in by itself everything it says,
    // so none of the From movie buttons needs pressing: the tool, the files,
    // the run's time, and a metric that names what the movie measures (one
    // that counts frames, steps or ticks takes its frame count; a time
    // metric named for the in-game time takes the game's own timer). A
    // field is filled only while it is empty or still holds what the
    // previous project put there, so nothing typed is ever overwritten, and
    // every value stays the author's to change. Other formats, and an edit's
    // archived movie, keep to the buttons. Answers what it filled, to say.
    var autoFrom = null; // the project read in this form, while it is the movie
    var autoFilled = {}; // what it wrote: tool, files, time, metric_<key>
    function autoFill() {
      var said = [];
      if (!autoFrom || movieInfo !== autoFrom) return said;
      var tool = madeTool();
      var toolNow = emuInput ? emuInput.value.trim() : null;
      if (
        tool &&
        toolNow !== null &&
        (!toolNow || toolNow === autoFilled.tool)
      ) {
        if (toolNow !== tool) fillTool(tool);
        autoFilled.tool = tool;
        said.push('the tool');
      }
      var rows = fileRowsOf.submitform;
      if (rows && rows.entries) {
        var made = madeFiles();
        var rowsNow = JSON.stringify(rows.entries());
        if (rowsNow === '[]' || rowsNow === autoFilled.files) {
          if (rowsNow !== '[]') rows.clear(); // the previous project's
          if (made.length) rows.fill(made);
          autoFilled.files = JSON.stringify(rows.entries());
          if (made.length)
            said.push(made.length === 1 ? 'the file' : made.length + ' files');
        }
      }
      if (
        timeImportSel &&
        autoFrom.seconds &&
        timeStatedNeeded() &&
        (!timeField.value || timeField.value === autoFilled.time)
      ) {
        importTime('movie');
        autoFilled.time = timeField.value;
        said.push('the time');
      }
      statedDefs().forEach(function (m) {
        var field = submitForm.querySelector(
          'input[name="metric_' + m.key + '"]'
        );
        if (!field || !field.fill || !field.blank) return;
        var names = (
          m.key +
          ' ' +
          (m.label || '') +
          ' ' +
          (m.unit || '')
        ).toLowerCase();
        var v = null;
        if (m.type === 'time') {
          if (autoFrom.igt != null && /\bigt\b|\bin-?game\b/.test(names))
            v = autoFrom.igt;
        } else if (autoFrom.frames && /\b(frames?|steps?|ticks?)\b/.test(names))
          v = autoFrom.frames;
        var k = 'metric_' + m.key;
        if (v === null || !(field.blank() || field.value === autoFilled[k]))
          return;
        field.fill(v);
        autoFilled[k] = field.value;
        said.push(m.label || m.key);
      });
      return said;
    }
    function paintKind() {
      // In edit mode authors and covering experts may replace the movie. Existing
      // reproductions remain historical but become obsolete because they synced
      // the old file. A run with NO movie may also receive its first file.
      var hasMovie = !!(editRecord && editRecord.run && editRecord.run.movie);
      var mayReplace = !!(editMay && (editMay.expert || editMay.author));
      movieWrap.hidden = !!(
        editRunId &&
        (hasMovie ? !mayReplace : !(mayReplace || (editMay && editMay.author)))
      );
      var stated = timeStatedNeeded();
      timeWrap.hidden = !stated;
      var secs = document.getElementById('t-s');
      if (secs) secs.required = stated;
      paintTimeImport();
      var n = statedDefs().length;
      var metricsBox = document.getElementById('s-metrics');
      var noMetrics = goalSelect.value !== 'unclassified' && !stated && n === 0;
      if (metricsBox)
        metricsBox.hidden = goalSelect.value === 'unclassified' || noMetrics;
      scoreNote.textContent =
        goalSelect.value === 'unclassified'
          ? 'Unclassified runs rank by likes alone: nothing to score'
          : noMetrics
            ? 'No scoring metrics: verified runs in this category rank by ★ stars alone'
            : stated
              ? n
                ? 'This category ranks by time, which you state, and by the values below'
                : 'This category ranks by time, which you state'
              : 'This category ranks by the values below';
      // Segment inputs compose themselves on input. Do not compose here:
      // category loading can run after edit mode restores the archived time,
      // and an empty set of segments would otherwise erase that value.
    }
    paintKind();
    var goalCache = {};
    var pendingDraft = null; // a restored draft waiting for its game's categories
    let restoringDraft = false; // blocks saveDraft() from overwriting storage mid-restore
    function fillGoals(goals, loaded) {
      goalSelect.innerHTML = '';
      (goals || []).forEach(function (g) {
        var o = document.createElement('option');
        o.value = g.key;
        o.textContent = g.label;
        goalSelect.appendChild(o);
      });
      var u = document.createElement('option');
      u.value = 'unclassified';
      u.textContent = 'Unclassified (no goal; ranked by likes)';
      goalSelect.appendChild(u);
      // a draft is applied once the game's categories are known, even when
      // there are none (Unclassified only): `loaded` says they arrived
      if (pendingDraft && loaded && pendingDraft.game === gameSelect.value) {
        var d = pendingDraft;
        pendingDraft = null;
        if (d.goal) goalSelect.value = d.goal;
        paintCategory();
        if (d.sub) subSelect.value = d.sub;
        applyDraftFields(d.fields || {});
        restoringDraft = false;
        paintPanels();
        return;
      }
      paintCategory();
    }
    function loadGoals() {
      // categories arrive from the archive itself when a game is picked:
      // the page ships no per-game payload up front
      var createCategoryBtn = document.getElementById('s-createcat');
      if (createCategoryBtn) {
        if (gameSelect.value) {
          createCategoryBtn.href =
            '../create-category/?game=' + encodeURIComponent(gameSelect.value);
          createCategoryBtn.removeAttribute('aria-disabled');
        } else {
          createCategoryBtn.removeAttribute('href');
          createCategoryBtn.setAttribute('aria-disabled', 'true');
        }
      }
      if (!gameSelect.value) {
        fillGoals([]);
        return;
      }
      if (goalCache[gameSelect.value]) {
        fillGoals(goalCache[gameSelect.value], true);
        return;
      }
      var key = gameSelect.value;
      fillGoals([]);
      // the archivist serves its checkout, at most ~20 s old; the raw-file
      // CDN (5-minute cache) is only the fallback when it is unreachable
      fetchWithTimeout(
        api + '/api/categories?game=' + encodeURIComponent(key),
        {},
        8000
      )
        .then(function (r) {
          return r.ok ? r.json() : Promise.reject();
        })
        .catch(function () {
          return fetchWithTimeout(
            gameData.raw + '/games/' + key + '/categories.json',
            {},
            8000
          ).then(function (r) {
            return r.ok ? r.json() : null;
          });
        })
        .then(function (cats) {
          if (!cats || gameSelect.value !== key) {
            if (pendingDraft && pendingDraft.game === key) {
              restoringDraft = false;
            }
            return;
          }
          var goals = [];
          (cats.dimensions || []).forEach(function (dim) {
            (dim.options || []).forEach(function (o) {
              goals.push({
                key: o.key,
                label: o.label,
                metrics: Array.isArray(o.metrics) ? o.metrics : null,
                subcategories: o.subcategories || [],
              });
            });
          });
          goalCache[key] = goals;
          fillGoals(goals, true);
        })
        .catch(function () {
          if (pendingDraft && pendingDraft.game === key) {
            restoringDraft = false;
            if (draftNote) {
              draftNote.hidden = false;
              draftNote.textContent =
                'Draft restored (categories could not be fetched; pick a category once online)';
            }
          }
        });
    }
    // the subcategory select: only when the chosen category has some
    var subWrap = document.getElementById('s-subwrap'),
      subSelect = document.getElementById('s-sub');
    function paintSub(picked) {
      var subs = (picked && picked.subcategories) || [];
      subSelect.innerHTML = '';
      subs.forEach(function (sc) {
        var o = document.createElement('option');
        o.value = sc.key;
        o.textContent = sc.label;
        subSelect.appendChild(o);
      });
      subWrap.hidden = !subs.length;
      subSelect.disabled = !subs.length; // a disabled field sends nothing
    }
    function paintCategory() {
      if (typeof paintPanels === 'function') setTimeout(paintPanels, 0); // the goals arrive later than the pick
      if (editRecord)
        setTimeout(function () {
          // the record's stated values into the fields the category defines
          var mv = editRecord.run.metrics || {};
          Object.keys(mv).forEach(function (k) {
            var h = submitForm.querySelector('input[name="metric_' + k + '"]');
            if (!h) return;
            if (h.fill) h.fill(mv[k]);
            else h.value = mv[k];
          });
          paintPanels();
        }, 0);
      document.getElementById('s-uncldesc').hidden =
        goalSelect.value !== 'unclassified';
      var goals = goalCache[gameSelect.value] || [];
      var picked = goals.filter(function (g) {
        return g.key === goalSelect.value;
      })[0];
      paintSub(picked);
      curMetrics =
        picked && Array.isArray(picked.metrics) ? picked.metrics : null;
      buildMetricFields();
      paintKind();
      autoFill(); // a project already read fills the new category's fields
    }
    goalSelect.addEventListener('change', paintCategory);

    // the game picker: type to find, nothing rendered until you type, and
    // the way out is always offered ("Add a new game")
    const derivedSection = document.getElementById('s-derived-section');
    const derivedToggle = document.getElementById('s-derived-toggle');
    const derivedWrap = document.getElementById('s-derived-wrap');
    const derivedInput = document.getElementById('s-derived');
    const derivedLock = document.getElementById('s-derived-lock');
    let derivedReadOnly = false;
    function derivedValid() {
      if (!derivedToggle?.checked || derivedReadOnly) return true;
      return (derivedInput?.value.trim().length ?? 0) >= 2;
    }
    function syncDerivedBox() {
      if (!derivedToggle || !derivedWrap) return;
      derivedWrap.hidden = !derivedToggle.checked;
      if (derivedInput) {
        derivedInput.disabled = derivedReadOnly || !derivedToggle.checked;
        derivedInput.required = Boolean(
          derivedToggle.checked && !derivedReadOnly
        );
      }
    }
    if (derivedToggle) {
      derivedToggle.addEventListener('change', () => {
        syncDerivedBox();
        if (typeof paintPanels === 'function') paintPanels();
      });
    }
    if (derivedInput) {
      derivedInput.addEventListener('input', () => {
        if (typeof paintPanels === 'function') paintPanels();
      });
    }
    syncDerivedBox();

    // ---- the draft: what was typed survives a closed window. Saved to
    // this browser's localStorage on every change (never the movie file,
    // which browsers refuse to restore), restored on the next visit,
    // dropped on a successful submit or on Clear. ----
    var DRAFT_KEY = 'tar-submit-draft';
    var draftNote = document.getElementById('s-draftnote');
    var draftTimer = null;
    function localTodayIso() {
      const now = new Date();
      return (
        now.getFullYear() +
        '-' +
        String(now.getMonth() + 1).padStart(2, '0') +
        '-' +
        String(now.getDate()).padStart(2, '0')
      );
    }
    let defaultCompletedDate = localTodayIso();
    let draftSuspended = false;
    let submitted = false;
    function draftFields() {
      // every named control except files, hidden plumbing and the consent
      // box (that one is signed each time); repeated names become arrays
      var out = {};
      Array.prototype.forEach.call(submitForm.elements || [], function (e) {
        if (
          !e.name ||
          e.type === 'file' ||
          e.type === 'button' ||
          e.type === 'submit'
        )
          return;
        if (
          e.name === 'consent' ||
          e.name === 'game' ||
          e.name === 'goal' ||
          e.name === 'sub'
        )
          return;
        if (e.name === 'derived_from' && e.disabled) return;
        if (e.blank?.()) return;
        var v = e.type === 'checkbox' ? (e.checked ? e.value : '') : e.value;
        if (e.name in out) {
          if (!Array.isArray(out[e.name])) out[e.name] = [out[e.name]];
          out[e.name].push(v);
        } else out[e.name] = v;
      });
      return out;
    }
    function applyDraftFields(fields) {
      // file rows first, so their inputs exist to be filled
      const rowsBox = submitForm.querySelector('.filerows');
      var names = [].concat(fields.file_name || []),
        shas = [].concat(fields.file_sha1 || []);
      if (rowsBox && names.length) {
        rowsBox.querySelectorAll('.filerow').forEach(function (r) {
          r.remove();
        });
        names.forEach(function () {
          rowsBox.querySelector('.addfile').click();
        });
      }
      // and the alternate encode rows, one per link the draft kept. Only
      // when it kept any: an edit comes through here too, with the record's
      // fields, and its rows are already in place
      if ('alt_url' in fields)
        altSet(
          [].concat(fields.alt_url).map(function () {
            return {};
          })
        );
      var seen = {};
      Array.prototype.forEach.call(submitForm.elements, function (e) {
        if (!e.name || !(e.name in fields) || e.type === 'file') return;
        let val = fields[e.name];
        if (Array.isArray(val)) {
          var i = seen[e.name] || 0;
          seen[e.name] = i + 1;
          val = val[i];
          if (val === undefined) return;
        }
        if (e.type === 'checkbox') e.checked = val === e.value;
        else if (e.fill) e.fill(val);
        else e.value = val;
        e.dispatchEvent(new Event('input', { bubbles: false }));
      });
      if (rowsBox && names.length) {
        var shaIns = rowsBox.querySelectorAll('input[name=file_sha1]');
        shas.forEach(function (v, i) {
          if (shaIns[i]) {
            shaIns[i].value = v;
            shaIns[i].dispatchEvent(new Event('input'));
          }
        });
      }
      if (!editRunId && derivedToggle && derivedInput && fields.derived_from) {
        derivedToggle.checked = true;
        derivedInput.value = String(fields.derived_from);
        syncDerivedBox();
      }
      paintKind();
      // the rows are filled now: mark the one main_encode names
      if ('main_encode' in fields) altPaint();
      var pick = submitForm.querySelector('.authpick');
      if (fields.authors && pick && pick.setAuthors)
        pick.setAuthors(fields.authors.split(',').filter(Boolean));
    }
    function stamp(t) {
      var d = new Date(t);
      return (
        d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) +
        ' ' +
        d.toLocaleTimeString(undefined, {
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
        })
      );
    }
    let preserveOtherDraft = false;
    function saveDraft() {
      if (
        editRunId ||
        restoringDraft ||
        preserveOtherDraft ||
        draftSuspended ||
        submitted
      )
        return; // never clobber a draft mid-restore, another game's draft, a cleared form, or an archived run
      // an untouched form is not a draft: the author picker seeds your own
      // name and the completed date defaults to today
      const fields = draftFields();
      const typed = Boolean(
        gameSelect.value ||
          Object.keys(fields).some((k) => {
            if (k === 'authors') {
              return Boolean(fields[k] && fields[k] !== (d.user || ''));
            }
            if (k === 'completed') {
              return Boolean(fields[k] && fields[k] !== defaultCompletedDate);
            }
            return [].concat(fields[k]).some((v) => Boolean(v));
          })
      );
      if (!typed) {
        dropDraft();
        return;
      }
      var data = {
        t: new Date().toISOString(),
        game: gameSelect.value,
        goal: goalSelect.value,
        sub: subSelect.disabled ? '' : subSelect.value,
        fields: fields,
      };
      try {
        localStorage.setItem(DRAFT_KEY, JSON.stringify(data));
      } catch (e) {
        draftNote.hidden = false;
        draftNote.textContent =
          'Could not save draft in browser storage (storage full or blocked).';
        return;
      }
      draftNote.hidden = false;
      draftNote.textContent = 'Draft saved ' + stamp(data.t);
    }
    function dropDraft() {
      if (draftTimer) {
        clearTimeout(draftTimer);
        draftTimer = null;
      }
      try {
        localStorage.removeItem(DRAFT_KEY);
      } catch (_e) {}
      draftNote.hidden = true;
      draftNote.textContent = '';
    }
    // ---- edit mode: the record prefilled, every panel open, the game
    // fixed, category and subcategory the expert's alone, Save instead of
    // Submit, the voiding rules asked before sending ----
    var editRecord = null,
      editMay = null;
    function enterEditMode() {
      byIdS('s-title').textContent = 'Edit run';
      byIdS('s-subtitle').textContent = 'Loading ' + editRunId + '…';
      byIdS('s-editback').hidden = false;
      byIdS('s-editback-link').href = '../runs/' + editRunId + '/';
      byIdS('s-clear').textContent = 'Discard changes';
      byIdS('s-submit').textContent = 'Save changes';
      byIdS('s-draftnote').hidden = true;
      fetch(api + '/api/run/record?run=' + encodeURIComponent(editRunId), {
        credentials: 'include',
      })
        .then(function (r) {
          return r.json();
        })
        .then(function (j) {
          if (!j.ok) {
            byIdS('s-subtitle').textContent =
              j.error || 'could not load the run';
            submitForm.hidden = true;
            return;
          }
          editRecord = j;
          editMay = j.may;
          var run = j.run;
          const canEditRun = Boolean(editMay.author || editMay.expert);
          const canEditAuthors = Boolean(editMay.authors || editMay.author);
          const canEditDerived = Boolean(editMay.derivedFrom);
          if (!(canEditRun || canEditAuthors || canEditDerived)) {
            byIdS('s-subtitle').textContent =
              'Only the authors of ' +
              editRunId +
              ', the experts covering ' +
              j.game.title +
              ', or the Steering Committee may edit it.';
            submitForm.hidden = true;
            return;
          }
          const modeLabel = editMay.author
            ? ''
            : editMay.expert
              ? ' · expert mode'
              : ' · committee mode (authors & attribution)';
          byIdS('s-subtitle').textContent =
            editRunId +
            ' · ' +
            j.game.title +
            ' · by ' +
            run.authors
              .map(function (a) {
                return a.user;
              })
              .join(', ') +
            modeLabel;
          // panel 1: the game is fixed; category and subcategory only for experts
          var expertish = editMay.expert;
          gameTitles[j.game.key] = gameTitles[j.game.key] || j.game.title;
          if (j.categories && Array.isArray(j.categories.dimensions)) {
            const seededGoals = [];
            for (const dim of j.categories.dimensions) {
              for (const o of dim.options || []) {
                seededGoals.push({
                  key: o.key,
                  label: o.label,
                  metrics: o.metrics || null,
                  subcategories: o.subcategories || [],
                });
              }
            }
            goalCache[j.game.key] = seededGoals;
          }
          pendingDraft = {
            game: j.game.key,
            goal: run.category.goal,
            sub: run.category.sub || '',
            fields: {},
          };
          pickGame(j.game.key);
          // A run filed under the wrong game is moved rather than resubmitted,
          // and the game is picked here like it was at submission. It carries
          // its own consequence: another game means another category, and a
          // category change invalidates the verifications, which judged the
          // old goal. Everyone else sees the game and cannot change it.
          document.querySelectorAll('#p-game .createq').forEach(function (e) {
            e.hidden = true;
          });
          // moving a run between games is a covering expert's act alone
          if (!editMay.expert) {
            gamePick.hidden = true;
            gameLocked.hidden = false;
            byIdS('s-gamelockname').textContent = j.game.title;
            gameLocked.innerHTML =
              'Game: <b>' +
              escapeHtml(j.game.title) +
              '</b> ' +
              '(an expert covering both games moves a run to another one)';
            if (systemSelect) systemSelect.disabled = true;
          }
          if (!expertish) {
            goalSelect.disabled = true;
            subSelect.disabled = true;
          }
          // panel 2 and on: the record
          submitForm.querySelector('[name=encode]').value =
            ((run.encodes || [])[0] || {}).url || '';
          submitForm
            .querySelector('[name=encode]')
            .dispatchEvent(new Event('input'));
          // and the alternates the run has beside it, in their order
          altSet((run.encodes || []).slice(1));
          var pick = submitForm.querySelector('.authpick');
          if (pick && pick.setAuthors)
            pick.setAuthors(
              run.authors.map(function (a) {
                return a.user;
              })
            );
          if (!canEditAuthors) {
            pick.querySelector('.authsearch').disabled = true;
            pick.querySelectorAll('.authx').forEach(function (x) {
              x.disabled = true;
            });
          }
          if (derivedSection && derivedToggle && derivedInput) {
            const existingDerived = (run.derivedFrom || '').trim();
            derivedToggle.checked = Boolean(existingDerived);
            derivedInput.value = existingDerived;
            if (!canEditDerived) {
              derivedReadOnly = true;
              derivedToggle.disabled = true;
              if (existingDerived) {
                if (derivedLock) derivedLock.hidden = false;
              } else {
                derivedSection.hidden = true;
              }
            } else {
              derivedReadOnly = false;
              derivedToggle.disabled = false;
              if (derivedLock) derivedLock.hidden = true;
            }
            syncDerivedBox();
          }
          var compInp = submitForm.querySelector('[name=completed]');
          if (compInp) {
            if (compInp.fill) compInp.fill(run.completed || '');
            else compInp.value = run.completed || '';
          }

          // the designated "You may also like" picks: search-as-you-type
          byIdS('s-relatedwrap').hidden = false;
          var relatedSeen = [];
          var relatedList = document.getElementById('s-relatedlist');
          var relatedPick = armMultiPick(
            submitForm,
            'related',
            's-relatedlist',
            function () {
              return relatedSeen;
            },
            function (q) {
              return searchArchive('runs', q).then(function (items) {
                relatedList.innerHTML = '';
                items.forEach(function (it) {
                  if (it.value === editRunId) return;
                  if (relatedSeen.indexOf(it.value) < 0)
                    relatedSeen.push(it.value);
                  var o = document.createElement('option');
                  o.value = it.value;
                  o.label = it.item ? it.item.title : it.value;
                  relatedList.appendChild(o);
                });
              });
            }
          );
          (run.related || []).forEach(function (v) {
            if (relatedSeen.indexOf(v) < 0) relatedSeen.push(v);
          });
          if (relatedPick) relatedPick.set(run.related || []);

          // the movie file stays unless an author or covering expert replaces it
          movieInput.required = false;
          if (!run.movie) {
            byIdS('s-movielabel').textContent =
              'The movie file, if this run has one after ' +
              'all (optional; adding it stops the run being video-only)';
          } else if (editMay.author || expertish) {
            byIdS('s-movielabel').textContent =
              'Replace the movie file (optional; the current one stays unless you pick another)';
          } else {
            movieWrap.hidden = true;
          }
          var movieSec =
            run.movie && run.movie.frames && run.movie.fps
              ? run.movie.frames / run.movie.fps
              : j.seconds || null;
          movieInfo = run.videoOnly
            ? null
            : {
                parsed: !!(run.movie && run.movie.frames),
                frames: (run.movie || {}).frames,
                seconds: movieSec,
                format: (run.movie || {}).format,
              };
          submitForm.querySelector('[name=emulator]').value =
            (run.contract || {}).emulator || '';
          updateEmulatorAssistant(systemOf(j.game.key));
          syncPresetFromInput();
          var files =
            (run.contract || {}).files ||
            ((run.contract || {}).rom ? [run.contract.rom] : []);
          var rowsBox = submitForm.querySelector('.filerows');
          files.forEach(function (f) {
            rowsBox.querySelector('.addfile').click();
            var rows = rowsBox.querySelectorAll('.filerow');
            var row = rows[rows.length - 1];
            row.querySelector('[name=file_name]').value = f.name || '';
            row.querySelector('[name=file_sha1]').value = f.sha1 || '';
          });
          existingAttachments = (run.attachments || []).map(function (a) {
            var p = a.file || '';
            var fn = p.indexOf('/') >= 0 ? p.split('/').pop() : p;
            return { name: fn, file: a.file, role: a.role || 'supplementary' };
          });
          deletedAttachments = new Set();
          replacedAttachments = new Map();
          stagedAttachments = [];
          renderAttachments();
          (run.contentWarnings || []).forEach(function (w) {
            var b = submitForm.querySelector(
              '[name=content_warnings][value="' + w + '"]'
            );
            if (b) b.checked = true;
          });
          // pre-fill notes from backend raw text (the stored markup, not
          // any rendered form); done before paintPanels opens the panels
          var notesArea = submitForm.querySelector('[name=notes]');
          if (notesArea) {
            notesArea.value = j.notes || '';
            notesArea.dispatchEvent(new Event('input', { bubbles: true }));
            // notes carried over from an older run are already upgraded; say
            // so only when something could not be carried over exactly
            var upgradeNotes = j.notesWarnings || [];
            if (upgradeNotes.length) {
              var upgradeBox = document.createElement('div');
              upgradeBox.className = 'warnbox';
              upgradeBox.textContent =
                'These notes were carried over to the current formatting. ' +
                'Please check them before saving: ' +
                upgradeNotes.join(' ');
              notesArea.parentNode.insertBefore(upgradeBox, notesArea);
            }
          }
          if (run.goalDescription)
            submitForm.querySelector('[name=goal_description]').value =
              run.goalDescription;
          if (!editMay.author) {
            byIdS('s-why').hidden = false;
            submitForm.querySelector('[name=reason]').required = true;
          }
          submitForm
            .querySelector('[name=consent]')
            .closest('label').hidden = true;
          submitForm.querySelector('[name=consent]').checked = true;
          // every panel open: the record is complete by definition
          for (var i = 1; i <= 6; i++) revealed[i] = true;
          previewed = true;
          editStatedTime(run, j.seconds);
          // make the archived time importable from the dropdown too
          if (j.seconds && timeImportSel) {
            recordSeconds = j.seconds;
            recordSecondsSource = j.secondsSource || null;
            if (!timeImportSel.querySelector('[value=record]')) {
              var recOpt = document.createElement('option');
              recOpt.value = 'record';
              timeImportSel.appendChild(recOpt);
            }
          }
          paintKind();
          if (!canEditRun && (canEditAuthors || canEditDerived)) {
            // Steering Committee without a covering expert scope edits only the author list and derivative attribution.
            for (const ctrl of submitForm.querySelectorAll(
              'input, select, textarea, button'
            )) {
              if (
                ctrl.closest('.authpick') ||
                (canEditDerived && ctrl.closest('#s-derived-section')) ||
                ctrl.name === 'reason' ||
                ctrl.id === 's-submit' ||
                ctrl.id === 's-clear'
              )
                continue;
              ctrl.disabled = true;
            }
            syncDerivedBox();
            movieWrap.hidden = true;
          }
          paintPanels();
        })
        .catch(function () {
          byIdS('s-subtitle').textContent = 'could not reach the archivist';
        });
    }
    function editStatedTime(run, sec) {
      // prefer the backend-computed seconds (includes system-fps fallback
      // for legacy runs that never stored fps in their movie metadata);
      // fall back to the run's own stated duration or frames-derived value
      if (!sec && run.duration) sec = run.duration;
      if (!sec && run.movie && run.movie.frames && run.movie.fps)
        sec = run.movie.frames / run.movie.fps;
      if (!sec && movieInfo && movieInfo.seconds) sec = movieInfo.seconds;
      if (!sec) return;
      setTime(sec);
      composeTime();
    }
    function byIdS(id) {
      return document.getElementById(id);
    }

    // ---- the panels: each unfolds once the one before is complete, and
    // stays open from then on; the same rule unfolds a restored draft ----
    var panels = Array.prototype.slice.call(
      submitForm.querySelectorAll('.panel')
    );
    var revealed = { 1: true };
    var previewed = false;
    // why a step is not done, in a few words (the first broken step is
    // named beside Submit once later panels are open)
    function isAuthorsOnlyEdit() {
      return Boolean(
        editRunId &&
          editMay &&
          !(editMay.author || editMay.expert) &&
          (editMay.authors || editMay.derivedFrom)
      );
    }
    function panelWhy(step) {
      if (isAuthorsOnlyEdit()) {
        if (step === 2) {
          if (!submitForm.querySelector('[name=authors]').value)
            return 'name at least one author';
          if (!derivedValid())
            return 'describe the source work and original authors (at least 2 characters)';
        }
        if (step === 6) return 'say why, publicly (at least 2 characters)';
        return '';
      }
      if (step === 1) {
        if (!gameSelect.value) return 'pick the game';
        if (!goalSelect.value) return 'pick the category';
        if (!subWrap.hidden && !subSelect.value) return 'pick the subcategory';
        return 'describe what the run does';
      }
      if (step === 2)
        return document.getElementById('enc-status').className !== 'enc-good'
          ? 'the encode link is not valid'
          : altsProblem() ||
              (!submitForm.querySelector('[name=authors]').value
                ? 'name at least one author'
                : 'describe the source work and original authors (at least 2 characters)');
      if (step === 3)
        return (
          movieInfo?.error ||
          'the movie file could not be checked; pick it again or remove it'
        );
      if (step === 4)
        return timeStatedNeeded() &&
          !/^(\d+:)?\d{1,2}:\d{2}/.test(document.getElementById('s-time').value)
          ? 'state the time'
          : 'every value the category ranks by is needed';
      if (step === 5)
        return 'write your notes, or press Preview to go on without any';
      if (step === 6)
        return editRunId
          ? 'say why, publicly (at least 2 characters)'
          : 'tick the agreement';
      return '';
    }
    var panelNames = {
      1: 'Game and category',
      2: 'The run',
      3: 'Reproduction information',
      4: 'Scoring',
      5: 'Submission notes',
      6: 'Agreement',
    };
    function panelDone(step) {
      if (isAuthorsOnlyEdit()) {
        if (step === 2)
          return (
            Boolean(submitForm.querySelector('[name=authors]').value) &&
            derivedValid()
          );
        if (step === 6)
          return (
            submitForm.querySelector('[name=reason]').value.trim().length >= 2
          );
        return true;
      }
      if (step === 1) {
        if (!gameSelect.value || !goalSelect.value) return false;
        if (!subWrap.hidden && !subSelect.value) return false;
        return !(
          goalSelect.value === 'unclassified' &&
          !submitForm.querySelector('[name=goal_description]').value.trim()
        );
      }
      if (step === 2) {
        return (
          document.getElementById('enc-status').className === 'enc-good' &&
          !altsProblem() &&
          !!submitForm.querySelector('[name=authors]').value &&
          derivedValid()
        );
      }
      if (step === 3) {
        // Everything here is optional, and an unreadable file is a warning
        // and never a refusal: the archive keeps it exactly as it is. So
        // this waits for the archivist to have LOOKED at the movie (without
        // refusing it), not for it to have parsed every detail.
        if (movieInput.files?.[0])
          return !movieChecking && movieInfo !== null && !movieInfo.error;
        return true;
      }
      if (step === 4) {
        // every value the category ranks by: stated metrics, and the time
        // whenever the category ranks by it (typed, or imported on demand)
        var ok = Array.prototype.every.call(
          submitForm.querySelectorAll('#s-mfields input[type=hidden]'),
          function (h) {
            return h.value !== '' && !isNaN(+h.value);
          }
        );
        if (
          timeStatedNeeded() &&
          !/^(\d+:)?\d{1,2}:\d{2}/.test(document.getElementById('s-time').value)
        )
          ok = false;
        return ok;
      }
      // notes that are written count; Preview stays the way on with none
      if (step === 5)
        return (
          previewed || !!submitForm.querySelector('[name=notes]').value.trim()
        );
      if (step === 6)
        return editRunId
          ? editMay && editMay.author
            ? true
            : submitForm.querySelector('[name=reason]').value.trim().length >= 2
          : submitForm.querySelector('[name=consent]').checked;
      return false;
    }
    // Whether a step is waiting on an in-flight check (encode verification or
    // movie inspection): waiting pauses Submit without flagging the step red.
    const panelWaiting = (step) => {
      if (isAuthorsOnlyEdit()) return false;
      if (step === 2) {
        const encEl = document.getElementById('enc-status');
        if (encEl?.className === 'enc-wait') return true;
        return altRows().some((row) => row.dataset.checking === '1');
      }
      if (step === 3) return movieChecking;
      return false;
    };
    const panelWaitingWhy = (step) => {
      if (step === 2) return 'checking the encode link\u2026';
      if (step === 3) return 'reading the movie file\u2026';
      return '';
    };
    // ---- alternate encodes: rows beside the verification encode ----
    // Each row is a link with the title and description the run page's
    // selector shows for it. The rows are plain named inputs, so a new run
    // sends them with the form and a draft keeps them; an edit states them
    // as a whole. A link is checked the way the verification encode is, by
    // the archivist. One row may be made main: the hidden main_encode field
    // names its link (empty: the verification encode is the main one), so
    // it travels with the form and the draft too. These are declarations on
    // purpose: a draft or a record may fill the rows before the lines below
    // them have run.
    function altRows() {
      return Array.prototype.slice.call(
        document.querySelectorAll('#s-altenc-list .altenc')
      );
    }
    function altFields(row) {
      return {
        url: row.querySelector('[name=alt_url]'),
        title: row.querySelector('[name=alt_title]'),
        desc: row.querySelector('[name=alt_desc]'),
        status: row.querySelector('.altenc-status'),
      };
    }
    function altSay(row, text, cls) {
      var status = altFields(row).status;
      status.textContent = text;
      status.className = 'altenc-status' + (cls ? ' ' + cls : '');
    }
    // what is wrong with a row, in a few words; '' when nothing is. A row
    // left wholly empty is no row at all.
    function altProblem(row) {
      var f = altFields(row);
      var url = f.url.value.trim();
      if (!url && !f.title.value.trim() && !f.desc.value.trim()) return '';
      if (!url) return 'an alternate encode has no link';
      if (row.dataset.checked !== url)
        return 'an alternate encode link is still being checked';
      if (row.dataset.good !== '1')
        return 'an alternate encode link is not valid';
      // an alternate that came without a title (an imported run's second
      // link) may stay as it came; one the member states needs its title
      if (!f.title.value.trim() && row.dataset.untitled !== url)
        return 'an alternate encode has no title';
      return '';
    }
    function altsProblem() {
      var rows = altRows();
      for (var i = 0; i < rows.length; i++) {
        var why = altProblem(rows[i]);
        if (why) return why;
      }
      return '';
    }
    function altCheck(row) {
      var f = altFields(row);
      var url = f.url.value.trim();
      row.dataset.checked = '';
      row.dataset.good = '';
      row.dataset.checking = '';
      if (!url) {
        altSay(row, '', '');
        paintPanels();
        return;
      }
      var verifyInp = document.getElementById('s-encode');
      if (verifyInp && verifyInp.value.trim() === url) {
        row.dataset.checked = url;
        row.dataset.thumb = '';
        altSay(row, '✗ this is the verification encode', 'enc-bad');
        paintPanels();
        return;
      }
      if (
        editRecord?.run &&
        (editRecord.run.encodes || []).slice(1).some((e) => e && e.url === url)
      ) {
        row.dataset.checking = '';
        row.dataset.checked = url;
        row.dataset.good = '1';
        altSay(row, '✓ archived encode', 'enc-good');
        paintPanels();
        return;
      }
      row.dataset.checking = '1';
      altSay(row, 'checking…', '');
      paintPanels();
      fetch(api + '/api/encode/check?url=' + encodeURIComponent(url), {
        credentials: 'include',
      })
        .then(function (r) {
          return r.json();
        })
        .then(function (j) {
          if (f.url.value.trim() !== url) return; // the field moved on
          row.dataset.checking = '';
          row.dataset.checked = url;
          row.dataset.good = j.ok ? '1' : '';
          row.dataset.thumb = j.ok && j.thumb ? j.thumb : '';
          altSay(
            row,
            j.ok
              ? '✓ ' + j.name
              : '✗ ' + (j.error || 'that link does not work'),
            j.ok ? 'enc-good' : 'enc-bad'
          );
          paintPanels();
        })
        .catch(function () {
          if (f.url.value.trim() !== url) return;
          row.dataset.checking = '';
          row.dataset.checked = url;
          altSay(
            row,
            '✗ could not reach the archivist to check the link',
            'enc-bad'
          );
          paintPanels();
        });
    }
    // the alternate made main: the row whose link main_encode names
    function altMainInput() {
      return document.getElementById('s-main-encode');
    }
    function altMainRow() {
      return altRows().filter(function (row) {
        return row.classList.contains('altenc-main');
      })[0];
    }
    // the first row cannot go up, the last cannot go down, and a run takes
    // five alternates at most. The row main_encode names is marked, and a
    // name no row answers to any more (its row was removed) is let go.
    function altPaint() {
      var rows = altRows();
      var mainInp = altMainInput();
      var mainUrl = mainInp ? mainInp.value.trim() : '';
      var marked = false;
      rows.forEach(function (row, i) {
        row.querySelector('.orderbtn.up').disabled = i === 0;
        row.querySelector('.orderbtn.down').disabled = i === rows.length - 1;
        var isMain =
          !marked && !!mainUrl && altFields(row).url.value.trim() === mainUrl;
        if (isMain) marked = true;
        row.classList.toggle('altenc-main', isMain);
        var btn = row.querySelector('.altenc-promote');
        btn.setAttribute('aria-pressed', isMain ? 'true' : 'false');
        btn.textContent = isMain ? 'Main' : 'Make main';
        btn.title = isMain
          ? 'The run page opens on this encode and its thumbnail stands for the run. Press again to make the verification encode the main one'
          : 'Show this encode first on the run page and use its thumbnail for the run; the verification encode stays the one verified';
      });
      if (mainInp && mainUrl && !marked) mainInp.value = '';
      var add = document.getElementById('s-altenc-add');
      if (add) {
        add.disabled = rows.length >= 5;
        add.title =
          rows.length >= 5 ? 'A run takes five alternate encodes at most' : '';
      }
    }
    function altChanged() {
      altPaint();
      submitForm.dispatchEvent(new Event('input', { bubbles: true }));
    }
    function altAdd(entry) {
      var list = document.getElementById('s-altenc-list');
      var tpl = document.getElementById('s-altenc-tpl');
      if (!list || !tpl || altRows().length >= 5) return null;
      var row = tpl.content.firstElementChild.cloneNode(true);
      var f = altFields(row);
      if (entry) {
        f.url.value = entry.url || '';
        f.title.value = entry.title || '';
        f.desc.value = entry.description || '';
        if (entry.url && !entry.title) row.dataset.untitled = entry.url;
      }
      f.url.addEventListener('input', function () {
        // the main one stays main under its new link
        var mainInp = altMainInput();
        if (mainInp && row.classList.contains('altenc-main'))
          mainInp.value = f.url.value.trim();
        row.dataset.checking = f.url.value.trim() ? '1' : '';
        clearTimeout(row.altTimer);
        row.altTimer = setTimeout(function () {
          altCheck(row);
        }, 400);
      });
      row.querySelector('.orderbtn.up').addEventListener('click', function () {
        if (row.previousElementSibling)
          list.insertBefore(row, row.previousElementSibling);
        altChanged();
      });
      row
        .querySelector('.orderbtn.down')
        .addEventListener('click', function () {
          if (row.nextElementSibling)
            list.insertBefore(row.nextElementSibling, row);
          altChanged();
        });
      row.querySelector('.altenc-rm').addEventListener('click', function () {
        row.remove();
        altChanged();
      });
      // this one becomes the main encode: the run page opens on it and its
      // thumbnail stands for the run. Nothing moves, the verification
      // encode least of all; pressed again, the verification encode is the
      // main one once more.
      row
        .querySelector('.altenc-promote')
        .addEventListener('click', function () {
          var mainInp = altMainInput();
          var mine = f.url.value.trim();
          if (!mainInp) return;
          if (row.classList.contains('altenc-main')) mainInp.value = '';
          else if (mine) mainInp.value = mine;
          else {
            altSay(row, '✗ give this encode its link first', 'enc-bad');
            return;
          }
          altChanged();
        });
      list.appendChild(row);
      altPaint();
      // checked once whoever is filling the form has finished: a record
      // being loaded has not set the rest of the form up yet
      if (f.url.value.trim())
        setTimeout(function () {
          altCheck(row);
        }, 0);
      return row;
    }
    // the rows as a record or a draft has them, with the one marked main
    function altSet(entries) {
      altRows().forEach(function (row) {
        clearTimeout(row.altTimer);
        row.remove();
      });
      (entries || []).forEach(altAdd);
      var mainInp = altMainInput();
      if (mainInp)
        mainInp.value =
          (
            (entries || []).filter(function (e) {
              return e && e.main;
            })[0] || {}
          ).url || '';
      altPaint();
    }
    var altAddBtn = document.getElementById('s-altenc-add');
    if (altAddBtn)
      altAddBtn.addEventListener('click', function () {
        var row = altAdd();
        if (row) altFields(row).url.focus();
      });
    function paintPanels() {
      var chain = true; // a step counts only with every step before it
      var broken = null; // the first step that is open, not waiting, and not done
      var waiting = null; // the first step waiting on an in-flight check
      panels.forEach(function (pn) {
        var step = +pn.dataset.step;
        var chainBefore = chain;
        var done = chain && panelDone(step);
        if (done && step < 6) revealed[step + 1] = true;
        pn.classList.toggle('folded', !revealed[step]);
        pn.classList.toggle('done', done);
        // the first step undone while later ones are open: say so on its
        // badge unless it is actively checking (uploading a movie or
        // verifying an encode link should never flash red; #124).
        // a plain yes or no: toggle(name, undefined) flips the class on
        // every call, which made the badge blink with each keystroke (#107)
        var later = !!revealed[step + 1];
        var wait = !!(chainBefore && !done && panelWaiting(step));
        var bad = !!(chainBefore && !done && !wait && revealed[step] && later);
        pn.classList.toggle('broken', bad);
        if (bad && !broken) broken = step;
        if (wait && !waiting) waiting = step;
        chain = done;
      });
      // Submit only once every step is done (the movie is optional; a
      // restored draft cannot carry a file, so one is re-picked if wanted)
      var sb = document.getElementById('s-submit');
      if (sb && !sb.dataset.sent) sb.disabled = !chain;
      var need = document.getElementById('s-need');
      if (need) {
        var why = broken
          ? 'Step ' +
            broken +
            ' (' +
            panelNames[broken] +
            ') needs attention: ' +
            panelWhy(broken) +
            '.'
          : waiting
            ? 'Step ' +
              waiting +
              ' (' +
              panelNames[waiting] +
              '): ' +
              panelWaitingWhy(waiting)
            : '';
        need.hidden = !why;
        need.classList.toggle('waiting', !broken && !!waiting);
        need.textContent = why;
      }
    }
    function scheduleDraft() {
      if (
        editRunId ||
        restoringDraft ||
        preserveOtherDraft ||
        draftSuspended ||
        submitted
      )
        return;
      clearTimeout(draftTimer);
      draftTimer = setTimeout(saveDraft, 300);
    }
    submitForm.addEventListener('input', paintPanels);
    submitForm.addEventListener('change', paintPanels);
    submitForm.addEventListener('input', scheduleDraft);
    submitForm.addEventListener('change', scheduleDraft);
    window.addEventListener('pagehide', () => {
      if (draftTimer && !draftSuspended && !submitted) {
        clearTimeout(draftTimer);
        draftTimer = null;
        saveDraft();
      }
    });
    window.addEventListener('pageshow', (ev) => {
      if (!ev?.persisted || editRunId) return;
      if (submitted) {
        submitted = false;
        draftSuspended = false;
        submitForm.hidden = false;
        resetSubmitForm();
      }
    });
    document.getElementById('s-clear').addEventListener('click', () => {
      if (
        !window.confirm(
          editRunId
            ? 'Discard your changes and reload the archived record?'
            : 'Clear every field and discard the saved draft?'
        )
      )
        return;
      if (editRunId) {
        submitFormDirty = false;
        if (typeof submitForm.reset === 'function') submitForm.reset();
        if (movieInput) movieInput.value = '';
        location.reload();
        return;
      }
      dropDraft();
      submitted = false;
      draftSuspended = false;
      resetSubmitForm();
      try {
        const u = new URL(location.href);
        if (u.searchParams.has('game')) {
          u.searchParams.delete('game');
          history.replaceState(null, '', u.pathname + u.search + u.hash);
        }
      } catch (_e) {}
    });
    function restoreDraft(forPresetGame) {
      var d = null;
      try {
        d = JSON.parse(localStorage.getItem(DRAFT_KEY) || 'null');
      } catch (e) {}
      if (!d || !d.t || Date.now() - Date.parse(d.t) > 30 * 86400000)
        return false;
      // Do not overwrite another game's draft when opening ?game=B directly.
      if (forPresetGame && d.game && d.game !== forPresetGame) {
        preserveOtherDraft = true;
        draftNote.hidden = false;
        draftNote.textContent =
          'A saved draft for ' +
          (gameTitles[d.game] || d.game) +
          ' is kept in browser storage.';
        return false;
      }
      draftNote.hidden = false;
      draftNote.textContent = 'Draft saved ' + stamp(d.t) + ' (restored)';
      // Restore non-category fields immediately so a slow or failed
      // /api/categories call can never leave fields blank and overwrite storage.
      restoringDraft = true;
      applyDraftFields(d.fields || {});
      if (d.game && gameTitles[d.game]) {
        pendingDraft = d; // goal/sub/metric fields re-apply once categories arrive
        pickGame(d.game);
      } else {
        restoringDraft = false;
      }
      paintPanels();
      return true;
    }

    var gamePick = document.getElementById('s-gamepick');
    var gameSearch = document.getElementById('s-gamesearch');
    var gameList = gamePick.querySelector('.gamelist');
    var gameLocked = document.getElementById('s-gamelocked');
    var gameKeys = Object.keys(gameTitles);

    // ---- the system comes first, and narrows the games below it ----
    // A game key IS system/slug, so the filter needs nothing the page does
    // not already carry. Empty means every system, which is what somebody
    // who knows the game's name wants.
    var systemNames = {};
    try {
      systemNames = JSON.parse(
        document.getElementById('systemdata').textContent
      );
    } catch (e) {
      systemNames = {};
    }
    var systemSelect = document.getElementById('s-system');
    function fillSystems(selected) {
      if (!systemSelect) return;
      var keys = Object.keys(systemNames).sort(function (a, b) {
        return systemNames[a].toLowerCase() < systemNames[b].toLowerCase()
          ? -1
          : 1;
      });
      systemSelect.innerHTML = '';
      var every = document.createElement('option');
      every.value = '';
      every.textContent = 'Every system';
      systemSelect.appendChild(every);
      keys.forEach(function (k) {
        var o = document.createElement('option');
        o.value = k;
        o.textContent = systemNames[k];
        systemSelect.appendChild(o);
      });
      systemSelect.value = selected || '';
    }
    fillSystems('');
    function systemOf(key) {
      return String(key).split('/')[0];
    }
    onArchiveBroadcast((ev) => {
      if (!ev?.type) return;
      if (ev.type === 'game-created' && ev.game && !gameTitles[ev.game]) {
        const sys = systemOf(ev.game);
        const sysLabel = systemNames[sys] || sys.toUpperCase();
        gameTitles[ev.game] = `${sysLabel} · ${ev.title || ev.game}`;
        gameKeys.push(ev.game);
      } else if (
        (ev.type === 'category-created' || ev.type === 'game-updated') &&
        ev.game
      ) {
        delete goalCache[ev.game];
        if (gameSelect.value === ev.game) loadGoals();
      }
    });
    function pickGame(key) {
      gameSelect.value = key;
      gameSearch.value = gameTitles[key];
      gameList.hidden = true;
      if (systemSelect && gameTitles[key]) systemSelect.value = systemOf(key);
      loadGoals();
      updateEmulatorAssistant(systemOf(key));
    }
    function fillGameList() {
      var q = gameSearch.value.trim().toLowerCase();
      var sys = systemSelect ? systemSelect.value : '';
      gameList.innerHTML = '';
      var pool = gameKeys.filter(function (k) {
        return !sys || systemOf(k) === sys;
      });
      // with a system chosen the list is worth showing unprompted: it is
      // short, and it is the answer to "what is already here?"
      var rows = q
        ? pool.filter(function (k) {
            return (
              gameTitles[k].toLowerCase().indexOf(q) >= 0 || k.indexOf(q) >= 0
            );
          })
        : sys
          ? pool
          : [];
      rows.slice(0, 12).forEach(function (k) {
        var row = el('div', 'authopt', gameTitles[k]);
        row.addEventListener('mousedown', function (ev) {
          ev.preventDefault();
          pickGame(k);
        });
        gameList.appendChild(row);
      });
      if (sys && !rows.length) {
        gameList.appendChild(
          el(
            'div',
            'authopt authnone',
            q
              ? 'no game of that name on this system yet'
              : 'no games on this system yet: create the game first'
          )
        );
      }
      gameList.hidden = false;
    }
    if (systemSelect)
      systemSelect.addEventListener('change', function () {
        // a game from another system is no longer the one being submitted
        if (
          gameSelect.value &&
          systemSelect.value &&
          systemOf(gameSelect.value) !== systemSelect.value
        ) {
          gameSelect.value = '';
          gameSearch.value = '';
          fillGoals([]);
        }
        paintPanels();
        updateEmulatorAssistant(systemSelect.value);
      });

    // ---- a machine nobody has listed yet, added from here ----
    var addSystemBtn = document.getElementById('s-addsystem');
    if (addSystemBtn) {
      var newBox = document.getElementById('s-newsystem');
      var newName = document.getElementById('s-newsystem-name');
      var newKey = document.getElementById('s-newsystem-key');
      var newMsg = document.getElementById('s-newsystem-msg');
      var newGo = document.getElementById('s-newsystem-go');
      function keyFor(name) {
        return name
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, '-')
          .replace(/^-+|-+$/g, '')
          .slice(0, 24)
          .replace(/-+$/, '');
      }
      addSystemBtn.addEventListener('click', function () {
        newBox.hidden = !newBox.hidden;
        if (!newBox.hidden) newName.focus();
      });
      newName.addEventListener('input', function () {
        newKey.textContent = keyFor(newName.value) || 'the-system-name';
      });
      newGo.addEventListener('click', function () {
        var name = newName.value.trim();
        if (name.length < 2) {
          note(newMsg, 'the name, as people write it', false);
          return;
        }
        var fd = new FormData();
        fd.append('name', name);
        post('/api/system/create', fd, newGo).then(function (res) {
          if (res.ok && res.j.ok) {
            systemNames[res.j.key] = res.j.system.name;
            fillSystems(res.j.key);
            note(
              newMsg,
              res.j.system.name +
                ' is a system here now, as ' +
                res.j.key +
                '. Create the game on it, then come back.',
              true
            );
            newName.value = '';
            fillGameList();
            paintPanels();
          } else note(newMsg, res.j.error || 'something went wrong', false);
        });
      });
    }
    gameSearch.addEventListener('input', fillGameList);
    gameSearch.addEventListener('focus', fillGameList);
    gameSearch.addEventListener('blur', function () {
      setTimeout(function () {
        gameList.hidden = true;
      }, 150);
    });

    // live encode check: the thumbnail is derived from the encode, so the
    // link is validated as it is typed — preview frame + green check
    var encodeInput = document.getElementById('s-encode');
    var encodeCheck = document.getElementById('enc-check');
    var encodeThumb = document.getElementById('enc-thumb');
    var encodeStatus = document.getElementById('enc-status');
    // by id, never by class: 'button.btn' picks the FIRST such button in
    // the form, which is Preview, so the encode check disabled Preview on
    // load and left Submit ungated (the same mistake broke double-submit)
    var submitBtn = document.getElementById('s-submit');
    var encTimer = null;

    function resetSubmitForm(opts) {
      const keepMsg = Boolean(opts?.keepMsg);
      const keepSent = Boolean(opts?.keepSent);
      const prevSuspended = draftSuspended;
      draftSuspended = true;
      try {
        if (draftTimer) {
          clearTimeout(draftTimer);
          draftTimer = null;
        }
        if (encTimer) {
          clearTimeout(encTimer);
          encTimer = null;
        }
        pendingDraft = null;
        restoringDraft = false;
        preserveOtherDraft = false;
        submitFormDirty = false;
        submitting = false;

        if (typeof submitForm.reset === 'function') submitForm.reset();

        // Panel 1: system, game, category, subcategory, unclassified
        if (systemSelect) systemSelect.value = '';
        if (newBox) newBox.hidden = true;
        if (newName) newName.value = '';
        if (newKey) newKey.textContent = 'the-system-name';
        if (newMsg) {
          newMsg.hidden = true;
          newMsg.textContent = '';
        }
        gameSelect.value = '';
        if (gameSearch) gameSearch.value = '';
        if (gameList) {
          gameList.hidden = true;
          gameList.innerHTML = '';
        }
        if (gamePick) gamePick.hidden = false;
        if (gameLocked) gameLocked.hidden = true;
        curMetrics = null;
        const createCategoryBtn = document.getElementById('s-createcat');
        if (createCategoryBtn) {
          createCategoryBtn.removeAttribute('href');
          createCategoryBtn.setAttribute('aria-disabled', 'true');
        }
        const unclInput = submitForm.querySelector('[name=goal_description]');
        if (unclInput) unclInput.value = '';
        fillGoals([]);

        // Panel 2: encodes, alternates, authors, derivative attribution, completed date
        if (encodeInput) encodeInput.value = '';
        encodeSeconds = null;
        if (encodeCheck) encodeCheck.hidden = true;
        if (encodeThumb) {
          encodeThumb.hidden = true;
          encodeThumb.removeAttribute('src');
        }
        if (encodeStatus) {
          encodeStatus.textContent = '';
          encodeStatus.className = '';
        }
        altSet([]);
        const mainInp = altMainInput();
        if (mainInp) mainInp.value = '';
        const relatedInp = submitForm.querySelector('[name=related]');
        if (relatedInp) relatedInp.value = '';
        const pick = submitForm.querySelector('.authpick');
        if (pick?.setAuthors) pick.setAuthors(d.user ? [d.user] : []);
        const authSearch = pick?.querySelector('.authsearch');
        if (authSearch) authSearch.value = '';
        const authList = pick?.querySelector('.authlist');
        if (authList) authList.hidden = true;
        if (derivedToggle) derivedToggle.checked = false;
        if (derivedInput) derivedInput.value = '';
        derivedReadOnly = false;
        if (derivedLock) derivedLock.hidden = true;
        syncDerivedBox();
        defaultCompletedDate = localTodayIso();
        const completedInp = document.getElementById('s-completed');
        if (completedInp) {
          if (completedInp.fill) completedInp.fill(defaultCompletedDate);
          else completedInp.value = defaultCompletedDate;
        }

        // Panel 3: movie file, tool/emulator, ROM/source files, attachments
        movieReq++;
        movieInfo = null;
        movieChecking = false;
        autoFrom = null;
        autoFilled = {};
        if (movieInput) {
          movieInput.value = '';
          if (Array.isArray(movieInput.files)) movieInput.files = [];
        }
        if (movieNote) {
          movieNote.hidden = true;
          movieNote.textContent = '';
          movieNote.className = 'rules fullw';
        }
        setMovieMark('', '');
        if (emuInput) emuInput.value = '';
        if (emuPresetSel) emuPresetSel.value = '';
        updateEmulatorAssistant('');
        syncPresetFromInput();
        if (fileRowsOf.submitform?.clear) fileRowsOf.submitform.clear();
        stagedAttachments = [];
        existingAttachments = [];
        deletedAttachments = new Set();
        replacedAttachments = new Map();
        replaceTargetName = null;
        if (attInput) attInput.value = '';
        if (attReplaceInput) attReplaceInput.value = '';
        setAttError(null);
        renderAttachments();

        // Panel 4: stated metrics and time
        for (const seg of timeSegments) {
          if (seg) seg.value = '';
        }
        if (timeField) timeField.value = '';
        if (timeImportSel) timeImportSel.value = '';
        if (encTimeWarn) encTimeWarn.hidden = true;
        recordSeconds = null;
        recordSecondsSource = null;
        msUserEdited = false;
        msActiveLead = '';
        msActiveTrail = '';
        hideMsPopup();
        buildMetricFields();

        // Panel 5: content warnings, notes, formatting dialogs, preview
        for (const cb of submitForm.querySelectorAll(
          'input[name=content_warnings]'
        )) {
          cb.checked = false;
        }
        const notesArea = submitForm.querySelector('[name=notes]');
        if (notesArea) notesArea.value = '';
        const nfLinkDlg = document.getElementById('nf-link-dialog');
        if (nfLinkDlg) nfLinkDlg.hidden = true;
        const nfTableDlg = document.getElementById('nf-table-dialog');
        if (nfTableDlg) nfTableDlg.hidden = true;
        previewed = false;
        const pv = document.getElementById('s-preview');
        if (pv) pv.hidden = true;
        const pvPoster = document.getElementById('pv-poster');
        if (pvPoster) pvPoster.hidden = true;
        const pvThumb = document.getElementById('pv-thumb');
        if (pvThumb) pvThumb.removeAttribute('src');
        for (const id of ['pv-title', 'pv-chips', 'pv-authors', 'pv-notes']) {
          const node = document.getElementById(id);
          if (node) node.textContent = '';
        }

        // Panel 6: consent, reason, status, panel fold state
        const consentCb = submitForm.querySelector('[name=consent]');
        if (consentCb) consentCb.checked = false;
        const reasonInp = submitForm.querySelector('[name=reason]');
        if (reasonInp) reasonInp.value = '';
        if (!keepSent && submitBtn) {
          delete submitBtn.dataset.sent;
          submitBtn.textContent = 'Submit';
        }
        if (!keepMsg && msg) {
          msg.hidden = true;
          msg.textContent = '';
        }
        revealed = { 1: true };
        paintKind();
        paintPanels();
      } finally {
        if (draftTimer) {
          clearTimeout(draftTimer);
          draftTimer = null;
        }
        draftSuspended = prevSuspended;
      }
    }

    // arriving from a game page: the context comes along, locked
    var presetGame = null;
    try {
      presetGame = new URLSearchParams(location.search).get('game');
    } catch (e) {}
    draftSuspended = true;
    initAuthorPick(submitForm.querySelector('.authpick'), [d.user]);
    initEmulatorAssistant();
    // a draft restores when it belongs to this game (or no game was preset);
    // opening ?game=B never clobbers an existing draft saved for Game A.
    var restored = editRunId ? false : restoreDraft(presetGame);
    let isHistoryNav = false;
    try {
      const navType = performance?.getEntriesByType?.('navigation')?.[0]?.type;
      isHistoryNav = navType === 'reload' || navType === 'back_forward';
    } catch (_e) {}
    if (!editRunId && !restored && isHistoryNav) {
      resetSubmitForm();
    }
    if (!editRunId && presetGame && gameTitles[presetGame]) {
      if (!restored) pickGame(presetGame);
      gamePick.hidden = true;
      gameLocked.hidden = false;
      document.getElementById('s-gamelockname').textContent =
        gameTitles[presetGame];
      document
        .getElementById('s-gameunlock')
        .addEventListener('click', function (ev) {
          ev.preventDefault();
          gameLocked.hidden = true;
          gamePick.hidden = false;
          gameSearch.focus();
        });
    }
    if (!restored && !presetGame && !editRunId) fillGoals([]);
    // a new run was completed today unless its author says otherwise (a
    // restored draft keeps its own date). Today is the reader's, not the
    // build's: the calendar's latest day, written when the site was built,
    // moves up to it too (the archivist takes any day that has begun
    // somewhere on Earth)
    if (!editRunId) {
      defaultCompletedDate = localTodayIso();
      var completedInp = document.getElementById('s-completed');
      if (completedInp && !completedInp.value) {
        if (completedInp.fill) completedInp.fill(defaultCompletedDate);
        else completedInp.value = defaultCompletedDate;
      }
      var completedCal = document.querySelector(
        '#s-completed-pick .datepick-native'
      );
      if (completedCal && completedCal.max < defaultCompletedDate)
        completedCal.max = defaultCompletedDate;
    }
    paintPanels();
    if (editRunId)
      setTimeout(function () {
        enterEditMode();
      }, 0); // once every handler below is wired

    var encodeHosts = 'ENCODE_HOSTS'.split('|');
    function knownHost(u) {
      var m = /^https?:\/\/([^\/:?#]+)/i.exec((u || '').trim());
      if (!m) return false;
      return encodeHosts.indexOf(m[1].toLowerCase().replace(/^www\./, '')) >= 0;
    }
    function checkEncode() {
      var url = encodeInput.value.trim();
      submitBtn.disabled = true;
      encodeThumb.hidden = true;
      encodeSeconds = null;
      paintTimeImport();
      const archivedUrl = ((editRecord?.run?.encodes || [])[0] || {}).url;
      if (archivedUrl && url === archivedUrl) {
        submitBtn.disabled = false;
        encodeCheck.hidden = false;
        encodeStatus.textContent = '✓ archived verification encode';
        encodeStatus.className = 'enc-good';
        paintPanels();
        return;
      }
      if (!knownHost(url)) {
        encodeThumb.removeAttribute('src');
        encodeCheck.hidden = url === '';
        encodeStatus.textContent = '✗ not a link from ENCODE_NAMES';
        encodeStatus.className = 'enc-bad';
        paintPanels();
        return;
      }
      encodeCheck.hidden = false;
      encodeStatus.textContent = 'checking…';
      encodeStatus.className = 'enc-wait';
      paintPanels();
      // the archivist resolves it: several platforms reveal their thumbnail
      // only through an API a browser is not allowed to call
      var asked = url;
      fetch(api + '/api/encode/check?url=' + encodeURIComponent(url), {
        credentials: 'include',
      })
        .then(function (r) {
          return r.json();
        })
        .then(function (j) {
          if (encodeInput.value.trim() !== asked) return; // the field moved on
          if (!j.ok) {
            encodeStatus.textContent =
              '✗ ' + (j.error || 'that link does not work');
            encodeStatus.className = 'enc-bad';
            paintPanels();
            return;
          }
          submitBtn.disabled = false;
          encodeStatus.textContent =
            '✓ ' +
            j.name +
            ' encode verified; this frame becomes the run thumbnail';
          encodeStatus.className = 'enc-good';
          encodeSeconds =
            typeof j.seconds === 'number' && j.seconds > 0 ? j.seconds : null;
          paintTimeImport();
          paintPanels();
          if (j.thumb) {
            encodeThumb.onerror = function () {
              encodeThumb.hidden = true;
            };
            encodeThumb.onload = function () {
              encodeThumb.hidden = false;
            };
            encodeThumb.src = j.thumb;
          }
        })
        .catch(function () {
          if (encodeInput.value.trim() !== asked) return;
          encodeStatus.textContent =
            '✗ could not reach the archivist to check the link';
          encodeStatus.className = 'enc-bad';
          paintPanels();
        });
    }
    encodeInput.addEventListener('input', function () {
      clearTimeout(encTimer);
      encTimer = setTimeout(checkEncode, 400);
    });
    checkEncode();
    if (draftTimer) {
      clearTimeout(draftTimer);
      draftTimer = null;
    }
    draftSuspended = false;

    // Map active attachment filenames to their raw archive URLs (or '#' for
    // staged/replaced local files) so live preview links match published pages.
    function previewAttachments() {
      var attMap = {};
      var canLinkExisting =
        editRecord && editRecord.run && gameData && gameData.raw;
      existingAttachments.forEach(function (att) {
        if (deletedAttachments.has(att.name)) return;
        attMap[att.name] =
          !replacedAttachments.has(att.name) && canLinkExisting
            ? gameData.raw +
              '/games/' +
              editRecord.run.game +
              '/runs/' +
              editRecord.run.id +
              '/' +
              att.file
            : '#';
      });
      stagedAttachments.forEach(function (f) {
        if (f && f.name) attMap[f.name] = '#';
      });
      return attMap;
    }

    document
      .getElementById('s-preview-btn')
      .addEventListener('click', function () {
        previewed = true;
        paintPanels();
        var preview = document.getElementById('s-preview');
        preview.hidden = false;
        var gameLabel = gameTitles[gameSelect.value] || '';
        var goalLabel =
          goalSelect.value === 'unclassified'
            ? 'Unclassified'
            : goalSelect.options[goalSelect.selectedIndex]
              ? goalSelect.options[goalSelect.selectedIndex].text
              : '';
        document.getElementById('pv-title').textContent = gameLabel;
        document.getElementById('pv-chips').innerHTML =
          '<span class="chip">' +
          escapeHtml(goalLabel) +
          '</span><span class="chip pendchip">Pending</span>';
        document.getElementById('pv-authors').textContent =
          'by ' +
          (submitForm.querySelector('[name=authors]').value || '')
            .split(',')
            .join(', ');
        // the poster is whatever the live check already resolved and drew:
        // the main encode's, an alternate's when one is made main
        var poster = document.getElementById('pv-poster');
        var mainRow = altMainRow();
        if (mainRow && mainRow.dataset.thumb) {
          document.getElementById('pv-thumb').src = mainRow.dataset.thumb;
          poster.hidden = false;
        } else if (!encodeThumb.hidden && encodeThumb.src) {
          document.getElementById('pv-thumb').src = encodeThumb.src;
          poster.hidden = false;
        } else poster.hidden = true;
        // the archivist renders the preview with the same code that renders
        // the published page, so what you see is what you will get (#30)
        var previewNotes = document.getElementById('pv-notes');
        previewNotes.textContent = 'Rendering…';
        var previewForm = new FormData();
        previewForm.append(
          'notes',
          submitForm.querySelector('[name=notes]').value || ''
        );
        previewForm.append('attachments', JSON.stringify(previewAttachments()));
        fetch(api + '/api/preview', {
          method: 'POST',
          body: previewForm,
          credentials: 'include',
        })
          .then(function (r) {
            return r.json();
          })
          .then(function (j) {
            previewNotes.innerHTML = j.ok
              ? j.html
              : escapeHtml(j.error || 'preview failed');
          })
          .catch(function () {
            previewNotes.textContent =
              'The archivist is not reachable; the preview needs it.';
          });
        preview.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });

    var submitting = false;
    // ---- saving an edit: the revision through /api/edit; category moves
    // remain their own expert-only logged edits ----
    function saveEdit() {
      var submitBtn = document.getElementById('s-submit');
      var run = editRecord.run,
        expertish = editMay.expert;
      const canEditRun = Boolean(editMay.author || editMay.expert);
      const canEditAuthors = Boolean(editMay.authors || editMay.author);
      const canEditDerived = Boolean(editMay.derivedFrom);
      const pickedMovie = movieInput.files?.[0];
      const hasMovieUpload = Boolean(
        pickedMovie && (editMay.author || editMay.expert)
      );
      const hasAttUpload = Boolean(
        editMay.author &&
          (replacedAttachments.size > 0 || stagedAttachments.length > 0)
      );
      const hasFileChanges = hasMovieUpload || hasAttUpload;
      // Authors and covering experts submit movie additions or replacements through
      // the ordinary revision.
      const newGoal = expertish
        ? goalSelect.value + (subWrap.hidden ? '' : `/${subSelect.value}`)
        : null;
      const oldGoal =
        run.category.goal + (run.category.sub ? `/${run.category.sub}` : '');
      // another GAME is a relocation, not a field edit: the run folder moves
      // and its category is chosen from the new game's own. It carries the
      // category change with it, so it voids what a category change voids.
      const moveGame =
        editMay.expert && gameSelect.value && gameSelect.value !== run.game
          ? gameSelect.value
          : null;
      const moveGoal =
        !moveGame && newGoal && newGoal !== oldGoal ? newGoal : null;
      const leavingUnclassified =
        run.category.goal === 'unclassified' &&
        goalSelect.value !== 'unclassified';

      function revision(dry) {
        var fd = new FormData();
        fd.append('run', editRunId);
        if (dry) fd.append('dry_run', '1');
        if (canEditAuthors)
          fd.append(
            'authors',
            submitForm.querySelector('[name=authors]').value
          );
        if (canEditDerived && derivedToggle && derivedInput)
          fd.append(
            'derived_from',
            derivedToggle.checked ? derivedInput.value.trim() : ''
          );
        const why = submitForm.querySelector('[name=reason]').value.trim();
        if (why) fd.append('reason', why);
        if (!canEditRun) return fd;
        if (moveGoal) fd.append('goal', moveGoal);
        ['encode', 'emulator', 'completed', 'notes'].forEach(function (n) {
          var e = submitForm.querySelector('[name=' + n + ']');
          if (e) fd.append(n, e.value);
        });
        const descInput = submitForm.querySelector('[name=goal_description]');
        if (descInput) {
          if (moveGoal && leavingUnclassified) {
            // Leaving Unclassified clears its custom description atomically
            // in the same /api/edit commit as the category change.
            fd.append('goalDescription', '');
          } else if (!(moveGame && leavingUnclassified)) {
            fd.append('goalDescription', descInput.value);
          }
        }
        // the notes were shown in the current formatting, and come back so
        if (editRecord.notesFormat)
          fd.append('notesFormat', editRecord.notesFormat);
        // the alternates, as a whole and in the order of the rows
        fd.append('alts', '1');
        altRows().forEach(function (row) {
          var f = altFields(row);
          var url = f.url.value.trim(),
            title = f.title.value.trim(),
            desc = f.desc.value.trim();
          if (!url && !title && !desc) return;
          fd.append('alt_url', url);
          fd.append('alt_title', title);
          fd.append('alt_desc', desc);
        });
        // and which of them is main (none: the verification encode is)
        fd.append('main_encode', (altMainInput() || {}).value || '');
        fd.append('content_warnings_set', '1');
        submitForm
          .querySelectorAll('[name=content_warnings]:checked')
          .forEach(function (c) {
            fd.append('content_warnings', c.value);
          });
        fd.append('files_set', '1');
        submitForm.querySelectorAll('[name=file_name]').forEach(function (i) {
          fd.append('file_name', i.value);
        });
        submitForm.querySelectorAll('[name=file_sha1]').forEach(function (i) {
          fd.append('file_sha1', i.value);
        });
        if (!moveGame) {
          submitForm
            .querySelectorAll('input[name^=metric_]')
            .forEach(function (h) {
              fd.append(h.name, h.value);
            });
        }
        if (timeStatedNeeded()) fd.append('time', byIdS('s-time').value);
        // Never upload large movie or attachment blobs during dry_run:
        // voiding rules for a movie replacement are deterministic from
        // the run's live reproductions, and attachments void nothing.
        if (!dry) {
          if (pickedMovie && (editMay.author || editMay.expert))
            fd.append('movie', pickedMovie);
          if (editMay.author) {
            replacedAttachments.forEach(function (file) {
              fd.append('attachments', file);
            });
            stagedAttachments.forEach(function (file) {
              fd.append('attachments', file);
            });
          }
        }
        if (editMay.author) {
          deletedAttachments.forEach(function (name) {
            fd.append('attachments_delete', name);
          });
        }
        return fd;
      }
      const liveVerifications = (run.verifications || []).filter(
        (v) => !v.invalidated
      ).length;
      const liveReproductions = (run.reproductions || []).filter(
        (r) => !r.invalidated
      ).length;
      const mayRevise = canEditRun || canEditAuthors || canEditDerived;
      function sendRevision() {
        const fd = revision(false);
        if (hasFileChanges) {
          return postProgress('/api/edit', fd, submitBtn, (pct) => {
            note(
              msg,
              pct < 100 ? `Uploading files (${pct}%)…` : 'Saving your changes…',
              true
            );
          });
        }
        return post('/api/edit', fd, submitBtn);
      }
      // Skip the dry_run roundtrip completely when nothing can be voided
      // and no separate game/category move accompanies the revision.
      const needDryRun =
        mayRevise &&
        (liveVerifications > 0 ||
          liveReproductions > 0 ||
          Boolean(moveGame) ||
          Boolean(moveGoal));
      const dry = needDryRun
        ? post('/api/edit', revision(true), submitBtn)
        : Promise.resolve({ ok: true, j: { ok: true, would_void: [] } });
      dry.then(function (res) {
        var wv = res.ok && res.j.ok ? res.j.would_void || [] : [];
        var nothing = !res.ok && /nothing to change/.test(res.j.error || '');
        if (!(res.ok && res.j.ok) && !nothing) {
          if (res.j.error && res.j.error.indexOf('attachment') !== -1)
            setAttError(res.j.error);
          note(msg, res.j.error || 'something went wrong', false);
          return;
        }
        if (moveGame && liveVerifications && wv.indexOf('verifications') < 0)
          wv = wv.concat(['verifications']);
        if (
          hasMovieUpload &&
          liveReproductions &&
          wv.indexOf('reproductions') < 0
        )
          wv = wv.concat(['reproductions']);
        var text = '';
        if (wv.indexOf('verifications') >= 0)
          text =
            'This run is verified. Changing its scoring invalidates the verifications: it leaves the ranking until somebody verifies it again.';
        if (wv.indexOf('reproductions') >= 0)
          text +=
            (text ? ' ' : '') +
            'Changing its reproduction information invalidates the reproductions: they synced the old setup.';
        if (text && !window.confirm(text + ' Save anyway?')) {
          setMark(submitBtn, '', '');
          return;
        }
        submitting = true;
        var steps = [];
        if (mayRevise && (!nothing || hasFileChanges)) steps.push(sendRevision);
        if (moveGame)
          steps.push(function () {
            var fd = new FormData();
            fd.append('run', editRunId);
            fd.append('game', moveGame);
            fd.append('goal', goalSelect.value);
            if (!subWrap.hidden && subSelect.value)
              fd.append('sub', subSelect.value);
            fd.append(
              'reason',
              submitForm.querySelector('[name=reason]').value.trim() ||
                'Moved to the game it belongs to.'
            );
            return post('/api/run/move', fd, submitBtn);
          });
        if (!steps.length) {
          submitting = false;
          note(msg, 'Nothing changed.', false);
          return;
        }
        var serial = null,
          voided = [];
        (function step() {
          if (!steps.length) {
            submitFormDirty = false;
            setLastBtn(submitBtn);
            var editRunUrl = runPageUrl(editRunId);
            var savedLine =
              'Saved.' +
              (voided.length ? ' Invalidated: ' + voided.join(', ') + '.' : '');
            var editRunLink =
              '<a href="' +
              escapeHtml(editRunUrl) +
              '">' +
              escapeHtml(editRunUrl) +
              '</a>';
            // saved is not yet shown: the run page is the old one until the
            // rebuilt site serves this revision, so say which it is (#103)
            setMark(submitBtn, 'spin', 'Saved. Publishing to the site\u2026');
            noteHtml(msg, true, [savedLine, 'Publishing to the site\u2026']);
            waitBuilt(serial, function (live) {
              submitting = false;
              setMark(submitBtn, 'ok', 'Saved.');
              noteHtml(msg, true, [
                savedLine,
                (live
                  ? 'The run page shows it now: '
                  : 'The run page will show it shortly: ') +
                  editRunLink +
                  '.',
              ]);
            });
            return;
          }
          steps
            .shift()()
            .then(function (r2) {
              if (r2.ok && r2.j.ok) {
                serial = r2.j.serial || serial;
                (r2.j.voided || []).forEach(function (v) {
                  if (voided.indexOf(v) < 0) voided.push(v);
                });
                step();
              } else {
                submitting = false;
                if (
                  r2.j &&
                  r2.j.error &&
                  r2.j.error.indexOf('attachment') !== -1
                )
                  setAttError(r2.j.error);
                note(
                  msg,
                  (r2.j && r2.j.error) || 'something went wrong',
                  false
                );
              }
            });
        })();
      });
    }
    submitForm.addEventListener('submit', function (ev) {
      ev.preventDefault();
      if (fileRowsOf.submitform && !fileRowsOf.submitform.valid()) return;
      // one archive per press: the button used to be picked by class, which
      // matched Preview, so a double click submitted the run twice
      if (submitting) return;
      if (editRunId) {
        saveEdit();
        return;
      }
      submitting = true;
      var submitBtn = document.getElementById('s-submit');
      if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = 'Archiving…';
      }
      note(msg, 'Archiving your run…', true);
      const pickedMovie = movieInput.files?.[0];
      const canReuseToken = Boolean(
        pickedMovie &&
          movieInfo?.inspect_token &&
          movieInfo._file === pickedMovie &&
          Date.now() - (movieInfo._at || 0) < 240000
      );
      function buildSubmitFd(useToken) {
        const fd = new FormData(submitForm);
        fd.delete('attachments');
        for (const f of stagedAttachments) fd.append('attachments', f);
        if (useToken && movieInfo?.inspect_token) {
          fd.delete('movie');
          fd.append('inspect_token', movieInfo.inspect_token);
        }
        return fd;
      }
      function sendSubmit(useToken) {
        const fd = buildSubmitFd(useToken);
        const hasLargeUpload =
          (!useToken && pickedMovie && pickedMovie.size > 262144) ||
          stagedAttachments.some((f) => f && f.size > 262144);
        const req = hasLargeUpload
          ? postProgress('/api/submit', fd, submitBtn, (pct) => {
              note(
                msg,
                pct < 100
                  ? `Uploading files (${pct}%)…`
                  : 'Archiving your run…',
                true
              );
            })
          : post('/api/submit', fd, submitBtn);
        return req.then((res) => {
          if (
            useToken &&
            (!res.ok || !res.j?.ok) &&
            /expired|inspect/i.test(res.j?.error || '')
          ) {
            return sendSubmit(false);
          }
          return res;
        });
      }
      sendSubmit(canReuseToken).then((res) => {
        submitting = false;
        if (submitBtn) submitBtn.textContent = 'Submit';
        if (res.ok && res.j.ok) {
          submitted = true;
          draftSuspended = true;
          if (submitBtn) {
            submitBtn.disabled = true;
            submitBtn.dataset.sent = '1';
          } // done: never offer it again
          submitFormDirty = false; // archived: nothing left to lose
          dropDraft();
          resetSubmitForm({ keepMsg: true, keepSent: true });
          submitForm.hidden = true;
          var forumUrl = res.j.forum ? String(res.j.forum) : '';
          var runUrl = runPageUrl(res.j.id);
          var runLink =
            '<a href="' +
            escapeHtml(runUrl) +
            '">' +
            escapeHtml(runUrl) +
            '</a>';
          var lines = [
            'Archived as ' + escapeHtml(String(res.j.id)) + '.',
            forumUrl
              ? 'Announced on the forum: <a href="' +
                escapeHtml(forumUrl) +
                '">' +
                escapeHtml(forumUrl) +
                '</a>'
              : '',
          ];
          // the page does not exist until the rebuilt site serves it
          noteHtml(msg, true, lines.concat('Publishing your run page\u2026'));
          waitBuilt(res.j.serial, function (live) {
            noteHtml(
              msg,
              true,
              lines.concat(
                (live
                  ? 'Your run page is live at '
                  : 'Your run page will be live shortly at ') +
                  runLink +
                  '.'
              )
            );
          });
        } else {
          if (res.j && res.j.error && res.j.error.indexOf('attachment') !== -1)
            setAttError(res.j.error);
          note(msg, (res.j && res.j.error) || 'something went wrong', false);
        }
      });
    });
  });
}

export const page = 'submit';
window.TARApp.page = page;
