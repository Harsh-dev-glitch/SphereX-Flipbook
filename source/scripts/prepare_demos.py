"""Prepare genuine, fixed-position, same-channel challenge demos.

Public NASA IRSA metadata and AWS native products only. Stored within the
approved web-cache budget. Synthetic fixtures are never read by this script.
"""
from pathlib import Path
import concurrent.futures
import hashlib
import json
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend' / 'src'))
from spherex_web.aws import aws_cutout
from spherex_web.settings import SearchRequest, CACHE_ROOT, CONFIG
from spherex_web.science import SequenceBuilder, PROCESSING_VERSION
from astronomy_backend.processing import normalize_observation
from astropy import log
log.setLevel('ERROR')
TARGETS = ['barnard', 'epsilon-indi-b', 'wise-0855', 'rw-aur', 'r-dra']


def main():
    cache = CACHE_ROOT / 'demos'
    cache.mkdir(parents=True, exist_ok=True)
    tasks = []
    definitions = {}
    for target in TARGETS:
        meta = json.loads((ROOT / 'reports' / f'{target}-metadata.json').read_text())
        q = SearchRequest(**{**meta['query'], 'channel': 15 if target == 'barnard' else 9, 'fov_arcmin': 10 if target == 'wise-0855' else 6})
        probes = json.loads((ROOT / 'reports' / f'{target}-probes.json').read_text())
        candidates = sorted((p for p in probes if p.get('channel') == q.channel and p.get('date')), key=lambda p: p['date'])
        # Up to four real observations spanning separate observing days.
        by_day = {}
        for p in candidates:
            by_day.setdefault(p['date'][:10], p)
        chosen = list(by_day.values())
        if len(chosen) > 4:
            chosen = [chosen[round(i*(len(chosen)-1)/3)] for i in range(4)]
        definitions[target] = {'name': meta['name'], 'query': q, 'chosen': chosen}
        # Prefer genuine neighbouring same-day pointings where channel edges
        # leave gaps. They remain separate dated frames, not fake epochs.
        if target == 'wise-0855':
            chosen = [p for p in candidates if p['date'].startswith(('2025-11-14','2025-12-12','2026-04-23'))]
            definitions[target]['chosen'] = chosen
        for p in chosen:
            token = hashlib.sha256((p['source_url'] + json.dumps(q.scientific_key(), sort_keys=True)).encode()).hexdigest()
            path = cache / f'{token}.fits'
            tasks.append((target, p, q, path))
    budget = CONFIG['max_cache_megabytes'] * 1024**2
    def download(task):
        target, p, q, path = task
        try:
            used = sum(f.stat().st_size for f in CACHE_ROOT.rglob('*') if f.is_file())
            reserve = int((q.fov_arcmin*60*1.5/6+4)**2*16+65536)
            if not path.exists() and used + reserve > budget:
                raise ValueError('Approved cache budget is full; no automatic deletion.')
            if not path.exists():
                aws_cutout(p['source_url'], q, path)
            print(target, p['date'], 'genuine crop', path.stat().st_size, flush=True)
            return target, p, path, None
        except Exception as exc:
            print(target, 'download failed:', str(exc)[:180], flush=True)
            return target, p, path, str(exc)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        downloaded = list(pool.map(download, tasks))
    class LocalArchive:
        def __init__(self, items):
            self.directory = CACHE_ROOT
            self.items = items
        def search(self, q, progress=lambda *args: None, all_detectors=False):
            return [normalize_observation({'access_url':p['source_url'], 'obs_id':Path(p['source_url']).stem, 't_min':p['date'], 'access_format':'image/fits'}) for p,path in self.items], []
        def download(self, observation, q):
            return next(path for p,path in self.items if p['source_url'] == observation.access_url)
    summary = []
    for target, definition in definitions.items():
        q = definition['query']
        items = [(p,path) for name,p,path,error in downloaded if name == target and error is None]
        errors = [e for name,p,path,e in downloaded if name == target and e]
        result = SequenceBuilder(LocalArchive(items)).build(q)
        result['warnings'].append('Prepared genuine DR1 demo subset: dates and quality metadata come from native SPHEREx FITS products. This is not exhaustive archive coverage; partial coverage and sensitivity limits remain.')
        result['retrieved_at'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        result['cached'] = True
        result['processing_version'] = PROCESSING_VERSION
        result['demo_target'] = target
        destination = cache / f'{target}.json'
        staging = destination.with_suffix('.tmp')
        staging.write_text(json.dumps(result, allow_nan=False, indent=2))
        staging.replace(destination)
        summary.append({'target_id': target, 'name': definition['name'], 'status': result['status'], 'frames':len(result['frames']), 'dates':[f['date'] for f in result['frames']], 'coverage':[f['coverage_percent'] for f in result['frames']], 'query':q.scientific_key(), 'errors':errors + result.get('errors',[])})
    (ROOT / 'reports' / 'demo-preparation.json').write_text(json.dumps(summary, allow_nan=False, indent=2))
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == '__main__':
    main()
