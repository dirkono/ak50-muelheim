// Service Worker für GC Mülheim AK 50 PWA
// Strategie: Network-First (nur Same-Origin, immer frische Daten, Cache als Offline-Fallback)

const CACHE_NAME = 'gcmh-ak50-v16';
const ASSETS_TO_CACHE = [
    './',
    './index.html',
    './ergebnisse.html',
    './app.js',
    './styles.css',
    './manifest.json',
    './icon-192.png',
    './icon-512.png'
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) => {
            return cache.addAll(ASSETS_TO_CACHE).catch((err) => {
                console.warn('[SW] Vorab-Caching Warnung:', err);
            });
        }).then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) => {
            return Promise.all(
                keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
            );
        }).then(() => self.clients.claim())
    );
});

// Network-First Strategie: Nur Same-Origin-GETs abfangen (Drittanbieter-Requests unberührt lassen)
self.addEventListener('fetch', (event) => {
    if (event.request.method !== 'GET') return;

    let reqUrl;
    try {
        reqUrl = new URL(event.request.url);
    } catch (e) {
        return;
    }
    if (reqUrl.origin !== self.location.origin) return;

    event.respondWith(
        fetch(event.request)
            .then((networkResponse) => {
                if (networkResponse && networkResponse.status === 200 && networkResponse.type === 'basic') {
                    const responseClone = networkResponse.clone();
                    caches.open(CACHE_NAME).then((cache) => {
                        cache.put(event.request, responseClone);
                    });
                }
                return networkResponse;
            })
            .catch(() => {
                return caches.match(event.request).then((cachedResponse) => {
                    if (cachedResponse) {
                        return cachedResponse;
                    }
                    if (event.request.mode === 'navigate') {
                        return caches.match('./index.html') || caches.match('./ergebnisse.html');
                    }
                    return Response.error();
                });
            })
    );
});
