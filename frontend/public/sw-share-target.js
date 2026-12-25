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
const MAX_SHARE_FILES = 10
const MAX_SHARE_FILE_BYTES = 10 * 1024 * 1024
const MAX_SHARE_TOTAL_BYTES = 20 * 1024 * 1024
const MAX_SHARE_TEXT_CHARS = 120_000

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url)
  if (
    event.request.method !== 'POST' ||
    url.origin !== self.location.origin ||
    url.pathname !== '/share-target'
  ) {
    return
  }

  event.respondWith(
    (async () => {
      try {
        const formData = await event.request.formData()
        const title = String(formData.get('title') ?? '').slice(0, 2000)
        const text = String(formData.get('text') ?? '').slice(0, MAX_SHARE_TEXT_CHARS)
        const sharedUrl = String(formData.get('url') ?? '').slice(0, 2000)

        const rawEntries = [
          ...formData.getAll('files'),
          ...formData.getAll('images'),
          ...formData.getAll('audio'),
        ]
        const files = rawEntries.filter((entry) => entry instanceof File && entry.size > 0)

        if (files.length > MAX_SHARE_FILES) {
          await caches.delete(SHARE_TARGET_CACHE)
          return Response.redirect('/ingest?shared=error', 303)
        }

        let totalBytes = 0
        for (const file of files) {
          if (file.size > MAX_SHARE_FILE_BYTES) {
            await caches.delete(SHARE_TARGET_CACHE)
            return Response.redirect('/ingest?shared=error', 303)
          }
          totalBytes += file.size
          if (totalBytes > MAX_SHARE_TOTAL_BYTES) {
            await caches.delete(SHARE_TARGET_CACHE)
            return Response.redirect('/ingest?shared=error', 303)
          }
        }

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
