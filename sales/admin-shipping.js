/* MMM Sales seller admin: Shipping and packaging.
   Seller picks the packaging (bag, gift box, gift wrap, shipping box) and sets the packaging fee;
   each item gets its packed weight and box. The server uses these to estimate shipping for
   shoppers. Separate from admin.js on purpose; every check happens on the server. */
(() => {
'use strict';
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money = c => '$' + (c / 100).toFixed(2);
let csrf = '', data = null, prods = [];

async function api(path, {method = 'GET', body} = {}) {
  if (method !== 'GET' && !csrf) { try { const me = await (await fetch('/api/admin/me', {credentials: 'same-origin', cache: 'no-store'})).json(); csrf = me.csrf || ''; } catch (e) {} }
  const h = {}; if (csrf) h['X-CSRF-Token'] = csrf; if (body !== undefined) h['Content-Type'] = 'application/json';
  let r; try { r = await fetch(path, {method, headers: h, credentials: 'same-origin', cache: 'no-store', body: body !== undefined ? JSON.stringify(body) : undefined}); }
  catch (e) { throw new Error("Can't reach the server. Check your connection."); }
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw Object.assign(new Error(j.error || ('Something went wrong (' + r.status + ')')), {status: r.status});
  return j;
}

const css = document.createElement('style');
css.textContent = `
#shp-panel{position:fixed;inset:0;z-index:60;background:var(--bg,#14112b);overflow:auto;-webkit-overflow-scrolling:touch}
#shp-panel .in{max-width:640px;margin:0 auto;padding:14px 14px 90px}
#shp-panel .top{display:flex;align-items:center;justify-content:space-between;gap:10px;position:sticky;top:0;background:var(--bg,#14112b);padding:10px 0;z-index:2}
#shp-panel .top button{border:1px solid var(--line,#3b3570);background:transparent;color:inherit;border-radius:999px;padding:9px 16px;font:600 15px inherit}
#shp-panel label{display:block;margin:10px 0 0;font-size:14px}
#shp-panel input,#shp-panel select{display:block;width:100%;box-sizing:border-box;margin-top:4px;padding:11px;border-radius:12px;border:1px solid var(--line,#3b3570);background:var(--card2,#2c2759);color:inherit;font:16px inherit}
#shp-panel .g3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px}#shp-panel .g2{display:grid;grid-template-columns:1fr 1fr;gap:8px}
#shp-panel .boxrow,#shp-panel .prow{border-top:1px solid var(--line,#3b3570);padding:10px 0}
#shp-panel .boxrow:first-child,#shp-panel .prow:first-child{border-top:0}
#shp-panel .small{font-size:13px;color:var(--muted,#a9a3cf)}
#shp-panel .mini{border:1px solid var(--line,#3b3570);background:transparent;color:inherit;border-radius:10px;padding:7px 12px;font:600 14px inherit;margin-top:8px}
#shp-panel .chk{display:flex;gap:8px;align-items:center}#shp-panel .chk input{width:22px;height:22px;margin:0}
.shp-open{display:block;width:100%;margin:0 0 14px;border:1px dashed var(--line,#3b3570);background:transparent;color:inherit;border-radius:14px;padding:12px;font:600 15px inherit;text-align:left}
`;
document.head.appendChild(css);

const panel = document.createElement('div');
panel.id = 'shp-panel'; panel.hidden = true; panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', 'Shipping and packaging');
document.body.appendChild(panel);

function note(t, k = 'info') { return t ? `<div class="msg ${k}" role="status">${esc(t)}</div>` : ''; }
function boxOpts(sel, none) { return `<option value="">${none}</option>` + data.boxes.filter(b => b.active || b.id === sel).map(b => `<option value="${esc(b.id)}" ${b.id === sel ? 'selected' : ''}>${esc(b.name)} (${esc(b.kindLabel)})</option>`).join(''); }
function boxForm(b) {
  b = b || {kind: 'shipping_box'};
  return `<label>Name<input data-k="name" value="${esc(b.name || '')}" placeholder="Small box"></label>
<label>Type<select data-k="kind">${Object.entries(data.kinds).map(([k, v]) => `<option value="${k}" ${k === b.kind ? 'selected' : ''}>${v}</option>`).join('')}</select></label>
<div class="g3"><label>Length (in)<input data-k="lengthIn" inputmode="decimal" value="${b.lengthIn ?? ''}"></label><label>Width (in)<input data-k="widthIn" inputmode="decimal" value="${b.widthIn ?? ''}"></label><label>Height (in)<input data-k="heightIn" inputmode="decimal" value="${b.heightIn ?? ''}"></label></div>
<div class="g2"><label>Empty weight (oz)<input data-k="emptyWeightOz" inputmode="decimal" value="${b.emptyWeightOz ?? ''}"></label><label>Extra fee for this box ($)<input data-k="extraFee" inputmode="decimal" value="${b.extraFeeCents ? (b.extraFeeCents / 100).toFixed(2) : ''}" placeholder="0.00"></label></div>
${b.id ? `<label class="chk"><input type="checkbox" data-k="active" ${b.active ? 'checked' : ''}> In use</label>` : ''}`;
}
function readForm(el) { const o = {}; el.querySelectorAll('[data-k]').forEach(i => { o[i.dataset.k] = i.type === 'checkbox' ? i.checked : i.value; }); return o; }

function render(msgText, kind) {
  const shipping = prods.filter(p => p.type !== 'news');
  panel.innerHTML = `<div class="in"><div class="top"><h2 style="margin:0">Shipping &amp; packaging</h2><button type="button" id="shp-close">Done</button></div>
${note(msgText, kind)}
<div class="card"><h3>Live shipping rates</h3>${data.missing.length ? `<p class="lead">Shoppers can't see shipping estimates yet. Missing on the server:</p><ul class="small">${data.missing.map(m => `<li>${esc(m)}</li>`).join('')}</ul><p class="small">Until then, shoppers see the item price and packaging, and "Shipping: not included yet". No total is shown, so shipping is never shown as free.</p>` : `<p class="lead">On${data.testMode ? ', in <b>test mode</b> (rates are from the shipping service\u2019s test system)' : ''}. Ships from ${esc(data.shipFrom || '')}.</p>`}</div>
<div class="card"><h3>Packaging fee per order</h3><p class="lead">Added once to every shipped order, on its own line. Boxes can add an extra fee below.</p>
<label>Packaging fee ($)<input id="shp-base" inputmode="decimal" value="${(data.packagingBaseCents / 100).toFixed(2)}"></label><button type="button" class="mini" id="shp-base-save">Save fee</button></div>
<div class="card"><h3>Your packaging</h3><p class="lead">Bags, gift boxes, gift wrap and shipping boxes you use, with their inside size and empty weight.</p>
<div id="shp-boxes">${data.boxes.length ? data.boxes.map(b => `<div class="boxrow" data-id="${esc(b.id)}"><b>${esc(b.name)}</b> <span class="small">${esc(b.kindLabel)} · ${b.lengthIn}×${b.widthIn}×${b.heightIn} in · ${b.emptyWeightOz} oz${b.extraFeeCents ? ' · +' + money(b.extraFeeCents) : ''}${b.active ? '' : ' · not in use'}</span><div class="bf" hidden>${boxForm(b)}<button type="button" class="mini b-save">Save</button></div><button type="button" class="mini b-edit">Edit</button></div>`).join('') : '<p class="small">None yet. Add your first one below.</p>'}</div>
<details style="margin-top:10px"><summary>Add packaging</summary><div id="shp-new">${boxForm()}</div><button type="button" class="mini" id="shp-add">Add</button></details></div>
<div class="card"><h3>Each item</h3><p class="lead">Weigh one item ready to ship (with any padding), then pick its packaging. For more than one, you can pick a bigger box and how many fit in it.</p>
${shipping.length ? shipping.map(p => { const s = data.products[p.id] || {}; return `<div class="prow" data-id="${esc(p.id)}"><b>${esc(p.title)}</b> <span class="small">${esc(p.status)}</span>
<div class="g2"><label>Packed weight, 1 item (oz)<input data-k="packedWeightOz" inputmode="decimal" value="${s.packedWeightOz ?? ''}"></label><label>Packaging for 1<select data-k="boxId">${boxOpts(s.boxId, 'Pick')}</select></label></div>
<div class="g2"><label>Packaging for 2 or more<select data-k="multiBoxId">${boxOpts(s.multiBoxId, 'Same as for 1')}</select></label><label>How many fit in one<input data-k="maxPerBox" inputmode="numeric" value="${s.maxPerBox ?? ''}" placeholder="All"></label></div>
<label class="chk"><input type="checkbox" data-k="localOnly" ${s.localOnly ? 'checked' : ''}> Pickup or market only (not shipped)</label>
<button type="button" class="mini p-save">Save</button><span class="small p-msg"></span></div>`; }).join('') : '<p class="small">No items yet.</p>'}</div></div>`;
  panel.querySelector('#shp-close').onclick = () => { panel.hidden = true; document.body.style.overflow = ''; };
  panel.querySelector('#shp-base-save').onclick = async () => {
    try { const j = await api('/api/admin/shipping/settings', {method: 'PUT', body: {packagingBase: panel.querySelector('#shp-base').value}}); data.packagingBaseCents = j.packagingBaseCents; render('Packaging fee saved: ' + money(j.packagingBaseCents) + ' per order.', 'ok'); }
    catch (e) { render(e.message, 'bad'); }
  };
  panel.querySelector('#shp-add').onclick = async () => {
    try { await api('/api/admin/shipping/boxes', {method: 'POST', body: readForm(panel.querySelector('#shp-new'))}); await load('Packaging added.'); }
    catch (e) { render(e.message, 'bad'); }
  };
  panel.querySelectorAll('.boxrow').forEach(row => {
    row.querySelector('.b-edit').onclick = () => { row.querySelector('.bf').hidden = false; row.querySelector('.b-edit').hidden = true; };
    row.querySelector('.b-save').onclick = async () => {
      try { await api('/api/admin/shipping/boxes/' + encodeURIComponent(row.dataset.id), {method: 'PUT', body: readForm(row.querySelector('.bf'))}); await load('Packaging saved. New estimates use it right away.'); }
      catch (e) { render(e.message, 'bad'); }
    };
  });
  panel.querySelectorAll('.prow').forEach(row => {
    row.querySelector('.p-save').onclick = async () => {
      const m = row.querySelector('.p-msg'); m.textContent = ' Saving\u2026';
      try { data.products[row.dataset.id] = await api('/api/admin/shipping/products/' + encodeURIComponent(row.dataset.id), {method: 'PUT', body: readForm(row)}); m.textContent = ' Saved'; }
      catch (e) { m.textContent = ' ' + e.message; }
    };
  });
}

async function load(msgText) {
  try {
    const [s, p] = await Promise.all([api('/api/admin/shipping'), api('/api/admin/products')]);
    data = s; prods = p.items || [];
    render(msgText, 'ok');
  } catch (e) {
    panel.innerHTML = `<div class="in"><div class="top"><h2 style="margin:0">Shipping &amp; packaging</h2><button type="button" id="shp-close">Done</button></div>${note(e.status === 401 ? 'Sign in first.' : e.message, 'bad')}</div>`;
    panel.querySelector('#shp-close').onclick = () => { panel.hidden = true; document.body.style.overflow = ''; };
  }
}

function open() { panel.hidden = false; document.body.style.overflow = 'hidden'; panel.innerHTML = '<div class="in"><p>Loading\u2026</p></div>'; load(); }

// A button on the Items screen, under its section tabs.
const list = document.getElementById('s-list');
if (list) {
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'shp-open'; b.id = 'shp-open';
  b.innerHTML = '&#128230; Shipping &amp; packaging <span class="small" style="display:block;font-weight:400;color:var(--muted,#a9a3cf)">Packaging fee, boxes, and each item\u2019s packed weight</span>';
  b.onclick = open;
  const nav = list.querySelector('nav.nav');
  nav ? nav.after(b) : list.prepend(b);
}
})();
