/* MMM Sales seller admin. Talks only to its own server (same origin); every
   permission is checked on the server, this page just shows the screens. */
(() => {
'use strict';
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const LBL = {preorder:'Preorder', regular:'For sale', clearance:'Closet clearance', news:'News'};
const ST = {published:'Live in the shop', draft:'Draft', archived:'Archived'};
let me = null, csrf = '', items = [], filter = 'all', cur = null, curType = 'preorder', dirty = false, mfaRecovery = false;

let toastT;
function toast(m){const t=$('#toast');t.textContent=m;t.classList.add('show');clearTimeout(toastT);toastT=setTimeout(()=>t.classList.remove('show'),2600)}
function msg(sel, text, kind='bad'){ $(sel).innerHTML = text ? `<div class="msg ${kind}" role="alert">${esc(text)}</div>` : '' }

async function api(path, {method='GET', body, form} = {}) {
  const h = {};
  if (csrf) h['X-CSRF-Token'] = csrf;
  if (body !== undefined) h['Content-Type'] = 'application/json';
  let r;
  try {
    r = await fetch(path, {method, headers: h, credentials: 'same-origin', cache: 'no-store',
      body: form || (body !== undefined ? JSON.stringify(body) : undefined)});
  } catch (e) { throw Object.assign(new Error("Can't reach the server. Check your connection."), {status: 0}); }
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (!r.ok) {
    const e = Object.assign(new Error(j.error || ('Something went wrong (' + r.status + ')')), {status: r.status, data: j});
    if (r.status === 401 && !['/api/admin/me', '/api/admin/login', '/api/admin/login/verify', '/api/admin/2fa/confirm', '/api/admin/password', '/api/admin/2fa/recovery-codes'].includes(path)) { me = null; csrf = ''; route(); }
    throw e;
  }
  return j;
}

function setMe(j){ me = j; csrf = j.csrf || csrf; }

/* ---------- screens ---------- */
const SCREENS = ['s-login','s-mfa','s-setup','s-enroll','s-codes','s-list','s-pay','s-bank','s-edit','s-acct'];
function screen(id, sub){
  $('#boot').hidden = true;
  SCREENS.forEach(s => $('#'+s).hidden = s !== id);
  $('#bar-list').hidden = id !== 's-list';
  $('#bar-edit').hidden = id !== 's-edit';
  $('#acct-btn').hidden = !(me && me.stage === 'full') || id === 's-acct';
  $('#hdr-sub').textContent = sub || 'Seller admin';
  scrollTo(0, 0);
}

async function route(){
  const setup = new URLSearchParams(location.hash.slice(1)).get('setup');
  if (setup) { sessionStorage.setItem('mmm-setup', setup); history.replaceState(null, '', location.pathname); }
  if (!me) { try { setMe(await api('/api/admin/me')); } catch (e) { me = null; } }
  if (!me && sessionStorage.getItem('mmm-setup')) return screen('s-setup', 'Create account');
  if (!me) return screen('s-login', 'Sign in');
  if (me.stage === 'mfa') { setMfaMode(false); screen('s-mfa', 'Sign in'); setTimeout(()=>$('#m-code').focus(), 50); return; }
  if (me.stage === 'enroll') return startEnroll();
  showList();
}

/* ---------- sign in ---------- */
$('#f-login').addEventListener('submit', async e => {
  e.preventDefault(); msg('#l-msg', '');
  const email = $('#l-email').value.trim(), password = $('#l-pass').value;
  if (!email || !password) return msg('#l-msg', 'Enter your email and password.');
  const b = e.submitter || $('#f-login .btn'); b.disabled = true;
  try { setMe(await api('/api/admin/login', {method:'POST', body:{email, password}})); $('#l-pass').value = ''; route(); }
  catch (x) { msg('#l-msg', x.message); }
  finally { b.disabled = false; }
});

function setMfaMode(rec){
  mfaRecovery = rec; const i = $('#m-code');
  i.value = ''; i.className = rec ? '' : 'code'; i.maxLength = rec ? 11 : 6;
  i.inputMode = rec ? 'text' : 'numeric'; i.autocomplete = rec ? 'off' : 'one-time-code';
  i.placeholder = rec ? 'xxxxx-xxxxx' : '';
  $('#m-label').firstChild.textContent = rec ? 'Recovery code' : '6-digit code';
  $('#m-toggle').textContent = rec ? 'Use my authenticator app instead' : 'Lost your phone? Use a recovery code';
}
$('#m-toggle').addEventListener('click', () => { setMfaMode(!mfaRecovery); msg('#m-msg',''); $('#m-code').focus(); });
$('#m-cancel').addEventListener('click', async () => { await api('/api/admin/logout', {method:'POST'}).catch(()=>{}); me = null; csrf=''; route(); });
$('#m-code').addEventListener('input', e => { if (!mfaRecovery && /^\d{6}$/.test(e.target.value)) $('#f-mfa').requestSubmit(); });
$('#f-mfa').addEventListener('submit', async e => {
  e.preventDefault(); msg('#m-msg', '');
  const code = $('#m-code').value.trim();
  if (!code) return msg('#m-msg', mfaRecovery ? 'Type one of your recovery codes.' : 'Type the 6-digit code.');
  try {
    const j = await api('/api/admin/login/verify', {method:'POST', body:{code}});
    setMe(j);
    if (j.usedRecoveryCode) toast(`Signed in. ${j.recoveryCodesLeft} recovery codes left.`);
    route();
  } catch (x) { msg('#m-msg', x.message); $('#m-code').select(); }
});

/* ---------- account setup from a one-time link ---------- */
$('#f-setup').addEventListener('submit', async e => {
  e.preventDefault(); msg('#u-msg', '');
  const name = $('#u-name').value.trim(), email = $('#u-email').value.trim(), password = $('#u-pass').value;
  if (!name || !email) return msg('#u-msg', 'Enter your name and email.');
  if (password.length < 10) return msg('#u-msg', 'Use at least 10 characters for the password.');
  if (password !== $('#u-pass2').value) return msg('#u-msg', "The two passwords don't match.");
  try {
    setMe(await api('/api/admin/setup', {method:'POST', body:{token: sessionStorage.getItem('mmm-setup'), name, email, password}}));
    sessionStorage.removeItem('mmm-setup'); $('#u-pass').value = $('#u-pass2').value = '';
    route();
  } catch (x) {
    msg('#u-msg', x.message);
    if (/used up or expired/.test(x.message)) sessionStorage.removeItem('mmm-setup');
  }
});

/* ---------- two-step enrolment ---------- */
async function startEnroll(){
  screen('s-enroll', 'Two-step sign-in'); msg('#e-msg', '');
  $('#e-qr').innerHTML = ''; $('#e-secret').textContent = 'Loading…';
  try {
    const j = await api('/api/admin/2fa/setup', {method:'POST'});
    if (j.qrSvg) $('#e-qr').innerHTML = j.qrSvg; else $('#e-qr').hidden = true;
    $('#e-secret').textContent = j.secret.replace(/(.{4})/g, '$1 ').trim();
    $('#e-secret').dataset.raw = j.secret;
    $('#e-open').href = j.uri;
  } catch (x) { msg('#e-msg', x.message); }
}
$('#e-copy').addEventListener('click', async () => { try { await navigator.clipboard.writeText($('#e-secret').dataset.raw || ''); toast('Setup key copied'); } catch (e) { toast('Press and hold the key to copy it'); } });
$('#e-code').addEventListener('input', e => { if (/^\d{6}$/.test(e.target.value)) $('#f-enroll').requestSubmit(); });
$('#f-enroll').addEventListener('submit', async e => {
  e.preventDefault(); msg('#e-msg', '');
  try {
    const j = await api('/api/admin/2fa/confirm', {method:'POST', body:{code: $('#e-code').value}});
    setMe(j); $('#e-code').value = '';
    showCodes(j.recoveryCodes);
  } catch (x) { msg('#e-msg', x.message); $('#e-code').select(); }
});
function showCodes(codes){
  $('#c-list').innerHTML = codes.map(c => `<span>${esc(c)}</span>`).join('');
  $('#c-list').dataset.raw = codes.join('\n');
  $('#c-ok').checked = false; $('#c-done').disabled = true;
  screen('s-codes', 'Recovery codes');
}
$('#c-copy').addEventListener('click', async () => { try { await navigator.clipboard.writeText($('#c-list').dataset.raw); toast('Copied'); } catch (e) { toast('Press and hold a code to copy it'); } });
$('#c-ok').addEventListener('change', e => $('#c-done').disabled = !e.target.checked);
$('#c-done').addEventListener('click', () => { $('#c-list').innerHTML = ''; $('#c-list').dataset.raw = ''; showList(); });

/* ---------- product list ---------- */
const money = c => c == null ? '' : '$' + (c / 100).toFixed(2);
async function showList(){
  screen('s-list', 'Your items');
  refreshZelleCount();
  try { items = (await api('/api/admin/products?archived=1')).items; } catch (x) { $('#p-list').innerHTML = `<div class="msg bad">${esc(x.message)}</div>`; return; }
  renderList();
}
function renderList(){
  const live = items.filter(i => i.status === 'published').length, drafts = items.filter(i => i.status === 'draft').length;
  $('#p-sum').textContent = `${live} live in the shop · ${drafts} draft${drafts === 1 ? '' : 's'}`;
  const list = items.filter(i => filter === 'all' ? i.status !== 'archived' : i.status === filter);
  $('#p-list').innerHTML = list.length ? list.map(i => `<button type="button" class="prod" data-id="${esc(i.id)}">
    <div class="thumb" ${i.images[0] ? `style="background-image:url('${esc(i.images[0].url)}')"` : ''}>${i.images[0] ? '' : '&#128247;'}</div>
    <div class="info"><b>${esc(i.title)}</b><small><span class="pill p-${esc(i.type)}">${esc(LBL[i.type])}</span> ${i.images.length} photo${i.images.length === 1 ? '' : 's'}</small>
    <span class="st st-${esc(i.status)}">${esc(ST[i.status])}</span></div>
    <div class="price">${esc(money(i.priceCents))}</div></button>`).join('')
    : `<div class="empty">${filter === 'all' ? 'Nothing here yet. Tap <b>Add an item</b> to post your first one.' : 'Nothing in this list.'}</div>`;
  $$('.prod').forEach(b => b.addEventListener('click', () => openEditor(items.find(i => i.id === b.dataset.id))));
}
$('#p-tabs').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; filter = b.dataset.f; $$('#p-tabs button').forEach(x => x.setAttribute('aria-pressed', x === b)); renderList(); });
$('#p-new').addEventListener('click', () => openEditor(null));

