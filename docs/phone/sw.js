// Offline cache for the phone app. Works at any path (Mac: "/", GitHub Pages:
// "/midi-gesture/phone/"). MediaPipe runtime + model are cache-first (pinned
// versions never change); app files are network-first so updates arrive.
const CACHE = "handfx-v3";
const SHELL = ["./", "app.js", "controller.js", "style.css", "manifest.webmanifest", "icon-192.png", "icon-512.png"];
const isAsset = (u) =>
  u.pathname.includes("/mp/") || u.hostname === "cdn.jsdelivr.net" || u.hostname === "storage.googleapis.com";

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});
const put = (req, res) => {
  if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
  return res;
};
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.endsWith("/ws")) return;
  if (isAsset(url)) {
    e.respondWith(caches.match(e.request).then((hit) => hit || fetch(e.request).then((res) => put(e.request, res))));
  } else if (url.origin === location.origin) {
    e.respondWith(fetch(e.request).then((res) => put(e.request, res))
      .catch(() => caches.match(e.request).then((hit) => hit || caches.match("./"))));
  }
});
