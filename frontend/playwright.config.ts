import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  testMatch: 'layout.spec.ts',
  workers: 2,
  timeout: 90000,
  use: { baseURL: 'http://127.0.0.1:5199', channel: process.env.RELAY_BROWSER_CHANNEL || 'chrome',
    reducedMotion: 'reduce', timezoneId: 'Asia/Tashkent' },
  webServer: { command: '../.venv/bin/python ../tools/demo_panel.py', url: 'http://127.0.0.1:5199',
    reuseExistingServer: true },
});