/* ---------- editor ---------- */
function setType(t){ curType = t; $$('#ed-types .type').forEach(b => b.setAttribute('aria-pressed', b.dataset.t === t)); $('#ed-closes-l').hidden = t !== 'preorder'; }
$('#ed-types').addEventListener('click', e => { const b = e.target.closest('.type'); if (b) { setType(b.dataset.t); dirty = true; } });
$('#f-edit').addEventListener('input', () => dirty = true);

function openEditor(p){
  cur = p; dirty = false; msg('#ed-msg', ''); msg('#ed-pmsg', ''); vUploading = false;
  $('#ed-name-tip').hidden = !!p;
  $('#ed-title').textContent = p ? 'Edit item' : 'New item';
  $('#ed-name').value = p ? p.title : '';
  $('#ed-price').value = p && p.priceCents != null ? (p.priceCents / 100).toFixed(2) : '';
  $('#ed-pnote').value = p ? p.priceNote : '';
  $('#ed-desc').value = p ? p.text : '';
  $('#ed-opts').value = p ? p.options : '';
  $('#ed-qty').value = p && p.qty != null ? p.qty : '';
  $('#ed-closes').value = p && p.closes ? p.closes : '';
  setType(p ? p.type : 'preorder');
  renderState(); renderPhotos(); renderVideo();
  screen('s-edit', p ? 'Edit item' : 'New item');
  if (!p) setTimeout(() => $('#ed-name').focus(), 50);
}
function renderState(){
  const s = cur ? cur.status : null;
  $('#ed-state').textContent = s ? ST[s] : 'Not saved yet';
  $('#ed-state').className = 'st' + (s ? ' st-' + s : '');
  $('#ed-state-hint').textContent = s === 'published' ? 'Customers can see this in the shop now. Changes show as soon as you save.' : s === 'archived' ? 'Hidden from the shop. Publish it again any time.' : 'Drafts are only visible to sellers.';
  $('#ed-archive').hidden = !cur || s === 'archived';
  $('#ed-save').textContent = s === 'published' ? 'Unpublish' : 'Save draft';
  $('#ed-publish').textContent = s === 'published' ? 'Save changes' : 'Publish';
  $('#ed-sub').textContent = s === 'published' ? 'This item is live in the shop.' : 'Fill this in, then publish it to the shop.';
}
function formData(){
  return {type: curType, title: $('#ed-name').value.trim(), price: $('#ed-price').value.trim(), priceNote: $('#ed-pnote').value.trim(),
    description: $('#ed-desc').value.trim(), options: $('#ed-opts').value.trim(), qty: $('#ed-qty').value.trim(),
    closes: curType === 'preorder' ? $('#ed-closes').value : ''};
}
async function save(status, {quiet} = {}){
  msg('#ed-msg', '');
  const d = formData(); d.status = status;
  if (!d.title) { msg('#ed-msg', 'Give the item a name.'); $('#ed-name').focus(); return null; }
  try {
    cur = cur ? await api('/api/admin/products/' + encodeURIComponent(cur.id), {method:'PATCH', body:d})
              : await api('/api/admin/products', {method:'POST', body:d});
    dirty = false; renderState(); upsert(cur);
    if (!quiet) toast(status === 'published' ? 'Live in the shop' : status === 'archived' ? 'Archived' : 'Saved as a draft');
    return cur;
  } catch (x) { msg('#ed-msg', x.message); return null; }
}
function upsert(p){ const i = items.findIndex(x => x.id === p.id); if (i >= 0) items[i] = p; else items.unshift(p); }
$('#ed-publish').addEventListener('click', async e => { e.target.disabled = true; const ok = await save('published'); e.target.disabled = false; if (ok) showList(); });
$('#ed-save').addEventListener('click', async e => { e.target.disabled = true; await save('draft'); e.target.disabled = false; });
$('#ed-archive').addEventListener('click', async () => { if (!confirm('Hide this item from the shop? You can publish it again later.')) return; if (await save('archived')) showList(); });
$('#ed-back').addEventListener('click', () => { if (dirty && !confirm('Leave without saving your changes?')) return; showList(); });

