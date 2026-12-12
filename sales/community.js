/* MMM Sales community side panel: how to join, the plan, upcoming items and plans (hearts and short
   comments for signed-up customers), the community showcase, private questions and ideas, business
   links and the community guidelines. All text from the server is shown as plain text. */
(function () {
  'use strict';
  var TOK = 'mmm-wallet-token';
  var API = (localStorage.getItem('mmm-wallet-api') || (location.hostname.endsWith('.pythonanywhere.com') ? location.origin : (location.hostname === 'localhost' || location.hostname === '127.0.0.1' ? location.origin : ''))).replace(/\/$/, '');
  var state = { posts: [], business: { about: '', links: [] }, me: { signedIn: false, name: '' }, limits: { comment: 280, idea: 1000 }, loaded: false, failed: false, mine: null };
  var tab = 'join', lastFocus = null, open = false;

  function el(tag, attrs, kids) {
    var e = document.createElement(tag);
    if (attrs) for (var k in attrs) {
      if (k === 'text') e.textContent = attrs[k];
      else if (k === 'class') e.className = attrs[k];
      else if (k.slice(0, 2) === 'on') e.addEventListener(k.slice(2), attrs[k]);
      else if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) e.setAttribute(k, attrs[k] === true ? '' : attrs[k]);
    }
    (kids || []).forEach(function (c) { if (c) e.appendChild(typeof c === 'string' ? document.createTextNode(c) : c); });
    return e;
  }
  function token() { return localStorage.getItem(TOK) || ''; }
  async function api(path, opt) {
    opt = opt || {};
    var h = {};
    if (opt.json !== undefined) { h['Content-Type'] = 'application/json'; opt.body = JSON.stringify(opt.json); }
    if (token()) h.Authorization = 'Bearer ' + token();
    var r = await fetch(API + path, { method: opt.method || 'GET', headers: h, body: opt.body, cache: 'no-store' });
    var j = {}; try { j = await r.json(); } catch (e) {}
    if (!r.ok) { var x = new Error(j.error || ('Something went wrong (' + r.status + '). Try again.')); x.status = r.status; x.code = j.code; throw x; }
    return j;
  }
  function ago(t) {
    var s = Math.max(1, Math.floor(Date.now() / 1000 - t));
    if (s < 60) return 'just now'; if (s < 3600) return Math.floor(s / 60) + 'm ago';
    if (s < 86400) return Math.floor(s / 3600) + 'h ago'; if (s < 86400 * 30) return Math.floor(s / 86400) + 'd ago';
    return new Date(t * 1000).toLocaleDateString();
  }
  var EMOJI = { item: '\u2728', plan: '\uD83D\uDDD3\uFE0F', showcase: '\uD83C\uDFA8' };

  /* ---------------- page hooks: header button, side tab, home teaser ---------------- */
  var holder, lockCard;
  function hooks() {
    var hdr = document.querySelector('header');
    if (hdr) {
      var b = el('button', { type: 'button', class: 'cm-hbtn', id: 'cm-open', 'aria-haspopup': 'dialog', 'aria-controls': 'cm-panel', 'aria-label': 'Menu: join, our vision, how buying works, ideas', onclick: function () { openPanel('menu'); } }, [el('span', { class: 'cm-ic', 'aria-hidden': 'true', text: '\u2630' }), el('span', { class: 'cm-lbl', text: 'Menu' })]);
      var w = document.getElementById('hdr-wallet');
      hdr.insertBefore(b, w || hdr.lastChild);
    }
    var wm = document.getElementById('w-menu'); if (wm) wm.onclick = function () { openPanel('menu'); };
    // The long reads (vision, get started, how the wallet works, your wallet) live in the menu now.
    holder = el('div', { id: 'cm-holder', hidden: true });
    document.body.appendChild(holder);
    ['vision', 'start', 'how', 'wallet'].forEach(function (id) { var n = document.getElementById(id); if (n) { n.setAttribute('data-cm-moved', ''); holder.appendChild(n); } });
    // Members-only card, shown instead of the items to people who haven't joined.
    var secs = document.getElementById('sections');
    lockCard = el('section', { class: 'cm-lock', id: 'members-only', 'aria-labelledby': 'cm-lock-h' }, [
      el('div', { class: 'cm-lock-ic', 'aria-hidden': 'true', text: '\uD83D\uDD12' }),
      el('h2', { id: 'cm-lock-h', text: 'Members see everything' }),
      el('p', { text: 'Join free to see every item, preorder and closet find, heart what you love and send us ideas.' }),
      el('ul', { class: 'cm-lock-list' }, [el('li', { text: 'Free to join' }), el('li', { text: 'No card needed' }), el('li', { text: 'Nothing to pay until you buy' })]),
      el('div', { class: 'cta' }, [el('a', { class: 'btn', href: 'wallet.html', text: 'Join free' }), el('button', { type: 'button', class: 'btn ghost', onclick: function () { openPanel('join'); } }, ['How joining works'])]),
      el('p', { class: 'cm-lock-in' }, ['Already joined? ', el('a', { href: 'wallet.html', text: 'Sign in' })])]);
    if (secs) secs.parentNode.insertBefore(lockCard, secs.nextSibling);
    // Guests: section bars, News and item links open the join screen instead of the items.
    document.addEventListener('click', function (e) {
      if (!document.body.classList.contains('mmm-guest')) return;
      var t = e.target.closest && e.target.closest('#sections [data-cat], #news-btn, #cats [data-cat], a[href="#sections"], a[href^="#item-"]');
      if (!t || (panel && panel.contains(t))) return;
      e.preventDefault(); e.stopImmediatePropagation(); openPanel('join');
    }, true);
    var news = document.getElementById('news-btn');
    if (news) {
      var t = el('section', { class: 'cm-teaser', id: 'community', 'aria-labelledby': 'cm-t-h' }, [
        el('p', { class: 'cm-kick', text: 'Community' }),
        el('h2', { id: 'cm-t-h', text: 'Coming up: heart what you love' }),
        el('div', { class: 'cm-row', id: 'cm-t-row' }, [el('p', { class: 'cm-empty', text: 'Loading\u2026' })]),
        el('div', { class: 'cta', style: 'margin-top:8px' }, [
          el('button', { type: 'button', class: 'cm-btn', onclick: function () { openPanel('coming'); } }, ['See what\u2019s coming']),
          el('button', { type: 'button', class: 'cm-btn ghost', onclick: function () { openPanel('share'); } }, ['Share an idea'])])]);
      var anchor = document.getElementById('notify-card') || secs;
      if (anchor) anchor.parentNode.insertBefore(t, anchor.nextSibling);
    }
    setGuest(!token());
  }
  function setGuest(g) {
    document.body.classList.toggle('mmm-guest', g);
    document.body.classList.toggle('mmm-member', !g);
  }
  function renderTeaser() {
    var row = document.getElementById('cm-t-row'); if (!row) return;
    row.textContent = '';
    if (state.failed) { row.appendChild(el('p', { class: 'cm-empty', text: 'Couldn\u2019t load the community right now. Pull down to refresh.' })); return; }
    var list = state.posts.slice(0, 6);
    if (!list.length) { row.appendChild(el('p', { class: 'cm-empty', text: 'New items and plans will show up here soon. Open the community panel to see how to join and to send us your ideas.' })); return; }
    list.forEach(function (p) {
      var ph = el('div', { class: 'cm-ph', 'aria-hidden': 'true' }, p.photo ? [el('img', { src: API + p.photo, alt: '', loading: 'lazy' })] : [EMOJI[p.kind] || '\u2728']);
      row.appendChild(el('button', { type: 'button', class: 'cm-mini', onclick: function () { openPanel(p.kind === 'showcase' ? 'showcase' : 'coming', p.id); } }, [ph,
        el('div', { class: 'cm-mt' }, [el('small', { text: p.kindLabel + (p.when ? ' \u00b7 ' + p.when : '') }), el('b', { text: p.title }), el('small', { text: '\u2665 ' + p.hearts + '  \u00b7  ' + p.comments.length + ' comment' + (p.comments.length === 1 ? '' : 's') })])]));
    });
  }

  /* ---------------- the side panel ---------------- */
  var VIEWS = {
    join: ['Join free', '\uD83D\uDC9C'], vision: ['Our vision', '\uD83C\uDF1F'], how: ['How buying works', '\uD83D\uDC5B'],
    coming: ['Coming up', '\u2728'], showcase: ['What people make', '\uD83C\uDFA8'], share: ['Ideas & questions', '\uD83D\uDCA1'],
    about: ['About us & links', '\uD83C\uDFE0'], rules: ['Community guidelines', '\uD83E\uDD1D'], menu: ['Menu', '']
  };
  var panel, scrim, body, backBtn, titleEl;
  function build() {
    scrim = el('div', { class: 'cm-scrim', hidden: true, onclick: closePanel });
    backBtn = el('button', { type: 'button', class: 'cm-back', 'aria-label': 'Back to the menu', hidden: true, onclick: function () { show('menu'); backBtn.blur(); var f = body.querySelector('button'); if (f) f.focus(); } }, ['\u2039 Menu']);
    titleEl = el('h2', { id: 'cm-title' }, ['Menu']);
    body = el('div', { class: 'cm-body', id: 'cm-body', tabindex: '-1' });
    panel = el('div', { class: 'cm-panel', id: 'cm-panel', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'cm-title', hidden: true }, [
      el('div', { class: 'cm-top' }, [el('img', { src: 'icon-192.png', alt: '', width: '40', height: '40' }), backBtn, titleEl,
        el('button', { type: 'button', class: 'cm-x', 'aria-label': 'Close the menu', onclick: closePanel }, ['\u00d7'])]),
      body]);
    document.addEventListener('keydown', function (e) {
      if (!open || e.key !== 'Escape') return;
      e.preventDefault(); if (tab !== 'menu') { show('menu'); var f = body.querySelector('button,a[href]'); if (f) f.focus(); } else closePanel();
    });
    panel.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab') return;
      var f = Array.prototype.filter.call(panel.querySelectorAll('button,a[href],input,textarea,select,[tabindex]:not([tabindex="-1"])'), function (x) { return !x.disabled && x.offsetParent !== null && !x.closest('.cm-hp'); });
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { f[f.length - 1].focus(); e.preventDefault(); }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { f[0].focus(); e.preventDefault(); }
    });
    document.body.appendChild(scrim); document.body.appendChild(panel);
  }
  function openPanel(which, postId) {
    if (!panel) build();
    if (!open) lastFocus = document.activeElement;
    scrim.hidden = false; panel.hidden = false; open = true;
    document.body.classList.add('cm-lock');
    requestAnimationFrame(function () { scrim.classList.add('on'); panel.classList.add('on'); });
    show(which || 'menu', postId);
    setTimeout(function () { if (postId) return; var x = which && which !== 'menu' ? backBtn : panel.querySelector('.cm-x'); if (x) x.focus(); }, 60);
    load();
  }
  function closePanel() {
    if (!open) return; open = false;
    scrim.classList.remove('on'); panel.classList.remove('on');
    document.body.classList.remove('cm-lock');
    setTimeout(function () { if (!open) { scrim.hidden = true; panel.hidden = true; } }, 320);
    if (/^#(community-|post-)/.test(location.hash)) history.replaceState(null, '', location.pathname + location.search);
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }
  function show(which, postId) {
    if (!VIEWS[which]) which = 'menu';
    tab = which;
    titleEl.textContent = VIEWS[which][0];
    backBtn.hidden = which === 'menu';
    render(postId);
    if (!postId) body.scrollTop = 0;
  }
  function render(postId) {
    if (!body) return;
    Array.prototype.forEach.call(body.querySelectorAll('[data-cm-moved]'), function (n) { holder.appendChild(n); });
    body.textContent = '';
    ({ menu: viewMenu, join: viewJoin, vision: viewVision, how: viewHow, coming: viewComing, showcase: viewShowcase, share: viewShare, about: viewAbout, rules: viewRules })[tab]();
    if (postId) {
      var c = document.getElementById('cm-post-' + postId);
      if (c) { c.scrollIntoView({ block: 'start' }); var h = c.querySelector('h4'); if (h) { h.tabIndex = -1; h.focus(); } }
    }
  }
  function moveIn(id) { var n = document.getElementById(id); if (n) body.appendChild(n); }

  /* ---------------- the menu ---------------- */
  function tile(view, sub) {
    return el('button', { type: 'button', class: 'cm-tile', onclick: function () { show(view); var b = backBtn; setTimeout(function () { b.focus(); }, 30); } }, [
      el('span', { class: 'cm-tile-ic', 'aria-hidden': 'true', text: VIEWS[view][1] }), el('span', { class: 'cm-tile-tx' }, [el('b', { text: VIEWS[view][0] }), el('small', { text: sub })]), el('span', { class: 'cm-tile-go', 'aria-hidden': 'true', text: '\u203a' })]);
  }
  function shopLink(label, cat, ic) {
    return el('button', { type: 'button', class: 'cm-shop', onclick: function () {
      closePanel();
      if (document.body.classList.contains('mmm-guest')) { setTimeout(function () { openPanel('join'); }, 340); return; }
      var b = document.querySelector('#sections [data-cat="' + cat + '"]') || document.getElementById('news-btn');
      setTimeout(function () { if (b) b.click(); }, 330);
    } }, [el('span', { 'aria-hidden': 'true', text: ic }), label]);
  }
  function viewMenu() {
    var guest = !state.me.signedIn && document.body.classList.contains('mmm-guest');
    if (guest) body.appendChild(el('div', { class: 'cm-hello' }, [el('b', { text: 'Join free to see everything' }), el('span', { text: 'No card needed. Nothing to pay until you buy.' }), el('a', { class: 'cm-btn', href: 'wallet.html', text: 'Join free' })]));
    else if (state.me.name) body.appendChild(el('p', { class: 'cm-hi', text: 'Hi, ' + state.me.name.split(' ')[0] + '!' }));
    body.appendChild(el('p', { class: 'cm-sec', text: 'Shop' + (guest ? ' (members)' : '') }));
    body.appendChild(el('div', { class: 'cm-shops' }, [shopLink('Preorders', 'preorder', '\uD83D\uDCC5'), shopLink('Ready to buy', 'regular', '\u2728'), shopLink('Closet finds', 'clearance', '\uD83D\uDCE6'), shopLink('News', 'news', '\uD83D\uDCE3')]));
    body.appendChild(el('p', { class: 'cm-sec', text: 'Get started' }));
    body.appendChild(tile('join', guest ? 'Free, takes a minute' : 'You\u2019re a member'));
    body.appendChild(tile('how', 'The wallet, preorders, shipping'));
    body.appendChild(tile('vision', 'Where we\u2019re headed'));
    body.appendChild(el('p', { class: 'cm-sec', text: 'Community' }));
    body.appendChild(tile('coming', 'Heart upcoming items and plans'));
    body.appendChild(tile('showcase', 'Creations from our community'));
    body.appendChild(tile('share', 'Send us an idea or a question'));
    body.appendChild(tile('about', 'Whatnot, social media and more'));
    body.appendChild(tile('rules', 'Six short rules'));
  }
  // Long lists show just their bold headings; tap one to read it.
  function compact(list) {
    if (!list || list.getAttribute('data-cm-compact')) return;
    list.setAttribute('data-cm-compact', '1');
    Array.prototype.forEach.call(list.children, function (li, i) {
      var head = li.querySelector('b'); if (!head) return;
      var more = el('div', { class: 'cm-more', id: 'cm-more-' + list.className.replace(/\W/g, '') + i });
      Array.prototype.slice.call(li.childNodes).forEach(function (n) { if (n !== head && !(n.contains && n.contains(head))) more.appendChild(n); });
      var btn = el('button', { type: 'button', class: 'cm-fold', 'aria-expanded': 'false', 'aria-controls': more.id });
      btn.appendChild(head); btn.appendChild(el('span', { class: 'cm-fold-ic', 'aria-hidden': 'true', text: '+' }));
      btn.onclick = function () { var on = btn.getAttribute('aria-expanded') !== 'true'; btn.setAttribute('aria-expanded', on ? 'true' : 'false'); li.classList.toggle('cm-open', on); };
      li.textContent = ''; li.appendChild(btn); li.appendChild(more);
    });
  }
  function viewVision() { moveIn('vision'); compact(body.querySelector('.v-list')); }
  function viewHow() { moveIn('how'); moveIn('wallet'); compact(body.querySelector('#how .steps')); }
  function gate(what) {
    return el('div', { class: 'cm-gate' }, ['Only signed-up customers can ' + what + '. ', el('a', { href: 'wallet.html', text: 'Sign up or sign in' }), ' \u2014 it\u2019s free, no card needed.']);
  }

  /* ---------------- Join: how to join + the overall plan ---------------- */
  function viewJoin() {
    var signed = state.me.signedIn;
    body.appendChild(el('div', { class: 'cm-free' }, [el('b', { text: 'Joining is free.' }), ' No card, no payment. Nothing is required until you buy something.']));
    body.appendChild(el('ol', { class: 'cm-steps' }, [
      el('li', {}, [el('b', { text: signed ? 'You\u2019re a member' : 'Join free' }), el('br'), signed ? ('Signed in as ' + state.me.name + '.') : 'Your real first and last name (the one on your ID) and your email. A business name is optional.']),
      el('li', {}, [el('b', { text: 'See everything' }), el('br'), 'Members see every preorder, item and closet find.']),
      el('li', {}, [el('b', { text: 'Turn on alerts' }), el('br'), 'Tap the bell at the top to hear about new pieces first.']),
      el('li', {}, [el('b', { text: 'Heart, comment, share ideas' }), el('br'), 'Help us decide what to make next.'])]));
    body.appendChild(signed ? el('a', { class: 'cm-btn ghost', href: 'wallet.html', style: 'width:100%', text: 'Open my account' }) : el('a', { class: 'cm-btn', href: 'wallet.html', style: 'width:100%', text: 'Join free' }));
    body.appendChild(el('p', { class: 'cm-fine', text: 'Nicknames and made-up names aren\u2019t accepted. We don\u2019t check IDs or emails, so please be yourself. Your email is never shown to others.' }));
  }

  /* ---------------- posts (Coming up + Showcase) ---------------- */
  function loadingOr(list, emptyText) {
    if (!state.loaded && !state.failed) { body.appendChild(el('p', { class: 'cm-empty', role: 'status', text: 'Loading\u2026' })); return true; }
    if (state.failed) { body.appendChild(el('div', {}, [el('p', { class: 'cm-msg bad', role: 'alert', text: 'Couldn\u2019t load the community. Check your connection.' }), el('button', { type: 'button', class: 'cm-btn ghost', onclick: load }, ['Try again'])])); return true; }
    if (!list.length) { body.appendChild(el('p', { class: 'cm-empty', text: emptyText })); return true; }
    return false;
  }
  function viewComing() {
    body.appendChild(el('h3', { text: 'What\u2019s coming' }));
    body.appendChild(el('p', { text: 'Upcoming items and plans. Heart what you love and tell us what you think \u2014 it helps us decide what to make next.' }));
    if (!state.me.signedIn) body.appendChild(gate('heart and comment'));
    var list = state.posts.filter(function (p) { return p.kind !== 'showcase'; });
    if (loadingOr(list, 'Nothing posted here yet. Check back soon, or send us an idea for what you\u2019d love to see.')) return;
    list.forEach(function (p) { body.appendChild(card(p)); });
  }
  function viewShowcase() {
    body.appendChild(el('h3', { text: 'What people are making' }));
    body.appendChild(el('p', { text: 'Ideas and creations from our community and maker friends, shared with their OK.' }));
    var list = state.posts.filter(function (p) { return p.kind === 'showcase'; });
    if (loadingOr(list, 'The showcase is just getting started. Make something? Share a photo with us and tick \u201cOK to feature\u201d \u2014 you could be first.')) {
      if (state.loaded) body.appendChild(el('button', { type: 'button', class: 'cm-btn', onclick: function () { show('share'); } }, ['Share what you make']));
      return;
    }
    if (!state.me.signedIn) body.appendChild(gate('heart and comment'));
    list.forEach(function (p) { body.appendChild(card(p)); });
  }
  function card(p) {
    var c = el('article', { class: 'cm-card', id: 'cm-post-' + p.id });
    if (p.photo) c.appendChild(el('img', { src: API + p.photo, alt: 'Photo: ' + p.title, loading: 'lazy' }));
    var b = el('div', { class: 'cm-cb' });
    b.appendChild(el('div', {}, [el('span', { class: 'cm-tag ' + p.kind, text: p.kindLabel }), p.when ? el('span', { class: 'cm-when', text: p.when }) : null]));
    b.appendChild(el('h4', { text: p.title }));
    if (p.body) b.appendChild(el('p', { class: 'cm-txt', text: p.body }));
    if (p.credit) b.appendChild(el('p', { class: 'cm-credit', text: 'Shared by ' + p.credit }));
    var heart = el('button', { type: 'button', class: 'cm-heart', 'aria-pressed': p.hearted ? 'true' : 'false', 'aria-label': (p.hearted ? 'Remove your heart' : 'Heart this') + ' (' + p.hearts + ')' }, [el('span', { class: 'h', 'aria-hidden': 'true', text: p.hearted ? '\u2665' : '\u2661' }), el('span', { text: String(p.hearts) })]);
    var msg = el('p', { class: 'cm-msg', role: 'status' });
    heart.onclick = async function () {
      if (!state.me.signedIn) { msg.className = 'cm-msg bad'; msg.textContent = 'Sign up or sign in to heart things.'; return; }
      heart.disabled = true;
      try { var r = await api('/api/community/posts/' + encodeURIComponent(p.id) + '/heart', { method: 'POST', json: { on: !p.hearted } }); p.hearted = r.hearted; p.hearts = r.hearts; msg.textContent = ''; replace(c, p); renderTeaser(); }
      catch (e) { heart.disabled = false; handleAuth(e); msg.className = 'cm-msg bad'; msg.textContent = e.message; }
    };
    var share = el('button', { type: 'button', class: 'cm-share', onclick: function () { sharePost(p, msg); } }, [el('span', { 'aria-hidden': 'true', text: '\u2197' }), 'Share']);
    b.appendChild(el('div', { class: 'cm-acts' }, [heart, share, el('span', { style: 'font-size:13px;color:var(--muted)', text: p.comments.length + ' comment' + (p.comments.length === 1 ? '' : 's') })]));
    b.appendChild(msg);
    var cm = el('div', { class: 'cm-cm' });
    p.comments.forEach(function (m) {
      var row = el('div', { class: 'cm-c' }, [el('b', { text: m.author }), el('span', { style: 'font-size:12px;color:var(--muted)', text: '  ' + ago(m.created) }), el('p', { text: m.body })]);
      if (m.mine) row.appendChild(el('button', { type: 'button', text: 'Delete my comment', onclick: async function () {
        try { var r = await api('/api/community/comments/' + encodeURIComponent(m.id), { method: 'DELETE' }); if (r.post) { Object.assign(p, r.post); replace(c, p); } } catch (e) { msg.className = 'cm-msg bad'; msg.textContent = e.message; }
      } }));
      cm.appendChild(row);
    });
    if (state.me.signedIn) cm.appendChild(commentForm(p, c));
    b.appendChild(cm);
    c.appendChild(b);
    return c;
  }
  function replace(c, p) { var n = card(p); c.replaceWith(n); var h = n.querySelector('.cm-heart'); if (h) h.focus(); }
  function commentForm(p, c) {
    var max = state.limits.comment, id = 'cm-c-' + p.id;
    var ta = el('textarea', { id: id, maxlength: String(max), rows: '2', placeholder: 'Leave a short comment', required: true });
    var count = el('div', { class: 'cm-count', 'aria-live': 'polite', text: '0/' + max });
    ta.oninput = function () { count.textContent = ta.value.length + '/' + max; };
    var agree = el('input', { type: 'checkbox', id: id + '-ok' });
    if (localStorage.getItem('mmm-cm-guidelines') === '1') agree.checked = true;
    var msg = el('p', { class: 'cm-msg', role: 'status' });
    var btn = el('button', { type: 'submit', class: 'cm-btn', style: 'min-height:40px;margin-top:6px', text: 'Post comment' });
    var f = el('form', { class: 'cm-form', novalidate: true }, [el('label', { for: id, text: 'Your comment' }), ta, count,
      el('label', { class: 'cm-chk', for: id + '-ok' }, [agree, el('span', { text: 'I\u2019ll follow the community guidelines.' })]), btn, msg]);
    f.onsubmit = async function (e) {
      e.preventDefault(); msg.className = 'cm-msg';
      var v = ta.value.trim();
      if (v.length < 2) { msg.className = 'cm-msg bad'; msg.textContent = 'Write a short comment first.'; ta.focus(); return; }
      if (!agree.checked) { msg.className = 'cm-msg bad'; msg.textContent = 'Please tick the guidelines box.'; agree.focus(); return; }
      btn.disabled = true; btn.textContent = 'Posting\u2026';
      try {
        var r = await api('/api/community/posts/' + encodeURIComponent(p.id) + '/comments', { method: 'POST', json: { body: v, agree: true } });
        localStorage.setItem('mmm-cm-guidelines', '1');
        Object.assign(p, r.post); var n = card(p); c.replaceWith(n);
        var s = n.querySelector('.cm-cm form .cm-msg'); if (s) { s.className = 'cm-msg ok'; s.textContent = 'Your comment is posted.'; }
        renderTeaser();
      } catch (x) { handleAuth(x); btn.disabled = false; btn.textContent = 'Post comment'; msg.className = 'cm-msg bad'; msg.textContent = x.message; }
    };
    return f;
  }
  async function sharePost(p, msg) {
    var url = location.origin + location.pathname + '#post-' + p.id;
    var data = { title: p.title + ' \u00b7 Magic Mouse Memories', text: p.title, url: url };
    try {
      if (navigator.share) { await navigator.share(data); return; }
      await navigator.clipboard.writeText(url); msg.className = 'cm-msg ok'; msg.textContent = 'Link copied. Paste it anywhere to share.';
    } catch (e) {
      if (e && e.name === 'AbortError') return;
      msg.className = 'cm-msg'; msg.textContent = 'Copy this link to share: ' + url;
    }
  }

  /* ---------------- Share an idea / ask a question ---------------- */
  function viewShare() {
    body.appendChild(el('h3', { text: 'Share an idea or ask a question' }));
    body.appendChild(el('p', { text: 'Tell us what you\u2019d love to see, ask us anything, or show us something you make. It comes privately to us \u2014 we get an alert and reply here.' }));
    if (!state.me.signedIn) { body.appendChild(gate('send ideas and questions')); return; }
    var max = state.limits.idea;
    var topic = el('select', { id: 'cm-i-topic' }, [['idea', 'An idea for something to make'], ['question', 'A question'], ['make', 'Something I make (photo welcome)'], ['other', 'Something else']].map(function (o) { return el('option', { value: o[0], text: o[1] }); }));
    var title = el('input', { type: 'text', id: 'cm-i-title', maxlength: '80', placeholder: 'Optional', autocomplete: 'off' });
    var ta = el('textarea', { id: 'cm-i-body', maxlength: String(max), rows: '5', required: true, placeholder: 'What would you love to see?' });
    var count = el('div', { class: 'cm-count', text: '0/' + max });
    ta.oninput = function () { count.textContent = ta.value.length + '/' + max; };
    var photo = el('input', { type: 'file', id: 'cm-i-photo', accept: 'image/jpeg,image/png,image/webp,image/heic,image/heif' });
    var feat = el('input', { type: 'checkbox', id: 'cm-i-feat' });
    var agree = el('input', { type: 'checkbox', id: 'cm-i-ok' });
    if (localStorage.getItem('mmm-cm-guidelines') === '1') agree.checked = true;
    var hp = el('div', { class: 'cm-hp', 'aria-hidden': 'true' }, [el('label', { for: 'cm-i-web', text: 'Leave this empty' }), el('input', { type: 'text', id: 'cm-i-web', tabindex: '-1', autocomplete: 'off' })]);
    var msg = el('p', { class: 'cm-msg', role: 'status', 'aria-live': 'polite' });
    var btn = el('button', { type: 'submit', class: 'cm-btn', style: 'margin-top:10px', text: 'Send to Magic Mouse Memories' });
    var f = el('form', { class: 'cm-form', novalidate: true }, [
      el('label', { for: 'cm-i-topic', text: 'What is it?' }), topic,
      el('label', { for: 'cm-i-title', text: 'Title' }), title,
      el('label', { for: 'cm-i-body', text: 'Your message' }), ta, count,
      el('label', { for: 'cm-i-photo', text: 'Photo (optional)' }), photo,
      el('label', { class: 'cm-chk', for: 'cm-i-feat' }, [feat, el('span', { text: 'OK to feature this on the site with my first name and last initial (and business name). We\u2019ll pick what to share; nothing is public until we post it.' })]),
      el('label', { class: 'cm-chk', for: 'cm-i-ok' }, [agree, el('span', { text: 'I\u2019ll follow the community guidelines.' })]),
      hp, btn, msg]);
    f.onsubmit = async function (e) {
      e.preventDefault(); msg.className = 'cm-msg';
      if (ta.value.trim().length < 5) { msg.className = 'cm-msg bad'; msg.textContent = 'Tell us a little more (a sentence is fine).'; ta.focus(); return; }
      if (!agree.checked) { msg.className = 'cm-msg bad'; msg.textContent = 'Please tick the guidelines box.'; agree.focus(); return; }
      if (photo.files[0] && photo.files[0].size > 12 * 1024 * 1024) { msg.className = 'cm-msg bad'; msg.textContent = 'That photo is too big (12 MB at most).'; return; }
      var fd = new FormData();
      fd.append('topic', topic.value); fd.append('title', title.value); fd.append('body', ta.value);
      fd.append('mayFeature', feat.checked ? 'true' : 'false'); fd.append('agree', 'true'); fd.append('website', document.getElementById('cm-i-web').value);
      if (photo.files[0]) fd.append('photo', photo.files[0]);
      btn.disabled = true; btn.textContent = 'Sending\u2026';
      try {
        await api('/api/community/ideas', { method: 'POST', body: fd });
        localStorage.setItem('mmm-cm-guidelines', '1');
        f.reset(); count.textContent = '0/' + max; if (localStorage.getItem('mmm-cm-guidelines') === '1') agree.checked = true;
        msg.className = 'cm-msg ok'; msg.textContent = 'Thanks! We got it. You\u2019ll see our reply below when we answer.';
        state.mine = null; loadMine(mineBox);
      } catch (x) { handleAuth(x); msg.className = 'cm-msg bad'; msg.textContent = x.message; }
      btn.disabled = false; btn.textContent = 'Send to Magic Mouse Memories';
    };
    body.appendChild(f);
    body.appendChild(el('h3', { text: 'Your messages' }));
    var mineBox = el('div', { 'aria-live': 'polite' }, [el('p', { class: 'cm-empty', text: 'Loading\u2026' })]);
    body.appendChild(mineBox);
    loadMine(mineBox);
  }
  async function loadMine(box) {
    try { var r = await api('/api/community/mine'); state.mine = r.ideas; }
    catch (e) { handleAuth(e); box.textContent = ''; box.appendChild(el('p', { class: 'cm-msg bad', text: 'Couldn\u2019t load your messages. ' + e.message })); return; }
    box.textContent = '';
    if (!state.mine.length) { box.appendChild(el('p', { class: 'cm-empty', text: 'Nothing sent yet.' })); return; }
    state.mine.forEach(function (i) {
      box.appendChild(el('div', { class: 'cm-mine' }, [el('b', { text: i.topicLabel + (i.title ? ': ' + i.title : '') }), el('span', { style: 'font-size:12px;color:var(--muted)', text: '  ' + ago(i.created) + (i.photo ? ' \u00b7 photo' : '') }),
        el('p', { style: 'margin:4px 0 0;white-space:pre-line', text: i.body }),
        i.reply ? el('div', { class: 'rp' }, [el('b', { text: 'Magic Mouse Memories replied: ' }), el('span', { style: 'white-space:pre-line', text: i.reply })]) : el('p', { style: 'margin:6px 0 0;font-size:13px;color:var(--muted)', text: 'Sent. We haven\u2019t replied yet.' })]));
    });
  }

  /* ---------------- About us: business info + links typed by the seller ---------------- */
  var ABBR = { whatnot: 'W', instagram: 'IG', facebook: 'f', tiktok: 'TT', etsy: 'E', youtube: '\u25B6', pinterest: 'P', x: 'X', threads: '@', web: '\uD83C\uDF10' };
  function viewAbout() {
    body.appendChild(el('h3', { text: 'About Magic Mouse Memories' }));
    if (state.business.about) body.appendChild(el('p', { style: 'white-space:pre-line', text: state.business.about }));
    else body.appendChild(el('p', { text: 'A small family business making unique, theme-park-inspired 3D prints that bring the magic home.' }));
    body.appendChild(el('h3', { text: 'Find us' }));
    if (!state.loaded && !state.failed) { body.appendChild(el('p', { class: 'cm-empty', text: 'Loading\u2026' })); return; }
    if (!state.business.links.length) { body.appendChild(el('p', { class: 'cm-empty', text: 'Our Whatnot, social media and other links will be listed here soon.' })); return; }
    var box = el('div', { class: 'cm-links' });
    state.business.links.forEach(function (l) {
      var host = ''; try { host = new URL(l.url).hostname.replace(/^www\./, ''); } catch (e) {}
      box.appendChild(el('a', { href: l.url, target: '_blank', rel: 'noopener noreferrer' }, [el('span', { class: 'ic', 'aria-hidden': 'true', text: ABBR[l.platform] || '\uD83C\uDF10' }), el('span', {}, [l.label, el('small', { text: host })])]));
    });
    body.appendChild(box);
  }

  /* ---------------- Guidelines ---------------- */
  function viewRules() {
    body.appendChild(el('h3', { text: 'Community guidelines' }));
    body.appendChild(el('p', { text: 'This is a place to support each other. Keep it kind, keep it real, and take part.' }));
    body.appendChild(el('ol', { class: 'cm-rules' }, [
      el('li', {}, [el('b', { text: 'Respect each other. ' }), 'Be kind and constructive. No insults, harassment or hateful comments.']),
      el('li', {}, [el('b', { text: 'Support the community. ' }), 'Heart what you love, cheer on other makers, share ideas and give helpful feedback.']),
      el('li', {}, [el('b', { text: 'Not just self-promotion. ' }), 'It\u2019s great to share what you make, but don\u2019t use the community only to advertise. Comments can have one link at most.']),
      el('li', {}, [el('b', { text: 'Joining is the first step, taking part is what counts. ' }), 'Signing up gives you a voice here; being part of the community means contributing to it.']),
      el('li', {}, [el('b', { text: 'Be yourself. ' }), 'Use your real name. Only share photos and ideas that are yours to share.']),
      el('li', {}, [el('b', { text: 'Keep private things private. ' }), 'Don\u2019t post addresses, phone numbers or payment details in comments.'])]));
    body.appendChild(el('p', { style: 'font-size:14px;color:var(--muted)', text: 'We may hide or remove comments that don\u2019t follow these guidelines.' }));
  }

  /* ---------------- data ---------------- */
  function handleAuth(e) {
    if (e && e.status === 401 && token()) { localStorage.removeItem(TOK); state.me = { signedIn: false, name: '' }; setGuest(true); }
  }
  var loading = null;
  function load() { if (!loading) loading = doLoad().finally(function () { loading = null; }); return loading; }
  async function doLoad() {
    state.failed = false;
    try {
      var j;
      try { j = await api('/api/community'); }
      catch (e) { if (e.status === 401 && token()) { localStorage.removeItem(TOK); j = await api('/api/community'); } else throw e; }
      state.posts = j.posts || []; state.business = j.business || state.business; state.me = j.me || state.me; state.limits = j.limits || state.limits;
      state.loaded = true;
      setGuest(!state.me.signedIn);
    } catch (e) { state.failed = true; }
    renderTeaser();
    if (open && !(body && body.contains(document.activeElement) && document.activeElement.matches('textarea,input,select'))) render();
  }
  function fromHash() {
    var m = /^#post-([A-Za-z0-9_]+)$/.exec(location.hash);
    if (m) { var p = state.posts.find(function (x) { return x.id === m[1]; }); openPanel(p && p.kind === 'showcase' ? 'showcase' : 'coming', m[1]); return; }
    var t = /^#community-(menu|join|vision|how|coming|showcase|share|about|rules)$/.exec(location.hash);
    if (t) openPanel(t[1]);
  }
  hooks();
  load().then(fromHash);
  window.addEventListener('hashchange', fromHash);
  window.MMMCommunity = { open: openPanel, reload: load };
})();
