// toolAssisted.run — the run page: the act zone (withdraw, reproduce,
// verify, move category, invalidate, reports), likes,
// the 18+ gate, and the in-place forum discussion. Moved out of app.js:
// these ids exist only on a run page.
import {
  api,
  mePromise,
  viewAsCoverage,
  el,
  fileRowsOf,
  note,
  noteBuilt,
  actionBtn,
  post,
  escapeHtml,
  initBlurhashes,
  recordRunMutation,
  readRunMutation,
  clearRunMutation,
  parseJsonEl,
  fetchWithTimeout,
} from './app.js';
import { initRunVideoFloat } from './page-run-video-float.js';

initRunVideoFloat();

// ---- run-page act zone ----
var actDataEl = document.getElementById('actdata');
var runData = actDataEl ? parseJsonEl(actDataEl, null) : null;
if (actDataEl && runData) {
  // the visit tally: counted here so plain crawlers stay out of it
  if (api) {
    var visitForm = new FormData();
    visitForm.append('run', runData.run);
    fetchWithTimeout(
      `${api}/api/visit`,
      { method: 'POST', body: visitForm },
      5000
    )
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => {
        if (!j?.ok) return;
        document.getElementById('visitnum').textContent =
          j.visits.toLocaleString();
        document.getElementById('visitbadge').hidden = false;
      })
      .catch(() => {});
  }
  mePromise.then(function (d) {
    var zone = document.getElementById('actzone');
    if (!zone || d.unreachable) return;
    var msg = document.getElementById('act-msg');
    var myName = d.loggedIn ? d.user.toLowerCase() : null;
    var isAuthor = myName !== null && runData.authors.indexOf(myName) >= 0;
    var isExpert =
      myName !== null &&
      viewAsCoverage(runData.experts, myName).indexOf(myName) >= 0;
    const isCommittee =
      myName !== null &&
      (window.TAR?.committee || []).some((n) => n.toLowerCase() === myName);
    var anything = false;
    function upgradePendingChip() {
      const pend = document.querySelector('.ghead .chips .pendchip');
      if (pend && pend.textContent.trim() === 'Pending') {
        pend.classList.remove('pendchip');
        pend.classList.add('verchip');
        pend.textContent = 'Verified';
      }
    }
    function markUnverifiedChip() {
      const chip = document.querySelector(
        '.ghead .chips .pendchip, .ghead .chips .verchip'
      );
      if (
        chip &&
        (chip.textContent.trim() === 'Pending' ||
          chip.textContent.trim() === 'Verified')
      ) {
        chip.classList.remove('pendchip', 'verchip');
        chip.classList.add('unvchip');
        chip.textContent = 'Unverified';
      }
    }
    const runMut = readRunMutation(runData.run);
    if (runMut) {
      const staleKeys = [];
      if (runMut.verified && myName && runData.verified.indexOf(myName) >= 0)
        staleKeys.push('verified');
      if (runMut.unverified && runData.unverified) staleKeys.push('unverified');
      if (
        runMut.reproduced &&
        myName &&
        runData.reproduced.indexOf(myName) >= 0
      )
        staleKeys.push('reproduced');
      if (staleKeys.length) clearRunMutation(runData.run, staleKeys);
      if (runMut.unverified && !runData.unverified) markUnverifiedChip();
      else if (
        runMut.verified &&
        !runData.unverified &&
        myName &&
        runData.verified.indexOf(myName) < 0
      )
        upgradePendingChip();
    }
    function arm(id, path, prefill) {
      var form = document.getElementById(id);
      if (!form) return;
      form.hidden = false;
      var wrap = document.getElementById(id + '-wrap');
      if (wrap) wrap.hidden = false;
      // a form housed in the bottom Expert menu opens the box with it, and
      // answers into the box's own message line
      var menu = wrap && wrap.closest ? wrap.closest('.expertmenu') : null;
      if (menu) menu.hidden = false;
      var msgBox = (menu && document.getElementById('expert-msg')) || msg;
      anything = true;
      if (prefill) prefill(form);
      form.addEventListener('submit', function (ev) {
        ev.preventDefault();
        if (fileRowsOf[form.id] && !fileRowsOf[form.id].valid()) return;
        var fd = new FormData(form);
        fd.append('run', runData.run);
        function send() {
          post(path, fd, actionBtn(form)).then(function (res) {
            if (res.ok && res.j.ok) {
              var voided = (res.j.voided || []).length
                ? ' Its ' +
                  res.j.voided.join(' and ') +
                  ' were invalidated by this change.'
                : '';
              // the act is done: the form folds shut, the check moves onto
              // its summary, and the message stands on its own (#68)
              var det = form.closest('details');
              if (det) {
                det.open = false;
                var sum = det.querySelector('summary');
                if (sum && !sum.querySelector('.sumdone'))
                  sum.appendChild(el('span', 'sumdone', '\u2713 recorded'));
              }
              if (id === 'f-verify') {
                upgradePendingChip();
                recordRunMutation(runData.run, { verified: true });
              } else if (id === 'f-unverify') {
                markUnverifiedChip();
                const verifyWrap = document.getElementById('f-verify-wrap');
                if (verifyWrap) verifyWrap.hidden = true;
                recordRunMutation(runData.run, { unverified: true });
              } else if (id === 'f-repro') {
                recordRunMutation(runData.run, { reproduced: true });
              } else if (id === 'f-withdraw') {
                recordRunMutation(runData.run, { withdrawn: true });
              }
              noteBuilt(
                msgBox,
                'Recorded, thank you: your act is archived.' +
                  voided +
                  ' You can leave this page whenever you like.',
                res.j.serial,
                null,
                true
              );
            } else note(msgBox, res.j.error || 'something went wrong', false);
          });
        }
        send();
      });
    }
    if (!d.loggedIn) {
      zone.hidden = false;
      document.getElementById('act-login').hidden = false;
      return;
    }
    if (isAuthor && !runMut?.withdrawn) arm('f-withdraw', '/api/withdraw');
    if (isExpert) {
      // move the run to another category or subcategory: the selects feed
      // the hidden value ("option" or "option/sub") the archivist reads
      arm('f-move', '/api/expert/edit', function (form) {
        var goalSel = document.getElementById('mv-goal'),
          subSel = document.getElementById('mv-sub');
        var subWrap = document.getElementById('mv-subwrap'),
          valueField = form.querySelector('[name=value]');
        runData.categories.forEach(function (o) {
          var opt = document.createElement('option');
          opt.value = o.key;
          opt.textContent = o.label;
          goalSel.appendChild(opt);
        });
        var uncl = document.createElement('option');
        uncl.value = 'unclassified';
        uncl.textContent = 'Unclassified';
        goalSel.appendChild(uncl);
        function paintMove() {
          var picked = runData.categories.filter(function (o) {
            return o.key === goalSel.value;
          })[0];
          var subs = (picked && picked.subcategories) || [];
          subSel.innerHTML = '';
          subs.forEach(function (x) {
            var opt = document.createElement('option');
            opt.value = x.key;
            opt.textContent = x.label;
            subSel.appendChild(opt);
          });
          subWrap.hidden = !subs.length;
          if (subs.length && runData.goal === goalSel.value && runData.sub)
            subSel.value = runData.sub;
          valueField.value =
            goalSel.value + (subs.length ? '/' + subSel.value : '');
        }
        goalSel.value = runData.goal || 'unclassified';
        goalSel.addEventListener('change', paintMove);
        subSel.addEventListener('change', function () {
          valueField.value = goalSel.value + '/' + subSel.value;
        });
        paintMove();
      });
    }
    if (isAuthor || isExpert || isCommittee) {
      // editing lives on the submit page, in edit mode: reveal the link
      var editWrap = document.getElementById('f-edit-wrap');
      if (editWrap) editWrap.hidden = false; // sits under the notes, not in the zone
    }
    if (!isAuthor && !runData.imported) {
      if (!runData.videoOnly) {
        if (runData.reproduced.indexOf(myName) < 0 && !runMut?.reproduced)
          arm('f-repro', '/api/reproduce');
      }
      if (
        runData.hasEncode &&
        !runData.unverified &&
        !runMut?.unverified &&
        runData.verified.indexOf(myName) < 0 &&
        !runMut?.verified
      )
        arm('f-verify', '/api/verify');
      if (
        isExpert &&
        runData.hasEncode &&
        !runData.unverified &&
        !runMut?.unverified
      )
        arm('f-unverify', '/api/verify');
      if (runData.openCase) {
        if (
          runData.openCase.verifiers.indexOf(myName) >= 0 &&
          runData.openCase.voted.indexOf(myName) < 0
        ) {
          var voteForm = document.getElementById('f-vote');
          voteForm.hidden = false;
          anything = true;
          voteForm
            .querySelectorAll('button[data-reaffirm]')
            .forEach(function (b) {
              b.addEventListener('click', function (ev) {
                ev.preventDefault();
                var fd = new FormData(voteForm);
                fd.append('run', runData.run);
                fd.append('case', runData.openCase.id);
                fd.append('reaffirm', b.dataset.reaffirm);
                post('/api/case/vote', fd, b).then(function (res) {
                  if (res.ok && res.j.ok) {
                    voteForm.hidden = true;
                    note(
                      msg,
                      'Vote recorded. The case is now ' +
                        res.j.case_status +
                        '.',
                      true
                    );
                  } else
                    note(msg, res.j.error || 'something went wrong', false);
                });
              });
            });
        }
      } else if (runData.liveVerifs > 0) {
        document.getElementById('f-case-wrap').hidden = false;
        arm('f-case', '/api/case/open');
      }
    }
    if (isExpert) {
      var moveGameWrap = document.getElementById('f-movegame-wrap');
      if (moveGameWrap) {
        moveGameWrap.hidden = false;
        document.getElementById('expertmenu').hidden = false;
      }
      arm('f-rundelete', '/api/run/delete');
      var deleteForm = document.getElementById('f-rundelete');
      if (deleteForm)
        deleteForm.addEventListener(
          'submit',
          function (ev) {
            if (
              !window.confirm(
                'Delete this run outright? This cannot be undone, ' +
                  'and only your reason remains.'
              )
            ) {
              ev.stopImmediatePropagation();
              ev.preventDefault();
            }
          },
          true
        );
      // invalidating: the target is a live act on this run, so offer exactly those
      var invalidateSelect = document.getElementById('inv-target');
      var kinds = [
        ['reproduction', runData.reproducedNames || []],
        ['verification', runData.verifiedNames || []],
      ];
      var options = [];
      kinds.forEach(function (pair) {
        pair[1].forEach(function (name) {
          options.push({ kind: pair[0], name: name });
        });
      });
      if (invalidateSelect && options.length) {
        const failedWho = (runData.failedVerifier || '').toLowerCase();
        options.forEach(function (o, i) {
          var opt = document.createElement('option');
          opt.value = o.name;
          opt.dataset.kind = o.kind;
          const isFailed =
            o.kind === 'verification' &&
            failedWho &&
            o.name.toLowerCase() === failedWho;
          opt.textContent =
            (isFailed ? 'failed verification' : o.kind) + ' by ' + o.name;
          invalidateSelect.appendChild(opt);
        });
        var kindField = document.getElementById('inv-kind');
        function syncKind() {
          var opt = invalidateSelect.options[invalidateSelect.selectedIndex];
          kindField.value = opt ? opt.dataset.kind : '';
        }
        invalidateSelect.addEventListener('change', syncKind);
        syncKind();
        arm('f-invalidate', '/api/invalidate');
      }
      // closing a report: only the open ones on this run
      var reportSelect = document.getElementById('res-report');
      if (reportSelect && (runData.openReports || []).length) {
        runData.openReports.forEach(function (rep) {
          var opt = document.createElement('option');
          opt.value = rep.id;
          opt.textContent = 'R' + rep.id + ' · ' + rep.kind + ' · by ' + rep.by;
          reportSelect.appendChild(opt);
        });
        arm('f-resolve', '/api/report/resolve');
      }
    }
    if (anything) zone.hidden = false;
  });
}

