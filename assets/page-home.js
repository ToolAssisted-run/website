// toolAssisted.run — the landing page: the drag-to-scroll shelves, the
// Random picks grid and the Bluesky feed in the News & Events column. Moved
// out of app.js: these ids (.hwrap, .picksmore, #bskyfeed) exist only on the
// home page.
import { escapeHtml, rel } from './app.js';

// ---- Random picks: the reader rolls the dice ----
// A static build cannot deal a different hand to each visitor, so the page
// ships a few cards of the pool and the pool itself as shard files of
// ready-made cards (views/home.py). The shipped cards come inside noscript,
// so with scripting on they are text and nothing of theirs downloads: they
// are laid out here at once with their thumbnails held back (the blurred
// placeholder shows), so the grid does not jump. One shard, chosen at random,
// then replaces them with a random data-shuffle of its cards (six rows of
// four), and as many again come as the reader scrolls to the grid's end,
// twice, then from the Load More button under it: from the rest of that
// shard, then from the other shards in random order. The shards split the
// pool, so no card comes twice in one pass. Once the pool is spent, it is
// shuffled and dealt again, so the button never runs out. Only if no shard
// arrives do the held thumbnails load.
function shuffled(items) {
  var list = items.slice();
  for (var i = list.length - 1; i > 0; i--) {
    var j = Math.floor(Math.random() * (i + 1));
    var swap = list[i];
    list[i] = list[j];
    list[j] = swap;
  }
  return list;
}

function cardsOf(html) {
  var box = document.createElement('template');
  box.innerHTML = html;
  return Array.prototype.slice.call(box.content.children);
}

function holdThumbs(cards) {
  cards.forEach(function (card) {
    card.querySelectorAll('img[src]').forEach(function (img) {
      img.setAttribute('data-held-src', img.getAttribute('src'));
      img.removeAttribute('src');
      img.style.visibility = 'hidden';
    });
  });
}

function releaseThumbs(grid) {
  grid.querySelectorAll('img[data-held-src]').forEach(function (img) {
    img.style.visibility = '';
    img.setAttribute('src', img.getAttribute('data-held-src'));
    img.removeAttribute('data-held-src');
  });
}

// deals the grid makes by itself as the reader scrolls, before the button
// takes over
var PICKS_AUTO = 2;
// rows one press of Load More deals, at the grid's current width
var PICKS_CLICK_ROWS = 20;

document.querySelectorAll('.hrow[data-shuffle]').forEach(function (grid) {
  var deal = parseInt(grid.dataset.shuffle, 10) || 24;
  var more = grid.parentElement.querySelector('.picksmore');
  var fallback = grid.querySelector('noscript');
  var shipped = fallback ? cardsOf(fallback.textContent) : [];
  holdThumbs(shipped);
  while (grid.firstChild) grid.removeChild(grid.firstChild);
  shipped.slice(0, deal).forEach(function (card) {
    grid.appendChild(card);
  });
  var count = parseInt(grid.dataset.shards, 10) || 0;
  var shards = [];
  for (var k = 0; k < count; k++) shards.push(k);
  shards = shuffled(shards);
  var queue = [];
  // every card the shards brought, kept to deal again once the pool is spent
  var deck = [];

  // the next shard's cards, shuffled, onto the queue; a shard that does not
  // arrive ends the fetching, so an offline reader is not sent round them all
  function fetchShard() {
    var shard = shards.shift();
    return fetch(
      rel +
        'assets/picks/' +
        shard +
        '.json?v=' +
        encodeURIComponent(grid.dataset.shardStamp || '')
    )
      .then(function (resp) {
        return resp.ok ? resp.json() : null;
      })
      .then(function (list) {
        var cards = Array.isArray(list) ? cardsOf(list.join('')) : [];
        if (!cards.length) shards = [];
        deck = deck.concat(cards);
        queue = queue.concat(shuffled(cards));
      })
      .catch(function () {
        shards = [];
      });
  }

  // n cards queued: from the shards while any is left, then the whole pool
  // again, shuffled anew (copies: the cards dealt before stay on the grid)
  function fill(n) {
    if (queue.length >= n) return Promise.resolve();
    if (shards.length)
      return fetchShard().then(function () {
        return fill(n);
      });
    while (queue.length < n && deck.length)
      queue = queue.concat(
        shuffled(deck).map(function (card) {
          return card.cloneNode(true);
        })
      );
    return Promise.resolve();
  }

  function paintMore() {
    if (more) more.hidden = !queue.length && !shards.length && !deck.length;
  }

  if (!shards.length) {
    releaseThumbs(grid);
    return;
  }
  fill(deal).then(function () {
    if (!queue.length) {
      releaseThumbs(grid);
    } else {
      while (grid.firstChild) grid.removeChild(grid.firstChild);
      queue.splice(0, deal).forEach(function (card) {
        grid.appendChild(card);
      });
    }
    paintMore();
  });
  if (!more) return;
  var label = more.textContent;
  var busy = false;
  // n cards more onto the grid
  function dealMore(n) {
    if (busy || more.hidden) return;
    busy = true;
    more.disabled = true;
    more.textContent = 'Loading\u2026';
    fill(n).then(function () {
      queue.splice(0, n).forEach(function (card) {
        grid.appendChild(card);
      });
      busy = false;
      more.disabled = false;
      more.textContent = label;
      paintMore();
    });
  }
  // a press deals PICKS_CLICK_ROWS rows: as many cards as the grid is
  // columns wide (four, or two on a phone) for each
  more.addEventListener('click', function () {
    var cols =
      getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean)
        .length || 4;
    dealMore(PICKS_CLICK_ROWS * cols);
  });

  // The first PICKS_AUTO deals come by themselves as the reader scrolls to
  // the end of the grid; after that only the button deals. Capped, so the
  // footer under the grid stays within reach. They start a row early, so the
  // cards are there on arrival, and each answers a scroll of the reader's:
  // on a screen tall enough to show the button at once, nothing is dealt
  // until the reader moves. The two cost no request: one shard is three
  // deals, and the first of them is already on the page.
  if (!('IntersectionObserver' in window)) return;
  var autoLeft = PICKS_AUTO,
    inView = false,
    scrolled = false;
  var ahead = (grid.firstElementChild || {}).offsetHeight || 300;
  var watch = new IntersectionObserver(
    function (entries) {
      inView = entries[entries.length - 1].isIntersecting;
      maybeAuto();
    },
    { rootMargin: '0px 0px ' + ahead + 'px 0px' }
  );
  function onScroll() {
    scrolled = true;
    maybeAuto();
  }
  function maybeAuto() {
    if (!autoLeft) {
      watch.disconnect();
      window.removeEventListener('scroll', onScroll);
      return;
    }
    if (!inView || !scrolled || busy || more.hidden) return;
    autoLeft--;
    scrolled = false;
    dealMore(deal);
  }
  watch.observe(more);
  window.addEventListener('scroll', onScroll, { passive: true });
});