/* ---------- photos ---------- */
let uploading = 0;
function renderPhotos(){
  const imgs = cur ? cur.images : [];
  let h = imgs.map((im, n) => `<div class="ph" style="background-image:url('${esc(im.url)}')">
     <button type="button" class="x" data-del="${esc(im.id)}" aria-label="Remove photo">&times;</button>
     ${n ? `<button type="button" class="mv" data-first="${esc(im.id)}" aria-label="Make cover photo">&#9733;</button>` : '<span class="cover">COVER</span>'}</div>`).join('');
  for (let i = 0; i < uploading; i++) h += '<div class="ph busy">Uploading…</div>';
  if (imgs.length + uploading < 8) h += `<label class="addph"><div><span>+</span>Add photos</div><input type="file" id="ed-file" accept="image/jpeg,image/png,image/webp,image/*" multiple></label>`;
  $('#ed-photos').innerHTML = h;
  const f = $('#ed-file'); if (f) f.addEventListener('change', e => addPhotos([...e.target.files]));
  $$('#ed-photos [data-del]').forEach(b => b.addEventListener('click', () => removePhoto(b.dataset.del)));
  $$('#ed-photos [data-first]').forEach(b => b.addEventListener('click', () => makeCover(b.dataset.first)));
}
// Shrink big phone photos before upload so it's quick on mobile data. The server checks and re-saves them anyway.
async function shrink(file){
  try {
    if (!/^image\/(jpeg|png|webp)$/.test(file.type) || file.size < 1.5e6 || !window.createImageBitmap) return file;
    const bmp = await createImageBitmap(file, {imageOrientation: 'from-image'});
    const k = Math.min(1, 2000 / Math.max(bmp.width, bmp.height));
    const c = document.createElement('canvas'); c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
    const x = c.getContext('2d'); x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height); x.drawImage(bmp, 0, 0, c.width, c.height);
    const blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.88));
    return blob && blob.size < file.size ? new File([blob], 'photo.jpg', {type: 'image/jpeg'}) : file;
  } catch (e) { return file; }
}
// Photos and the video need a saved item, which needs a name. Say so right under the photos, then take them to the name box.
async function needItem(what){
  if (cur) return true;
  if (!$('#ed-name').value.trim()) {
    msg('#ed-pmsg', `Type the item's name in step 1 first, then add ${what}.`);
    $('#ed-name').scrollIntoView({behavior: 'smooth', block: 'center'}); $('#ed-name').focus();
    return false;
  }
  if (!await save('draft', {quiet: true})) { msg('#ed-pmsg', $('#ed-msg').textContent || 'Could not save the item.'); return false; }
  toast('Saved as a draft'); return true;
}
async function addPhotos(files){
  msg('#ed-msg', ''); msg('#ed-pmsg', '');
  if (!files.length) return;
  if (!await needItem('photos')) { renderPhotos(); return; }
  const room = 8 - cur.images.length; files = files.slice(0, room);
  uploading = files.length; renderPhotos();
  for (const f of files) {
    const fd = new FormData(); fd.append('photo', await shrink(f));
    try { const j = await api(`/api/admin/products/${encodeURIComponent(cur.id)}/images`, {method:'POST', form: fd}); cur.images = j.images; upsert(cur); }
    catch (x) { msg('#ed-pmsg', (f.name ? f.name + ': ' : '') + x.message); }
    uploading--; renderPhotos();
  }
}
async function removePhoto(id){
  if (!confirm('Remove this photo?')) return;
  try { const j = await api(`/api/admin/products/${encodeURIComponent(cur.id)}/images/${encodeURIComponent(id)}`, {method:'DELETE'}); cur.images = j.images; upsert(cur); renderPhotos(); }
  catch (x) { msg('#ed-pmsg', x.message); }
}
async function makeCover(id){
  const ids = [id, ...cur.images.map(i => i.id).filter(x => x !== id)];
  try { const j = await api(`/api/admin/products/${encodeURIComponent(cur.id)}/images/order`, {method:'POST', body:{ids}}); cur.images = j.images; upsert(cur); renderPhotos(); }
  catch (x) { msg('#ed-pmsg', x.message); }
}

