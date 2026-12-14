// toolAssisted.run — the landing page: the run grids (the lists and Random
// picks) and the Bluesky feed in the News & Events column. Moved out of
// app.js: these (.homegrid, #bskyfeed) exist only on the home page.
import { escapeHtml, rel } from './app.js';

// ---- the run grids: Freshly archived, Most liked, Most viewed, Random picks ----
// Each is a grid four across (two on a phone) that starts with a few rows.
// Its bottom-right slot is the more tile: the run that would come there,
// darkened under a big plus. A press puts that run in its place and deals
// twenty rows more of the same list, and the tile moves to the new
// bottom-right; once a list is spent the tile goes. The cards come from
// files of ready-made cards (views/home.py), fetched as they are needed.
//
// The lists (data-deck="ordered") ship their first cards in the page and
// read their files in order. Random picks cannot: a static build cannot
// deal a different hand to each visitor, so the page ships a few cards of
// the pool inside noscript (with scripting on they are text, and nothing of
// theirs downloads), laid out here at once with their thumbnails held back
// (the blurred placeholder shows) so the grid does not jump. One shard,
// chosen at random, then replaces them with a random hand of its cards, and
// more come from the rest of it, then from the other shards in random
// order, so no card comes twice in one pass through the pool. Once the pool
// is spent it is shuffled and dealt again, so its tile never goes. Picks
// also deal six rows by themselves as the reader scrolls to the grid's end,
// twice. Only if no shard arrives do the held thumbnails load.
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

// deals Random picks makes by itself as the reader scrolls, before the tile
// alone deals
var PICKS_AUTO = 2;
// rows one press of the more tile deals, at the grid's current width
var MORE_ROWS = 20;

function columnsOf(grid) {
  return (
    getComputedStyle(grid).gridTemplateColumns.split(' ').filter(Boolean)
      .length || 4
  );
}

// the more tile over a card: the run that would come next, under a plus.
// The lists' tile is a link to the whole list (a middle click opens it);
// Random picks has no such list, so its tile is a button.
function makeTile(href, what) {
  var tile = document.createElement(href ? 'a' : 'button');
  if (href) tile.href = href;
  else tile.type = 'button';
  tile.className = 'card moretile';
  tile.setAttribute('aria-label', 'Show more: ' + what);
  var prev = document.createElement('span');
  prev.className = 'moreprev';
  prev.setAttribute('aria-hidden', 'true');
  var plus = document.createElement('span');
  plus.className = 'moreplus';
  plus.setAttribute('aria-hidden', 'true');
  plus.textContent = '+';
  tile.appendChild(prev);
  tile.appendChild(plus);
  return tile;
}

function showUnder(tile, card) {
  tile.querySelector('.moreprev').innerHTML = card.innerHTML;
  var id = (card.getAttribute('href') || '').match(/M\d+/);
  if (id) tile.dataset.run = id[0];
}

