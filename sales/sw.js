const CACHE='mmm-sales-v5';
const SHELL=['./','./index.html','./install.html','./manifest.json','./theme.css','./favicon-64.png','./icon-180.png','./icon-192.png','./icon-512.png','./icon-maskable-192.png','./icon-maskable-512.png','./app-screenshot.jpg'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(CACHE).then(c=>c.addAll(SHELL)).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x!==CACHE).map(x=>caches.delete(x)))).then(()=>self.clients.claim()))});
self.addEventListener('fetch',e=>{
  const u=new URL(e.request.url);
  if(e.request.method!=='GET'||u.origin!==location.origin)return;
  // Never cache the server's live data, sign-in or photos of unpublished items.
  if(u.pathname.startsWith('/api/')||u.pathname.startsWith('/media/'))return;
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
    if(seen){const fresh=(d.items||[]).filter(i=>!seen.includes(i.id));
      for(const i of fresh.slice(0,3))await self.registration.showNotification(label(i.type)+': '+i.title,{body:i.text||'',icon:'icon-192.png',tag:i.id,data:{url:'./#shop'}});}
    await db.put('seen',new Response(JSON.stringify(Array.from(new Set([...(seen||[]),...ids])))));
  }catch(e){}
}
function label(t){return t==='preorder'?'New preorder':t==='clearance'?'Closet clearance':'Magic Mouse Memories'}
self.addEventListener('periodicsync',e=>{if(e.tag==='mmm-items')e.waitUntil(checkItems())});
self.addEventListener('message',e=>{if(e.data==='check')e.waitUntil(checkItems())});
self.addEventListener('notificationclick',e=>{e.notification.close();e.waitUntil(self.clients.matchAll({type:'window'}).then(l=>{for(const c of l){if('focus' in c){c.navigate&&c.navigate('./#shop');return c.focus()}}return self.clients.openWindow('./#shop')}))});
