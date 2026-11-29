"""Anonymous AWS mirror cutouts for already identified SPHEREx products.

AWS stores genuine spectral images, but does not provide an RA/Dec metadata
search API here. This fallback bypasses IRSA FITS-download outages, not the
need to discover the appropriate observation identifiers.
"""
from __future__ import annotations

import io
import math
import urllib.parse
from pathlib import Path

import numpy as np
import requests
from astropy.io import fits
from astropy.nddata import Cutout2D
from astropy.wcs import WCS
import astropy.units as u

from .settings import SearchRequest

AWS_BASE = "https://nasa-irsa-spherex.s3.us-east-1.amazonaws.com/"


class RangeFile(io.RawIOBase):
    """Small read-only HTTP range file with explicit transfer/memory bounds."""
    def __init__(self, url: str, max_bytes=32 * 1024**2):
        self.url = url
        self.pos = 0
        self.transferred = 0
        self.max_bytes = max_bytes
        self.session = requests.Session()
        response = self.session.head(url, timeout=15, allow_redirects=False)
        response.raise_for_status()
        self.length = int(response.headers["Content-Length"])
        self.name = "aws-spherex.fits"
        self.blocks = {}
        self.block_size = 65536

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos
    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.length + offset
        if self.pos < 0: raise ValueError("Negative file offset.")
        return self.pos
    def read(self, size=-1):
        if size < 0: size = self.length - self.pos
        size = min(size, self.length - self.pos)
        if size <= 0: return b""
        start = self.pos
        stop = start + size
        parts = []
        while start < stop:
            block = start // self.block_size
            if block not in self.blocks:
                lower = block * self.block_size
                upper = min(lower + self.block_size, self.length) - 1
                if self.transferred + upper - lower + 1 > self.max_bytes:
                    raise ValueError("AWS range transfer exceeds the cutout budget.")
                response = self.session.get(self.url, headers={"Range": f"bytes={lower}-{upper}"}, timeout=25, allow_redirects=False)
                response.raise_for_status()
                if response.status_code != 206 or len(response.content) != upper - lower + 1:
                    raise ValueError("AWS did not honor the bounded byte-range request.")
                self.blocks[block] = response.content
                self.transferred += len(response.content)
            data = self.blocks[block]
            offset = start - block * self.block_size
            take = min(len(data) - offset, stop - start)
            parts.append(data[offset:offset + take])
            start += take
        self.pos = stop
        return b"".join(parts)
    def readinto(self, buffer):
        data = self.read(len(buffer));buffer[:len(data)] = data;return len(data)

    def close(self):
        if not self.closed:
            self.session.close()
            self.blocks.clear()
        super().close()


def probe_product(url: str, request: SearchRequest) -> dict:
    """Read real headers/WAVE-TAB only, before transferring a spatial image.

    This is an optimization, not a replacement for per-pixel channel masking.
    It also provides an actual wavelength at the fixed query position for
    selecting a scientifically comparable demo channel across real dates.
    """
    remote = RangeFile(mirror_url(url), max_bytes=2 * 1024**2)
    try:
        with fits.open(remote, memmap=False, lazy_load_hdus=True) as hdul:
            image = hdul['IMAGE']
            spatial = WCS(image.header).celestial
            x, y = spatial.world_to_pixel(request.coordinates)
            x, y = float(x), float(y)
            if not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError('Query coordinate has no valid native projection.')
            wave = WCS(image.header, fobj=hdul, key='W')
            wave.sip = None
            unit = u.Unit(str(wave.wcs.cunit[0]) or 'um')
            scale = np.sqrt(abs(np.linalg.det(spatial.pixel_scale_matrix)))
            radius = request.fov_arcmin / 60 * 0.8 / scale
            pixels = np.asarray([[x, y], [x-radius, y-radius], [x+radius, y-radius], [x-radius, y+radius], [x+radius, y+radius]])
            wavelengths = (wave.all_pix2world(pixels, 0)[:, 0] * unit).to_value(u.um)
            if not np.all(np.isfinite(wavelengths)):
                raise ValueError('Native spectral WCS returned nonfinite wavelengths.')
            return {'source_url': url, 'wavelength_um': float(wavelengths[0]), 'minimum_um': float(wavelengths.min()), 'maximum_um': float(wavelengths.max()),
                    'date': image.header.get('DATE-AVG') or image.header.get('DATE-OBS'), 'x': x, 'y': y, 'transfer_bytes': remote.transferred}
    finally:
        remote.close()


def mirror_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "irsa.ipac.caltech.edu" or not parsed.path.startswith("/ibe/data/spherex/"):
        raise ValueError("Not an approved SPHEREx archive product.")
    key = parsed.path.removeprefix("/ibe/data/spherex/")
    if not key.startswith(("dr1/", "qr3/", "qr2/")) or ".." in key or "%" in key:
        raise ValueError("Invalid SPHEREx AWS product key.")
    return AWS_BASE + key