document.querySelectorAll('.homegrid').forEach(function (grid) {
  var picks = grid.dataset.deck !== 'ordered';
  var section = grid.closest('section');
  var heading = section && section.querySelector('h2');
  var what = heading ? heading.textContent.trim() : 'runs';
  var count = parseInt(grid.dataset.shards, 10) || 0;
  var shards = [];
  for (var k = 0; k < count; k++) shards.push(k);
  if (picks) shards = shuffled(shards);
  var base = picks
    ? 'assets/picks/'
    : 'assets/shelves/' + grid.dataset.key + '/';
  var queue = [];
  // every card Random picks' shards brought, to deal again once it is spent
  var deck = [];
  var tile = grid.querySelector('.moretile');

  // the next file's cards onto the queue (Random picks' shuffled); a file
  // that does not arrive ends the fetching, so an offline reader is not sent
  // round them all
  function fetchShard() {
    var shard = shards.shift();
    return fetch(
      rel +
        base +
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
        if (picks) {
          deck = deck.concat(cards);
          cards = shuffled(cards);
        }
        queue = queue.concat(cards);
      })
      .catch(function () {
        shards = [];
      });
  }

  // n cards queued: from the files while any is left, then (Random picks)
  // the whole pool again, shuffled anew; copies, since the cards dealt
  // before stay on the grid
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

  // the tile shows the card that comes next, or goes once nothing does
  function paintTile() {
    if (!tile) return;
    if (queue.length) showUnder(tile, queue[0]);
    else {
      tile.remove();
      tile = null;
    }
  }

  var busy = false;
  // n cards more onto the grid, before the tile, and as many again as keep
  // the tile in the bottom-right slot: the cards and the tile fill whole rows
  function dealMore(n) {
    if (busy || !tile) return Promise.resolve();
    busy = true;
    tile.setAttribute('aria-busy', 'true');
    tile.querySelector('.moreplus').textContent = '…';
    var cols = columnsOf(grid);
    var cards = grid.querySelectorAll('.card:not(.moretile)').length;
    var take = n + ((cols - ((cards + n + 1) % cols)) % cols);
    return fill(take + 1).then(function () {
      queue.splice(0, take).forEach(function (card) {
        grid.insertBefore(card, tile);
      });
      busy = false;
      if (tile) {
        tile.removeAttribute('aria-busy');
        tile.querySelector('.moreplus').textContent = '+';
      }
      paintTile();
    });
  }

  // a press of the tile: twenty rows, as many cards as the grid is columns
  // wide (four, or two on a phone) for each. A press that asks for a new
  // tab is left to the link: the whole list, sorted the same way.
  grid.addEventListener('click', function (ev) {
    var hit = ev.target.closest && ev.target.closest('.moretile');
    if (!hit) return;
    if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey)
      return;
    ev.preventDefault();
    dealMore(MORE_ROWS * columnsOf(grid));
  });

  if (!picks) return;

  var deal = parseInt(grid.dataset.shuffle, 10) || 24;
  var fallback = grid.querySelector('noscript');
  var shipped = fallback ? cardsOf(fallback.textContent) : [];
  holdThumbs(shipped);
  while (grid.firstChild) grid.removeChild(grid.firstChild);
  shipped.slice(0, deal).forEach(function (card) {
    grid.appendChild(card);
  });
  if (!shards.length) {
    releaseThumbs(grid);
    return;
  }
  fill(deal).then(function () {
    if (!queue.length) {
      releaseThumbs(grid);
      return;
    }
    while (grid.firstChild) grid.removeChild(grid.firstChild);
    queue.splice(0, deal - 1).forEach(function (card) {
      grid.appendChild(card);
    });
    tile = makeTile(null, what);
    grid.appendChild(tile);
    paintTile();
    if (tile) startAuto();
  });

  // The first PICKS_AUTO deals come by themselves as the reader scrolls to
  // the end of the grid; after that only the tile deals. Capped, so the
  // footer under the grid stays within reach. They start a row early, so the
  // cards are there on arrival, and each answers a scroll of the reader's:
  // on a screen tall enough to show the tile at once, nothing is dealt
  // until the reader moves. The two cost no request: one shard is three
  // deals, and the first of them is already on the page.
  function startAuto() {
    if (!('IntersectionObserver' in window)) return;
    var autoLeft = PICKS_AUTO,
      inView = false,
      scrolled = false;
    var ahead = (grid.firstElementChild || {}).offsetHeight || 300;
    var end = document.createElement('div');
    end.className = 'gridend';
    grid.after(end);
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
      if (!autoLeft || !tile) {
        watch.disconnect();
        window.removeEventListener('scroll', onScroll);
        return;
      }
      if (!inView || !scrolled || busy) return;
      autoLeft--;
      scrolled = false;
      dealMore(deal);
    }
    watch.observe(end);
    window.addEventListener('scroll', onScroll, { passive: true });
  }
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
