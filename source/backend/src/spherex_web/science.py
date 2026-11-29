"""Scientific cutouts, fixed-sky reprojection and honest comparison products."""
from __future__ import annotations

import hashlib
import json
import math
import warnings
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import astropy.units as u
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from photutils.aperture import CircularAperture, CircularAnnulus, aperture_photometry
from reproject import reproject_interp

from astronomy_backend.fits_handler import read_fits_metadata
from astronomy_backend.models import Observation

from .archive import Archive, detector_of, representative_observations
from .settings import CONFIG, SearchRequest, selected_channel, channels

PROCESSING_VERSION = 'masked-reprojection-2x-v2'
BAD_FLAGS = {"TRANSIENT", "OVERFLOW", "SUR_ERROR", "NONFUNC", "DICHROIC", "MISSING_DATA", "HOT", "COLD", "NONLINEAR", "PERSIST", "OUTLIER", "CROSSTALK", "GHOST", "GHOST_FPA", "GHOST_EXT", "STREAK", "BLOOM", "SNOWBALL", "HALO", "SATURATED", "SATURATION", "BAD"}


def finite_number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def output_grid(request: SearchRequest) -> tuple[WCS, tuple[int, int], float]:
    # Finer display sampling is NOT additional telescope resolution.
    n = max(64, min(768, int(math.ceil(request.fov_arcmin * 60 / 3.1))))
    scale = request.fov_arcmin / 60 / n
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crval = [float(request.ra), float(request.dec)]
    wcs.wcs.crpix = [(n + 1) / 2, (n + 1) / 2]
    wcs.wcs.cdelt = [-scale, scale]
    wcs.wcs.cunit = ["deg", "deg"]
    wcs.wcs.radesys = "ICRS"
    return wcs, (n, n), scale * 3600


def bad_pixel_mask(flags: np.ndarray, header: fits.Header):
    bitmap = np.asarray(flags, dtype=np.uint32)
    bad = np.zeros(bitmap.shape, dtype=bool)
    definitions = []
    for key in header:
        if not key.startswith("MSKN"):
            continue
        try:
            bit = int(key[4:])
        except ValueError:
            continue
        if not 0 <= bit < 32:
            continue
        name = str(header[key]).strip()
        flagged = (bitmap & np.uint32(1 << bit)) != 0
        rejected = name.upper() in BAD_FLAGS
        if rejected:
            bad |= flagged
        definitions.append({"bit": bit, "name": name, "description": str(header.get(f"MSKD{bit:04d}", "")), "pixels": int(np.count_nonzero(flagged)), "masked": rejected})
    return bad, definitions


@dataclass
class NativeFrame:
    data: np.ndarray
    variance: np.ndarray
    wavelength: np.ndarray | None
    wcs: WCS
    metadata: dict


