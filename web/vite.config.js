import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// The UI is same-origin in dev: requests to the API paths below are proxied to the
// FastAPI service (callbot.apps.api) on :8000. SSE (/calls/{id}/turn/stream) streams
// straight through http-proxy untouched. No CORS, no backend changes.
const API = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/health': API,
      '/reps': API,
      '/calls': API,
      '/trace': API,
    },
  },
  // Vitest config — pure helpers run in a node env (no DOM needed).
  test: {
    environment: 'node',
    include: ['src/**/*.test.{js,jsx}'],
  },
})