// ---- likes (any run page) ----
var likeDataEl = document.getElementById('likedata');
var likeData = likeDataEl ? parseJsonEl(likeDataEl, null) : null;
if (likeDataEl && likeData) {
  var likeBtn = document.getElementById('likebtn');
  mePromise.then(function (d) {
    if (!likeBtn) return;
    if (d.unreachable) {
      likeBtn.disabled = true;
      return;
    }
    if (!d.loggedIn) {
      likeBtn.addEventListener('click', function () {
        location.href = api + '/login';
      });
      likeBtn.title = 'Log in to like this run';
      return;
    }
    var myName = d.user.toLowerCase();
    if (likeData.authors.indexOf(myName) >= 0) {
      likeBtn.disabled = true;
      likeBtn.title = 'Authors cannot like their own run';
      return;
    }
    // the same star both ways: press to like, press again to take it back
    const likeCountEl = document.getElementById('likecount');
    const pageLiked = likeData.likes.indexOf(myName) >= 0;
    let curLiked = pageLiked;
    let curCount =
      (likeCountEl && parseInt(likeCountEl.textContent, 10)) ||
      likeData.likes.length;
    const likeMut = readRunMutation(likeData.run);
    if (likeMut && typeof likeMut.liked === 'boolean') {
      if (likeMut.liked === pageLiked) {
        clearRunMutation(likeData.run, ['liked', 'likes']);
      } else {
        curLiked = likeMut.liked;
        if (typeof likeMut.likes === 'number') curCount = likeMut.likes;
        else curCount = Math.max(0, curCount + (curLiked ? 1 : -1));
        if (likeCountEl) likeCountEl.textContent = curCount;
      }
    }
    function paint(liked) {
      curLiked = liked;
      likeBtn.classList.toggle('on', liked);
      const word = likeBtn.querySelector('.likeword');
      if (word) word.textContent = liked ? 'Liked' : 'Like';
      likeBtn.title = liked
        ? 'You like this run; press again to take it back'
        : 'Like this run';
    }
    paint(curLiked);
    let likeInFlight = false;
    likeBtn.addEventListener('click', () => {
      if (likeInFlight) return;
      likeInFlight = true;
      const prevLiked = curLiked;
      const prevCount = curCount;
      const nextLiked = !prevLiked;
      const nextCount = Math.max(0, prevCount + (nextLiked ? 1 : -1));
      curCount = nextCount;
      paint(nextLiked);
      if (likeCountEl) likeCountEl.textContent = nextCount;
      const fd = new FormData();
      fd.append('run', likeData.run);
      post('/api/like', fd, null).then((res) => {
        likeInFlight = false;
        if (res.ok && res.j?.ok) {
          curCount = res.j.likes;
          if (likeCountEl) likeCountEl.textContent = res.j.likes;
          paint(res.j.liked);
          recordRunMutation(likeData.run, {
            liked: res.j.liked,
            likes: res.j.likes,
          });
        } else {
          curCount = prevCount;
          if (likeCountEl) likeCountEl.textContent = prevCount;
          paint(prevLiked);
        }
      });
    });
  });
  mePromise.then(function (d) {
    if (!d.loggedIn || d.unreachable) return;
    var reportBox = document.getElementById('reportbox');
    if (!reportBox) return;
    reportBox.hidden = false;
    var reportForm = document.getElementById('f-report');
    reportForm.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var fd = new FormData(reportForm);
      fd.append('run', likeData.run);
      var msg = document.getElementById('report-msg');
      post('/api/report', fd, actionBtn(reportForm)).then(function (res) {
        if (res.ok && res.j.ok) {
          reportBox.hidden = true;
          note(msg, 'Report ' + res.j.report + ' filed. ' + res.j.note, true);
        } else note(msg, res.j.error || 'something went wrong', false);
      });
    });
  });
}

