import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const backend = 'http://127.0.0.1:8788'

export default defineConfig({
  plugins: [react()],
  // Separate files only: the page's security policy does not allow inline assets.
  build: { assetsInlineLimit: 0 },
  // The Host header is kept, so the backend's same-origin check still passes.
  server: { host: '127.0.0.1', proxy: { '/api': { target: backend, changeOrigin: false }, '/ws': { target: backend, ws: true } } },
})
