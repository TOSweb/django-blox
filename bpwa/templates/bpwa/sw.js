// Rendered by bpwa.views.service_worker -- not a static file. The cache name
// and the precache list below are filled in from Django settings.
//
// Two rules shape everything here:
//
// 1. HTML is never cached. A cached page carries a CSRF token, and a token
//    from three days ago fails the POST with a bare 403 that looks like a
//    permissions bug. Pages go to the network or to the offline page; there
//    is no third option.
// 2. Nothing but GET is intercepted. A write must reach the server or fail
//    loudly. Queuing writes for later is a real feature, and a much bigger
//    one -- it needs idempotency keys and somewhere to show what is pending.

const VERSION = '{{ version }}';
const CACHE = 'bpwa-' + VERSION;

const OFFLINE_URL = '{{ offline_url }}';
const STATIC_PREFIX = '{{ static_prefix }}';

// Never served from cache: the worker would then be updating itself from a
// copy of itself, and the manifest would outlive a colour change.
const NEVER_CACHE = ['{{ sw_url }}', '{{ manifest_url }}'];

const PRECACHE = {{ precache|safe }};

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);

    // addAll is all-or-nothing: one 404 anywhere in the list and the whole
    // install rejects, leaving the site with no worker and no error a user
    // could report. So only the offline page -- the one file whose absence
    // would make the worker pointless -- is allowed to fail the install.
    await cache.addAll([OFFLINE_URL]);

    // Everything else is best effort. A font that 404s costs that font.
    await Promise.allSettled(PRECACHE.map((url) => cache.add(url)));

    // Safe here only because pages are never cached: a tab still running the
    // old HTML asks for the old asset URLs, misses this cache, and falls
    // through to the network. With HTML caching on, this would serve halves
    // of two different deploys to the same page.
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      // Scoped to this app's prefix. Deleting every cache would take out
      // whatever else on the origin is using the Cache API.
      if (key.startsWith('bpwa-') && key !== CACHE) {
        await caches.delete(key);
      }
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', (event) => {
  const request = event.request;

  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (NEVER_CACHE.includes(url.pathname)) return;

  if (request.mode === 'navigate') {
    event.respondWith(pageOrOffline(request));
    return;
  }

  if (url.pathname.startsWith(STATIC_PREFIX)) {
    event.respondWith(cacheFirst(request));
  }

  // Anything else -- fragments, lookups, downloads -- is left to the browser.
  // Not calling respondWith is the way to say "handle this normally"; an
  // empty handler would be a bug that shows up as every htmx swap failing.
});

async function pageOrOffline(request) {
  try {
    return await fetch(request);
  } catch (err) {
    const cached = await caches.match(OFFLINE_URL, { cacheName: CACHE });
    if (cached) return cached;
    return new Response('Offline', {
      status: 503,
      headers: { 'Content-Type': 'text/plain' },
    });
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE);
  const hit = await cache.match(request);
  if (hit) return hit;

  const response = await fetch(request);

  // `basic` excludes opaque cross-origin responses, whose status always reads
  // 0 -- caching one stores a failure that then serves for the life of this
  // version, and the asset is simply missing until the next deploy.
  if (response.ok && response.type === 'basic') {
    cache.put(request, response.clone());
  }
  return response;
}

// -- push -----------------------------------------------------------------

const APP_NAME = '{{ app_name|escapejs }}';
const DEFAULT_ICON = '{{ default_icon }}';
const DEFAULT_BADGE = '{{ default_badge }}';

self.addEventListener('push', (event) => {
  // A notification MUST be shown for every push. The subscription is
  // userVisibleOnly, and a push that shows nothing makes Chrome post its own
  // "This site has been updated in the background" instead -- which looks
  // like a bug in the app and cannot be styled or suppressed.
  event.waitUntil(show(event));
});

async function show(event) {
  let payload = {};
  if (event.data) {
    try {
      payload = event.data.json();
    } catch (err) {
      // A push sent by something other than bpwa, or a truncated body.
      // Showing the raw text beats showing the generic browser message.
      payload = { title: APP_NAME, body: event.data.text() };
    }
  }

  const options = {
    body: payload.body || '',
    icon: payload.icon || DEFAULT_ICON,
    data: { link: payload.link || '/' },
  };
  // Android shrinks the badge to a 24px silhouette in the status bar. Left
  // unset it falls back to the app icon, which comes out as a grey blob.
  if (DEFAULT_BADGE) options.badge = DEFAULT_BADGE;
  // Same tag replaces an unread notification instead of stacking beside it.
  if (payload.tag) options.tag = payload.tag;
  if (payload.requireInteraction) options.requireInteraction = true;

  await self.registration.showNotification(payload.title || APP_NAME, options);
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  event.waitUntil(focusOrOpen(data.link || '/'));
});

// Named for what it does rather than 'open', which reads like window.open
// and is not the same thing -- there is no window here.
async function focusOrOpen(link) {
  const url = new URL(link, self.location.origin).href;
  const windows = await self.clients.matchAll({
    type: 'window',
    // The app's own windows are not controlled by this worker until it has
    // claimed them. Without this they are invisible here and every tap opens
    // a second copy of an app that is already on screen.
    includeUncontrolled: true,
  });

  for (const client of windows) {
    if (client.url === url) return client.focus();
  }
  // Reuse a window that is open on some other page rather than stacking a
  // new one beside it.
  for (const client of windows) {
    if ('navigate' in client) {
      await client.focus();
      return client.navigate(url);
    }
  }
  if (self.clients.openWindow) return self.clients.openWindow(url);
}

self.addEventListener('pushsubscriptionchange', (event) => {
  // The push service rotated this browser's endpoint. Re-subscribe here so
  // the browser keeps a valid one; the page syncs it to the server on its
  // next load, because a worker has no access to a CSRF token and this app
  // does not exempt an authenticated write from CSRF to get one.
  //
  // Until that next load the server holds a dead endpoint. That is
  // self-healing rather than permanent: the first send to it returns 410 and
  // the subscription row is deleted.
  event.waitUntil(
    self.registration.pushManager.subscribe(
      event.oldSubscription ? event.oldSubscription.options : { userVisibleOnly: true }
    ).catch(() => {})
  );
});
