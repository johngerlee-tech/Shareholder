const CACHE_NAME = "chip-chaser-pwa-v15";
const SHELL_ASSETS = [
  "/app/styles.css?v=15",
  "/app/charts.js?v=15",
  "/app/app.js?v=15",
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
  // HTML 與首頁強制 no-store 直連伺服器，杜絕 iPhone PWA 卡住舊版 JS
  if (event.request.mode === "navigate" || url.pathname === "/app" || url.pathname === "/app/" || url.pathname.endsWith(".html")) {
    event.respondWith(
      fetch(event.request, { cache: "no-store" }).catch(() => caches.match("/app"))
    );
    return;
  }
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