/* ---------- video (one per item, MP4 or MOV, 60 s and 20 MB at most; the server checks too) ---------- */
const V_MAX_BYTES = 20 * 1024 * 1024, V_MAX_SECONDS = 60;
let vUploading = false;
function renderVideo(){
  const v = cur && cur.video;
  let h;
  if (vUploading) h = '<div class="vbusy">Uploading video… keep this page open.</div>';
  else if (v) h = `<div class="vid"><button type="button" class="x" id="ed-vdel" aria-label="Remove video">&times;</button>
     <video src="${esc(v.url)}" controls playsinline preload="metadata"></video></div>`;
  else h = `<label class="addvid">+ Add a video<input type="file" id="ed-vfile" accept="video/mp4,video/quicktime,video/*"></label>`;
  $('#ed-video').innerHTML = h;
  const f = $('#ed-vfile'); if (f) f.addEventListener('change', e => addVideo(e.target.files[0]));
  const d = $('#ed-vdel'); if (d) d.addEventListener('click', removeVideo);
}
function videoSeconds(file){
  return new Promise(res => {
    const u = URL.createObjectURL(file), el = document.createElement('video');
    const done = s => { URL.revokeObjectURL(u); res(s); };
    el.preload = 'metadata'; el.muted = true;
    el.onloadedmetadata = () => done(isFinite(el.duration) ? el.duration : null);
    el.onerror = () => done(null);
    setTimeout(() => done(null), 8000);
    el.src = u;
  });
}
async function addVideo(file){
  msg('#ed-msg', ''); msg('#ed-pmsg', '');
  if (!file) return;
  if (file.size > V_MAX_BYTES) { msg('#ed-pmsg', `That video is ${(file.size / 1048576).toFixed(0)} MB. Videos can be 20 MB at most. Try a shorter clip.`); renderVideo(); return; }
  const secs = await videoSeconds(file);
  if (secs && secs > V_MAX_SECONDS + 0.5) { msg('#ed-pmsg', `That video is ${Math.round(secs)} seconds long. Videos can be 60 seconds at most.`); renderVideo(); return; }
  if (!await needItem('a video')) { renderVideo(); return; }
  vUploading = true; renderVideo();
  const fd = new FormData(); fd.append('video', file);
  try { const j = await api(`/api/admin/products/${encodeURIComponent(cur.id)}/video`, {method:'POST', form: fd}); cur.video = j.video; upsert(cur); toast('Video added'); }
  catch (x) { msg('#ed-pmsg', x.message); }
  vUploading = false; renderVideo();
}
async function removeVideo(){
  if (!cur || !cur.video || !confirm('Remove this video?')) return;
  try { const j = await api(`/api/admin/products/${encodeURIComponent(cur.id)}/video/${encodeURIComponent(cur.video.id)}`, {method:'DELETE'}); cur.video = j.video; upsert(cur); renderVideo(); }
  catch (x) { msg('#ed-pmsg', x.message); }
}

/* ---------- account ---------- */
$('#acct-btn').addEventListener('click', () => {
  $('#a-who').textContent = `Signed in as ${me.name} (${me.email})`;
  $('#a-2fa').textContent = me.twoFactor ? `On. ${me.recoveryCodesLeft} unused recovery code${me.recoveryCodesLeft === 1 ? '' : 's'} left.` : 'Off.';
  $('#f-rc').hidden = !me.twoFactor;
  msg('#a-rc-msg', ''); msg('#a-pw-msg', '');
  screen('s-acct', 'Account');
  pushStatus();
});

