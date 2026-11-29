"""Synthetic FITS fixtures used ONLY by tests, never served as real data."""
from pathlib import Path
from datetime import datetime,timedelta
import json
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from astronomy_backend.processing import normalize_observation
from spherex_web.settings import SearchRequest


def fake_mef(directory: Path, index=0, wavelength=1.346, detector=2, date=None):
    n=80; yy,xx=np.indices((n,n)); x=40+index*2
    data=0.1+3*np.exp(-((xx-x)**2+(yy-40)**2)/5)
    flags=np.zeros((n,n),dtype=np.int32);flags[10,10]=1<<6;flags[40,x]=1<<21
    w=WCS(naxis=2);w.wcs.ctype=['RA---TAN','DEC--TAN'];w.wcs.crval=[150.1,2.2];w.wcs.crpix=[40.5,40.5];w.wcs.cdelt=[-.0016666667,.0016666667];w.wcs.cunit=['deg','deg']
    h=w.to_header(); h['DATE-OBS']=date or (datetime(2025,5,1)+timedelta(days=index*180)).isoformat();h['DETECTOR']=detector;h['BUNIT']='MJy / sr';h['WAVEUM']=wavelength;h['OBSID']=f'test-{index}'
    fh=h.copy();fh['MSKN0006']='NONFUNC';fh['MSKD0006']='Unusable test pixel';fh['MSKN0021']='SOURCE';fh['MSKD0021']='Known test source'
    ph=fits.PrimaryHDU();ph.header['VERSION']='synthetic-test-fixture'
    path=directory/f'fixture-{index}.fits';directory.mkdir(parents=True,exist_ok=True)
    fits.HDUList([ph,fits.ImageHDU(data.astype(np.float32),header=h,name='IMAGE'),fits.ImageHDU(flags,header=fh,name='FLAGS'),fits.ImageHDU(np.full((n,n),.01,dtype=np.float32),header=h,name='VARIANCE'),fits.ImageHDU(np.full((n,n),.03,dtype=np.float32),header=h,name='ZODI')]).writeto(path)
    obs=normalize_observation({'obs_id':f'test-{index}','t_min':h['DATE-OBS'],'access_url':f'https://irsa.ipac.caltech.edu/ibe/data/spherex/dr1/level2/test/2/test_2D2_{index}.fits','access_format':'image/fits','detector':detector,'obs_collection':'spherex_dr1'})
    return path,obs

class FixtureArchive:
    def __init__(self,directory,count=3):
        self.directory=directory;self.items=[fake_mef(directory/'raw',i) for i in range(count)]
    def search(self,request,progress=lambda *args:None,all_detectors=False):return [obs for _,obs in self.items],[]
    def download(self,observation,request):return next(path for path,obs in self.items if obs.observation_id==observation.observation_id)


def request():return SearchRequest(ra=150.1,dec=2.2,fov_arcmin=6)