// ---- shelves: one row, dragged sideways (home page) ----
// native touch panning is left alone; the mouse gets click-hold-drag,
// and the faint arrows appear only on the side with more to see
document.querySelectorAll('.hwrap > .hrow').forEach(function (row) {
  var wrap = row.parentElement;
  function makeArrow(dir) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'harr ' + (dir < 0 ? 'left' : 'right');
    b.textContent = dir < 0 ? '\u2039' : '\u203a';
    b.setAttribute('aria-label', dir < 0 ? 'scroll left' : 'scroll right');
    b.addEventListener('click', function () {
      row.scrollBy({ left: dir * row.clientWidth * 0.8, behavior: 'smooth' });
    });
    wrap.appendChild(b);
    return b;
  }
  var left = makeArrow(-1),
    right = makeArrow(1);
  function paint() {
    var max = row.scrollWidth - row.clientWidth - 1;
    left.hidden = row.scrollLeft <= 0;
    right.hidden = row.scrollLeft >= max;
  }
  row.addEventListener('scroll', paint, { passive: true });
  window.addEventListener('resize', paint);
  paint();
  var down = false,
    moved = false,
    startX = 0,
    startScroll = 0;
  row.addEventListener('pointerdown', function (e) {
    if (e.pointerType !== 'mouse' || e.button !== 0) return;
    down = true;
    moved = false;
    startX = e.clientX;
    startScroll = row.scrollLeft;
  });
  row.addEventListener('pointermove', function (e) {
    if (!down) return;
    var dx = e.clientX - startX;
    if (!moved && Math.abs(dx) > 4) {
      moved = true;
      row.classList.add('dragging');
      // capture only once it IS a drag: capturing on pointerdown
      // retargets the click at the row and kills the card links
      try {
        row.setPointerCapture(e.pointerId);
      } catch (err) {}
    }
    if (moved) row.scrollLeft = startScroll - dx;
  });
  function lift() {
    if (!down) return;
    down = false;
    setTimeout(function () {
      moved = false;
      row.classList.remove('dragging');
    }, 0);
  }
  row.addEventListener('pointerup', lift);
  row.addEventListener('pointercancel', lift);
  row.addEventListener(
    'click',
    function (e) {
      if (moved) {
        e.preventDefault();
        e.stopPropagation();
      }
    },
    true
  );
});

