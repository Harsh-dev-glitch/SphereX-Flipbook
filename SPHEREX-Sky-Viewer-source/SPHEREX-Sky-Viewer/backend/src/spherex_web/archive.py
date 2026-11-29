"""Bounded archive access, using the team's normalized metadata pipeline."""
from __future__ import annotations

import hashlib
import io
import logging
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse, urlunparse

import numpy as np
import pyvo
import requests
from astropy.io.votable import parse_single_table
from astropy.time import Time

from astronomy_backend.cache import FileCache
from astronomy_backend.exceptions import IRSAError
from astronomy_backend.irsa import IRSAClient, create_query
from astronomy_backend.models import ImageProduct, Observation
from astronomy_backend.pipeline import AstronomyPipeline
from astronomy_backend.processing import normalize_observation
from astronomy_backend.products import ProductDownloader
from astronomy_backend.pyvo_client import TimeoutSession

from .settings import CONFIG, SearchRequest

LOGGER = logging.getLogger(__name__)


class ArchiveUnavailable(RuntimeError):
    pass


def allowed_spherex_url(url: str) -> str:
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname != "irsa.ipac.caltech.edu"
            or parsed.port not in (None, 443) or parsed.username or parsed.password
            or not parsed.path.startswith("/ibe/data/spherex/")
            or not parsed.path.lower().endswith((".fits", ".fits.gz"))
            or "/../" in parsed.path or "%" in parsed.path):
        raise ValueError("Only archive-issued IRSA SPHEREx FITS URLs are permitted.")
    return urlunparse(parsed._replace(query="", fragment=""))


def cutout_url(url: str, request: SearchRequest) -> str:
    base = allowed_spherex_url(url)
    # Request a generous native crop before reprojection, including rotated
    # corners of the fixed output grid. The UI exposes the output FOV.
    query = urlencode({"center": f"{request.ra},{request.dec}d", "size": round(request.fov_arcmin / 60 * 1.5, 8)})
    return base + "?" + query


def detector_of(observation: Observation) -> int | None:
    metadata = observation.original_metadata
    for key in ("detector", "DETECTOR"):
        try:
            value = int(metadata.get(key))
            if 1 <= value <= 6:
                return value
        except (TypeError, ValueError):
            pass
    text = " ".join(str(metadata.get(key, "")) for key in ("energy_bandpassname", "bandpass", "instrument_name", "obs_id")) + " " + (observation.access_url or "")
    match = re.search(r"(?:SPHEREx-D|2D|DETECTOR[ _-]?)([1-6])", text, re.I)
    if not match:
        match = re.search(r"/([1-6])/[^/]+\.fits", text, re.I)
    return int(match.group(1)) if match else None


