/**
 * Keeper PWA Web Share Target Level 2 handler (loaded via workbox.importScripts).
 *
 * Intercepts POST /share-target (multipart/form-data) from mobile OS Share Sheets
 * (images, audio, chat export files, title/text/url), stages the payload briefly
 * into CacheStorage `keeper-share-target-v1`, and 303-redirects to `/ingest?shared=1`.
 * The frontend page deletes the cache immediately upon consumption.
 */

const SHARE_TARGET_CACHE = 'keeper-share-target-v1'
const SHARE_META_KEY = '/__share_meta__'

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url)
  if (event.request.method !== 'POST' || url.pathname !== '/share-target') {
    return
  }

  event.respondWith(
    (async () => {
      try {
        const formData = await event.request.formData()
        const title = String(formData.get('title') ?? '')
        const text = String(formData.get('text') ?? '')
        const sharedUrl = String(formData.get('url') ?? '')

        const rawEntries = [
          ...formData.getAll('files'),
          ...formData.getAll('images'),
          ...formData.getAll('audio'),
        ]
        const files = rawEntries.filter((entry) => entry instanceof File && entry.size > 0)

        await caches.delete(SHARE_TARGET_CACHE)
        const cache = await caches.open(SHARE_TARGET_CACHE)
        const storedFiles = []

        for (let i = 0; i < files.length; i += 1) {
          const file = files[i]
          const cacheKey = `/__share_file__/${i}`
          await cache.put(
            cacheKey,
            new Response(file, {
              headers: {
                'Content-Type': file.type || 'application/octet-stream',
              },
            }),
          )
          storedFiles.push({
            cacheKey,
            name: file.name || `shared-${i}`,
            type: file.type || 'application/octet-stream',
            size: file.size,
          })
        }

        const meta = {
          title,
          text,
          url: sharedUrl,
          files: storedFiles,
          receivedAt: Date.now(),
        }
        await cache.put(
          SHARE_META_KEY,
          new Response(JSON.stringify(meta), {
            headers: { 'Content-Type': 'application/json' },
          }),
        )

        return Response.redirect('/ingest?shared=1', 303)
      } catch {
        return Response.redirect('/ingest?shared=error', 303)
      }
    })(),
  )
})
