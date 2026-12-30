import { fileURLToPath, URL } from 'node:url'

import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig({
  plugins: [
    vue(),
    tailwindcss(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['icons/apple-touch-icon.png'],
      manifest: {
        name: '向上管理 · Akra',
        short_name: '向上管理',
        description:
          '面向职场向上管理与高价值关系维护的私人记忆助手：语音、截图、文字随手录入，自动清洗去重成档，见面前 30 秒看懂忌讳与近况。',
        lang: 'zh-CN',
        start_url: '/',
        scope: '/',
        display: 'standalone',
        theme_color: '#F5F5F7',
        background_color: '#F5F5F7',
        share_target: {
          action: '/share-target',
          method: 'POST',
          enctype: 'multipart/form-data',
          params: {
            title: 'title',
            text: 'text',
            url: 'url',
            files: [
              {
                name: 'files',
                accept: [
                  'image/*',
                  'audio/*',
                  'text/plain',
                  'text/csv',
                  'text/html',
                  'application/json',
                  '.txt',
                  '.json',
                  '.csv',
                  '.html',
                  '.mp3',
                  '.m4a',
                  '.wav',
                  '.ogg',
                  '.webm',
                ],
              },
            ],
          },
        },
        icons: [
          { src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png' },
          { src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png' },
          {
            src: '/icons/icon-maskable-512.png',
            sizes: '512x512',
            type: 'image/png',
            purpose: 'maskable',
          },
        ],
      },
      workbox: {
        // 前端壳预缓存；API 一律走网络，绝不把隐私数据写进 CacheStorage。
        // 引入轻量 Share Target Level 2 拦截脚本，处理 POST /share-target 后立刻由页面清缓存。
        importScripts: ['/sw-share-target.js'],
        navigateFallback: '/index.html',
        navigateFallbackDenylist: [/^\/api\//],
        globPatterns: ['**/*.{js,css,html,png,svg,webmanifest}'],
        runtimeCaching: [
          {
            urlPattern: /\/api\//,
            handler: 'NetworkOnly',
          },
        ],
      },
      devOptions: { enabled: false },
    }),
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    // 验收时要和日常开发并存：e2e 起一份指向新后端的实例，不抢 5173
    port: Number(process.env.VITE_PORT ?? 5173),
    host: true,
    // 手机在外网演示时走临时隧道，Vite 6 默认拦未知 Host（403）。
    // 只放行隧道域名后缀，本地与 e2e 的 127.0.0.1 访问不受影响。
    allowedHosts: ['.loca.lt', '.pinggy-free.link', '.pinggy.net'],
    // 端口被占时直接报错，别自己往上跳。
    // 验收脚本按固定端口写地址，偷偷跳到 5174/5175 会让 e2e 连到旧进程上，查半天。
    strictPort: true,
    proxy: {
      // 开发时把 API 代理到后端，前端代码里永远用同源 /api
      '/api': {
        target: process.env.VITE_API_TARGET ?? 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('@fullcalendar')) return 'vendor-fullcalendar'
          if (id.includes('markdown-it')) return 'vendor-markdown'
          if (id.includes('reka-ui') || id.includes('@floating-ui')) return 'vendor-reka'
          if (id.includes('vue') || id.includes('pinia')) return 'vendor-vue'
        },
      },
    },
  },
})
