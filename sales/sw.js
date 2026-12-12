const CACHE='mmm-sales-v10';
const SHELL=['./','./index.html','./install.html','./manifest.json','./theme.css','./push-client.js','./favicon-64.png','./icon-180.png','./icon-192.png','./icon-512.png','./icon-maskable-192.png','./icon-maskable-512.png','./app-screenshot.jpg'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(CACHE).then(c=>c.addAll(SHELL)).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x!==CACHE).map(x=>caches.delete(x)))).then(()=>self.clients.claim()))});
self.addEventListener('fetch',e=>{
  const u=new URL(e.request.url);
  if(e.request.method!=='GET'||u.origin!==location.origin)return;
  // Never cache the server's live data, sign-in or photos of unpublished items.
  if(u.pathname.startsWith('/api/')||u.pathname.startsWith('/media/')||u.pathname.startsWith('/community-media/'))return;
  // Network first so updates and new items show right away; cache when offline.
  e.respondWith(fetch(e.request).then(r=>{if(r.ok&&!u.pathname.endsWith('items.json')){const c=r.clone();caches.open(CACHE).then(x=>x.put(e.request,c))}return r}).catch(()=>caches.match(e.request,{ignoreSearch:true})));
});
async function checkItems(){
  try{
    let d={items:[]};
    try{const c=await fetch('/api/catalog',{cache:'no-store'});if(c.ok)d.items.push(...((await c.json()).items||[]))}catch(e){}
    try{const r=await fetch('./items.json?t='+Date.now(),{cache:'no-store'});if(r.ok)d.items.push(...((await r.json()).items||[]))}catch(e){}
    const db=await caches.open('mmm-seen');const s=await db.match('seen');const seen=s?await s.json():null;
    const ids=(d.items||[]).map(i=>i.id);
    // A phone signed up for push gets alerts from the server; don't show them twice.
    const pushed=await self.registration.pushManager.getSubscription().catch(()=>null);
    if(seen&&!pushed){const fresh=(d.items||[]).filter(i=>!seen.includes(i.id));
      for(const i of fresh.slice(0,3))await self.registration.showNotification(label(i.type)+': '+i.title,{body:i.text||'',icon:'icon-192.png',tag:i.id,data:{url:'./#shop'}});}
    await db.put('seen',new Response(JSON.stringify(Array.from(new Set([...(seen||[]),...ids])))));
  }catch(e){}
}
function label(t){return t==='preorder'?'New preorder':t==='clearance'?'Closet clearance':'Magic Mouse Memories'}
self.addEventListener('periodicsync',e=>{if(e.tag==='mmm-items')e.waitUntil(checkItems())});
self.addEventListener('message',e=>{if(e.data==='check')e.waitUntil(checkItems())});
// Push from the MMM Sales server (new items, or a seller's TEST alert). Data is encrypted end to end.
self.addEventListener('push',e=>{
  let d={};try{d=e.data?e.data.json():{}}catch(x){d={title:'Magic Mouse Memories',body:e.data?e.data.text():''}}
  const title=String(d.title||'Magic Mouse Memories').slice(0,120);
  const opts={body:String(d.body||'').slice(0,240),icon:'icon-192.png',badge:'icon-192.png',tag:String(d.tag||'mmm'),data:{url:d.url||'./#shop'}};
  e.waitUntil((async()=>{
    await self.registration.showNotification(title,opts);
    if(d.id&&!d.test){try{const db=await caches.open('mmm-seen');const s=await db.match('seen');const seen=s?await s.json():[];if(!seen.includes(d.id)){seen.push(d.id);await db.put('seen',new Response(JSON.stringify(seen)))}}catch(x){}}
  })());
});
// The browser renewed this phone's sign-up: tell the server the new one so alerts keep coming.
self.addEventListener('pushsubscriptionchange',e=>{
  e.waitUntil((async()=>{try{
    const k=await (await fetch('/api/push/key',{cache:'no-store'})).json();
    const b=atob(k.publicKey.replace(/-/g,'+').replace(/_/g,'/')+'='.repeat((4-k.publicKey.length%4)%4));
    const s=await self.registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:Uint8Array.from(b,c=>c.charCodeAt(0))});
    await fetch('/api/push/subscribe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({subscription:s.toJSON()})});
  }catch(x){}})());
});
self.addEventListener('notificationclick',e=>{
  e.notification.close();
  // Only open pages inside this shop.
  let url=new URL('./#shop',self.registration.scope).href;
  try{const u=new URL((e.notification.data||{}).url||'./#shop',self.registration.scope);if(u.origin===location.origin&&u.pathname.startsWith(new URL(self.registration.scope).pathname))url=u.href}catch(x){}
  e.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(l=>{for(const c of l){if(c.url.startsWith(self.registration.scope)&&'focus' in c){c.navigate&&c.navigate(url).catch(()=>{});return c.focus()}}return self.clients.openWindow(url)}));
});
