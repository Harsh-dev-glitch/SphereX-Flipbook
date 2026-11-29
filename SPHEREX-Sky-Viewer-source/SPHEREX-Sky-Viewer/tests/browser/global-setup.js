import { execFileSync } from 'node:child_process';

export default async function globalSetup() {
  execFileSync('.venv/bin/python', ['scripts/browser_fixtures.py'], { cwd: process.cwd(), stdio: 'inherit' });
}
