"""Bounded genuine SPHEREx header inspection for the five required targets.

Only reads official observation URLs already retrieved from IRSA. Reports
are resumable. No science image or observation date is synthesized.
"""
from pathlib import Path
import concurrent.futures
import json
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend' / 'src'))
from spherex_web.aws import probe_product
from spherex_web.settings import SearchRequest, selected_channel
from astropy import log
log.setLevel('ERROR')
TARGETS = ['barnard', 'epsilon-indi-b', 'wise-0855', 'rw-aur', 'r-dra']


def main():
    start = time.monotonic()
    tasks = []
    output = {}
    for name in TARGETS:
        metadata = json.loads((ROOT / 'reports' / f'{name}-metadata.json').read_text())
        query = SearchRequest(**metadata['query'])
        path = ROOT / 'reports' / f'{name}-probes.json'
        saved = json.loads(path.read_text()) if path.exists() else []
        output[name] = {r['source_url']: r for r in saved if 'error' not in r}
        for row in metadata['observations']:
            if row['access_url'] not in output[name]:
                tasks.append((name, row['access_url'], query))

    def inspect(task):
        name, url, query = task
        try:
            result = probe_product(url, query)
            result['channel'] = next((i for i in range(1, 18) if selected_channel(query.detector, i)['selection_low_um'] <= result['wavelength_um'] < selected_channel(query.detector, i)['selection_high_um']), None)
        except Exception as exc:
            result = {'source_url': url, 'error': str(exc)[:250]}
        return name, result

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for index, (name, result) in enumerate(pool.map(inspect, tasks)):
            output[name][result['source_url']] = result
            (ROOT / 'reports' / f'{name}-probes.json').write_text(json.dumps(list(output[name].values()), allow_nan=False, indent=2))
            if index % 25 == 0:
                print(f'Inspected {index+1}/{len(tasks)} genuine headers; elapsed {time.monotonic()-start:.1f}s', flush=True)
    for name in TARGETS:
        groups = {}
        for row in output[name].values():
            if row.get('channel') and row.get('date'):
                groups.setdefault(row['channel'], []).append(row['date'][:10])
        print(name, 'date counts by channel:', {k: len(set(v)) for k, v in groups.items()}, flush=True)


if __name__ == '__main__':
    main()