/* ---------- phone alerts (web push) ---------- */
function pushRender(j){
  const M = window.MMMPush, mine = (j && j.myDevices) || [];
  const can = M && M.supported(), granted = can && Notification.permission === 'granted';
  let t;
  if (!can) t = M && M.why() === 'home' ? 'This screen is in Safari, so it can’t get alerts. Use the Home Screen app.' : 'This browser can’t get alerts.';
  else if (Notification.permission === 'denied') t = 'Alerts are blocked for this app. On iPhone: Settings › Notifications › MMM Sales › Allow Notifications, then come back.';
  else if (mine.length) t = `Linked: ${mine.map(d => d.device + (d.lastAccepted ? ` (last test accepted ${when(d.lastAccepted)})` : '')).join(', ')}.` + (granted ? '' : ' Tap Link again on this phone to allow alerts here.');
  else t = 'No phone linked yet.';
  if (j && typeof j.subscribers === 'number') t += ` ${j.subscribers} device${j.subscribers === 1 ? '' : 's'} signed up for new-item alerts in all.`;
  $('#push-state').textContent = t;
  $('#push-how').hidden = !!can;
  $('#push-link').hidden = !can;
  $('#push-link').textContent = mine.length ? 'Link this phone again' : 'Link this phone for alerts';
  $('#push-test').hidden = !mine.length;
}
async function pushStatus(){
  msg('#push-msg', '');
  try { pushRender(await api('/api/admin/push/status')); } catch (x) { pushRender(null); msg('#push-msg', x.message); }
}
$('#push-link').addEventListener('click', async () => {
  msg('#push-msg', ''); const b = $('#push-link'); b.disabled = true;
  try {
    await MMMPush.permit();                 // must run straight from the tap on iPhone
    const s = await MMMPush.ensure();
    const j = await api('/api/admin/push/link', {method:'POST', body:{subscription: s.toJSON()}});
    localStorage.setItem('mmm-push', 'on');
    pushRender(Object.assign({}, j)); pushStatus();
    msg('#push-msg', 'This phone is linked. Tap "Send a test alert to my phone" to try it.', 'ok');
  } catch (x) {
    msg('#push-msg', x.code === 'denied' ? 'Alerts weren’t allowed. On iPhone: Settings › Notifications › MMM Sales › Allow Notifications.' :
      x.code === 'home' ? 'Open MMM Sales from your Home Screen icon to link this phone.' : x.message);
  } finally { b.disabled = false; }
});
$('#push-test').addEventListener('click', async () => {
  msg('#push-msg', ''); const b = $('#push-test'); b.disabled = true;
  try {
    const j = await api('/api/admin/push/test', {method:'POST', body:{}});
    pushRender(j);
    const n = j.results.length, ok = j.accepted;
    const bad = j.results.filter(r => !r.accepted).map(r => r.error).filter(Boolean);
    msg('#push-msg', ok ? `Sent. ${ok === n ? (n === 1 ? 'Your phone’s' : `All ${n} phones’`) : `${ok} of ${n} phones’`} alert service accepted it, so it should pop up in a few seconds.` + (bad.length ? ' ' + bad.join(' ') : '')
      : 'Not sent: ' + (bad.join(' ') || 'the alert service didn’t accept it.'), ok ? 'ok' : 'bad');
  } catch (x) { msg('#push-msg', x.message); }
  finally { setTimeout(() => { b.disabled = false; }, 3000); }
});
$('#a-back').addEventListener('click', showList);
$('#f-rc').addEventListener('submit', async e => {
  e.preventDefault(); msg('#a-rc-msg', '');
  try { const j = await api('/api/admin/2fa/recovery-codes', {method:'POST', body:{code: $('#a-code').value}}); $('#a-code').value = ''; me.recoveryCodesLeft = j.recoveryCodes.length; showCodes(j.recoveryCodes); }
  catch (x) { msg('#a-rc-msg', x.message); }
});
$('#f-pw').addEventListener('submit', async e => {
  e.preventDefault(); msg('#a-pw-msg', '');
  try { await api('/api/admin/password', {method:'POST', body:{current: $('#a-cur').value, new: $('#a-new').value}}); $('#a-cur').value = $('#a-new').value = ''; msg('#a-pw-msg', 'Password changed. Other devices were signed out.', 'ok'); }
  catch (x) { msg('#a-pw-msg', x.message); }
});
$('#a-out').addEventListener('click', async () => { await api('/api/admin/logout', {method:'POST'}).catch(()=>{}); me = null; csrf = ''; route(); });

/* ---------- Zelle payments (logged by hand; nothing here talks to Zelle or a bank) ---------- */
const ZST = {pending:'Pending · not spendable', received:'Received · added to balance', not_received:'Not received'};
let zStatus = 'pending', zCust = null, zKey = '', zSearchT, zBusy = false;
const newKey = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2)).replace(/-/g, '');
const when = t => t ? new Date(t * 1000).toLocaleString([], {month:'short', day:'numeric', hour:'numeric', minute:'2-digit'}) : '';
const usd = c => '$' + (c / 100).toFixed(2);
function setZCount(n){ $$('.z-count').forEach(e => { e.textContent = n; e.hidden = !n; }); }
async function refreshZelleCount(){ try { setZCount((await api('/api/admin/zelle?status=pending')).counts.pending); } catch (e) {} }

async function showPay(){
  screen('s-pay', 'Zelle payments');
  if (!zKey) zKey = newKey();
  msg('#z-msg', '');
  searchCustomers();
  loadZelle();
}
$$('.go-pay').forEach(b => b.addEventListener('click', showPay));
$$('.go-items').forEach(b => b.addEventListener('click', showList));
$$('.go-bank').forEach(b => b.addEventListener('click', showBank));
$$('.go-alerts').forEach(b => b.addEventListener('click', () => $('#acct-btn').click()));

