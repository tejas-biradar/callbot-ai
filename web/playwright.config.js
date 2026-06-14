import { defineConfig, devices } from '@playwright/test'

// Live UX validation — assumes the backend (:8000) and Vite dev server (:5173) are
// already running (started separately). Captures full-viewport screenshots per tab.
export default defineConfig({
  testDir: './tests',
  timeout: 200000,
  fullyParallel: false,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: 'http://localhost:5173',
    viewport: { width: 1480, height: 900 },
    headless: !process.env.HEADED,
    // slow the actions down in headed mode so it's easy to watch live
    launchOptions: process.env.HEADED ? { slowMo: 350 } : {},
    screenshot: 'only-on-failure',
    trace: 'off',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