def aws_cutout(url: str, request: SearchRequest, destination: Path) -> Path:
    """Read rows from IMAGE/FLAGS/VARIANCE/ZODI and full spectral lookup.

    The spatial cutout shifts CRPIX (and SIP reference pixels), keeping the
    alternative spectral WCS shift. PSF tables are not required by this
    exploratory viewer, and are not transferred.
    """
    remote = RangeFile(mirror_url(url))
    with fits.open(remote, memmap=False, lazy_load_hdus=True) as hdul:
        image = hdul["IMAGE"]
        spatial = WCS(image.header).celestial
        x, y = spatial.world_to_pixel(request.coordinates)
        if not (math.isfinite(float(x)) and math.isfinite(float(y))):
            raise ValueError("Coordinate does not project into the AWS spectral image.")
        scale = np.sqrt(abs(np.linalg.det(spatial.pixel_scale_matrix)))
        n = int(math.ceil(request.fov_arcmin / 60 * 1.5 / scale))
        nx, ny = int(image.header["NAXIS1"]), int(image.header["NAXIS2"])
        x0, y0 = max(0, int(x) - n // 2), max(0, int(y) - n // 2)
        x1, y1 = min(nx, int(x) + n // 2 + 1), min(ny, int(y) + n // 2 + 1)
        if x1 <= x0 or y1 <= y0:
            raise ValueError("AWS image does not cover the search position.")
        primary = fits.PrimaryHDU(header=hdul[0].header.copy())
        primary.header["HISTORY"] = "Spatial subset read anonymously from NASA IRSA AWS mirror."
        output = [primary]
        for name in ("IMAGE", "FLAGS", "VARIANCE", "ZODI"):
            if name not in hdul: continue
            hdu = hdul[name]
            data = np.asarray(hdu.section[y0:y1, x0:x1]).copy()
            header = hdu.header.copy()
            for suffix in ("", "A", "W"):
                for axis, shift in ((1, x0), (2, y0)):
                    key = f"CRPIX{axis}{suffix}"
                    if key in header: header[key] -= shift
            output.append(fits.ImageHDU(data=data, header=header, name=name))
        if "WCS-WAVE" in hdul:
            output.append(hdul["WCS-WAVE"].copy())
        fits.HDUList(output).writeto(destination, overwrite=False)
    remote.close()
    return destination


def cube_url(request: SearchRequest) -> str:
    from astropy_healpix import HEALPix
    healpix = HEALPix(nside=32, order="nested", frame="icrs")
    index = int(healpix.skycoord_to_healpix(request.coordinates))
    return AWS_BASE + f"dr1/hips5_cube/hips_20261026/Norder5/Dir{index // 10000 * 10000}/Npix{index}_cube.fits"


def cube_spatial_wcs(header):
    clean = header.copy()
    # The spectral axis uses WAVE-TAB; the celestial geometry does not.
    for key in list(clean):
        if key in ("NAXIS3", "CTYPE3", "CNAME3", "CUNIT3", "CRPIX3", "CDELT3", "CRVAL3") or key.startswith(("PS3_", "PV3_", "PC3_")) or (key.startswith("PC") and key.endswith("_3")):
            del clean[key]
    clean["NAXIS"] = 2
    clean["WCSAXES"] = 2
    return WCS(clean).celestial


def cube_context(request: SearchRequest, directory: Path):
    """Genuine SPHEREx spectral context, NEVER a temporal replacement."""
    from .science import bad_pixel_mask, output_grid, fixed_cuts
    from reproject import reproject_interp
    import hashlib,json
    key = hashlib.sha256(("dr1-cube:" + json.dumps(request.scientific_key(),sort_keys=True)).encode()).hexdigest()
    directory.mkdir(parents=True,exist_ok=True)
    path=directory/f"{key}.fits"
    meta_path=directory/f"{key}.json"
    if path.is_file() and meta_path.is_file():
        return json.loads(meta_path.read_text())
    remote=RangeFile(cube_url(request))
    try:
        with fits.open(remote,memmap=False,lazy_load_hdus=True) as hdul:
            spatial=cube_spatial_wcs(hdul['IMAGE'].header)
            x,y=spatial.world_to_pixel(request.coordinates)
            from astropy.wcs.utils import proj_plane_pixel_scales
            # HEALPix projected scales vary slightly; pad the native crop.
            n=max(16,int(math.ceil(request.fov_arcmin*60/12.8*1.6)))
            x0=max(0,int(x)-n//2);x1=min(512,int(x)+n//2+1)
            y0=max(0,int(y)-n//2);y1=min(512,int(y)+n//2+1)
            if x1<=x0 or y1<=y0:raise ValueError('Mosaic position is outside its tile.')
            index=(request.detector-1)*17+request.channel-1
            data=np.asarray(hdul['IMAGE'].section[index,y0:y1,x0:x1],dtype=float).copy()
            flags=np.asarray(hdul['FLAGS'].section[index,y0:y1,x0:x1])
            mask,defs=bad_pixel_mask(flags,hdul['FLAGS'].header)
            if request.mask_bad:data[mask]=np.nan
            data[~np.isfinite(data)]=np.nan
            native=spatial.slice((slice(y0,y1),slice(x0,x1)))
            output,shape,scale=output_grid(request)
            aligned,footprint=reproject_interp((data,native),output,shape_out=shape)
            aligned[footprint<=0]=np.nan
            channel_table=hdul['SPECTRAL_CHANNELS'].data
            wavelength=float(channel_table['WAVELENGTH'][index])
            header=output.to_header()
            header['BUNIT']='MJy/sr'
            header['OBJECT']='SPHEREx DR1 survey spectral mosaic; NOT an individual observation'
            header['DATE-BEG']=hdul[0].header.get('DATE-BEG','')
            header['DATE-END']=hdul[0].header.get('DATE-END','')
            header['WAVEUM']=wavelength
            header['HISTORY']='This spectral mosaic is NOT used as a time sequence.'
            fits.PrimaryHDU(aligned.astype(np.float32),header=header).writeto(path,overwrite=False)
            frame={'id':key,'url':f'/api/frames/{key}.fits','kind':'spectral_context','is_mosaic':True,'observation_id':f'SPHEREx DR1 all-sky mosaic D{request.detector}/C{request.channel}', 'date':hdul[0].header.get('DATE-BEG','')+'Z','date_end':hdul[0].header.get('DATE-END','')+'Z','detector':request.detector,'channel':request.channel,'wavelength_um':wavelength,'version':str(hdul[0].header.get('VERSION','DR1')),'unit':'MJy/sr','coverage_percent':round(float(np.isfinite(aligned).mean()*100),2),'bad_pixel_percent':round(float(mask.mean()*100),2),'any_flag_percent':round(float((flags!=0).mean()*100),2),'flags':defs,'mask_bad':request.mask_bad,'zodi_subtracted':False,'source_url':cube_url(request),'warnings':['Survey mosaic combines dates. This is wavelength context, NOT temporal playback.']}
            result={'status':'spectral_context','frames':[frame],'query':request.scientific_key(),'cuts':list(fixed_cuts([aligned])),'warnings':['Image search unavailable: showing a genuine SPHEREx DR1 spectral mosaic from AWS. Time playback is disabled; this does not fulfill the dated-sequence requirement by itself.'],'errors':[],'channel':{'wavelength_um':wavelength},'pixel_scale_arcsec':scale,'cached':False}
            meta_path.write_text(json.dumps(result,allow_nan=False,indent=2))
            return result
    finally:
        remote.close()


def cube_spectrum(request: SearchRequest):
    """Quick-look 102-channel aperture spectrum from real AWS mosaic pixels."""
    from .science import NativeFrame,aperture_sample,bad_pixel_mask
    remote=RangeFile(cube_url(request))
    try:
        with fits.open(remote,memmap=False,lazy_load_hdus=True) as hdul:
            spatial=cube_spatial_wcs(hdul['IMAGE'].header)
            x,y=spatial.world_to_pixel(request.coordinates)
            x0=max(0,int(x)-9);x1=min(512,int(x)+10)
            y0=max(0,int(y)-9);y1=min(512,int(y)+10)
            local=spatial.slice((slice(y0,y1),slice(x0,x1)))
            table=hdul['SPECTRAL_CHANNELS'].data
            points=[]
            for index in range(102):
                data=np.asarray(hdul['IMAGE'].section[index,y0:y1,x0:x1],dtype=float).copy()
                flags=np.asarray(hdul['FLAGS'].section[index,y0:y1,x0:x1])
                bad,_=bad_pixel_mask(flags,hdul['FLAGS'].header)
                if request.mask_bad:data[bad]=np.nan
                wavelength=float(table['WAVELENGTH'][index])
                meta={'unit':'MJy/sr','wavelength_um':wavelength,'date':'survey mosaic; mixed dates','detector':int(table['DETECTOR'][index]),'bad_pixel_percent':round(float(bad.mean()*100),2)}
                native=NativeFrame(data,np.full(data.shape,np.nan),np.full(data.shape,wavelength),local,meta)
                sample=aperture_sample(native,request)
                if sample and sample['flux_mjy'] is not None:points.append(sample)
            return {'status':'ready' if points else 'no_data','points':points,'source':cube_url(request),'warnings':['Genuine SPHEREx DR1 survey mosaic quick-look spectrum from AWS. It combines dates and is not an epoch-specific or publication-grade spectrum. The aperture is measured at mosaic resolution (~13 arcsec/pixel); missing channels are not fabricated.'],'errors':[],'cached':False}
    finally:
        remote.close()
