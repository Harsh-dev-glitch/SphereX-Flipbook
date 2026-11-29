import json,time,io
from pathlib import Path
from unittest.mock import Mock,patch
import numpy as np
import pytest
from astropy.io import fits
from astropy.wcs import WCS
from fastapi.testclient import TestClient
from pydantic import ValidationError
from spherex_web.settings import SearchRequest,channels,parse_coordinates
from spherex_web.archive import Archive,ArchiveUnavailable,allowed_spherex_url,cutout_url,detector_of
from spherex_web.science import SequenceBuilder,read_native,align_native,aperture_sample,bad_pixel_mask
from spherex_web.app import create_app
from web_fixtures import fake_mef,FixtureArchive,request


def test_all_102_channels():
    c=channels();assert len(c)==102;assert all(sum(x['detector']==d for x in c)==17 for d in range(1,7));assert c[25]['wavelength_um']==1.346

@pytest.mark.parametrize('ra,dec',[(-1,0),(360,0),(0,91),(float('nan'),0),('',0),(True,0)])
def test_input_rejects_invalid(ra,dec):
    with pytest.raises((ValidationError,ValueError)):SearchRequest(ra=ra,dec=dec)

def test_nasa_coordinate_and_limits():
    r=SearchRequest(ra='08h55m10.831s',dec='-7d14m42.53s');assert r.ra==pytest.approx(133.79512916666667);assert r.dec==pytest.approx(-7.245147222222222)
    with pytest.raises(ValidationError):SearchRequest(ra=1,dec=2,fov_arcmin=999)
    with pytest.raises(ValidationError):SearchRequest(ra=1,dec=2,release='untrusted')

@pytest.mark.parametrize('url',['file:///etc/passwd','https://example.com/a.fits','https://irsa.ipac.caltech.edu/ibe/data/spherex/../a.fits','https://irsa.ipac.caltech.edu@evil.test/a.fits','https://irsa.ipac.caltech.edu:444/ibe/data/spherex/a.fits'])
def test_remote_download_allowlist(url):
    with pytest.raises(ValueError):allowed_spherex_url(url)

def test_native_quality_wavelength_and_zodi(tmp_path):
    p,o=fake_mef(tmp_path);n=read_native(p,o,request());assert np.isnan(n.data[10,10]);assert np.isfinite(n.data[40,40]);assert n.wavelength is not None;assert n.metadata['wavelength_um']==1.346;assert n.metadata['zodi_subtracted'];assert n.data[0,0]==pytest.approx(.07);assert n.metadata['date'].startswith('2025-05-01')

def test_nonmatching_channel_has_no_frame(tmp_path):
    p,o=fake_mef(tmp_path,wavelength=4.2);n=read_native(p,o,request());assert align_native(n,request()) is None

def test_sequence_aligns_dates_and_single_image_hdu(tmp_path):
    archive=FixtureArchive(tmp_path);result=SequenceBuilder(archive).build(request());assert result['status']=='ready';assert len(result['frames'])==3
    dates=[f['mjd'] for f in result['frames']];assert dates==sorted(dates)
    headers=[]
    for f in result['frames']:
        with fits.open(tmp_path/'frames'/f"{f['id']}.fits") as hd:
            assert len(hd)==1;assert hd[0].data.ndim==2;headers.append(hd[0].header)
    for k in ('CRVAL1','CRVAL2','CDELT1','CDELT2','CRPIX1','CRPIX2'):assert len(set(h[k] for h in headers))==1
    assert result['cuts'][1]>result['cuts'][0]

@pytest.mark.parametrize('count,status',[(0,'no_data'),(1,'single_epoch')])
def test_missing_dates_are_not_invented(tmp_path,count,status):
    result=SequenceBuilder(FixtureArchive(tmp_path,count)).build(request());assert result['status']==status;assert len(result['frames'])==count

def test_arithmetic_numeric_and_metadata(tmp_path):
    b=SequenceBuilder(FixtureArchive(tmp_path));seq=b.build(request());a,c=seq['frames'][:2]
    result=b.arithmetic(a['id'],c['id'],'subtract')
    with fits.open(tmp_path/'frames'/f"{a['id']}.fits") as hd:aa=hd[0].data.copy()
    with fits.open(tmp_path/'frames'/f"{c['id']}.fits") as hd:bb=hd[0].data.copy()
    with fits.open(tmp_path/'frames'/f"{result['frame']['id']}.fits") as hd:np.testing.assert_allclose(hd[0].data,aa-bb,equal_nan=True)
    assert result['cuts'][0]==-result['cuts'][1]
    with pytest.raises(ValueError):b.arithmetic('../bad',c['id'],'subtract')

def test_detector_stacking_uses_actual_groups(tmp_path):
    result=SequenceBuilder(FixtureArchive(tmp_path)).build(request().model_copy(update={'mode':'detector_stack','stack_days':180}))
    assert result['frames'];assert all(f['kind']=='detector_stack' for f in result['frames']);assert all('date_end' in f for f in result['frames'])

def test_aperture_spectrum_units(tmp_path):
    p,o=fake_mef(tmp_path);n=read_native(p,o,request());sample=aperture_sample(n,request());assert sample['flux_mjy']>0;assert sample['wavelength_um']==1.346

def test_api_static_configuration_and_security(tmp_path):
    app=create_app(tmp_path)
    with TestClient(app) as client:
        assert client.get('/').status_code==200;assert client.get('/explore').status_code==200
        assert len(client.get('/api/config').json()['channels'])==102
        assert len(client.get('/api/targets').json()['targets'])==5
        assert "worker-src 'self' blob:" in client.get('/').headers['content-security-policy']
        assert client.get('/api/frames/not-a-token.fits').status_code==404
        assert client.post('/api/sequences',json={'ra':360,'dec':0}).status_code==422
        assert client.post('/api/sequences',json={'ra':1,'dec':2},headers={'origin':'https://evil.test'}).status_code==403

def test_api_job_completes_and_cache_avoids_network(tmp_path):
    app=create_app(tmp_path);jobs=app.state.jobs;fixture=FixtureArchive(tmp_path/'fixture');jobs.builder=SequenceBuilder(fixture)
    with TestClient(app) as client:
        first=client.post('/api/sequences',json={'ra':150.1,'dec':2.2}).json()
        for _ in range(100):
            job=client.get('/api/jobs/'+first['job_id']).json()
            if job['state']!='running':break
            time.sleep(.02)
        assert job['state']=='done';assert len(job['result']['frames'])==3
        second=client.post('/api/sequences',json={'ra':150.1,'dec':2.2}).json();assert second['state']=='done';assert second['result']['cached']

def test_archive_unavailable_job_is_error_not_empty(tmp_path):
    app=create_app(tmp_path);app.state.jobs.builder.build=Mock(side_effect=ArchiveUnavailable('Archive temporarily down'))
    with patch('spherex_web.aws.cube_context',side_effect=RuntimeError('AWS unavailable')), TestClient(app) as client:
        result=client.post('/api/sequences',json={'ra':1,'dec':2}).json()
        for _ in range(50):
            job=client.get('/api/jobs/'+result['job_id']).json()
            if job['state']!='running':break
            time.sleep(.01)
        assert job['state']=='error';assert 'result' not in job