def read_native(path: Path, observation: Observation, request: SearchRequest) -> NativeFrame:
    # Reuse the team's validator and header-inspection facility.
    inspected = read_fits_metadata(path)
    with fits.open(path, memmap=False) as hdul:
        hdu = hdul["IMAGE"] if "IMAGE" in hdul else hdul[inspected.image_hdu_indices[0]]
        if hdu.data is None or hdu.data.ndim != 2 or hdu.data.size > 2_000_000:
            raise ValueError("Expected a bounded two-dimensional SPHEREx image cutout.")
        data = np.asarray(hdu.data, dtype=np.float64).copy()
        native_wcs = WCS(hdu.header, fobj=hdul).celestial
        if not native_wcs.has_celestial:
            raise ValueError("The cutout has no valid celestial WCS.")
        detector = int(hdu.header.get("DETECTOR", detector_of(observation) or request.detector))
        if detector != request.detector and request.mode != "spectrum":
            raise ValueError("Cutout detector does not match the requested detector.")
        valid = np.isfinite(data)
        warning_messages = []
        definitions = []
        bad = np.zeros(data.shape, dtype=bool)
        flagged_percent = None
        if "FLAGS" in hdul and hdul["FLAGS"].data.shape == data.shape:
            flags = hdul["FLAGS"].data
            bad, definitions = bad_pixel_mask(flags, hdul["FLAGS"].header)
            flagged_percent = round(float(np.count_nonzero(flags) / flags.size * 100), 2)
            if request.mask_bad:
                valid &= ~bad
            if not definitions:
                warning_messages.append("Quality bitmap present, but flag definitions are unavailable.")
        else:
            warning_messages.append("No matching quality bitmap; pixel contamination cannot be checked.")
        if not request.mask_bad:
            warning_messages.append("Bad-pixel masking is OFF; artifacts may mimic changes.")
        variance = np.full(data.shape, np.nan)
        if "VARIANCE" in hdul and hdul["VARIANCE"].data.shape == data.shape:
            variance = np.asarray(hdul["VARIANCE"].data, dtype=float).copy()
            valid &= (~np.isfinite(variance) | (variance >= 0))
        if request.subtract_zodi:
            if "ZODI" in hdul and hdul["ZODI"].data.shape == data.shape:
                data -= np.asarray(hdul["ZODI"].data, dtype=float)
            else:
                warning_messages.append("Zodiacal model unavailable; no model subtraction applied.")
        wavelength = None
        center_wave = None
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                spectral_wcs = WCS(hdu.header, fobj=hdul, key="W")
                spectral_wcs.sip = None
                yy, xx = np.indices(data.shape)
                values = spectral_wcs.all_pix2world(xx, yy, 0)
                unit = u.Unit(str(spectral_wcs.wcs.cunit[0]) or "um")
                wavelength = (np.asarray(values[0]) * unit).to_value(u.um)
                x, y = native_wcs.world_to_pixel(request.coordinates)
                central = spectral_wcs.all_pix2world([[float(x), float(y)]], 0)[0, 0]
                center_wave = finite_number((central * unit).to_value(u.um))
        except Exception:
            if "WAVELENGTH" in hdul and hdul["WAVELENGTH"].data.shape == data.shape:
                wavelength = np.asarray(hdul["WAVELENGTH"].data, dtype=float)
                center_wave = finite_number(np.nanmedian(wavelength))
            elif hdu.header.get("WAVEUM") is not None:
                center_wave = finite_number(hdu.header.get("WAVEUM"))
                if center_wave is not None:
                    wavelength = np.full(data.shape, center_wave)
            else:
                warning_messages.append("Per-pixel spectral WCS is unavailable.")
        bad_percent = round(float(np.count_nonzero(bad) / bad.size * 100), 2)
        data[~valid] = np.nan
        variance[~valid] = np.nan
        timestamp = hdu.header.get("DATE-AVG") or hdu.header.get("DATE-OBS")
        observation_time = Time(timestamp, scale="utc") if timestamp else observation.observation_time
        if observation_time is None:
            raise ValueError("No genuine observation date is recorded.")
        header_metadata = {key: hdu.header.get(key) for key in ("OBSID", "DETECTOR", "DATE-OBS", "DATE-AVG", "EXPTIME", "BUNIT", "PSF_FWHM", "SPS_FLAGS") if key in hdu.header}
        metadata = {
            "observation_id": str(hdu.header.get("OBSID", observation.observation_id or path.stem)),
            "date": str(observation_time.isot) + "Z", "mjd": float(observation_time.mjd),
            "detector": detector, "wavelength_um": center_wave,
            "unit": str(hdu.header.get("BUNIT", "MJy / sr")),
            "version": str(hdul[0].header.get("VERSION", "unknown")),
            "bad_pixel_percent": bad_percent, "any_flag_percent": flagged_percent,
            "flags": definitions, "warnings": warning_messages,
            "source_url": observation.access_url,
            "header": header_metadata,
            "zodi_subtracted": request.subtract_zodi and "ZODI" in hdul,
            "mask_bad": request.mask_bad,
        }
        return NativeFrame(data, variance, wavelength, native_wcs, metadata)


def align_native(native: NativeFrame, request: SearchRequest, spectral_selection=True):
    wcs, shape, scale = output_grid(request)
    data = native.data.copy()
    variance = native.variance.copy()
    if spectral_selection:
        if native.wavelength is None:
            raise ValueError("Cannot build a same-channel sequence without wavelength metadata.")
        channel = selected_channel(request.detector, request.channel)
        mask = ((native.wavelength >= channel["selection_low_um"]) & (native.wavelength < channel["selection_high_um"]))
        data[~mask] = np.nan
        variance[~mask] = np.nan
    if not np.any(np.isfinite(data)):
        return None
    # NaN-contaminated bilinear interpolation used to expand each rejected
    # native pixel into several blank output pixels. Resample measured values
    # and their weights separately; still reject pixels whose nearest native
    # support is invalid. This is interpolation, never inpainting.
    valid = np.isfinite(data)
    numerator, footprint = reproject_interp((np.where(valid, data, 0.0), native.wcs), wcs, shape_out=shape, order="bilinear")
    weight, _ = reproject_interp((valid.astype(float), native.wcs), wcs, shape_out=shape, order="bilinear")
    nearest_valid, _ = reproject_interp((valid.astype(float), native.wcs), wcs, shape_out=shape, order="nearest-neighbor")
    usable = (footprint > 0) & (nearest_valid > .5) & (weight > .5)
    aligned = np.divide(numerator, weight, out=np.full(shape, np.nan), where=usable)
    variance_aligned, _ = reproject_interp((variance, native.wcs), wcs, shape_out=shape, order="nearest-neighbor")
    variance_aligned[~usable] = np.nan
    coverage = float(np.count_nonzero(np.isfinite(aligned)) / aligned.size)
    if coverage < 0.02:
        return None
    return np.asarray(aligned, dtype=np.float32), np.asarray(variance_aligned, dtype=np.float32), coverage, wcs, scale