async function searchCustomers(){
  const q = $('#z-q').value.trim();
  try {
    const j = await api('/api/admin/customers?q=' + encodeURIComponent(q));
    $('#z-test').hidden = !j.testMode;
    const list = j.customers.filter(c => !zCust || c.id !== zCust.id);
    $('#z-custs').innerHTML = list.length ? list.slice(0, 6).map(c => `<button type="button" class="cust" data-id="${esc(c.id)}"><b>${esc(c.name)}${c.business ? ' · ' + esc(c.business) : ''}</b>
      <small>${esc(c.email || 'No email')} · ${usd(c.availableCents)} available${c.pendingCents ? ' · ' + usd(c.pendingCents) + ' pending' : ''}</small></button>`).join('')
      : `<p class="hint">${q ? 'No customer matches that.' : 'No customers yet. A customer gets an account when they set up store credit.'}</p>`;
    $$('#z-custs .cust').forEach(b => b.addEventListener('click', () => pickCustomer(j.customers.find(c => c.id === b.dataset.id))));
  } catch (x) { $('#z-custs').innerHTML = `<div class="msg bad">${esc(x.message)}</div>`; }
}
function pickCustomer(c){
  zCust = c; zKey = newKey();
  $('#z-picked').innerHTML = c ? `<div class="cust on"><b>${esc(c.name)}${c.business ? ' · ' + esc(c.business) : ''}</b><small>${esc(c.email || 'No email')} · ${usd(c.availableCents)} available${c.pendingCents ? ' · ' + usd(c.pendingCents) + ' pending' : ''}</small></div>
    <button class="link" type="button" id="z-unpick">Choose someone else</button>` : '';
  $('#z-custs').hidden = !!c; $('#z-q').closest('label').hidden = !!c;
  if (c) $('#z-unpick').addEventListener('click', () => { pickCustomer(null); searchCustomers(); });
  if (c) $('#z-amt').focus();
}
$('#z-q').addEventListener('input', () => { clearTimeout(zSearchT); zSearchT = setTimeout(searchCustomers, 250); });
['#z-amt', '#z-ref', '#z-sender', '#z-note'].forEach(s => $(s).addEventListener('input', () => { zKey = newKey(); }));

$('#f-zelle').addEventListener('submit', async e => {
  e.preventDefault(); msg('#z-msg', '');
  if (zBusy) return;
  if (!zCust) return msg('#z-msg', 'Pick the customer this payment is from.');
  const amount = $('#z-amt').value.trim().replace(/^\$/, '');
  if (!/^\d+(\.\d{1,2})?$/.test(amount) || Number(amount) <= 0) return msg('#z-msg', 'Enter the amount, like 25.00.');
  zBusy = true; $('#z-save').disabled = true;
  try {
    const j = await api('/api/admin/zelle', {method:'POST', body:{customerId: zCust.id, amount, reference: $('#z-ref').value.trim(),
      senderName: $('#z-sender').value.trim(), note: $('#z-note').value.trim(), idempotencyKey: zKey}});
    toast(`Logged ${usd(j.payment.amountCents)} from ${j.payment.customerName} as pending`);
    ['#z-amt', '#z-ref', '#z-sender', '#z-note', '#z-q'].forEach(s => $(s).value = '');
    pickCustomer(null); zKey = newKey(); searchCustomers();
    zStatus = 'pending'; $$('#z-tabs button').forEach(x => x.setAttribute('aria-pressed', x.dataset.s === 'pending'));
    loadZelle();
  } catch (x) { msg('#z-msg', x.message); }
  finally { zBusy = false; $('#z-save').disabled = false; }
});

$('#z-tabs').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; zStatus = b.dataset.s; $$('#z-tabs button').forEach(x => x.setAttribute('aria-pressed', x === b)); loadZelle(); });

