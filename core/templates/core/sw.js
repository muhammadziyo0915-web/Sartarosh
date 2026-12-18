{% load static %}/* Barber Aura — service worker.
   Maqsad: ilova o'rnatilishi va internet/server uzilganda tushunarli sahifa ko'rsatish.
   CRM sahifalari (shaxsiy ma'lumot) HECH QACHON keshlanmaydi. */
const CACHE = 'barber-aura-v9';
const OFFLINE_URL = '{% url "pwa_offline" %}';
const STATIC_PREFIX = '{% static "" %}';
const PRECACHE = [
    OFFLINE_URL,
    '{% static "core/style.css" %}?v=20261207r',
    '{% static "core/pwa/pwa.css" %}?v=20261207l',
    '{% static "core/pwa/icon-192.png" %}',
    '{% static "core/pwa/icon-512.png" %}'
];

self.addEventListener('install', function (event) {
    event.waitUntil(
        caches.open(CACHE)
            .then(function (cache) { return cache.addAll(PRECACHE); })
            .then(function () { return self.skipWaiting(); })
    );
});

self.addEventListener('activate', function (event) {
    event.waitUntil(
        caches.keys()
            .then(function (keys) {
                return Promise.all(keys
                    .filter(function (k) { return k.indexOf('barber-aura-') === 0 && k !== CACHE; })
                    .map(function (k) { return caches.delete(k); }));
            })
            .then(function () { return self.clients.claim(); })
    );
});

self.addEventListener('fetch', function (event) {
    var req = event.request;
    if (req.method !== 'GET') return;

    var url = new URL(req.url);
    if (url.origin !== self.location.origin) return;

    // Sahifalar: doim tarmoqdan. Tarmoq/server yo'q bo'lsa — offline sahifa.
    if (req.mode === 'navigate') {
        event.respondWith(
            fetch(req).catch(function () { return caches.match(OFFLINE_URL); })
        );
        return;
    }

    // Statik fayllar (CSS, ikonka): keshdan tez, orqada yangilanadi.
    if (url.pathname.indexOf(STATIC_PREFIX) === 0) {
        event.respondWith(
            caches.open(CACHE).then(function (cache) {
                return cache.match(req).then(function (cached) {
                    var fresh = fetch(req).then(function (res) {
                        if (res && res.ok) cache.put(req, res.clone());
                        return res;
                    }).catch(function () { return cached; });
                    return cached || fresh;
                });
            })
        );
    }
    // Qolgan so'rovlar (media, API) — brauzer odatdagidek yuboradi.
});