class Archive:
    def __init__(self, directory: Path):
        self.directory = directory
        self.metadata_cache = FileCache(directory / "metadata", ttl_seconds=CONFIG["cache_ttl_seconds"])
        self.client = IRSAClient(timeout_seconds=CONFIG["request_timeout_seconds"])
        self.pipeline = AstronomyPipeline(self.client, cache=self.metadata_cache)
        self._download_lock = threading.Lock()
        self.max_cache_bytes = CONFIG["max_cache_megabytes"] * 1024**2

    def search(self, request: SearchRequest, progress=lambda *args: None, all_detectors=False):
        result: list[Observation] = []
        errors: list[str] = []
        successful = 0
        truncated = False
        for index, collection in enumerate(request.collections):
            progress(4 + index * 8, f"Searching {collection.replace('spherex_', '').upper()} observations…")
            query = create_query(float(request.ra), float(request.dec), 1 / 3600, collection=collection)
            # Search for images actually containing the center; crop size is
            # applied later. No cube collections enter the time player.
            if request.refresh:
                from astronomy_backend.cache import query_cache_key
                self.metadata_cache.invalidate(query_cache_key(query) + f"-{CONFIG['max_records_per_collection']}")
            pipeline_result = self.pipeline.run(query, max_records=CONFIG["max_records_per_collection"])
            if pipeline_result.status == "query_failed":
                # A brief retry for transient upstream service failures.
                time.sleep(1)
                pipeline_result = self.pipeline.run(query, max_records=CONFIG["max_records_per_collection"])
            if pipeline_result.status == "query_failed":
                errors.append(f"{collection}: archive search unavailable")
                LOGGER.warning("%s", pipeline_result.errors)
            else:
                successful += 1
                result.extend(pipeline_result.observations)
                truncated |= len(pipeline_result.observations) >= CONFIG["max_records_per_collection"]
        if successful == 0:
            # IRSA's officially demonstrated TAP joins give fresh spectral
            # image metadata without the SIA ingestion delay.
            try:
                result = self._tap_search(request, all_detectors=all_detectors)
                successful = 1
                errors = ["SIA service unavailable; metadata retrieved using IRSA TAP."]
            except Exception as exc:
                LOGGER.warning("TAP fallback: %s", exc)
                raise ArchiveUnavailable("IRSA image search is unavailable or timed out. Retry later; no observations were fabricated.") from exc
        unique = {}
        for row in result:
            if not row.access_url or row.observation_time is None:
                continue
            try:
                allowed_spherex_url(row.access_url)
            except ValueError:
                continue
            if not all_detectors and detector_of(row) not in (None, request.detector):
                continue
            unique[row.access_url] = row
        observations = sorted(unique.values(), key=lambda obs: float(obs.observation_time.mjd))
        if truncated:
            errors.append("Archive record limit reached; this search may not include every exposure.")
        return observations, errors

    def _tap_search(self, request: SearchRequest, all_detectors=False):
        release_names = [name.replace("spherex_", "").replace("_deep", "") for name in request.collections]
        clause = " OR ".join(f"a.uri LIKE '%/spherex/{name}/%'" for name in sorted(set(release_names)))
        detector_clause = "" if all_detectors else f"AND p.energy_bandpassname = 'SPHEREx-D{request.detector}'"
        sql = f"""SELECT TOP {CONFIG['max_records_per_collection']}
            'https://irsa.ipac.caltech.edu/' || a.uri AS access_url,
            p.time_bounds_lower AS t_min, p.energy_bandpassname
            FROM spherex.artifact a JOIN spherex.plane p ON a.planeid = p.planeid
            WHERE 1 = CONTAINS(POINT('ICRS', {float(request.ra)}, {float(request.dec)}), p.poly)
            {detector_clause} AND ({clause}) ORDER BY p.time_bounds_lower"""
        # Coordinates, detector and releases are validated, not user SQL.
        response = requests.get("https://irsa.ipac.caltech.edu/TAP/sync", params={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "votable", "QUERY": sql}, timeout=CONFIG["request_timeout_seconds"])
        response.raise_for_status()
        if len(response.content) > 8 * 1024**2:
            raise ArchiveUnavailable("Archive metadata response is too large.")
        table = parse_single_table(io.BytesIO(response.content)).to_table()
        rows = []
        for r in table:
            row = {key: r[key] for key in table.colnames}
            row["access_format"] = "image/fits"
            row["obs_id"] = Path(urlparse(str(row["access_url"])).path).stem
            rows.append(normalize_observation(row))
        return rows

    def matching_channel(self, rows, request, progress=lambda *args: None):
        """For large views, inspect wavelengths before spending crop storage."""
        from concurrent.futures import ThreadPoolExecutor
        from .aws import probe_product
        from .settings import selected_channel
        c = selected_channel(request.detector, request.channel)
        def check(observation):
            try:
                p = probe_product(observation.access_url, request)
                return observation if p['minimum_um'] < c['selection_high_um'] and p['maximum_um'] >= c['selection_low_um'] else None
            except Exception:
                # A failed optimization must not hide valid archive products.
                return observation
        progress(22, 'Checking infrared coverage before downloading large sky areas…')
        with ThreadPoolExecutor(max_workers=4) as executor:
            return [r for r in executor.map(check, rows) if r is not None]

    def download(self, observation: Observation, request: SearchRequest) -> Path:
        url = cutout_url(observation.access_url, request)
        key = hashlib.sha256(url.encode()).hexdigest()
        destination = self.directory / "cutouts"
        path = destination / f"{key}.fits"
        # Serialize the budget check and downloads. Only one scientific job
        # is active in this lightweight Cloud Shell preview.
        with self._download_lock:
            if path.is_file():
                return path
            import tempfile
            # Native IMAGE/FLAGS/VARIANCE/ZODI crops omit multi-megabyte PSF
            # tables this viewer does not use. Previously every new image
            # reserved 32 MB even for a tiny crop, causing false capacity
            # failures as the cache approached its limit.
            current = sum(p.stat().st_size for p in self.directory.rglob("*") if p.is_file()) if self.directory.exists() else 0
            reserve = int((request.fov_arcmin * 60 * 1.5 / 6.0 + 4)**2 * 16 + 65536)
            if current + reserve > self.max_cache_bytes:
                raise ArchiveUnavailable("The preview cache budget is full. Saved examples still work. A smaller sky area uses less storage; generated cache must be explicitly cleared or its budget approved before more downloads.")
            destination.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='native-crop-', dir=destination) as temporary:
                staged = Path(temporary) / 'image.fits'
                try:
                    from .aws import aws_cutout
                    aws_cutout(observation.access_url, request, staged)
                except Exception as aws_error:
                    LOGGER.warning("Native AWS crop failed, trying IRSA: %s", aws_error)
                    if staged.exists():
                        raise ArchiveUnavailable("A native crop was interrupted. Retry this sky patch.") from aws_error
                    session = requests.Session()
                    session.max_redirects = 0
                    downloader = ProductDownloader(Path(temporary), timeout_seconds=CONFIG["request_timeout_seconds"], session=session, max_download_bytes=min(CONFIG["max_cutout_megabytes"] * 1024**2, self.max_cache_bytes-current))
                    try:
                        downloader.download(ImageProduct(observation.observation_id, url, "image/fits"), filename=staged.name)
                    except Exception as exc:
                        raise ArchiveUnavailable("A SPHEREx image crop could not be downloaded from IRSA or its AWS mirror. Try a saved example or a smaller sky area.") from exc
                    finally:
                        session.close()
                # Only final files count against storage; staging is bounded
                # and is removed automatically if the request cannot commit.
                final_usage = sum(p.stat().st_size for p in self.directory.rglob("*") if p.is_file() and p != staged)
                if final_usage + staged.stat().st_size > self.max_cache_bytes:
                    raise ArchiveUnavailable("The preview cache budget is full; no additional observation was stored.")
                staged.replace(path)
            return path


def representative_observations(rows: list[Observation], limit: int, all_detectors=False) -> list[Observation]:
    """Spread a bounded preview over time and, for spectra, detectors."""
    if len(rows) <= limit:
        return rows
    if all_detectors:
        buckets = [[row for row in rows if detector_of(row) == detector] for detector in range(1, 7)]
        picked = []
        per_detector = max(1, limit // 6)
        for bucket in buckets:
            if bucket:
                indices = np.linspace(0, len(bucket)-1, min(len(bucket), per_detector), dtype=int)
                picked.extend(bucket[int(index)] for index in indices)
        return sorted(picked, key=lambda row: float(row.observation_time.mjd))
    indices = np.linspace(0, len(rows)-1, limit, dtype=int)
    return [rows[int(index)] for index in indices]
