/* NetPack Rider PWA service worker (scope: /pickup-pwa)
 *
 * - Offline app shell: the rider app opens without a network connection.
 * - Web Push: shows new-pickup notifications even when the app is closed
 *   (replaces the APK's 15-second background alarm).
 * - Updates: a new version waits until the rider taps "Reload" in the app.
 */
const SHELL_CACHE = 'netpack-rider-shell-v1'
const ASSET_CACHE = 'netpack-rider-assets-v1'
const SHELL_URL = '/pickup-pwa'
const ICON = '/images/netpack-rider-icon-192.png'
const PRECACHE = [SHELL_URL, '/rider.webmanifest', ICON, '/images/netpack-rider-icon-512.png']
const MAX_ASSET_ENTRIES = 150

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then((cache) => Promise.all(PRECACHE.map((url) => cache.add(url).catch(() => null))))
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keep = new Set([SHELL_CACHE, ASSET_CACHE])
      const names = await caches.keys()
      await Promise.all(names.filter((n) => n.startsWith('netpack-rider-') && !keep.has(n)).map((n) => caches.delete(n)))
      await self.clients.claim()
    })()
  )
})

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') self.skipWaiting()
})

// ─── Fetch: offline shell + cached build assets ───────────────────────────────

async function trimCache(cacheName, max) {
  const cache = await caches.open(cacheName)
  const keys = await cache.keys()
  for (let i = 0; i < keys.length - max; i++) await cache.delete(keys[i])
}

async function networkFirstShell(request) {
  const cache = await caches.open(SHELL_CACHE)
  try {
    const response = await fetch(request)
    const type = response.headers.get('content-type') || ''
    if (response.ok && type.includes('text/html')) cache.put(SHELL_URL, response.clone())
    return response
  } catch (err) {
    const cached = await cache.match(SHELL_URL)
    if (cached) return cached
    throw err
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(ASSET_CACHE)
  const cached = await cache.match(request)
  if (cached) return cached
  const response = await fetch(request)
  if (response.ok) {
    cache.put(request, response.clone()).then(() => trimCache(ASSET_CACHE, MAX_ASSET_ENTRIES))
  }
  return response
}

async function networkFirst(request) {
  const cache = await caches.open(ASSET_CACHE)
  try {
    const response = await fetch(request)
    if (response.ok) cache.put(request, response.clone())
    return response
  } catch (err) {
    const cached = await cache.match(request)
    if (cached) return cached
    throw err
  }
}

self.addEventListener('fetch', (event) => {
  const { request } = event
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return // API on another host, fonts, maps
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/uploads/')) return // always live data

  if (request.mode === 'navigate') {
    event.respondWith(networkFirstShell(request))
  } else if (url.pathname.startsWith('/assets/')) {
    // Vite build output: file names contain a content hash, safe to cache forever
    event.respondWith(cacheFirst(request))
  } else if (url.pathname.startsWith('/images/') || url.pathname === '/rider.webmanifest') {
    event.respondWith(networkFirst(request))
  }
})

// ─── Web Push: new pickup alerts ──────────────────────────────────────────────

self.addEventListener('push', (event) => {
  let data = {}
  try {
    data = event.data ? event.data.json() : {}
  } catch {
    data = { body: event.data ? event.data.text() : '' }
  }

  const title = data.title || '🚨 New Pickup'
  const options = {
    body: data.body || 'A new pickup request is waiting.',
    icon: ICON,
    badge: ICON,
    tag: data.tag || 'netpack-pickup',
    renotify: true,
    requireInteraction: true,
    vibrate: [300, 100, 300, 100, 300],
    timestamp: Date.now(),
    data: { url: data.url || SHELL_URL, pickupId: data.pickupId || null },
  }

  event.waitUntil(
    (async () => {
      await self.registration.showNotification(title, options)
      // Tell an open app to refresh its list right away
      const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      windows.forEach((client) => client.postMessage({ type: 'PUSH_RECEIVED', payload: data }))
    })()
  )
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const target = new URL((event.notification.data && event.notification.data.url) || SHELL_URL, self.location.origin)

  event.waitUntil(
    (async () => {
      const windows = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      for (const client of windows) {
        if (new URL(client.url).pathname.startsWith(SHELL_URL) && 'focus' in client) {
          client.postMessage({ type: 'NOTIFICATION_CLICKED', payload: event.notification.data })
          return client.focus()
        }
      }
      return self.clients.openWindow(target.href)
    })()
  )
})
