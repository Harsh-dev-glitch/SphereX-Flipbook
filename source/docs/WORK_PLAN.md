# Implementation work plan

Approved scope: clone/preserve team repository, project-only installs/downloads, new frontend and API integration, bounded observation caching, tests, preview on port 8080. No GitHub pushes, public deployments, SSH changes, system package installations, or deletion of original files.

## Reference design

Two separate pages, not a single split-screen: homepage with the SPHEREx spacecraft/earth artwork, BARE BRAINERS in locally served JetBrains Mono Bold, Explore the Sky and outlined arrow; Control Room with dark sparse star background, RA/Dec inputs, green search, large Aladin viewport and compact player. Responsive units, viewport meta, fluid grid, touch-friendly and keyboard-accessible controls. Optional tools start collapsed.

## Official brief checked

https://www.spaceappschallenge.org/2026/challenges/planet-x-and-spherex/?tab=details
Retrieved 2026-11-15. Required: public coordinate-driven SPHEREx time-sequence viewer and testing on Barnard's Star, Epsilon Indi B, WISE 0855, RW Aurigae, R Draconis. Optional: easy updates, 102-band visualization/6-detector stacking, quick-look spectra, addition/subtraction, adjustable FOV, Gaia/WISE, coordinate URLs/embed, contamination metadata and reusable astronomy software.

## Repository audit

Upstream commit 83524aab7b0e5f7d3915c0b0e341142701dfd679. All tracked files preserved. Original offline suite: 52 passed, 1 integration test deselected. `backend/data/raw` and `processed` are empty placeholders, not uploaded observations. Astronomy package is a scientific Python library, not a full API. Legacy integration is a minimal unconstrained IRSA query. Reuse validation, pipeline, normalizers, download safety, cache, storage, presets and FITS inspection. Data format (`RES_FORMAT`) filtering must not be confused with VOTable response format.

## Working layers

- Isolated .venv with Astropy, PyVO, FastAPI/Uvicorn, reproject, photutils, Pillow, testing packages.
- Pinned, unmodified Aladin Lite v3.8.2 ES module with embedded WASM and COPYING/COPYING.LESSER retained. Do not suppress its logo/link.
- Same-origin static frontend/API served by FastAPI.
- Configurable DR1 + QR3 search (wide/deep) with retries, archive errors not relabeled as no data.
- Bounded cutouts -> native quality/spectral masks -> common TAN grid -> same-channel, fixed-cut sequence.
- Asynchronous jobs and progress; distinguish no frames, only one epoch, unavailable archive, and partial results.
- Honest optional broadband stacking, same-grid arithmetic, sampled quick-look aperture spectra, real catalogue overlays, share/embed, metadata.
- Offline scientific/API/browser tests plus separately recorded live verification attempts.

## Assets

The chat attachments are not exposed as device files. NASA artwork identified as PIA26531: https://images-assets.nasa.gov/image/PIA26531/PIA26531~orig.jpg (1920x1080). Credit NASA/JPL-Caltech. Artwork is an artist's concept, not an observation. JetBrains Mono WOFF2 files from its official repository with OFL. Visually match reference; original Figma measurements are unavailable.

## Limits to report

IRSA SIA/TAP requests repeatedly returned 502/timeouts in initial checks; a direct documented QR3 cutout answered once, then 503. End-to-end live data validation cannot be claimed until it succeeds. Do not tick a feature merely because a button exists. Tests with synthetic FITS fixtures must remain explicitly identified as tests, not real science.
