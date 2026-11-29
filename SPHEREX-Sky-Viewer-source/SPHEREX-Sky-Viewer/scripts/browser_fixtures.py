"""Generate deterministic browser-only fixtures without touching observation data.

All outputs stay in reports/test-fixtures. Temporary synthetic inputs are
regenerated on every run, so a fresh checkout and repeated tests both work.
"""
from pathlib import Path
import json
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "src"), str(ROOT / "backend" / "tests")]
from web_fixtures import FixtureArchive, request
from spherex_web.science import SequenceBuilder


def main():
    output = ROOT / "reports" / "test-fixtures"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="synthetic-", dir=output) as temporary:
        source = Path(temporary)
        builder = SequenceBuilder(FixtureArchive(source))
        sequence = builder.build(request())
        sequence["warnings"] = ["SYNTHETIC FITS TEST FIXTURE — not a real SPHEREx observation."]
        sequence["cached"] = False
        (output / "sequence.json").write_text(json.dumps(sequence, allow_nan=False, indent=2), encoding="utf-8")
        for frame in sequence["frames"]:
            name = f"{frame['id']}.fits"
            shutil.copyfile(source / "frames" / name, output / name)
    print(f"Prepared {len(sequence['frames'])} synthetic browser-test frames; not served as observations.")


if __name__ == "__main__":
    main()
