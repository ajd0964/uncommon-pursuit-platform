// Field mode service worker (decision 0022). Keeps field pages and their styles on the
// phone so a team member can keep working with no signal. Pages are fetched from the
// network first and saved; when there is no signal the saved copy is shown.
const CACHE = "upp-field-v2";
const SHELL = [
  "/field", "/field/offline", "/field/report",
  "/static/upp.css", "/static/console.css", "/static/field.css", "/static/field.js",
  "/static/fonts/inter-latin-400-normal.woff2",
];
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (!(url.pathname.startsWith("/field") || url.pathname.startsWith("/static/"))) return;
  if (url.pathname.startsWith("/field/photos/")) {
    e.respondWith(caches.match(e.request).then((hit) => hit || fetch(e.request).then((res) => {
      const copy = res.clone();
      if (res.ok) caches.open(CACHE).then((c) => c.put(e.request, copy));
      return res;
    })));
    return;
  }
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok && !res.redirected) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy));
        }
        return res;
      })
      .catch(() => caches.match(e.request, { ignoreSearch: url.pathname !== "/field" })
        .then((hit) => hit || (e.request.mode === "navigate" ? caches.match("/field/offline") : Response.error()))),
  );
});
