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
  function hooks() {
    var hdr = document.querySelector('header');
    if (hdr) {
      var b = el('button', { type: 'button', class: 'cm-hbtn', id: 'cm-open', 'aria-label': 'Community: how to join, what is coming, share ideas', 'aria-haspopup': 'dialog', 'aria-controls': 'cm-panel', onclick: function () { openPanel('join'); } }, [el('span', { class: 'cm-ic', 'aria-hidden': 'true', text: '\u2728' }), el('span', { class: 'cm-lbl', text: 'Community' })]);
      var w = document.getElementById('hdr-wallet');
      hdr.insertBefore(b, w || hdr.lastChild);
    }
    document.body.appendChild(el('button', { type: 'button', class: 'cm-edge', 'aria-label': 'Open the community panel: how to join, what is coming, share ideas', onclick: function () { openPanel('join'); } }, [el('span', { text: 'Join \u00b7 Ideas \u00b7 Plans' })]));
    var news = document.getElementById('news-btn');
    if (news) {
      var t = el('section', { class: 'cm-teaser', id: 'community', 'aria-labelledby': 'cm-t-h' }, [
        el('p', { class: 'cm-kick', text: 'Community' }),
        el('h2', { id: 'cm-t-h', text: 'Coming up: heart what you love' }),
        el('p', { class: 'sub', text: 'See what we are making next and what our community is creating. Signed-up customers can heart a favorite, leave a short comment, or send us an idea.' }),
        el('div', { class: 'cm-row', id: 'cm-t-row' }, [el('p', { class: 'cm-empty', text: 'Loading what\u2019s coming\u2026' })]),
        el('div', { class: 'cta', style: 'display:flex;gap:8px;flex-wrap:wrap;margin-top:8px' }, [
          el('button', { type: 'button', class: 'cm-btn', onclick: function () { openPanel('coming'); } }, ['See what\u2019s coming']),
          el('button', { type: 'button', class: 'cm-btn ghost', onclick: function () { openPanel('share'); } }, ['Share an idea'])])]);
      news.parentNode.insertBefore(t, news.nextSibling);
    }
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
  var TABS = [['join', 'Join'], ['coming', 'Coming up'], ['showcase', 'Showcase'], ['share', 'Share an idea'], ['about', 'About us'], ['rules', 'Guidelines']];
  var panel, scrim, body;
  function build() {
    scrim = el('div', { class: 'cm-scrim', hidden: true, onclick: closePanel });
    var tabs = el('div', { class: 'cm-tabs', role: 'tablist', 'aria-label': 'Community sections' });
    TABS.forEach(function (t) {
      tabs.appendChild(el('button', { type: 'button', role: 'tab', id: 'cm-tab-' + t[0], 'aria-controls': 'cm-body', 'aria-selected': 'false', onclick: function () { show(t[0]); } }, [t[1]]));
    });
    tabs.addEventListener('keydown', function (e) {
      if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
      var i = TABS.findIndex(function (t) { return t[0] === tab; });
      i = (i + (e.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length;
      show(TABS[i][0]); document.getElementById('cm-tab-' + TABS[i][0]).focus(); e.preventDefault();
    });
    body = el('div', { class: 'cm-body', id: 'cm-body', role: 'tabpanel', tabindex: '-1' });
    panel = el('div', { class: 'cm-panel', id: 'cm-panel', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'cm-title', hidden: true }, [
      el('div', { class: 'cm-top' }, [el('img', { src: 'icon-192.png', alt: '', width: '44', height: '44' }),
        el('h2', { id: 'cm-title' }, ['Our community', el('small', { text: 'Magic Mouse Memories' })]),
        el('button', { type: 'button', class: 'cm-x', 'aria-label': 'Close the community panel', onclick: closePanel }, ['\u00d7'])]),
      tabs, body]);
    panel.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); closePanel(); return; }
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
    lastFocus = document.activeElement;
    scrim.hidden = false; panel.hidden = false; open = true;
    document.body.classList.add('cm-lock');
    requestAnimationFrame(function () { scrim.classList.add('on'); panel.classList.add('on'); });
    show(which || tab, postId);
    setTimeout(function () { var x = panel.querySelector('.cm-x'); if (x && !postId) x.focus(); }, 60);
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
    tab = which;
    TABS.forEach(function (t) { var b = document.getElementById('cm-tab-' + t[0]); if (b) { b.setAttribute('aria-selected', t[0] === which ? 'true' : 'false'); b.tabIndex = t[0] === which ? 0 : -1; } });
    body.setAttribute('aria-labelledby', 'cm-tab-' + which);
    render(postId);
    if (!postId) body.scrollTop = 0;
  }
  function render(postId) {
    if (!body) return;
    body.textContent = '';
    ({ join: viewJoin, coming: viewComing, showcase: viewShowcase, share: viewShare, about: viewAbout, rules: viewRules })[tab]();
    if (postId) {
      var c = document.getElementById('cm-post-' + postId);
      if (c) { c.scrollIntoView({ block: 'start' }); var h = c.querySelector('h4'); if (h) { h.tabIndex = -1; h.focus(); } }
    }
  }
  function gate(what) {
    return el('div', { class: 'cm-gate' }, ['Only signed-up customers can ' + what + '. ', el('a', { href: 'wallet.html', text: 'Sign up or sign in' }), ' with your real name and email \u2014 it\u2019s free.']);
  }

  /* ---------------- Join: how to join + the overall plan ---------------- */
  function viewJoin() {
    body.appendChild(el('h3', { text: 'Welcome! Here\u2019s how to join' }));
    body.appendChild(el('p', { text: 'We make unique 3D prints that bring the magic home to families, and we\u2019re growing this into a friendly place for makers and the people who love what they make.' }));
    var signed = state.me.signedIn;
    body.appendChild(el('ol', { class: 'cm-steps' }, [
      el('li', {}, [el('b', { text: signed ? 'You\u2019re signed up' : 'Sign up' }), el('br'), signed ? ('Signed in as ' + state.me.name + '.') : 'Use your real first and last name and your email. A business name is optional. ', signed ? null : el('a', { href: 'wallet.html', text: 'Sign up' })]),
      el('li', {}, [el('b', { text: 'Turn on alerts' }), el('br'), 'Get a heads-up on your phone when we post a new item, preorder or news. Tap the bell at the top of the shop.']),
      el('li', {}, [el('b', { text: 'Heart and comment' }), el('br'), 'See what\u2019s coming, heart the things you love and leave a short comment. It tells us what to make next. ', el('button', { type: 'button', class: 'cm-btn ghost', style: 'min-height:36px;margin-top:6px', onclick: function () { show('coming'); } }, ['See what\u2019s coming'])]),
      el('li', {}, [el('b', { text: 'Share ideas and your makes' }), el('br'), 'Send us an idea, a question or a photo of something you make. It comes privately to us, and we reply right here. ', el('button', { type: 'button', class: 'cm-btn ghost', style: 'min-height:36px;margin-top:6px', onclick: function () { show('share'); } }, ['Share an idea'])])]));
    body.appendChild(el('p', { style: 'font-size:13px;color:var(--muted)', text: 'Signing up doesn\u2019t check your identity or your email yet, so please be yourself. Your email is never shown to other people; comments show your first name and last initial (and your business name if you added one).' }));
    body.appendChild(el('h3', { text: 'The bigger plan' }));
    body.appendChild(el('ul', { class: 'cm-plan' }, [
      el('li', {}, [el('b', { text: 'Now: ' }), 'Browse our preorders, items ready to buy and closet finds, get alerts, heart and comment on what\u2019s coming, and send us ideas.']),
      el('li', {}, [el('b', { text: 'Coming soon: the wallet. ' }), 'Add money ahead of time and pay for items, preorders and shipping from your balance. ', el('a', { href: '#how', onclick: closePanel, text: 'How the wallet will work' }), '. Nothing can be paid on the site yet.']),
      el('li', {}, [el('b', { text: 'Later: a home for makers. ' }), 'A digital marketplace and community where crafters and small businesses can show their work, share ideas and markets, and help each other grow.']),
      el('li', {}, [el('b', { text: 'An idea we\u2019re exploring: ' }), 'tools for other small businesses to hear from and answer their own customers, like this, for a small fee to the business. It\u2019s only a plan for now, and taking part as a customer will always be free.'])]));
    body.appendChild(el('p', {}, ['Please read our short ', el('button', { type: 'button', style: 'border:0;background:none;padding:0;color:var(--lav-ink);font:inherit;text-decoration:underline;cursor:pointer', onclick: function () { show('rules'); } }, ['community guidelines']), ' before you post.']));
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
    if (e && e.status === 401 && token()) { localStorage.removeItem(TOK); state.me = { signedIn: false, name: '' }; }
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
    } catch (e) { state.failed = true; }
    renderTeaser();
    if (open && !(body && body.contains(document.activeElement) && document.activeElement.matches('textarea,input,select'))) render();
  }
  function fromHash() {
    var m = /^#post-([A-Za-z0-9_]+)$/.exec(location.hash);
    if (m) { var p = state.posts.find(function (x) { return x.id === m[1]; }); openPanel(p && p.kind === 'showcase' ? 'showcase' : 'coming', m[1]); return; }
    var t = /^#community-(join|coming|showcase|share|about|rules)$/.exec(location.hash);
    if (t) openPanel(t[1]);
  }
  hooks();
  load().then(fromHash);
  window.addEventListener('hashchange', fromHash);
  window.MMMCommunity = { open: openPanel, reload: load };
})();
