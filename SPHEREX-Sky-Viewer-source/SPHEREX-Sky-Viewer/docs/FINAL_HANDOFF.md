# Submission handoff

Read CHALLENGE_CHECKLIST.md for the factual verification boundary.

## Start locally / Cloud Shell
```sh
cd /home/h7671397/SPHEREX-Sky-Viewer
bash scripts/run.sh
```
Use Cloud Shell Web Preview on port 8080. Keep the environment running; it is not unauthenticated public hosting.

## Demonstrate
1. Homepage arrow opens the viewer.
2. Choose a sky example, then press the green magnifying glass.
3. Play / step / date slider. Camera/channel settings for the real demo are populated automatically.
4. "How to use" explains the controls to beginners.
5. More tools: sky area, infrared colour, comparison pictures, chart, links, and quality notes.

## Repeat tests
```sh
.venv/bin/python -m pytest backend/tests -m 'not integration' -q
npm run check
npm run test:unit
SPHEREX_VERIFY_DEMOS=1 npm run test:browser
```
The opt-in genuine demo tests need downloaded real data. Synthetic fixture generation is repeat-safe and remains test-only.

## Public deployment caution
The repo contains frontend + persistent FastAPI backend. Its background ThreadPoolExecutor jobs, file-backed manifests, and NumPy/FITS processing cannot be assumed to work just by uploading the frontend. No permanent deployment is complete. Decide the backend architecture and authorize the Vercel project/account before deploying; never share passwords in chat.
