const CACHE_NAME = "stock-decoupe-alerte-blocage-premier-plan";
const APP_SHELL = [
  "/",
  "/index.html",
  "/styles.css?v=blocage-emplacements",
  "/app.js?v=alerte-blocage-premier-plan",
  "/sweetalert2.all.min.js",
  "/sage-logo.png",
  "/sage-favicon.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(APP_SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET" || event.request.url.includes("/api/")) return;
  event.respondWith(
    fetch(event.request).then((response) => {
      const copy = response.clone();
      caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
      return response;
    }).catch(() => caches.match(event.request).then((cached) => cached || caches.match("/index.html")))
  );
});
