const CACHE_NAME = "chip-chaser-pwa-v7";
const SHELL_ASSETS = [
  "/app",
  "/app/styles.css?v=7",
  "/app/charts.js?v=7",
  "/app/app.js?v=7",
  "/app/manifest.webmanifest",
  "/app/icons/apple-touch-icon.png",
  "/app/icons/icon-192.png"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/")) {
    event.respondWith(fetch(event.request));
    return;
  }
  // Network-first for shell so updates appear immediately on iPhone
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