async function loadZelle(){
  try {
    const j = await api('/api/admin/zelle?status=' + zStatus);
    setZCount(j.counts.pending); $('#z-test').hidden = !j.testMode;
    $('#z-list').innerHTML = j.payments.length ? j.payments.map(p => `<div class="zrow" data-id="${esc(p.id)}">
      <div class="top"><div class="who">${esc(p.customerName)}<div class="meta" style="margin:0">${esc(p.customerEmail)}</div></div><div class="amt">${usd(p.amountCents)}</div></div>
      <div style="margin-top:6px"><span class="zpill">Zelle</span> <span class="zpill z-${esc(p.status)}">${esc(ZST[p.status])}</span></div>
      <div class="meta">${p.reference ? 'Confirmation # ' + esc(p.reference) + ' · ' : 'No confirmation # · '}${p.senderName ? 'From ' + esc(p.senderName) + ' · ' : ''}Logged ${esc(when(p.reportedAt))} by ${esc(p.reportedBy)}</div>
      ${p.note ? `<div class="meta">${esc(p.note)}</div>` : ''}
      ${p.decidedAt ? `<div class="meta">${p.status === 'received' ? 'Checked and marked received' : 'Marked not received'} ${esc(when(p.decidedAt))} by ${esc(p.decidedBy)}${p.decisionNote ? ': ' + esc(p.decisionNote) : ''}</div>` : ''}
      ${p.status === 'pending' ? `<div class="z-matches"><div class="matches"><div class="meta" style="margin:0">Looking in the test bank feed…</div></div></div><div class="acts"><button class="btn ghost z-no" type="button">Not received</button><button class="btn ghost z-yes" type="button">Mark received</button></div>` : ''}
    </div>`).join('')
    : `<div class="empty">${zStatus === 'pending' ? 'No Zelle payments waiting to be checked.' : 'Nothing in this list yet.'}</div>`;
    $$('#z-list .zrow').forEach(row => {
      const p = j.payments.find(x => x.id === row.dataset.id);
      const yes = row.querySelector('.z-yes'), no = row.querySelector('.z-no');
      if (yes) yes.addEventListener('click', () => markReceived(p, yes));
      if (no) no.addEventListener('click', () => markNotReceived(p, no));
    });
    if (zStatus === 'pending' && j.payments.length) autoMatch(j.payments);
  } catch (x) { $('#z-list').innerHTML = `<div class="msg bad">${esc(x.message)}</div>`; }
}
async function markReceived(p, b, checked){
  if (!checked && !confirm(`Did ${usd(p.amountCents)} from ${p.senderName || p.customerName}${p.reference ? ' (confirmation # ' + p.reference + ')' : ''} show up in your bank or Zelle app?\n\nTapping OK adds ${usd(p.amountCents)} to ${p.customerName}'s balance, and they can spend it right away.`)) return;
  b.disabled = true;
  try {
    const j = await api(`/api/admin/zelle/${encodeURIComponent(p.id)}/received`, {method:'POST', body:{confirm: true, amountCents: p.amountCents}});
    toast(j.duplicate ? 'Already marked received. Nothing extra was added.' : `${usd(p.amountCents)} added. ${j.customer.name} now has ${usd(j.customer.availableCents)} to spend.`);
  } catch (x) { toast(x.message); }
  loadZelle();
}
async function markNotReceived(p, b){
  const reason = prompt(`Mark ${usd(p.amountCents)} from ${p.customerName} as not received? Nothing will be added to their balance.\n\nReason (optional):`, '');
  if (reason === null) return;
  b.disabled = true;
  try { await api(`/api/admin/zelle/${encodeURIComponent(p.id)}/not-received`, {method:'POST', body:{reason}}); toast('Marked not received. Nothing was added.'); }
  catch (x) { toast(x.message); }
  loadZelle();
}