// ---- 18+ gate for sexual-content flags ----
function adultOk() {
  try {
    return sessionStorage.getItem('tar-adult') === '1';
  } catch (e) {
    return false;
  }
}
// drop the blur and the 18+ buttons once the reader has said yes
function unblurAll() {
  document.querySelectorAll('.nsfwblur').forEach(function (i) {
    i.classList.remove('nsfwblur');
  });
  document.querySelectorAll('.nsfw18').forEach(function (b) {
    b.remove();
  });
}
// the gate box is swapped for the real content it stands in front of
var nsfwGate = document.getElementById('nsfwgate');
function revealGate() {
  var realContent = document.getElementById('nsfwreal');
  if (nsfwGate && realContent) {
    nsfwGate.replaceWith(realContent.content.cloneNode(true));
    initRunVideoFloat();
    initBlurhashes(document.getElementById('run-stage-player'));
  }
}
// the page-level gate: the page is blurred and inert behind the
// declaration until the reader says yes; no JS, it simply stays shut
var ageGate = document.getElementById('agegate');
function setGateInert(state) {
  if (!ageGate?.parentNode) return;
  for (const sib of Array.from(ageGate.parentNode.children)) {
    if (sib !== ageGate && 'inert' in sib) sib.inert = state;
  }
}
function liftAgeGate() {
  setGateInert(false);
  if (ageGate) ageGate.remove(); // the blur is keyed on its presence (CSS :has)
}
if (adultOk()) {
  unblurAll();
  revealGate();
  liftAgeGate();
} else if (ageGate) {
  setGateInert(true);
  const yesBtn = ageGate.querySelector('button');
  if (yesBtn) yesBtn.focus();
}
// the 18+ yes buttons: remembered for the tab
function adultYes() {
  try {
    sessionStorage.setItem('tar-adult', '1');
  } catch (e) {}
  unblurAll();
  revealGate();
  liftAgeGate();
}
var adultOkBtn = document.getElementById('nsfwok');
if (adultOkBtn) adultOkBtn.addEventListener('click', adultYes);
var ageGateYes = document.getElementById('agegate-yes');
if (ageGateYes) ageGateYes.addEventListener('click', adultYes);