def fixed_cuts(arrays: list[np.ndarray]) -> tuple[float, float]:
    values = np.concatenate([data[np.isfinite(data)][::max(1, data.size // 10000)] for data in arrays])
    if not values.size:
        return 0.0, 1.0
    low, high = np.percentile(values, [2, 99.7])
    if high <= low:
        high = low + max(abs(float(low)) * .05, 1.0)
    return float(low), float(high)


def write_frame(directory: Path, frame_id: str, data: np.ndarray, variance: np.ndarray, wcs: WCS, metadata: dict):
    directory.mkdir(parents=True, exist_ok=True)
    header = wcs.to_header()
    header["BUNIT"] = metadata.get("unit", "MJy / sr")
    header["DATE-OBS"] = metadata["date"].rstrip("Z")
    header["ORIGIN"] = "BARE BRAINERS / SPHEREx Sky Viewer"
    header["HISTORY"] = "Fixed ICRS TAN reprojection; visualization, not precision photometry."
    if metadata.get("wavelength_um") is not None:
        header["WAVEUM"] = metadata["wavelength_um"]
    # Only one image HDU in browser FITS files; additional MEF HDUs must not
    # accidentally overlay FLAGS or VARIANCE over the science image.
    fits.PrimaryHDU(data=data, header=header).writeto(directory / f"{frame_id}.fits", overwrite=False)
    np.savez_compressed(directory / f"{frame_id}.npz", data=data, variance=variance)
    (directory / f"{frame_id}.json").write_text(json.dumps(metadata, allow_nan=False, indent=2), encoding="utf-8")


class SequenceBuilder:
    def __init__(self, archive: Archive):
        self.archive = archive
        self.directory = archive.directory / "frames"

    def build(self, request: SearchRequest, progress=lambda *args: None):
        rows, messages = self.archive.search(request, progress)
        limit = min(CONFIG["max_products"], 4) if request.fov_arcmin >= 20 else CONFIG["max_products"]
        eligible = rows
        if request.fov_arcmin >= 20 and request.mode == "channel" and hasattr(self.archive, "matching_channel"):
            eligible = self.archive.matching_channel(rows, request, progress)
        candidates = representative_observations(eligible, limit)
        if len(rows) > len(candidates):
            messages.append(f"Bounded preview: sampled {len(candidates)} of {len(rows)} spectral images across time. Increase the server budget for fuller coverage.")
        prepared = []
        failures = []
        capacity_error = None
        for index, observation in enumerate(candidates):
            progress(25 + int(60 * index / max(1, len(candidates))), f"Preparing observation {index+1}/{len(candidates)}…")
            try:
                native = read_native(self.archive.download(observation, request), observation, request)
                result = align_native(native, request, spectral_selection=request.mode == "channel")
                if result is None:
                    continue
                data, variance, coverage, wcs, scale = result
                metadata = dict(native.metadata)
                metadata["coverage_percent"] = round(coverage * 100, 2)
                if coverage < .8:
                    metadata["warnings"] = metadata["warnings"] + ["Partial wavelength/spatial coverage; blank pixels are not missing stars."]
                prepared.append((data, variance, metadata))
            except Exception as exc:
                if "cache budget" in str(exc).lower():
                    capacity_error = exc
                    break
                failures.append(f"{observation.observation_id or 'image'}: {str(exc)[:160]}")
        if failures:
            messages.append(f"{len(failures)} cutouts could not be prepared; see metadata errors.")
        if capacity_error and not prepared:
            raise capacity_error
        if capacity_error:
            messages.append("Storage limit reached; showing only the genuine frames already prepared. Try a smaller sky area.")
        if not prepared:
            return {"status": "no_data" if not rows else "no_comparable_frames", "frames": [], "query": request.scientific_key(), "warnings": messages, "errors": failures, "observation_count": len(rows), "message": "No SPHEREx observations cover this coordinate." if not rows else "No usable frames in this detector/channel. Try another channel, larger FOV, or retry the archive."}
        prepared.sort(key=lambda frame: frame[2]["mjd"])
        if request.mode == "detector_stack":
            groups = {}
            start = prepared[0][2]["mjd"]
            for frame in prepared:
                groups.setdefault(int((frame[2]["mjd"] - start) // request.stack_days), []).append(frame)
            stacks = []
            for group in groups.values():
                arrays = np.stack([frame[0] for frame in group])
                finite = np.isfinite(arrays)
                count = finite.sum(axis=0)
                total = np.nansum(arrays, axis=0)
                mean = np.divide(total, count, out=np.full_like(total, np.nan), where=count > 0)
                variances = np.stack([frame[1] for frame in group])
                sumvar = np.nansum(variances, axis=0)
                var = np.divide(sumvar, count**2, out=np.full_like(sumvar, np.nan), where=count > 0)
                meta = dict(group[0][2])
                meta.update({"kind": "detector_stack", "contributing_observations": len(group), "date_end": group[-1][2]["date"], "wavelength_um": None, "warnings": meta["warnings"] + ["Broadband detector mean combines different wavelengths; changing wavelength coverage can mimic variability."]})
                stacks.append((mean.astype(np.float32), var.astype(np.float32), meta))
            prepared = stacks
        # Exact duplicate epochs are not independent time frames.
        unique = {}
        for frame in prepared:
            unique.setdefault(round(frame[2]["mjd"], 7), frame)
        prepared = list(unique.values())
        if len(prepared) > request.max_frames:
            indices = np.linspace(0, len(prepared)-1, request.max_frames, dtype=int)
            prepared = [prepared[int(i)] for i in indices]
        minimum, maximum = fixed_cuts([frame[0] for frame in prepared])
        frames = []
        key = hashlib.sha256((PROCESSING_VERSION + json.dumps(request.scientific_key(), sort_keys=True)).encode()).hexdigest()
        for index, (data, variance, metadata) in enumerate(prepared):
            frame_id = hashlib.sha256(f"{key}:{index}:{metadata['mjd']}:{metadata['observation_id']}".encode()).hexdigest()
            metadata.update({"processing_version": PROCESSING_VERSION, "native_pixel_scale_arcsec": 6.15, "display_sampling_note": "Interpolated display sampling, not extra telescope detail; unavailable pixels remain blank.", "kind": metadata.get("kind", "channel"), "id": frame_id, "index": index, "channel": request.channel if request.mode == "channel" else None, "nominal_wavelength_um": selected_channel(request.detector, request.channel)["wavelength_um"] if request.mode == "channel" else None})
            if not (self.directory / f"{frame_id}.fits").is_file():
                write_frame(self.directory, frame_id, data, variance, output_grid(request)[0], metadata)
            metadata["url"] = f"/api/frames/{frame_id}.fits"
            frames.append(metadata)
        progress(98, "Finishing the aligned time sequence…")
        status = "ready" if len(frames) > 1 else "single_epoch"
        if status == "single_epoch":
            messages.append("Only one usable observation epoch is available; time playback is disabled.")
        return {"status": status, "frames": frames, "query": request.scientific_key(), "cuts": [minimum, maximum], "wcs": dict(output_grid(request)[0].to_header()), "pixel_scale_arcsec": output_grid(request)[2], "processing_version": PROCESSING_VERSION, "warnings": messages, "errors": failures, "observation_count": len(rows), "prepared_count": len(prepared), "channel": selected_channel(request.detector, request.channel), "methodology": "Fixed ICRS TAN grid, per-pixel channel selection, native bad-pixel masking, optional ZODI subtraction, identical grayscale/asinh cuts across dates. Reprojection/PSF effects remain; this is exploratory visualization."}

    def arithmetic(self, first_id: str, second_id: str, operation: str):
        ids = [first_id, second_id]
        for identifier in ids:
            if not (len(identifier) == 64 and all(c in "0123456789abcdef" for c in identifier)):
                raise ValueError("Invalid server-issued frame identifier.")
        metas = [json.loads((self.directory / f"{identifier}.json").read_text()) for identifier in ids]
        with fits.open(self.directory / f"{first_id}.fits") as hd:
            wcs = WCS(hd[0].header)
            first_header = hd[0].header
        with fits.open(self.directory / f"{second_id}.fits") as hd:
            if any(first_header.get(k) != hd[0].header.get(k) for k in ("CRVAL1", "CRVAL2", "CRPIX1", "CRPIX2", "CDELT1", "CDELT2", "NAXIS1", "NAXIS2")):
                raise ValueError("Images must have the same sky grid before arithmetic.")
        if any(metas[0].get(k) != metas[1].get(k) for k in ("kind", "detector", "channel", "unit", "mask_bad", "zodi_subtracted")):
            raise ValueError("Choose frames with matching detector, channel, processing and units.")
        arrays = [np.load(self.directory / f"{identifier}.npz") for identifier in ids]
        a, b = arrays[0]["data"], arrays[1]["data"]
        data = a + b if operation == "add" else a - b
        variance = arrays[0]["variance"] + arrays[1]["variance"]
        meta = dict(metas[0])
        meta.update({"kind": operation, "comparison_dates": [m["date"] for m in metas], "warnings": ["Difference/addition is exploratory: wavelength coverage, PSF, saturation and background residuals can create artifacts."], "observation_id": f"{operation}({metas[0]['observation_id']}, {metas[1]['observation_id']})"})
        identifier = hashlib.sha256(f"{first_id}:{second_id}:{operation}".encode()).hexdigest()
        if not (self.directory / f"{identifier}.fits").exists():
            write_frame(self.directory, identifier, data, variance, wcs, meta)
        meta.update({"id": identifier, "url": f"/api/frames/{identifier}.fits"})
        if operation == "subtract":
            values = np.abs(data[np.isfinite(data)])
            limit = float(np.percentile(values, 99.7)) if values.size else 1.
            cuts = [-max(limit, 1e-6), max(limit, 1e-6)]
        else:
            cuts = list(fixed_cuts([data]))
        return {"frame": meta, "cuts": cuts}


def aperture_sample(native: NativeFrame, request: SearchRequest):
    x, y = native.wcs.world_to_pixel(request.coordinates)
    x, y = float(x), float(y)
    r = 2.5
    if not (r + 4 <= x < native.data.shape[1]-r-4 and r+4 <= y < native.data.shape[0]-r-4):
        return None
    aperture = CircularAperture((x, y), r=r)
    annulus = CircularAnnulus((x, y), r_in=4, r_out=6)
    mask = ~np.isfinite(native.data)
    annulus_mask = annulus.to_mask(method="center")
    background_values = annulus_mask.get_values(native.data, mask=mask)
    background_values = background_values[np.isfinite(background_values)]
    if background_values.size < 10:
        return None
    aperture_mask = aperture.to_mask(method="exact")
    usable_area = float(np.sum(aperture_mask.multiply((~mask).astype(float))))
    if usable_area < .8 * aperture.area:
        return None
    table = aperture_photometry(np.nan_to_num(native.data), aperture, mask=mask)
    signal = float(table["aperture_sum"][0]) - float(np.median(background_values)) * usable_area
    # Tangent-plane approximation for the small native cutout.
    matrix = native.wcs.pixel_scale_matrix
    solid_angle = abs(float(np.linalg.det(matrix))) * (math.pi/180)**2
    factor = (1 * u.Unit(native.metadata["unit"]) * solid_angle * u.sr).to_value(u.mJy)
    flux = signal * factor
    return {"wavelength_um": native.metadata["wavelength_um"], "flux_mjy": finite_number(flux), "date": native.metadata["date"], "detector": native.metadata["detector"], "bad_pixel_percent": native.metadata["bad_pixel_percent"]}


def build_spectrum(archive: Archive, request: SearchRequest, progress=lambda *args: None):
    rows, messages = archive.search(request, progress, all_detectors=True)
    candidates = representative_observations(rows, CONFIG["max_spectrum_products"], all_detectors=True)
    points, errors = [], []
    for index, observation in enumerate(candidates):
        progress(25 + int(65 * index / max(1, len(candidates))), f"Sampling spectrum {index+1}/{len(candidates)}…")
        try:
            detector = detector_of(observation) or request.detector
            local_request = request.model_copy(update={"detector": detector})
            native = read_native(archive.download(observation, local_request), observation, local_request)
            if native.wavelength is None:
                continue
            sample = aperture_sample(native, local_request)
            if sample and sample["wavelength_um"] is not None and sample["flux_mjy"] is not None:
                points.append(sample)
        except Exception as exc:
            errors.append(str(exc)[:150])
    # Never draw invented fluxes for channels without actual measurements.
    points.sort(key=lambda point: point["wavelength_um"])
    return {"status": "ready" if points else "no_data", "points": points, "warnings": messages + ["Quick-look aperture spectrum combines observation dates and is not a calibrated forced-photometry spectrum. Missing channels are not filled. Variable/moving objects require epoch-specific analysis; use the official IRSA spectrophotometry tool for science."], "errors": errors, "source": "SPHEREx spectral IMAGE cutouts; 2.5-pixel aperture, 4–6-pixel background annulus", "observation_count": len(rows), "sampled_count": len(candidates)}
