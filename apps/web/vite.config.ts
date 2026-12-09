import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// In development the app calls the API on its own origin (/api/...) and this
// proxy forwards it to the backend. The browser therefore never makes a
// cross-origin request: no CORS preflight, and the refresh cookie stays
// same-site, whether the app was opened at http://localhost:5173 or
// http://127.0.0.1:5173. The Origin header is passed through unchanged, so the
// API's cookie-mode CSRF check still sees (and verifies) the real page origin.
const devApiTarget = process.env.VITE_DEV_API_PROXY_TARGET || 'http://127.0.0.1:8000'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/api': { target: devApiTarget, changeOrigin: false },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
  },
})