// ---- forum discussion, in place ----
// The archivist proxies the topic so the browser talks to one origin, and
// posts a reply as the logged-in member (never as the bot).
var discussion = document.getElementById('discussion');
if (discussion && api) {
  var postsBox = document.getElementById('disc-posts');
  var replyForm = document.getElementById('disc-reply');
  var loginNote = document.getElementById('disc-login');
  var topicId = discussion.dataset.topic;
  const safeHttpUrl = (u) =>
    typeof u === 'string' && /^https?:\/\//i.test(u) ? u : '';
  let discussionTopicUrl = safeHttpUrl(discussion.dataset.url);
  let discussionLoaded = false;
  const renderPostHtml = (p, topicUrl) => {
    const avatarUrl = safeHttpUrl(p.avatar);
    const postNum = Number(p.number) || 1;
    return (
      '<article class="dpost"><div class="dhead">' +
      (avatarUrl
        ? '<img class="davatar" src="' +
          escapeHtml(avatarUrl) +
          '" alt="" loading="lazy">'
        : '') +
      '<b>' +
      escapeHtml(p.user || '') +
      '</b>' +
      '<span class="actmeta">' +
      escapeHtml((p.date || '').replace('T', ' ')) +
      '</span>' +
      (topicUrl
        ? '<a class="actmeta" href="' +
          escapeHtml(topicUrl) +
          '/' +
          postNum +
          '">#' +
          postNum +
          '</a>'
        : '<span class="actmeta">#' + postNum + '</span>') +
      '</div>' +
      '<div class="dbody">' +
      (p.html || '') +
      '</div></article>'
    );
  };
  const renderPosts = (d) => {
    discussionTopicUrl = safeHttpUrl(d.url) || discussionTopicUrl;
    if (!d.posts?.length) {
      postsBox.innerHTML =
        '<p class="emptynote">No posts yet. Be the first to say ' +
        'something about this run.</p>';
      return;
    }
    postsBox.innerHTML = d.posts
      .map((p) => renderPostHtml(p, discussionTopicUrl))
      .join('');
  };
  const loadDiscussion = () => {
    discussionLoaded = true;
    return fetchWithTimeout(
      api + '/api/discussion?topic=' + encodeURIComponent(topicId),
      { credentials: 'include' },
      8000
    )
      .then((r) => {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then((d) => {
        if (!d?.ok) throw new Error(d?.error || 'failed');
        renderPosts(d);
      })
      .catch(() => {
        const fallbackUrl = safeHttpUrl(discussion.dataset.url);
        postsBox.innerHTML = fallbackUrl
          ? '<p class="emptynote">The discussion could not be loaded. ' +
            'Read it on <a href="' +
            escapeHtml(fallbackUrl) +
            '">the forum</a>.</p>'
          : '<p class="emptynote">The discussion could not be loaded.</p>';
      });
  };
  if (
    typeof IntersectionObserver !== 'undefined' &&
    location.hash !== '#discussion'
  ) {
    const discObs = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            discObs.disconnect();
            if (!discussionLoaded) loadDiscussion();
            break;
          }
        }
      },
      { rootMargin: '400px 0px' }
    );
    discObs.observe(discussion);
  } else {
    loadDiscussion();
  }
  mePromise.then(function (me) {
    if (me.unreachable) {
      loginNote.textContent =
        'The archivist is currently unreachable (read-only mode); replies will return when it is back.';
      loginNote.hidden = false;
      return;
    }
    if (!me.loggedIn) {
      loginNote.hidden = false;
      return;
    }
    document.getElementById('disc-who').textContent = me.user;
    replyForm.hidden = false;
    const replyBody = replyForm.querySelector('[name=body]');
    window.addEventListener('beforeunload', (ev) => {
      if (replyBody?.value.trim()) {
        ev.preventDefault();
        ev.returnValue = '';
      }
    });
    replyForm.addEventListener('submit', (ev) => {
      ev.preventDefault();
      const msg = document.getElementById('disc-msg');
      const btn = actionBtn(replyForm);
      const fd = new FormData(replyForm);
      fd.append('topic', topicId);
      btn.disabled = true;
      note(msg, 'Posting…', true);
      post('/api/discussion/reply', fd, btn).then((res) => {
        btn.disabled = false;
        if (!res.ok || !res.j?.ok) {
          note(msg, res.j?.error || 'could not post', false);
          return;
        }
        note(msg, 'Posted. Thank you.', true);
        if (replyBody) replyBody.value = '';
        if (res.j?.rendered && discussionLoaded) {
          const empty = postsBox.querySelector('.emptynote');
          if (empty) empty.remove();
          postsBox.insertAdjacentHTML(
            'beforeend',
            renderPostHtml(res.j.rendered, discussionTopicUrl)
          );
        } else {
          loadDiscussion();
        }
      });
    });
  });
}