// ---- the frame ruler under each shelf title: a dial rides it ----
// it spans the part of the shelf in view and moves as the shelf scrolls, the
// way a TAStudio playhead marks the frames on screen; no easing, it simply
// is where the shelf is. Dragging it scrolls the shelf: a pixel of dial is
// as much of the shelf as the ruler is scaled to
document.querySelectorAll('.hwrap > .hrow').forEach(function (row) {
  var title = row.parentElement.previousElementSibling;
  if (!title || title.tagName !== 'H2') return;
  var dial = document.createElement('span');
  dial.className = 'rulerdial';
  dial.setAttribute('aria-hidden', 'true');
  title.appendChild(dial);
  function place() {
    var span = row.scrollWidth,
      seen = row.clientWidth;
    dial.hidden = span <= seen + 1;
    if (dial.hidden) return;
    dial.style.left = (row.scrollLeft / span) * 100 + '%';
    dial.style.width = (seen / span) * 100 + '%';
  }
  row.addEventListener('scroll', place, { passive: true });
  window.addEventListener('resize', place);
  place();
  var grab = null;
  dial.addEventListener('pointerdown', function (e) {
    if (e.button !== 0) return;
    e.preventDefault();
    grab = { x: e.clientX, scroll: row.scrollLeft };
    dial.classList.add('dragging');
    try {
      dial.setPointerCapture(e.pointerId);
    } catch (err) {}
  });
  dial.addEventListener('pointermove', function (e) {
    if (!grab) return;
    var scale = row.scrollWidth / title.clientWidth;
    row.scrollLeft = grab.scroll + (e.clientX - grab.x) * scale;
  });
  function drop() {
    grab = null;
    dial.classList.remove('dragging');
  }
  dial.addEventListener('pointerup', drop);
  dial.addEventListener('pointercancel', drop);
});

// one Bluesky post, rendered in our own markup
function bskyPostHtml(item, profileUrl, linkify, since) {
  var postView = item.post || {},
    record = postView.record || {};
  var rkey = String(postView.uri || '')
    .split('/')
    .pop();
  var url = profileUrl + '/post/' + rkey;
  var card = '';
  var embed = postView.embed || {};
  if (embed.external && embed.external.uri) {
    card =
      '<a class="bcard" href="' +
      escapeHtml(embed.external.uri) +
      '" rel="noopener">' +
      (embed.external.thumb
        ? '<img src="' +
          escapeHtml(embed.external.thumb) +
          '" alt="" loading="lazy">'
        : '') +
      '<span><b>' +
      escapeHtml(embed.external.title || embed.external.uri) +
      '</b>' +
      escapeHtml((embed.external.description || '').slice(0, 90)) +
      '</span></a>';
  } else if (embed.images && embed.images.length) {
    card =
      '<a class="bcard" href="' +
      escapeHtml(url) +
      '" rel="noopener">' +
      '<img src="' +
      escapeHtml(embed.images[0].thumb) +
      '" alt="' +
      escapeHtml(embed.images[0].alt || '') +
      '" loading="lazy">' +
      '<span><b>Image</b>view on Bluesky</span></a>';
  }
  return (
    '<article class="bpost"><div class="btext">' +
    linkify(record.text || '') +
    '</div>' +
    card +
    '<div class="bmeta"><a href="' +
    escapeHtml(url) +
    '" rel="noopener">' +
    since(record.createdAt || postView.indexedAt) +
    '</a>' +
    '<span>♥ ' +
    (postView.likeCount || 0) +
    '</span>' +
    '<span>↻ ' +
    (postView.repostCount || 0) +
    '</span></div></article>'
  );
}

// ---- Bluesky feed in the News & Events column ----
// The AT Protocol serves public posts as JSON to anybody (CORS open, no
// token, no cookies), so the panel renders in our own markup instead of
// handing the reader to a third-party widget.

// the Bluesky feed box: fetch the public feed and draw it
var feedBox = document.getElementById('bskyfeed');
if (feedBox) {
  var handle = feedBox.dataset.handle || '';
  var profileUrl = 'https://bsky.app/profile/' + handle;
  var since = function (iso) {
    var s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 3600) return Math.floor(s / 60) + 'm ago';
    if (s < 86400) return Math.floor(s / 3600) + 'h ago';
    if (s < 2592000) return Math.floor(s / 86400) + 'd ago';
    return new Date(iso).toISOString().slice(0, 10);
  };
  var linkify = function (text) {
    return escapeHtml(text).replace(/(https?:\/\/[^\s<]+)/g, function (u) {
      return '<a href="' + u + '" rel="noopener">' + u + '</a>';
    });
  };
  var showFeedError = function () {
    feedBox.innerHTML =
      '<p class="emptynote">Could not reach Bluesky just now. ' +
      'Read the latest at <a href="' +
      profileUrl +
      '">@' +
      escapeHtml(handle) +
      '</a>.</p>';
  };
  fetch(
    'https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?actor=' +
      encodeURIComponent(handle) +
      '&limit=10&filter=posts_no_replies'
  )
    .then(function (r) {
      return r.ok ? r.json() : Promise.reject(r.status);
    })
    .then(function (d) {
      var items = (d && d.feed) || [];
      if (!items.length) {
        feedBox.innerHTML =
          '<p class="emptynote">No posts yet. Follow ' +
          '<a href="' +
          profileUrl +
          '">@' +
          escapeHtml(handle) +
          '</a> for announcements.</p>';
        return;
      }
      feedBox.innerHTML = items
        .map(function (item) {
          return bskyPostHtml(item, profileUrl, linkify, since);
        })
        .join('');
    })
    .catch(showFeedError);
}

export const page = 'home';
window.TARApp.page = page;