/* ---------- bank feed (Plaid Sandbox, read-only: never adds credit) ---------- */
const txDate = d => d ? new Date(d + 'T12:00:00').toLocaleDateString([], {month:'short', day:'numeric'}) : '';
const agoS = t => t ? when(t) : 'never';
let bBusy = false;
function txRow(t, extra=''){
  return `<div class="tx"><div style="min-width:0"><div class="nm">${esc(t.name || t.merchant || 'Deposit')}</div>
    <small>${esc(txDate(t.date))}${t.pending ? ' · still pending at the bank' : ''}${t.merchant && t.name && t.merchant !== t.name ? ' · ' + esc(t.merchant) : ''}</small>${extra}</div>
    <div class="amt">+${usd(t.amountCents)}</div></div>`;
}
async function showBank(){
  screen('s-bank', 'Bank feed (test)');
  refreshZelleCount();
  msg('#b-msg', '');
  await loadBank();
}
async function loadBank(){
  let st;
  try { st = await api('/api/admin/plaid/status'); }
  catch (x) { $('#b-conn').innerHTML = `<div class="msg bad">${esc(x.message)}</div>`; $('#b-list').innerHTML = ''; return; }
  if (!st.configured) {
    $('#b-conn').innerHTML = `<h3>Not set up on the server</h3><p class="lead">The Plaid test keys aren't on this server, so the bank feed can't run.</p>`;
    $('#b-list').innerHTML = ''; return;
  }
  const items = st.items || [];
  if (!items.length) {
    $('#b-conn').innerHTML = `<h3>No test bank linked yet</h3>
      <p class="lead">Tap below to link Plaid's fake test bank. It comes with made-up transactions so you can see how the feed works. Your real bank isn't touched.</p>
      <button class="btn" type="button" id="b-add">Link the test bank</button>`;
    $('#b-add').addEventListener('click', addTestBank);
    $('#b-list').innerHTML = `<div class="empty">Link the test bank to see money coming in.</div>`;
    return;
  }
  $('#b-conn').innerHTML = items.map(i => `<h3>${esc(i.institution || 'Test bank')}</h3>
      <p class="lead">${i.transactions} transaction${i.transactions === 1 ? '' : 's'} pulled · last checked ${esc(agoS(i.lastSync))}</p>`).join('') +
    `<div class="row"><button class="btn sm" type="button" id="b-sync">Pull new transactions</button><button class="btn sm ghost" type="button" id="b-remove">Unlink test bank</button></div>`;
  $('#b-sync').addEventListener('click', syncBank);
  $('#b-remove').addEventListener('click', () => removeTestBank(items));
  await loadIncoming();
}
async function loadIncoming(){
  try {
    const j = await api('/api/admin/plaid/incoming?days=30');
    $('#b-list').innerHTML = j.transactions.length ? j.transactions.map(t => txRow(t,
      `<button class="use" type="button" data-id="${esc(t.id)}">Practice: log a Zelle entry for this</button>`)).join('')
      + `<p class="hint">These are fake test-bank deposits. "Practice" fills in the Zelle form with this amount so you can try a match. It only fills the form; nothing is logged until you tap Log as pending.</p>`
      : `<div class="empty">No money in yet. Tap <b>Pull new transactions</b>. Right after linking, Plaid can take a minute to get the test transactions ready.</div>`;
    $$('#b-list .use').forEach(b => b.addEventListener('click', () => practiceZelle(j.transactions.find(t => t.id === b.dataset.id))));
  } catch (x) { $('#b-list').innerHTML = `<div class="msg bad">${esc(x.message)}</div>`; }
}
async function addTestBank(e){
  if (bBusy) return; bBusy = true; e.target.disabled = true; e.target.textContent = 'Linking the test bank…';
  try {
    await api('/api/admin/plaid/sandbox-item', {method:'POST', body:{}});
    toast('Test bank linked. Pulling its transactions…');
    await doSync(true);
  } catch (x) { msg('#b-msg', x.message); }
  finally { bBusy = false; }
  loadBank();
}
async function doSync(quiet){
  const j = await api('/api/admin/plaid/sync', {method:'POST', body:{}});
  const errs = j.results.filter(r => r.error);
  const added = j.results.reduce((n, r) => n + (r.added || 0), 0);
  if (errs.length) {
    const notReady = errs.some(r => r.error === 'PRODUCT_NOT_READY');
    msg('#b-msg', notReady ? 'Plaid is still getting the test transactions ready. Try Pull new transactions again in a minute.' : 'Plaid said: ' + errs.map(r => r.error).join(', '), notReady ? 'info' : 'bad');
  } else if (!quiet || added) { msg('#b-msg', added ? `Pulled ${added} new transaction${added === 1 ? '' : 's'} from the test bank.` : 'No new transactions.', 'ok'); }
  else if (!added) { msg('#b-msg', 'Plaid can take a minute to get the test transactions ready. Tap Pull new transactions shortly.', 'info'); }
}
async function syncBank(e){
  if (bBusy) return; bBusy = true; e.target.disabled = true; e.target.textContent = 'Pulling…';
  try { await doSync(false); } catch (x) { msg('#b-msg', x.message); }
  finally { bBusy = false; }
  loadBank();
}
async function removeTestBank(items){
  if (!confirm('Unlink the test bank? Its fake transactions will be cleared from this page. No store credit or Zelle entries change.')) return;
  try {
    for (const i of items) await api(`/api/admin/plaid/items/${encodeURIComponent(i.itemId)}/remove`, {method:'POST', body:{}});
    msg('#b-msg', 'Test bank unlinked.', 'ok');
  } catch (x) { msg('#b-msg', x.message); }
  loadBank();
}
function practiceZelle(t){
  showPay();
  $('#z-amt').value = (t.amountCents / 100).toFixed(2);
  $('#z-sender').value = (t.name || t.merchant || '').slice(0, 80);
  $('#z-note').value = 'Practice match with test bank';
  msg('#z-msg', 'Filled in from a fake test-bank deposit. Pick a customer (try Test Customer), then Log as pending. The new entry will show its bank match with a box to tick.', 'info');
  setTimeout(() => $('#z-q').focus(), 60);
}
let lastAutoSync = 0;
async function autoMatch(payments){
  const boxes = () => $$('#z-list .zrow').filter(r => r.querySelector('.z-matches'));
  let st;
  try { st = await api('/api/admin/plaid/status'); } catch (x) { st = null; }
  if (!st || !st.configured || !(st.items || []).length) {
    boxes().forEach(r => r.querySelector('.z-matches').innerHTML = `<div class="matches"><div class="meta" style="margin:0">No bank feed linked, so there's nothing to match against. Check your bank yourself.</div></div>`);
    return;
  }
  // Pull fresh transactions in the background (read-only), at most once a minute.
  if (Date.now() - lastAutoSync > 60000) { lastAutoSync = Date.now(); try { await api('/api/admin/plaid/sync', {method:'POST', body:{}}); } catch (x) {} }
  for (const row of boxes()) {
    const p = payments.find(x => x.id === row.dataset.id); if (!p) continue;
    const box = row.querySelector('.z-matches');
    try {
      const m = (await api(`/api/admin/zelle/${encodeURIComponent(p.id)}/bank-matches`)).matches;
      renderMatch(p, m, box, row);
    } catch (x) { box.innerHTML = `<div class="matches"><div class="meta" style="margin:0">${esc(x.message)}</div></div>`; }
  }
}
function renderMatch(p, m, box, row){
  if (!m.length) { box.innerHTML = `<div class="matches"><div class="meta" style="margin:0">No ${usd(p.amountCents)} deposit found in the test bank feed yet.</div></div>`; return; }
  const best = m[0], more = m.length - 1;
  box.innerHTML = `<div class="matches"><div class="meta" style="margin:0 0 6px"><b>Found in the bank feed</b> <span class="zpill">Test bank · fake data</span></div>
    ${txRow(best, `<div>${best.reasons.map(r => `<span class="reason">${esc(r)}</span>`).join('')}</div>`)}
    ${more ? `<div class="meta" style="margin:0 0 4px">${more} other deposit${more === 1 ? '' : 's'} with the same amount. Make sure this is the right one.</div>` : ''}
    <label class="check"><input type="checkbox" class="z-ok"> <span>Yes, this deposit is ${esc(p.customerName)}'s payment. Add ${usd(p.amountCents)} to their balance.</span></label>
    <button class="btn z-approve" type="button" disabled>Approve ${usd(p.amountCents)}</button></div>`;
  const ok = box.querySelector('.z-ok'), ap = box.querySelector('.z-approve');
  ok.addEventListener('change', () => { ap.disabled = !ok.checked; });
  ap.addEventListener('click', () => { if (ok.checked) markReceived(p, ap, true); });
}

window.addEventListener('beforeunload', e => { if (dirty && !$('#s-edit').hidden) { e.preventDefault(); e.returnValue = ''; } });
window.addEventListener('hashchange', () => { if (/setup=/.test(location.hash)) { me = null; route(); } });
route();
})();