// ---- movie and attachment downloads for text/json formats ----
// Browsers navigate to raw text/json files instead of downloading them,
// because GitHub raw serves text with inline disposition and ignores
// cross-origin <a download>. For text formats, fetch as blob and trigger
// a same-origin download so the file saves to disk as expected.
var TEXT_DOWNLOAD_RE =
  /\.(chimeraproject|json|txt|text|fm2|fm3|dsm|jrsr|mc2|ymv|bkm|3ct|tas|ctas|dft|htas|hltas|p2tas|srctas|qtas|mctas|inputs|itf|otts|ronr|sub|rec|csv|tsv|log|yaml|yml|xml|ini|cfg|conf|lua|py|sh|bash|bat|cmd|md|markdown|diff|patch)$/i;

document.addEventListener('click', function (ev) {
  if (
    ev.defaultPrevented ||
    ev.button !== 0 ||
    ev.metaKey ||
    ev.ctrlKey ||
    ev.shiftKey ||
    ev.altKey
  )
    return;
  var a = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
  if (!a || !a.href) return;
  var url = a.href;
  var inFactfoot = Boolean(a.closest && a.closest('.factfoot'));
  var inFactbox = Boolean(a.closest && a.closest('.factbox'));
  var isRawArchive = url.indexOf('raw.githubusercontent.com') !== -1;
  if (!isRawArchive && !inFactfoot && !inFactbox) return;

  var pathname = url.split('?')[0].split('#')[0];
  if (!inFactfoot && !TEXT_DOWNLOAD_RE.test(pathname)) return;

  ev.preventDefault();
  var rawName = pathname.substring(pathname.lastIndexOf('/') + 1) || 'download';
  var filename;
  try {
    filename = decodeURIComponent(rawName);
  } catch (e) {
    filename = rawName;
  }
  var originalText = a.textContent;
  var isBtn = a.classList.contains('btn');
  if (isBtn) {
    a.textContent = 'Downloading…';
    a.style.pointerEvents = 'none';
  }

  function done() {
    if (isBtn) {
      a.textContent = originalText;
      a.style.pointerEvents = '';
    }
  }

  fetchWithTimeout(url, {}, 15000)
    .then(function (res) {
      if (!res.ok) throw new Error('Fetch failed');
      return res.blob();
    })
    .then(function (blob) {
      var blobUrl = URL.createObjectURL(blob);
      var dlLink = document.createElement('a');
      dlLink.href = blobUrl;
      dlLink.download = filename;
      document.body.appendChild(dlLink);
      dlLink.click();
      setTimeout(function () {
        dlLink.remove();
        URL.revokeObjectURL(blobUrl);
      }, 1000);
      done();
    })
    .catch(function () {
      done();
      window.location.href = url;
    });
});

// ---- the encode selector: a run's alternate encodes beside its verification encode ----
// Each key puts its video in the player above it, and the key of the one
// playing is held down. Delegated, because the player of an age-gated run
// joins the page only once the reader has declared. With no player to put
// it in, or a click that asks for a new tab, the key is the plain link it
// is: the video where it is hosted.
document.addEventListener('click', function (ev) {
  var opt = ev.target.closest && ev.target.closest('.encopt');
  if (!opt || !opt.dataset.embed) return;
  if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey)
    return;
  var frame = document.querySelector('#run-player iframe');
  if (!frame) return;
  ev.preventDefault();
  if (opt.classList.contains('on')) return;
  frame.src = opt.dataset.embed;
  var watch = document.getElementById('run-encode-watch');
  if (watch) {
    watch.href = opt.href;
    watch.textContent = 'watch on ' + opt.dataset.name;
  }
  document.querySelectorAll('.encopt').forEach(function (other) {
    var playing = other === opt;
    other.classList.toggle('on', playing);
    if (playing) other.setAttribute('aria-current', 'true');
    else other.removeAttribute('aria-current');
  });
});

export const page = 'run';
window.TARApp.page = page;
