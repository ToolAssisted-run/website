// toolAssisted.run — the landing page: the run grids (the lists and Random
// picks) and the Bluesky feed in the News & Events column. Moved out of
// app.js: these (.homegrid, #bskyfeed) exist only on the home page.
import { escapeHtml, rel, initBlurhashes, fetchWithTimeout } from './app.js';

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
// is spent it is shuffled and dealt again, so its tile never goes. Only if
// no shard arrives do the held thumbnails load. No grid grows by itself as
// the reader scrolls: only the tile deals.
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
    card.querySelectorAll('source[srcset]').forEach((src) => {
      src.setAttribute('data-held-srcset', src.getAttribute('srcset'));
      src.removeAttribute('srcset');
    });
    card.querySelectorAll('img[src]').forEach(function (img) {
      img.setAttribute('data-held-src', img.getAttribute('src'));
      img.removeAttribute('src');
      img.style.visibility = 'hidden';
    });
  });
}

function releaseThumbs(grid) {
  grid.querySelectorAll('source[data-held-srcset]').forEach((src) => {
    src.setAttribute('srcset', src.getAttribute('data-held-srcset'));
    src.removeAttribute('data-held-srcset');
  });
  grid.querySelectorAll('img[data-held-src]').forEach(function (img) {
    img.style.visibility = '';
    img.setAttribute('src', img.getAttribute('data-held-src'));
    img.removeAttribute('data-held-src');
  });
}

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

  // the next file's cards onto the queue (Random picks' shuffled); on a
  // transient network/server blip, put the shard back so clicking the More
  // tile again retries instead of permanently removing the tile.
  let lastFetchFailed = false;
  function fetchShard() {
    const shard = shards.shift();
    lastFetchFailed = false;
    return fetchWithTimeout(
      `${rel}${base}${shard}.json?v=${encodeURIComponent(grid.dataset.shardStamp || '')}`,
      {},
      8000
    )
      .then((resp) => {
        if (!resp?.ok) throw new Error(`HTTP ${resp ? resp.status : 0}`);
        return resp.json();
      })
      .then((list) => {
        let cards = Array.isArray(list) ? cardsOf(list.join('')) : [];
        if (!cards.length) {
          shards = [];
          return;
        }
        if (picks) {
          deck = deck.concat(cards);
          cards = shuffled(cards);
        }
        queue = queue.concat(cards);
      })
      .catch(() => {
        lastFetchFailed = true;
        shards.unshift(shard);
      });
  }

  // n cards queued: from the files while any is left, then (Random picks)
  // the whole pool again, shuffled anew; copies, since the cards dealt
  // before stay on the grid
  function fill(n) {
    if (queue.length >= n) return Promise.resolve();
    if (shards.length)
      return fetchShard().then(() => {
        if (lastFetchFailed) return Promise.resolve();
        return fill(n);
      });
    while (queue.length < n && deck.length)
      queue = queue.concat(shuffled(deck).map((card) => card.cloneNode(true)));
    return Promise.resolve();
  }

  // the tile shows the card that comes next, or stays as retry on transient
  // error, or goes once nothing remains
  function paintTile() {
    if (!tile) return;
    if (queue.length) showUnder(tile, queue[0]);
    else if (lastFetchFailed && shards.length) {
      const plus = tile.querySelector('.moreplus');
      if (plus) plus.textContent = '↻';
    } else {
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
      initBlurhashes(grid);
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

  var deal = parseInt(grid.dataset.shuffle, 10) || 32;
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
    initBlurhashes(grid);
  });
});

// one Bluesky post, rendered in our own markup
function bskyPostHtml(item, profileUrl, linkify, since) {
  const safeHttpUrl = (u) =>
    typeof u === 'string' && /^https?:\/\//i.test(u) ? u : '';
  const postView = item.post || {};
  const record = postView.record || {};
  const rkey = String(postView.uri || '')
    .split('/')
    .pop();
  const url = safeHttpUrl(profileUrl + '/post/' + encodeURIComponent(rkey));
  let card = '';
  const embed = postView.embed || {};
  const extUri = safeHttpUrl(embed.external?.uri);
  const extThumb = safeHttpUrl(embed.external?.thumb);
  if (extUri) {
    card =
      '<a class="bcard" href="' +
      escapeHtml(extUri) +
      '" rel="noopener noreferrer">' +
      (extThumb
        ? '<img src="' + escapeHtml(extThumb) + '" alt="" loading="lazy">'
        : '') +
      '<span><b>' +
      escapeHtml(embed.external.title || extUri) +
      '</b>' +
      escapeHtml((embed.external.description || '').slice(0, 90)) +
      '</span></a>';
  } else if (embed.images?.length) {
    const imgThumb = safeHttpUrl(embed.images[0].thumb);
    if (imgThumb && url) {
      card =
        '<a class="bcard" href="' +
        escapeHtml(url) +
        '" rel="noopener noreferrer">' +
        '<img src="' +
        escapeHtml(imgThumb) +
        '" alt="' +
        escapeHtml(embed.images[0].alt || '') +
        '" loading="lazy">' +
        '<span><b>Image</b>view on Bluesky</span></a>';
    }
  }
  return (
    '<article class="bpost"><div class="btext">' +
    linkify(record.text || '') +
    '</div>' +
    card +
    '<div class="bmeta">' +
    (url
      ? '<a href="' +
        escapeHtml(url) +
        '" rel="noopener noreferrer">' +
        escapeHtml(since(record.createdAt || postView.indexedAt)) +
        '</a>'
      : '<span>' +
        escapeHtml(since(record.createdAt || postView.indexedAt)) +
        '</span>') +
    '<span>♥ ' +
    (Number(postView.likeCount) || 0) +
    '</span>' +
    '<span>↻ ' +
    (Number(postView.repostCount) || 0) +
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
  var profileUrl = 'https://bsky.app/profile/' + encodeURIComponent(handle);
  var since = function (iso) {
    var d = new Date(iso);
    var t = d.getTime();
    if (!Number.isFinite(t)) return '';
    var s = Math.max(0, (Date.now() - t) / 1000);
    if (s < 3600) return Math.floor(s / 60) + 'm ago';
    if (s < 86400) return Math.floor(s / 3600) + 'h ago';
    if (s < 2592000) return Math.floor(s / 86400) + 'd ago';
    return d.toISOString().slice(0, 10);
  };
  var linkify = function (text) {
    return escapeHtml(text).replace(/(https?:\/\/[^\s<]+)/g, function (u) {
      return '<a href="' + u + '" rel="noopener noreferrer">' + u + '</a>';
    });
  };
  var showFeedError = function () {
    feedBox.innerHTML =
      '<p class="emptynote">Could not reach Bluesky just now. ' +
      'Read the latest at <a href="' +
      escapeHtml(profileUrl) +
      '">@' +
      escapeHtml(handle) +
      '</a>.</p>';
  };
  fetchWithTimeout(
    'https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?actor=' +
      encodeURIComponent(handle) +
      '&limit=10&filter=posts_no_replies',
    {},
    8000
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
          escapeHtml(profileUrl) +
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
