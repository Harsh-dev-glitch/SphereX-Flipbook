# Final verified preview status

This is a verified Cloud Shell demo, NOT an assertion that public deployment or every possible archive query has passed.

## Passing checks
- Backend regression: **88 passed**, 1 live integration test deselected.
- JavaScript unit tests: **16 passed**; syntax checks pass.
- Full browser suite: **19 passed**, no skipped, unexpected, or flaky results. Includes actual Aladin Lite v3.8.2 rendering/stepping for all five required targets, responsive layouts, accessibility checks, homepage flip, origin handling, beginner guide, and explicit FOV limits.
- Addition/subtraction: real FITS arithmetic numerically checked through the running API and rendered through Aladin. Return-to-playback checked.
- Sky-grid toggle, view-link channel preservation, embed-code generation, spectrum plot/CSV download checked in Chromium. Spectrum UI used previously verified genuine AWS measurements; its request was intercepted for this UI check, not claimed as a new live spectrum endpoint test.
- Genuine AWS mosaic quick-look spectrum: 50 available measurements verified directly. This combines dates, is not publication-grade, and does not invent missing channels.
- Detector stacking: local numerical/metadata tests pass; no full live demo claim.
- Final git diff whitespace check passes.

## Required genuine SPHEREx demo data
All rows below rendered and stepped in the actual browser. Date metadata comes from native SPHEREx FITS. Channel edges and bad pixels remain masked.

| Target | Real frames | Camera / channel | Fixed sky area |
|---|---:|---|---|
| barnard | 2 | D2 / C15 | 6 arcmin |
| epsilon-indi-b | 4 | D2 / C9 | 6 arcmin |
| r-dra | 4 | D2 / C9 | 6 arcmin |
| rw-aur | 2 | D2 / C9 | 6 arcmin |
| wise-0855 | 4 | D6 / C9 | 10 arcmin |

## Fixes and beginner UI
- Cloud Shell's exact HTTPS preview origin is allowed even when the proxy rewrites Host; unrelated website origins remain rejected.
- Exact team-supplied homepage artwork is used and horizontally flipped; wordmark/text are not flipped.
- "How to use" guide, plain-language labels, question-mark SVG, and image-coverage explanation added.
- Display is resampled more smoothly, without inpainting. Invalid native support remains blank. This is not increased telescope resolution.
- Barnard's demo now chooses a better-covered same channel: about 96–98% usable pixels.
- Native AWS crops omit unused PSF tables. Actual storage is checked instead of reserving 32 MB per tiny crop.
- Wide-field preview samples at most four eligible native observations. A live 30 arcmin test returned one usable real epoch (partial coverage), correctly disabling playback. Above 30 arcmin is not supported.

## Explicitly skipped / incomplete
- Optional Gaia/AllWISE overlays skipped by user approval after repeated archive failures. Hidden/disabled in the submission UI. **WISE 0855 remains a required demo and is included.**
- Arbitrary RA/Dec supported, but temporal coverage, detector/channel, masked data, archive outages, and the 512 MB cache limit may prevent results. Not every coordinate is guaranteed a video.
- Three non-preset locations have verified DR1 metadata: (337.8783221, -5.1891588), (127.69444, -39.17760), (83.82208, -5.39111). Metadata verification is NOT a guarantee of same-channel playback.
- Cloud Shell preview requires the owner's Google authentication and a running session. **Permanent public hosting is not done.**
- The current Python server uses process-local background jobs and disk cache. Deploying frontend files alone will NOT provide its science APIs. Permanent hosting needs the Python backend supported/adapted and tested.
- No GitHub push/commit or public deployment has been performed.

## Evidence
`reports/browser-results.json`, `reports/demo-preparation.json`, `reports/cloudshell-proxy-verification.json`, `reports/final-arithmetic-checks.json`, `reports/final-optional-browser.json`, `reports/wide-verification-result.json`, `reports/custom-coordinate-checks.json`, `reports/real-aws-spectrum.json`.

## References
- Challenge: https://www.spaceappschallenge.org/2026/challenges/planet-x-and-spherex/?tab=details
- IRSA API: https://caltech-ipac.github.io/spherex-archive-documentation/spherex-data-access/
- AWS: https://irsa.ipac.caltech.edu/cloud_access/#spherex

Checked on 2026-11-15T18:13:15Z
