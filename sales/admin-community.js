/* MMM Sales seller admin: Community.
   Messages (questions, ideas and photos customers send privately) with replies; upcoming items,
   plans and showcase posts with hearts and comments; business info and links (Whatnot, social media).
   Separate from admin.js on purpose; every check happens on the server. */
(() => {
'use strict';
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const when = t => t ? new Date(t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'}) : '';
let csrf = '', data = null, view = 'msgs', showArchived = false;

async function getCsrf() {
  if (!csrf) { try { const me = await (await fetch('/api/admin/me', {credentials: 'same-origin', cache: 'no-store'})).json(); csrf = me.csrf || ''; } catch (e) {} }
  return csrf;
}
async function api(path, {method = 'GET', body, form} = {}) {
  const h = {};
  if (method !== 'GET') { await getCsrf(); if (csrf) h['X-CSRF-Token'] = csrf; }
  if (body !== undefined) h['Content-Type'] = 'application/json';
  let r; try { r = await fetch(path, {method, headers: h, credentials: 'same-origin', cache: 'no-store', body: form || (body !== undefined ? JSON.stringify(body) : undefined)}); }
  catch (e) { throw new Error("Can't reach the server. Check your connection."); }
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (r.status === 403 && /csrf/i.test(j.error || '') ) csrf = '';
  if (!r.ok) throw Object.assign(new Error(j.error || ('Something went wrong (' + r.status + ')')), {status: r.status});
  return j;
}

const css = document.createElement('style');
css.textContent = `
#cmy-panel{position:fixed;inset:0;z-index:60;background:var(--bg,#14112b);overflow:auto;-webkit-overflow-scrolling:touch}
#cmy-panel .in{max-width:680px;margin:0 auto;padding:14px 14px 90px}
#cmy-panel .top{display:flex;align-items:center;justify-content:space-between;gap:10px;position:sticky;top:0;background:var(--bg,#14112b);padding:10px 0;z-index:2}
#cmy-panel .top button{border:1px solid var(--line,#3b3570);background:transparent;color:inherit;border-radius:999px;padding:9px 16px;font:600 15px inherit}
#cmy-panel .tabs{display:flex;gap:6px;flex-wrap:wrap;margin:4px 0 12px}
#cmy-panel .tabs button{border:1px solid var(--line,#3b3570);background:transparent;color:inherit;border-radius:999px;padding:8px 14px;font:600 14px inherit}
#cmy-panel .tabs button[aria-pressed="true"]{background:var(--brand2,#7759c4);color:#fff;border-color:transparent}
#cmy-panel label{display:block;margin:10px 0 0;font-size:14px}
#cmy-panel input[type=text],#cmy-panel input[type=url],#cmy-panel select,#cmy-panel textarea{display:block;width:100%;box-sizing:border-box;margin-top:4px;padding:11px;border-radius:12px;border:1px solid var(--line,#3b3570);background:var(--card2,#2c2759);color:inherit;font:16px inherit}
#cmy-panel textarea{min-height:80px;resize:vertical}
#cmy-panel .cmy-row{border-top:1px solid var(--line,#3b3570);padding:12px 0}
#cmy-panel .cmy-row:first-child{border-top:0}
#cmy-panel .small{font-size:13px;color:var(--muted,#a9a3cf)}
#cmy-panel .pre{white-space:pre-line;overflow-wrap:anywhere;margin:6px 0}
#cmy-panel .mini{border:1px solid var(--line,#3b3570);background:transparent;color:inherit;border-radius:10px;padding:7px 12px;font:600 14px inherit;margin:8px 6px 0 0}
#cmy-panel .mini.pri{background:var(--brand2,#7759c4);color:#fff;border-color:transparent}
#cmy-panel .mini.bad{color:var(--bad,#c9405a)}
#cmy-panel .cmy-pill{display:inline-block;font-size:12px;font-weight:700;padding:2px 8px;border-radius:999px;background:var(--card2,#2c2759)}
#cmy-panel .cmy-pill.new{background:#f9e2ec;color:#93346a}
#cmy-panel img.ph{max-width:100%;max-height:260px;border-radius:12px;display:block;margin:8px 0}
#cmy-panel .cmy-cm{font-size:14px;padding:6px 0 6px 10px;border-left:3px solid var(--line,#3b3570);margin:6px 0}
#cmy-panel .cmy-cm.hid{opacity:.55}
.cmy-open{display:block;width:100%;margin:0 0 14px;border:1px dashed var(--line,#3b3570);background:transparent;color:inherit;border-radius:14px;padding:12px;font:600 15px inherit;text-align:left}
.cmy-open .cnt{display:inline-block;margin-left:6px;min-width:20px;padding:1px 7px;border-radius:999px;background:#e0599b;color:#fff;font-size:12px;text-align:center}
`;
document.head.appendChild(css);

const panel = document.createElement('div');
panel.id = 'cmy-panel'; panel.hidden = true; panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', 'Community');
document.body.appendChild(panel);

function note(t, k = 'info') { return t ? `<div class="msg ${k}" role="status">${esc(t)}</div>` : ''; }

function msgsView() {
  const list = data.ideas.filter(i => showArchived ? i.status === 'archived' : i.status !== 'archived');
  return `<div class="card"><h3>Questions &amp; ideas</h3>
<p class="lead">Sent privately by signed-up customers. Only you see these. ${data.linkedPhones ? `New ones alert your ${data.linkedPhones} linked phone${data.linkedPhones === 1 ? '' : 's'}.` : 'No phone is linked for alerts yet: open Alerts and tap "Link this phone for alerts" to get a ping for each new one.'}</p>
<button type="button" class="mini" id="cmy-arch">${showArchived ? 'Show current' : 'Show archived'}</button>
${list.length ? list.map(i => `<div class="cmy-row" data-id="${esc(i.id)}">
<span class="cmy-pill ${i.status === 'new' ? 'new' : ''}">${esc(i.status === 'new' ? 'New' : i.status[0].toUpperCase() + i.status.slice(1))}</span> <b>${esc(i.topicLabel)}${i.title ? ': ' + esc(i.title) : ''}</b>
<div class="small">${esc(i.name)}${i.author.includes('\u00b7') ? ' (' + esc(i.author.split('\u00b7')[1].trim()) + ')' : ''} · ${esc(i.email)} · ${esc(when(i.created))}${i.mayFeature ? ' · OK to feature' : ' · Private, not OK to feature'}</div>
<p class="pre">${esc(i.body)}</p>
${i.photo ? `<img class="ph" src="${esc(i.photo)}" alt="Photo the customer sent" loading="lazy">` : ''}
<label>Reply (the customer sees it in the shop under Community, Share an idea)<textarea class="i-reply" maxlength="1000">${esc(i.reply)}</textarea></label>
<button type="button" class="mini pri i-send">${i.reply ? 'Update reply' : 'Save reply'}</button>
${i.status === 'new' ? '<button type="button" class="mini i-read">Mark read</button>' : ''}
${i.status !== 'archived' ? '<button type="button" class="mini i-arch">Archive</button>' : '<button type="button" class="mini i-unarch">Move back</button>'}
${i.mayFeature ? (i.featuredPost ? `<span class="small"> In showcase (${esc(i.featuredPost.status)})</span>` : '<button type="button" class="mini i-feat">Make a showcase draft</button>') : ''}
<div class="small">The email is what they typed when signing up; the shop doesn't check it.</div>
</div>`).join('') : `<p class="small">${showArchived ? 'Nothing archived.' : 'Nothing yet. When customers send questions or ideas, they show up here.'}</p>`}</div>`;
}

const KIND_OPTS = k => [['item', 'Upcoming item'], ['plan', 'Plan'], ['showcase', 'Community showcase']].map(([v, l]) => `<option value="${v}" ${v === k ? 'selected' : ''}>${l}</option>`).join('');
function postForm(p) {
  p = p || {kind: 'item', status: 'draft'};
  return `<label>Type<select data-k="kind">${KIND_OPTS(p.kind)}</select></label>
<label>Title<input type="text" data-k="title" maxlength="80" value="${esc(p.title || '')}"></label>
<label>A few lines<textarea data-k="body" maxlength="1200">${esc(p.body || '')}</textarea></label>
<label>When (optional, like "Spring" or "Next market")<input type="text" data-k="when" maxlength="40" value="${esc(p.when || '')}"></label>
${p.kind === 'showcase' || p.credit ? `<label>Credit (shown as "Shared by")<input type="text" data-k="credit" maxlength="100" value="${esc(p.credit || '')}"></label>` : ''}`;
}
function readForm(el) { const o = {}; el.querySelectorAll('[data-k]').forEach(i => { o[i.dataset.k] = i.value; }); return o; }
function postsView() {
  return `<div class="card"><h3>Add an upcoming item or plan</h3><p class="lead">Shoppers see published posts under Community. Signed-up customers can heart them and leave short comments. Publishing here doesn't send alerts.</p>
<div id="cmy-new">${postForm()}</div><button type="button" class="mini pri" id="cmy-add">Save as draft</button><button type="button" class="mini" id="cmy-add-pub">Publish now</button></div>
<div class="card"><h3>Your posts</h3>${data.posts.length ? data.posts.map(p => `<div class="cmy-row" data-id="${esc(p.id)}">
<span class="cmy-pill">${esc(p.kindLabel)}</span> <span class="cmy-pill ${p.status === 'published' ? '' : 'new'}">${esc(p.status === 'published' ? 'Published' : p.status === 'draft' ? 'Draft (hidden)' : 'Archived (hidden)')}</span>
<span class="small"> ♥ ${p.hearts} · ${p.comments.length} comment${p.comments.length === 1 ? '' : 's'}</span>
${p.photo ? `<img class="ph" src="${esc(p.photo)}" alt="" loading="lazy">` : ''}
<details><summary><b>${esc(p.title)}</b></summary>${postForm(p)}<button type="button" class="mini pri p-save">Save changes</button></details>
<label>Photo<input type="file" class="p-photo" accept="image/jpeg,image/png,image/webp,image/heic,image/heif"></label>
${p.photo ? '<button type="button" class="mini p-nophoto">Remove photo</button>' : ''}
${p.status !== 'published' ? '<button type="button" class="mini pri p-pub">Publish</button>' : '<button type="button" class="mini p-unpub">Hide (back to draft)</button>'}
<button type="button" class="mini bad p-del">Delete</button>
${p.comments.map(c => `<div class="cmy-cm ${c.hidden ? 'hid' : ''}" data-c="${esc(c.id)}"><b>${esc(c.author)}</b> <span class="small">${esc(when(c.created))}${c.hidden ? ' · hidden from shoppers' : ''}</span><div class="pre">${esc(c.body)}</div>
<button type="button" class="mini c-hide">${c.hidden ? 'Show' : 'Hide'}</button><button type="button" class="mini bad c-del">Delete</button></div>`).join('')}
</div>`).join('') : '<p class="small">No posts yet.</p>'}</div>`;
}

function bizView() {
  const b = data.business;
  return `<div class="card"><h3>About the business</h3><p class="lead">Shown to shoppers under Community, About us.</p>
<label>A few lines about you<textarea id="cmy-about" maxlength="600">${esc(b.about)}</textarea></label><button type="button" class="mini pri" id="cmy-about-save">Save</button></div>
<div class="card"><h3>Social media &amp; business links</h3><p class="lead">Add your Whatnot, Instagram, Facebook, TikTok, Etsy or any other link. Copy the full link from the app or browser (it starts with https://). Shoppers see exactly what you add here.</p>
${b.links.length ? b.links.map(l => `<div class="cmy-row" data-l="${esc(l.id)}"><b>${esc(l.label)}</b> <span class="small">${esc(l.platformName)}</span><div class="small" style="overflow-wrap:anywhere"><a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.url)}</a></div><button type="button" class="mini bad l-del">Remove</button></div>`).join('') : '<p class="small">No links yet.</p>'}
<label>Link<input type="url" id="cmy-url" placeholder="https://" autocomplete="off" inputmode="url"></label>
<label>Name to show (optional)<input type="text" id="cmy-label" maxlength="40" placeholder="Like: Whatnot shows"></label>
<button type="button" class="mini pri" id="cmy-link-add">Add link</button></div>`;
}

function render(msgText, kind) {
  const newN = data.ideas.filter(i => i.status === 'new').length;
  panel.innerHTML = `<div class="in"><div class="top"><h2 style="margin:0">Community</h2><button type="button" id="cmy-close">Done</button></div>
<div class="tabs"><button type="button" data-v="msgs" aria-pressed="${view === 'msgs'}">Questions &amp; ideas${newN ? ' (' + newN + ' new)' : ''}</button><button type="button" data-v="posts" aria-pressed="${view === 'posts'}">Upcoming &amp; showcase</button><button type="button" data-v="biz" aria-pressed="${view === 'biz'}">Business info &amp; links</button></div>
${note(msgText, kind)}${view === 'msgs' ? msgsView() : view === 'posts' ? postsView() : bizView()}</div>`;
  wire();
  updateCount();
}

async function act(fn, okText) {
  try { await fn(); await reload(); render(okText, 'ok'); }
  catch (e) { render(e.message, 'bad'); }
}
function wire() {
  const $ = s => panel.querySelector(s);
  $('#cmy-close').onclick = close;
  panel.querySelectorAll('.tabs button').forEach(b => b.onclick = () => { view = b.dataset.v; render(); });
  if (view === 'msgs') {
    $('#cmy-arch').onclick = () => { showArchived = !showArchived; render(); };
    panel.querySelectorAll('.cmy-row[data-id]').forEach(r => {
      const id = r.dataset.id, u = '/api/admin/community/ideas/' + encodeURIComponent(id), on = (s, f) => { const b = r.querySelector(s); if (b) b.onclick = f; };
      on('.i-send', () => act(() => api(u, {method: 'POST', body: {reply: r.querySelector('.i-reply').value}}), 'Reply saved. The customer sees it next time they open Community.'));
      on('.i-read', () => act(() => api(u, {method: 'POST', body: {status: 'read'}})));
      on('.i-arch', () => act(() => api(u, {method: 'POST', body: {status: 'archived'}}), 'Archived.'));
      on('.i-unarch', () => act(() => api(u, {method: 'POST', body: {status: 'read'}}), 'Moved back.'));
      on('.i-feat', () => act(async () => { await api(u + '/feature', {method: 'POST'}); view = 'posts'; }, 'Showcase draft made. Check it, then tap Publish when you are happy with it.'));
    });
  } else if (view === 'posts') {
    const add = status => act(() => api('/api/admin/community/posts', {method: 'POST', body: {...readForm($('#cmy-new')), status}}), status === 'published' ? 'Published. Shoppers see it under Community.' : 'Saved as a hidden draft.');
    $('#cmy-add').onclick = () => add('draft');
    $('#cmy-add-pub').onclick = () => add('published');
    panel.querySelectorAll('.cmy-row[data-id]').forEach(r => {
      const id = r.dataset.id, u = '/api/admin/community/posts/' + encodeURIComponent(id), on = (s, f) => { const b = r.querySelector(s); if (b) b.onclick = f; };
      on('.p-save', () => act(() => api(u, {method: 'PUT', body: readForm(r.querySelector('details'))}), 'Saved.'));
      on('.p-pub', () => act(() => api(u, {method: 'PUT', body: {status: 'published'}}), 'Published. Shoppers see it under Community.'));
      on('.p-unpub', () => act(() => api(u, {method: 'PUT', body: {status: 'draft'}}), 'Hidden from shoppers.'));
      on('.p-del', () => { if (confirm('Delete this post with its hearts and comments?')) act(() => api(u, {method: 'DELETE'}), 'Deleted.'); });
      on('.p-nophoto', () => act(() => api(u + '/photo', {method: 'DELETE'}), 'Photo removed.'));
      const f = r.querySelector('.p-photo');
      f.onchange = () => { if (!f.files[0]) return; const fd = new FormData(); fd.append('photo', f.files[0]); render('Uploading photo\u2026'); act(() => api(u + '/photo', {method: 'POST', form: fd}), 'Photo added.'); };
      r.querySelectorAll('.cmy-cm[data-c]').forEach(c => {
        const cu = '/api/admin/community/comments/' + encodeURIComponent(c.dataset.c), hidden = c.classList.contains('hid');
        c.querySelector('.c-hide').onclick = () => act(() => api(cu, {method: 'POST', body: {hidden: !hidden}}), hidden ? 'Comment shown again.' : 'Comment hidden from shoppers.');
        c.querySelector('.c-del').onclick = () => { if (confirm('Delete this comment?')) act(() => api(cu, {method: 'DELETE'}), 'Comment deleted.'); };
      });
    });
  } else {
    $('#cmy-about-save').onclick = () => act(() => api('/api/admin/community/business', {method: 'PUT', body: {about: $('#cmy-about').value}}), 'Saved.');
    $('#cmy-link-add').onclick = () => act(() => api('/api/admin/community/links', {method: 'POST', body: {url: $('#cmy-url').value, label: $('#cmy-label').value}}), 'Link added. Check it opens the right page.');
    panel.querySelectorAll('.cmy-row[data-l]').forEach(r => { r.querySelector('.l-del').onclick = () => act(() => api('/api/admin/community/links/' + encodeURIComponent(r.dataset.l), {method: 'DELETE'}), 'Link removed.'); });
  }
}

async function reload() { data = await api('/api/admin/community'); }
async function open(v) {
  if (v) view = v;
  panel.hidden = false; document.body.style.overflow = 'hidden';
  panel.innerHTML = '<div class="in"><p>Loading\u2026</p></div>';
  try { await reload(); render(); }
  catch (e) { panel.innerHTML = `<div class="in"><div class="top"><h2 style="margin:0">Community</h2><button type="button" id="cmy-close">Done</button></div>${note(e.status === 401 ? 'Sign in first.' : e.message, 'bad')}</div>`; panel.querySelector('#cmy-close').onclick = close; }
}
function close() { panel.hidden = true; document.body.style.overflow = ''; if (location.hash === '#community') history.replaceState(null, '', location.pathname); }

const btn = document.createElement('button');
btn.type = 'button'; btn.className = 'cmy-open'; btn.id = 'cmy-open';
btn.innerHTML = '&#128172; Community <span class="cnt" hidden></span><span class="small" style="display:block;font-weight:400;color:var(--muted,#a9a3cf)">Questions and ideas from customers, upcoming items and plans, your business links</span>';
btn.onclick = () => open();
function updateCount() {
  const c = btn.querySelector('.cnt'); const n = data ? data.ideas.filter(i => i.status === 'new').length : 0;
  c.hidden = !n; c.textContent = n;
}
const list = document.getElementById('s-list');
if (list) {
  const nav = list.querySelector('nav.nav');
  const ship = document.getElementById('shp-open');
  if (ship) ship.after(btn); else if (nav) nav.after(btn); else list.prepend(btn);
  // Show the new-message count once the seller is signed in and the Items screen is visible.
  const peek = async () => { if (list.hidden) return; try { await reload(); updateCount(); } catch (e) {} };
  new MutationObserver(peek).observe(list, {attributes: true, attributeFilter: ['hidden']});
  peek();
  // Alerts for new questions open admin.html#community.
  const fromHash = () => { if (location.hash === '#community') { let n = 0; const tryOpen = () => { if (!list.hidden) open('msgs'); else if (n++ < 300) setTimeout(tryOpen, 600); }; tryOpen(); } };
  window.addEventListener('hashchange', fromHash); fromHash();
}
})();
