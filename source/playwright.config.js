import { defineConfig, devices } from '@playwright/test';
export default defineConfig({
  testDir: './tests/browser', globalSetup: './tests/browser/global-setup.js', timeout: 45000, expect: { timeout: 15000 },
  fullyParallel: false, workers: 1, retries: 0,
  reporter: [['list'], ['json', { outputFile: 'reports/browser-results.json' }]],
  use: { baseURL: 'http://127.0.0.1:8080', viewport: { width: 1440, height: 900 },
    launchOptions: { args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] },
    screenshot: 'only-on-failure', trace: 'retain-on-failure' },
  outputDir: 'reports/browser-artifacts'
});
