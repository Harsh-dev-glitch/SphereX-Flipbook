"""Regression tests for authenticated Cloud Shell's HTTPS proxy origin."""
from fastapi.testclient import TestClient
import pytest
from spherex_web.app import create_app, origin_key

HOST = 'cs-regression.cs-asia-southeast1-kelp.cloudshell.dev'
PREVIEW = f'https://8080-{HOST}'


@pytest.mark.parametrize('endpoint,payload', [
    ('/api/sequences', {'ra':360, 'dec':0}),
    ('/api/spectra', {'ra':360, 'dec':0}),
    ('/api/arithmetic', {'first':'invalid', 'second':'invalid', 'operation':'add'}),
])
def test_exact_preview_origin_allowed_when_proxy_rewrites_host(tmp_path, monkeypatch, endpoint, payload):
    monkeypatch.setenv('WEB_HOST', HOST)
    monkeypatch.setenv('PORT', '8080')
    monkeypatch.delenv('SPHEREX_ALLOWED_ORIGINS', raising=False)
    with TestClient(create_app(tmp_path)) as client:
        response = client.post(endpoint, json=payload, headers={'host':'127.0.0.1:8080', 'origin':PREVIEW})
        # Validation is reached; no archive calls or scientific jobs started.
        assert response.status_code == 422


@pytest.mark.parametrize('origin', [
    'https://evil.test',
    f'https://8081-{HOST}',
    f'http://8080-{HOST}',
    PREVIEW + '.evil.test',
    f'https://user@8080-{HOST}',
    PREVIEW + ':444',
    'null',
])
def test_other_origins_still_rejected(tmp_path, monkeypatch, origin):
    monkeypatch.setenv('WEB_HOST', HOST)
    monkeypatch.setenv('PORT', '8080')
    monkeypatch.delenv('SPHEREX_ALLOWED_ORIGINS', raising=False)
    with TestClient(create_app(tmp_path)) as client:
        response = client.post('/api/sequences', json={'ra':360,'dec':0}, headers={
            'host':'127.0.0.1:8080', 'origin':origin,
            'x-forwarded-host':origin.removeprefix('https://'),
        })
        assert response.status_code == 403


def test_local_same_origin_works(tmp_path, monkeypatch):
    monkeypatch.delenv('WEB_HOST', raising=False)
    monkeypatch.delenv('SPHEREX_ALLOWED_ORIGINS', raising=False)
    with TestClient(create_app(tmp_path)) as client:
        assert client.post('/api/sequences', json={'ra':360,'dec':0}, headers={'origin':'http://testserver'}).status_code == 422
        assert client.post('/api/sequences', json={'ra':360,'dec':0}, headers={'origin':'https://testserver'}).status_code == 403


def test_origin_normalization_rejects_url_not_origin():
    assert origin_key('https://EXAMPLE.test:443') == origin_key('https://example.test')
    assert origin_key('https://example.test/api') is None
    assert origin_key('https://example.test?x=1') is None
    assert origin_key('https://example.test:invalid') is None
