/* Site kapalıyken bildirim (142). Dürtmenin içinde hiçbir bilgi yoktur: yazıyı cihaz kendi oturumuyla siteden alır.
 * Sayfaların açılışına karışmaz, hiçbir şeyi saklamaz. */
"use strict";
const SITE = "çeşitli ilanlar", ICON = "/static/simge-180.png";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

async function post(path, body) {
  const r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  if (!r.ok) throw Object.assign(new Error(String(r.status)), { status: r.status });
  return r.json();
}

async function told() {
  const wins = await self.clients.matchAll({ type: "window" });
  for (const w of wins) w.postMessage({ n3: "haber" });
  const sub = await self.registration.pushManager.getSubscription();
  let list = [], out = false;
  try { list = sub ? (await post("/v1/bildirim/yeni", { endpoint: sub.endpoint })).news : []; }
  catch (e) { out = e.status === 401; }
  if (!list.length && wins.some((w) => w.visibilityState === "visible")) return;      // zaten sayfada, haberi gördü
  if (out && sub) await sub.unsubscribe().catch(() => {});       // bu cihazda oturum kapanmış: bir daha dürtülmez
  const x = list[0];
  await self.registration.showNotification(x ? x.title || SITE : SITE, {
    body: x ? x.say + (list.length > 1 ? ` (${list.length - 1} haber daha)` : "") : "Yeni bir haberin var.",
    icon: ICON, badge: ICON, lang: "tr", tag: x ? x.key : "haber", data: { href: x && list.length === 1 ? x.href : "/", key: x && list.length === 1 ? x.key : null, stamp: x && x.stamp } });
}
self.addEventListener("push", (e) => e.waitUntil(told()));

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const d = e.notification.data || {}, url = new URL(d.href || "/", self.location.origin);
  e.waitUntil((async () => {
    if (d.key) await post("/v1/haberler/seen", { key: d.key, stamp: d.stamp }).catch(() => {});
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const w of wins) { try { await w.focus(); await w.navigate(url.href); return; } catch (_) { /* öteki pencere */ } }
    await self.clients.openWindow(url.href);
  })());
});
