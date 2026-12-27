// toolAssisted.run — the create-game and create-category pages: a
// shared gated-form wiring (login gate, one press at a time) around
// the metrics editor app.js exports. Moved out of app.js: these ids
// exist only here.
import {
  api,
  rel,
  mePromise,
  note,
  waitBuilt,
  post,
  initMetricsEd,
  broadcastArchive,
  parseJsonEl,
  fetchWithTimeout,
} from './app.js';

// the create-game / create-category form: gated on login, one press at a time
function wireCreateForm(form, loginEl, msgEl, endpoint, done) {
  mePromise.then(function (d) {
    if (d.unreachable) {
      note(
        msgEl,
        'The archivist is not reachable right now; try again later.',
        false
      );
      return;
    }
    if (!d.loggedIn) {
      loginEl.hidden = false;
      return;
    }
    form.hidden = false;
    form._metricsEd = initMetricsEd(form.querySelector('.metriced'));
    let inFlight = false;
    let formDirty = false;
    form.addEventListener('input', (ev) => {
      if (!ev || ev.isTrusted !== false) formDirty = true;
    });
    window.addEventListener('beforeunload', (ev) => {
      if (!formDirty || form.hidden) return;
      ev.preventDefault();
      ev.returnValue = '';
    });
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      if (inFlight) return;
      inFlight = true;
      const btn = form.querySelector('button.btn:not(.quiet):not(.mmove)');
      if (btn) btn.disabled = true;
      note(msgEl, 'Creating…', true);
      post(endpoint, new FormData(form), btn).then((res) => {
        inFlight = false;
        if (btn) btn.disabled = false;
        if (res.ok && res.j?.ok) {
          formDirty = false;
          form.hidden = true;
          done(res.j);
        } else note(msgEl, res.j?.error || 'something went wrong', false);
      });
    });
  });
}
// ---- create-game page ----
var createGameForm = document.getElementById('creategameform');
if (createGameForm) {
  var createGameMsg = document.getElementById('cg-msg');
  wireCreateForm(
    createGameForm,
    document.getElementById('cg-login'),
    createGameMsg,
    '/api/game/create',
    (j) => {
      broadcastArchive({
        type: 'game-created',
        game: j.game,
        title:
          (createGameForm.querySelector('[name=title]') || {}).value || j.game,
      });
      note(createGameMsg, 'Created. Publishing to the site…', true);
      waitBuilt(j.serial, (live) => {
        const targetUrl = `${rel}games/${j.game}/`;
        if (live) {
          location.href = targetUrl;
          return;
        }
        note(
          createGameMsg,
          'Created. It will appear on the site shortly.',
          true
        );
        const a = document.createElement('a');
        a.className = 'btn';
        a.href = targetUrl;
        a.textContent = 'Open game page';
        createGameMsg.appendChild(document.createElement('br'));
        createGameMsg.appendChild(a);
      });
    }
  );
}
// ---- create-category page ----
var createCatForm = document.getElementById('createcatform');
if (createCatForm) {
  var catGameTitles = parseJsonEl('ccgamedata', {});
  var catGameKey = null;
  try {
    catGameKey = new URLSearchParams(location.search).get('game');
  } catch (e) {}
  if (!catGameKey || !catGameTitles[catGameKey]) {
    document.getElementById('cc-nogame').hidden = false;
  } else {
    document.getElementById('cc-game').value = catGameKey;
    // Set the visible game name and — when the element is an <a> — attach the game page URL
    var ccGamenameEl = document.getElementById('cc-gamename');
    var ccCrumbGameEl = document.getElementById('cc-crumb-game');
    if (ccGamenameEl || ccCrumbGameEl) {
      var name = catGameTitles[catGameKey];
      if (ccGamenameEl) {
        ccGamenameEl.textContent = name;
        try {
          if (
            ccGamenameEl.tagName &&
            ccGamenameEl.tagName.toLowerCase() === 'a'
          ) {
            ccGamenameEl.href = rel + 'games/' + catGameKey + '/';
          }
        } catch (e) {}
      }
      if (ccCrumbGameEl) {
        const ccCrumbWrap = document.getElementById('cc-crumb-game-wrap');
        if (ccCrumbWrap) ccCrumbWrap.hidden = false;
        ccCrumbGameEl.textContent = name;
        try {
          if (
            ccCrumbGameEl.tagName &&
            ccCrumbGameEl.tagName.toLowerCase() === 'a'
          ) {
            ccCrumbGameEl.href = rel + 'games/' + catGameKey + '/';
          }
        } catch (e) {}
      }
    }
    var createCatMsg = document.getElementById('cc-msg');
    // the game's categories, to offer "subcategory of"; a subcategory has
    // no metrics of its own and may leave the rule to its category
    var parentSelect = document.getElementById('cc-parent');
    fetchWithTimeout(
      api + '/api/categories?game=' + encodeURIComponent(catGameKey),
      {},
      8000
    )
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (cats) {
        if (!cats) return;
        (cats.dimensions || []).forEach(function (dim) {
          (dim.options || []).forEach(function (o) {
            var opt = document.createElement('option');
            opt.value = o.key;
            opt.textContent = o.label;
            parentSelect.appendChild(opt);
          });
        });
      })
      .catch(function () {});
    function paintParent() {
      var isSub = !!parentSelect.value;
      document.getElementById('cc-parenthint').hidden = !isSub;
      var metricsBox = document.getElementById('cc-metrics');
      metricsBox.hidden = isSub;
      metricsBox
        .querySelectorAll('input, select, button')
        .forEach(function (e) {
          e.disabled = isSub;
        });
      if (!isSub && createCatForm._metricsEd) createCatForm._metricsEd.sync();
      var ruleIn = createCatForm.querySelector('[name=rule]');
      ruleIn.required = !isSub;
      ruleIn.placeholder = isSub
        ? 'What this subcategory adds to the category rule (optional)'
        : 'What must a run do to belong here?';
      createCatForm.querySelector('[name=label]').placeholder = isSub
        ? 'e.g. any%'
        : 'e.g. 100k points';
    }
    parentSelect.addEventListener('change', paintParent);

    // Preview button render logic for rules
    var ccRuleIn = createCatForm.querySelector('[name=rule]');
    var ccPvBtn = document.getElementById('cc-preview-btn');
    var ccPvBox = document.getElementById('cc-preview');
    var ccPvContent = document.getElementById('cc-preview-content');
    if (ccPvBtn && ccPvBox && ccPvContent) {
      ccPvBtn.addEventListener('click', function () {
        if (ccPvBox.hidden) {
          ccPvBox.hidden = false;
          ccPvContent.textContent = 'Rendering…';
          var fd = new FormData();
          fd.append('notes', ccRuleIn.value || '');
          fd.append('kind', 'rules');
          post('/api/preview', fd, ccPvBtn)
            .then(function (res) {
              if (res.ok && res.j.ok) {
                ccPvContent.innerHTML = res.j.html;
              } else {
                ccPvContent.textContent =
                  (res.j && res.j.error) || 'preview failed';
              }
            })
            .catch(function () {
              ccPvContent.textContent =
                'The archivist is not reachable; the preview needs it.';
            });
        } else {
          ccPvBox.hidden = true;
        }
      });
    }
    wireCreateForm(
      createCatForm,
      document.getElementById('cc-login'),
      createCatMsg,
      '/api/category/add',
      (j) => {
        const addedLabel =
          (createCatForm.querySelector('[name=label]') || {}).value || '';
        const wasSub = !!parentSelect.value;
        broadcastArchive({
          type: 'category-created',
          game: catGameKey,
          key: j.key || '',
          label: addedLabel,
        });
        if (!wasSub && j.key && addedLabel) {
          const opt = document.createElement('option');
          opt.value = j.key;
          opt.textContent = addedLabel;
          parentSelect.appendChild(opt);
        }
        note(createCatMsg, 'Created. Publishing to the site…', true);
        waitBuilt(j.serial, (live) => {
          note(
            createCatMsg,
            live
              ? 'Created. The category is live; submit the run now.'
              : 'Created. It will appear on the site shortly.',
            true
          );
          const a = document.createElement('a');
          a.className = 'btn';
          a.href = `../submit/?game=${catGameKey}`;
          a.textContent = 'Submit a run';
          createCatMsg.appendChild(document.createElement('br'));
          createCatMsg.appendChild(a);
          try {
            createCatForm.hidden = false;
            createCatForm.reset();
            paintParent();
            const lab = createCatForm.querySelector('[name=label]');
            if (lab?.focus) lab.focus();
          } catch (_e) {}
        });
      }
    );
  }
}

export const page = 'create';
window.TARApp.page = page;
