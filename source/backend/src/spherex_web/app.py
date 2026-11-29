"""Same-origin web server, bounded scientific jobs and static frontend."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

import requests
from astropy.io.votable import parse_single_table
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from astronomy_backend.presets import load_presets
from astronomy_backend.storage import FileStorage
from .archive import Archive, ArchiveUnavailable
from .science import SequenceBuilder, build_spectrum, PROCESSING_VERSION
from .settings import BACKEND, CACHE_ROOT, CONFIG, FRONTEND, PRESETS_PATH, SearchRequest, channels, parse_coordinates

LOGGER = logging.getLogger(__name__)


def origin_key(value: str):
    """Normalize a concrete HTTP origin, rejecting credentials and URL paths."""
    from urllib.parse import urlsplit
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            return None
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        return parsed.scheme, parsed.hostname.lower(), port
    except ValueError:
        return None


def configured_preview_origins():
    """Exact trusted origins only; never trust an arbitrary forwarded host."""
    values = [v.strip() for v in os.getenv('SPHEREX_ALLOWED_ORIGINS', '').split(',') if v.strip()]
    web_host = os.getenv('WEB_HOST', '').strip()
    port = os.getenv('PORT', '8080')
    if web_host.endswith('.cloudshell.dev') and port.isdecimal():
        values.append(f'https://{port}-{web_host}')
    return {key for value in values if (key := origin_key(value)) is not None}


class ArithmeticRequest(BaseModel):
    first: str = Field(pattern=r"^[a-f0-9]{64}$")
    second: str = Field(pattern=r"^[a-f0-9]{64}$")
    operation: str = Field(pattern=r"^(add|subtract)$")


class JobService:
    def __init__(self, directory: Path):
        self.directory = directory
        self.archive = Archive(directory)
        self.builder = SequenceBuilder(self.archive)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="spherex-job")
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.in_flight = False
        self.storage = FileStorage(directory / "queries", directory / "sequences")

    def prepared_demo(self, request: SearchRequest):
        """Exact scientifically matching, genuine DR1 demo subsets only."""
        if request.refresh:
            return None
        for path in (self.directory / 'demos').glob('*.json'):
            result = json.loads(path.read_text())
            q = result.get('query', {})
            if not result.get('frames') or result.get('status') not in ('ready', 'single_epoch'):
                continue
            if abs(float(q.get('ra', -999)) - float(request.ra)) > 1e-7 or abs(float(q.get('dec', -999)) - float(request.dec)) > 1e-7:
                continue
            scientific = request.scientific_key()
            if any(scientific.get(k) != q.get(k) for k in scientific if k not in ('ra', 'dec', 'max_frames')):
                continue
            if not all((self.directory / 'frames' / f"{f['id']}.fits").is_file() for f in result['frames']):
                continue
            if len(result['frames']) > request.max_frames:
                import numpy as np
                result['frames'] = [result['frames'][int(i)] for i in np.linspace(0, len(result['frames'])-1, request.max_frames, dtype=int)]
            result['cached'] = True
            return result
        return None

    def submit(self, request: SearchRequest, kind="sequence"):
        demo = self.prepared_demo(request) if kind == 'sequence' else None
        if demo is not None:
            return {'job_id': None, 'state': 'done', 'progress': 100, 'result': demo}
        key = hashlib.sha256(json.dumps({"request": request.scientific_key(), "kind": kind, "processing": PROCESSING_VERSION}, sort_keys=True).encode()).hexdigest()
        cached_path = self.directory / "sequences" / f"{key}.json"
        if not request.refresh and cached_path.is_file() and time.time() - cached_path.stat().st_mtime < CONFIG["cache_ttl_seconds"]:
            result = json.loads(cached_path.read_text())
            result["cached"] = True
            return {"job_id": None, "state": "done", "progress": 100, "result": result}
        with self.lock:
            if self.in_flight:
                raise HTTPException(409, "Another observation job is running. Wait for it to finish before starting another.")
            self.in_flight = True
            if len(self.jobs) > 100:
                self.jobs = {key: value for key, value in self.jobs.items() if time.time() - value.get("created", 0) < 3600}
            job_id = uuid.uuid4().hex
            job = {"job_id": job_id, "state": "running", "progress": 1, "message": "Connecting to the SPHEREx archive…", "created": time.time(), "kind": kind}
            self.jobs[job_id] = job
        self.executor.submit(self._work, job_id, request, kind, key)
        return self.jobs[job_id].copy()

    def _work(self, job_id, request, kind, key):
        def progress(percent, message):
            with self.lock:
                self.jobs[job_id].update(progress=percent, message=message)
        try:
            result = build_spectrum(self.archive, request, progress) if kind == "spectrum" else self.builder.build(request, progress)
            result.update(cached=False, retrieved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            if result.get("status") in ("ready", "single_epoch"):
                path = self.directory / "sequences" / f"{key}.json"
                if path.exists():
                    # Refresh writes atomically, only over application-owned
                    # cached manifests, not original repository files.
                    tmp = path.with_suffix(".tmp")
                    tmp.write_text(json.dumps(result, allow_nan=False, indent=2))
                    tmp.replace(path)
                else:
                    self.storage.save_processed_metadata(result, f"{key}.json")
            with self.lock:
                self.jobs[job_id].update(state="done", progress=100, message="Complete", result=result)
        except ArchiveUnavailable as exc:
            if 'cache budget' in str(exc).lower():
                with self.lock:
                    self.jobs[job_id].update(state='error', progress=100, message=str(exc), error=str(exc))
                return
            # A real survey mosaic is useful fallback context, but must never
            # be passed off as a time-separated image sequence.
            try:
                from .aws import cube_context, cube_spectrum
                progress(70, "Image search unavailable; reading genuine SPHEREx AWS mosaic…")
                result = cube_spectrum(request) if kind == "spectrum" else cube_context(request, self.directory / "frames")
                result["retrieved_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                with self.lock:
                    self.jobs[job_id].update(state="done", progress=100, message="SPHEREx mosaic fallback; time comparison unavailable", result=result)
            except Exception as fallback_error:
                LOGGER.warning("AWS context fallback failed: %s", fallback_error)
                with self.lock:
                    self.jobs[job_id].update(state="error", progress=100, message=str(exc), error=str(exc))
        except Exception as exc:
            LOGGER.exception("Scientific job %s failed", job_id)
            with self.lock:
                self.jobs[job_id].update(state="error", progress=100, error="Could not prepare the observations. Check server logs or retry the archive.", message="Observation preparation failed.")
        finally:
            with self.lock:
                self.in_flight = False

    def get(self, job_id):
        with self.lock:
            if job_id not in self.jobs:
                raise HTTPException(404, "Observation job not found; it may have expired after a restart.")
            return self.jobs[job_id].copy()


def catalog_query(kind: str, ra: float, dec: float, radius_deg: float):
    if kind == "gaia":
        endpoint = "https://gea.esac.esa.int/tap-server/tap/sync"
        query = f"SELECT TOP 300 source_id,ra,dec,phot_g_mean_mag,pmra,pmdec,ref_epoch FROM gaiadr3.gaia_source WHERE 1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{ra},{dec},{radius_deg})) ORDER BY phot_g_mean_mag"
        label = "Gaia DR3 · positions at catalog reference epoch"
    elif kind == "wise":
        endpoint = "https://irsa.ipac.caltech.edu/TAP/sync"
        query = f"SELECT TOP 300 designation,ra,dec,w1mpro,w2mpro FROM allwise_p3as_psd WHERE 1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{ra},{dec},{radius_deg})) ORDER BY w1mpro"
        label = "AllWISE · catalog-epoch positions"
    else:
        raise ValueError("Unknown catalog.")
    response = requests.get(endpoint, params={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "votable", "QUERY": query}, timeout=30)
    response.raise_for_status()
    if len(response.content) > 2 * 1024**2:
        raise ValueError("Catalog response exceeds size limit.")
    table = parse_single_table(io.BytesIO(response.content)).to_table()
    rows = []
    for row in table:
        values = {}
        for key in table.colnames:
            value = row[key]
            if hasattr(value, "item"):
                value = value.item()
            if isinstance(value, float) and not __import__("math").isfinite(value):
                value = None
            values[key] = value if isinstance(value, (str, int, float, type(None))) else str(value)
        rows.append(values)
    return {"catalog": kind, "label": label, "sources": rows, "warnings": ["Catalog coordinates are not automatically propagated to SPHEREx dates. High-proper-motion objects may not line up; compare coordinate epochs."]}


def create_app(cache_directory: Path | None = None) -> FastAPI:
    directory = cache_directory or CACHE_ROOT
    jobs = JobService(directory)

    @asynccontextmanager
    async def lifespan(app):
        yield
        jobs.executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="BARE BRAINERS · SPHEREx Sky Viewer", version="1.0.0", lifespan=lifespan)
    app.state.jobs = jobs
    allowed_preview_origins = configured_preview_origins()
    limits = defaultdict(deque)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        if request.method == "POST" and request.url.path.startswith("/api/"):
            origin = request.headers.get("origin")
            # Cloud Shell can rewrite Host to 127.0.0.1 while the browser
            # sends the external HTTPS Origin. Allow that exact configured
            # preview origin, not '*' or untrusted forwarded-header values.
            if origin:
                key = origin_key(origin)
                same_origin = origin_key(f"{request.url.scheme}://{request.headers.get('host', '')}")
                if key is None or (key != same_origin and key not in allowed_preview_origins):
                    LOGGER.warning('Rejected job Origin %r for Host %r', origin, request.headers.get('host'))
                    return JSONResponse({"detail": "Cross-origin job requests are not allowed."}, status_code=403)
            ip = request.client.host if request.client else "unknown"
            now = time.monotonic()
            queue = limits[ip]
            while queue and now-queue[0] > 60:
                queue.popleft()
            if len(queue) >= 12:
                return JSONResponse({"detail": "Too many requests; please wait a minute."}, status_code=429)
            queue.append(now)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # Aladin ships embedded WASM and injects its own scoped CSS.
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob: https:; connect-src 'self' data: blob: https://*.unistra.fr https://*.u-strasbg.fr https://irsa.ipac.caltech.edu https://aladin.cds.unistra.fr; font-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'self' https:"
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok", "engine": "Aladin Lite v3.8.2", "data_source": "NASA/IPAC IRSA SPHEREx", "archive_status": "verified on query, not inferred from server health", "active_job": jobs.in_flight}

    @app.get("/api/config")
    def configuration():
        return {"releases": CONFIG["releases"], "default_release": CONFIG["default_release"], "max_fov_arcmin": 30, "max_frames": 24, "channels": channels(), "cache_budget_mb": CONFIG["max_cache_megabytes"]}

    @app.get("/api/targets")
    def targets():
        presets = load_presets(PRESETS_PATH)
        original = json.loads(PRESETS_PATH.read_text())
        extra = {row["target_id"]: row for row in original["presets"]}
        available = {}
        for path in (directory / 'demos').glob('*.json'):
            try:
                manifest = json.loads(path.read_text())
                if manifest.get('frames'):
                    available[path.stem] = {'query': manifest['query'], 'frames': len(manifest['frames']), 'prepared_at': manifest.get('retrieved_at')}
            except (ValueError, KeyError):
                continue
        return {"targets": [{**asdict(value), "fov_arcmin": value.radius * 2, "preset_epoch": extra[key].get("preset_epoch"), "reference_ra": extra[key].get("reference_ra"), "reference_dec": extra[key].get("reference_dec"), 'prepared_demo': available.get(key)} for key, value in presets.items()], "note": original["note"]}

    @app.post("/api/sequences")
    def sequence(request: SearchRequest):
        return jobs.submit(request)

    @app.post("/api/spectra")
    def spectrum(request: SearchRequest):
        return jobs.submit(request, "spectrum")

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return jobs.get(job_id)

    @app.get("/api/frames/{frame_id}.fits")
    def frame(frame_id: str):
        if not re.fullmatch(r"[a-f0-9]{64}", frame_id):
            raise HTTPException(404, "Frame not found.")
        path = directory / "frames" / f"{frame_id}.fits"
        if not path.is_file():
            raise HTTPException(404, "Frame unavailable; reload this sequence.")
        return FileResponse(path, media_type="application/fits", headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/api/arithmetic")
    def arithmetic(request: ArithmeticRequest):
        try:
            return jobs.builder.arithmetic(request.first, request.second, request.operation)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Frame no longer available; reload the sequence.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/catalogs/{kind}")
    def catalog(kind: str, ra: float, dec: float, fov_arcmin: float = 6):
        if kind not in ("gaia", "wise") or not 1 <= fov_arcmin <= 30:
            raise HTTPException(422, "Invalid catalog or field of view.")
        try:
            ra, dec = parse_coordinates(ra, dec)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            return catalog_query(kind, ra, dec, fov_arcmin / 60 / 2)
        except Exception as exc:
            LOGGER.warning("Catalog %s failed: %s", kind, exc)
            raise HTTPException(502, "The catalog archive is unavailable. No catalog positions were fabricated.") from exc

    @app.get("/api/query")
    def legacy_query(ra: float = 269.45208, dec: float = 4.69339, radius: float = .01):
        # Preserve the team's integration URL with explicit SPHEREx filtering.
        try:
            request = SearchRequest(ra=ra, dec=dec, fov_arcmin=max(1, min(30, radius * 120)))
            observations, warnings = jobs.archive.search(request)
            return {"status": "success", "count": len(observations), "data": [{"access_url": row.access_url, "date": str(row.observation_time.isot), "target_ra": ra, "target_dec": dec} for row in observations], "warnings": warnings}
        except Exception as exc:
            raise HTTPException(502, "SPHEREx metadata could not be retrieved.") from exc

    app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")

    @app.get("/")
    def home():
        return FileResponse(FRONTEND / "index.html")

    @app.get("/explore")
    @app.get("/explore/")
    def explore():
        return FileResponse(FRONTEND / "explore.html")

    @app.get("/methodology")
    def methodology():
        return FileResponse(FRONTEND / "methodology.html")

    return app


app = create_app()
