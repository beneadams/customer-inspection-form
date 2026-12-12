/* MMM Sales: estimated shipping for shoppers.
   - Store-credit page (wallet.html): a "Shipping address" card saved to the customer's account.
   - Shop (index.html): an "Estimate total" button on each item, showing item + packaging +
     estimated shipping = total, to the address on the customer's account.
   The server builds every number; this file only shows them. Nothing here moves money. */
(() => {
'use strict';
const TOK = 'mmm-wallet-token';
const API = (localStorage.getItem('mmm-wallet-api') || (location.hostname.endsWith('.pythonanywhere.com') ? location.origin : '')).replace(/\/$/, '');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money = c => '$' + (c / 100).toFixed(2);
const STATES = 'AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR VI GU AS MP AA AE AP'.split(' ');

async function call(path, opt = {}) {
  const h = {'Content-Type': 'application/json'}; const t = localStorage.getItem(TOK);
  if (t) h.Authorization = 'Bearer ' + t;
  let r; try { r = await fetch(API + path, {...opt, headers: h, cache: 'no-store'}); }
  catch (e) { throw Object.assign(new Error("Can't reach the shop right now. Check your connection."), {status: 0}); }
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw Object.assign(new Error(j.error || ('Something went wrong (' + r.status + ')')), {status: r.status, data: j});
  return j;
}

const css = document.createElement('style');
css.textContent = `
.shp-card label{display:block;margin:10px 0 0;font-size:14px}
.shp-card input,.shp-card select{display:block;width:100%;box-sizing:border-box;margin-top:4px;padding:12px;border-radius:12px;border:1px solid rgba(127,127,160,.45);font:16px inherit;background:rgba(255,255,255,.06);color:inherit}
.shp-row{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.shp-msg{margin-top:10px;font-size:14px;padding:10px 12px;border-radius:12px;background:rgba(127,127,160,.15)}
.shp-msg.ok{background:rgba(47,191,113,.18)}.shp-msg.bad{background:rgba(255,93,108,.18)}
.shp-est{margin-top:10px}
.shp-est button.shp-go{border:1px solid rgba(127,127,160,.5);background:transparent;color:inherit;border-radius:999px;padding:8px 14px;font:600 14px inherit;cursor:pointer}
.shp-box{margin-top:8px;padding:12px;border-radius:14px;background:rgba(127,127,160,.12);font-size:14px}
.shp-box .shp-l{display:flex;justify-content:space-between;gap:10px;padding:3px 0}
.shp-box .shp-t{border-top:1px solid rgba(127,127,160,.4);margin-top:6px;padding-top:6px;font-weight:700}
.shp-box small{display:block;opacity:.8;margin-top:6px;line-height:1.35}
.shp-box .shp-qty{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.shp-box .shp-qty select{padding:6px 8px;border-radius:10px;font:inherit}
.shp-test{display:inline-block;font-size:11px;font-weight:700;padding:2px 7px;border-radius:999px;background:rgba(255,176,32,.25);margin-left:6px}
`;
document.head.appendChild(css);

/* ---------------- store-credit page: shipping address ---------------- */
function walletPage() {
  const acct = document.getElementById('acct');
  if (!acct || !document.getElementById('avail')) return false;
  const card = document.createElement('div');
  card.className = 'card shp-card'; card.id = 'shp-addr';
  card.innerHTML = `<h3>Shipping address</h3>
<p class="lead">Used to estimate shipping on preorders and items. Only you and the shop can see it.</p>
<label>Name<input id="sa-name" autocomplete="shipping name" maxlength="60"></label>
<label>Street address<input id="sa-s1" autocomplete="shipping address-line1" maxlength="35"></label>
<label>Apartment, suite or unit (optional)<input id="sa-s2" autocomplete="shipping address-line2" maxlength="35"></label>
<label>City<input id="sa-city" autocomplete="shipping address-level2" maxlength="40"></label>
<div class="shp-row"><label>State<select id="sa-st" autocomplete="shipping address-level1"><option value="">Pick</option>${STATES.map(s => `<option>${s}</option>`).join('')}</select></label>
<label>ZIP code<input id="sa-zip" inputmode="numeric" autocomplete="shipping postal-code" maxlength="10"></label></div>
<button class="btn" id="sa-save" type="button">Save address</button>
<div id="sa-msg"></div>`;
  const hero = acct.querySelector('.hero');
  (hero ? hero.nextSibling : acct.firstChild) ? acct.insertBefore(card, hero ? hero.nextSibling : acct.firstChild) : acct.appendChild(card);
  const $ = id => document.getElementById(id);
  const say = (t, k) => { $('sa-msg').innerHTML = t ? `<div class="shp-msg ${k || ''}" role="status">${esc(t)}</div>` : ''; };
  const fill = a => { if (!a) return; $('sa-name').value = a.name; $('sa-s1').value = a.street1; $('sa-s2').value = a.street2 || ''; $('sa-city').value = a.city; $('sa-st').value = a.state; $('sa-zip').value = a.zip; };
  async function load() {
    if (!localStorage.getItem(TOK)) return;
    try { const j = await call('/api/account/address'); fill(j.address); if (!j.address) say('Add your address to see shipping estimates in the shop.'); }
    catch (e) { if (e.status !== 401) say(e.message, 'bad'); }
  }
  $('sa-save').onclick = async () => {
    const b = {name: $('sa-name').value, street1: $('sa-s1').value, street2: $('sa-s2').value, city: $('sa-city').value, state: $('sa-st').value, zip: $('sa-zip').value, country: 'US'};
    $('sa-save').disabled = true;
    try { const j = await call('/api/account/address', {method: 'PUT', body: JSON.stringify(b)}); fill(j.address); say('Saved. Shipping estimates in the shop will use this address.', 'ok'); }
    catch (e) { say(e.message, 'bad'); }
    finally { $('sa-save').disabled = false; }
  };
  // The account section appears after sign-up; load when it shows.
  new MutationObserver(() => { if (!acct.hidden && !card.dataset.loaded) { card.dataset.loaded = '1'; load(); } })
    .observe(acct, {attributes: true, attributeFilter: ['hidden']});
  if (!acct.hidden) { card.dataset.loaded = '1'; load(); }
  return true;
}

/* ---------------- shop: estimate total on each item ---------------- */
const BUY = ['preorder', 'regular', 'clearance'];
function quoteHTML(j) {
  const ln = (a, b) => `<div class="shp-l"><span>${a}</span><b>${b}</b></div>`;
  let h = '';
  if (j.itemCents != null) h += ln(`Item${j.qty > 1 ? 's (' + j.qty + ')' : ''}`, money(j.itemCents));
  if (j.packagingCents != null) {
    const names = [...new Set((j.boxes || []).map(b => b.kind || b.name))].join(', ');
    h += ln(`Packaging${names ? ' (' + esc(names) + ')' : ''}`, money(j.packagingCents));
  }
  if (j.ok) {
    h += ln(`Estimated shipping${j.testMode ? '<span class="shp-test">TEST RATE</span>' : ''}`, money(j.shippingCents));
    h += `<div class="shp-l shp-t"><span>Estimated total</span><b>${money(j.totalCents)}</b></div>`;
    h += `<small>${esc(j.carrier)} ${esc(j.service)} to ${esc(j.shipTo)}${(j.boxes || []).length > 1 ? ', in ' + j.boxes.length + ' boxes' : ''}. ${esc(j.note)}${j.testMode ? ' This rate came from the shipping service\u2019s test mode, so it may not match a real label.' : ''}</small>`;
  } else {
    h += ln('Shipping', 'Not included yet');
    h += `<small>${esc(j.reason)}${j.code === 'NO_ADDRESS' || j.code === 'SIGN_IN' ? ' <a href="wallet.html">Open store credit</a>' : ''}</small>`;
  }
  return h;
}
function shopPage() {
  const feedEl = document.getElementById('feed');
  if (!feedEl) return false;
  // The shop's own item list is private to its script, so read the same public catalog it shows
  // and match each card by its title and type.
  let cat = [];
  function find(art) {
    const t = (art.querySelector('h4') || {}).textContent || '', pill = art.querySelector('.pill');
    const ty = pill ? ([...pill.classList].find(c => c.startsWith('p-')) || '').slice(2) : '';
    return cat.find(i => i.title === t && i.type === ty);
  }
  function decorate() {
    [...feedEl.querySelectorAll('article.post')].forEach(art => {
      const it = find(art);
      if (!it || art.querySelector('.shp-est') || !BUY.includes(it.type) || !it.price || !/^prd_/.test(String(it.id || ''))) return;
      if (it.qty != null && +it.qty === 0) return;
      const max = Math.max(1, Math.min(20, it.qty != null ? +it.qty : 10));
      const d = document.createElement('div'); d.className = 'shp-est';
      d.innerHTML = `<button type="button" class="shp-go">Estimate total with shipping</button><div class="shp-box" hidden><div class="shp-qty"><span>How many</span><select>${Array.from({length: max}, (_, i) => `<option>${i + 1}</option>`).join('')}</select></div><div class="shp-out" aria-live="polite"></div></div>`;
      art.appendChild(d);
      const box = d.querySelector('.shp-box'), out = d.querySelector('.shp-out'), sel = d.querySelector('select');
      async function run() {
        box.hidden = false; out.innerHTML = '<small>Checking shipping\u2026</small>';
        if (!localStorage.getItem(TOK)) { out.innerHTML = quoteHTML({ok: false, code: 'SIGN_IN', qty: +sel.value, reason: 'Set up store credit and add your shipping address to see shipping to you.'}); return; }
        try { out.innerHTML = quoteHTML(await call('/api/shipping/quote', {method: 'POST', body: JSON.stringify({productId: it.id, qty: +sel.value})})); }
        catch (e) { out.innerHTML = quoteHTML({ok: false, code: e.status === 401 ? 'SIGN_IN' : 'ERR', qty: +sel.value, reason: e.status === 401 ? 'Sign in to your store credit to see shipping to your address.' : e.message}); }
      }
      d.querySelector('.shp-go').onclick = run; sel.onchange = run;
    });
  }
  new MutationObserver(decorate).observe(feedEl, {childList: true});
  call('/api/catalog').then(j => { cat = j.items || []; decorate(); }).catch(() => {});
  return true;
}

walletPage() || shopPage();
})();
