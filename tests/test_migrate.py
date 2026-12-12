"""migrate: files end up owned by the user each bot runs as, and data one folder down is found."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import migrate_volumes as mv

ROOT = Path(__file__).resolve().parents[1]
needs_root = pytest.mark.skipif(os.geteuid() != 0, reason="changing file owners needs root (migrate runs as root)")


def _old_pcbp(base: Path, nested: bool) -> Path:
    data = base / "old" / "pcbp" / ("data" if nested else "")
    (data / "models").mkdir(parents=True)
    (data / "models" / "model_BTC_USD.json").write_text(json.dumps({"kind": "neural"}))
    (data / "journal.jsonl").write_text('{"ts": 1, "type": "trade"}\n')
    t = time.time() - 3600  # not "still running"
    for r, _d, fs in os.walk(base / "old"):
        for f in fs:
            os.utime(Path(r) / f, (t, t))
    for b in ("hub", "cptb", "pcbp"):
        (base / "new" / b).mkdir(parents=True, exist_ok=True)
        (base / "old" / b).mkdir(parents=True, exist_ok=True)
    return data


def _run(base: Path) -> str:
    env = {**os.environ, "MIGRATE_OLD_ROOT": str(base / "old"), "MIGRATE_NEW_ROOT": str(base / "new")}
    out = subprocess.run([sys.executable, "-m", "app.migrate_volumes"], env=env, cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    return out.stdout


def test_data_root_finds_a_nested_folder(tmp_path):
    data = _old_pcbp(tmp_path, nested=True)
    assert mv.data_root("pcbp", tmp_path / "old" / "pcbp") == data
    assert mv.data_root("hub", tmp_path / "old" / "hub") == tmp_path / "old" / "hub"  # nothing there: unchanged


@needs_root
@pytest.mark.parametrize("nested", [False, True])
def test_copied_files_belong_to_the_bot(tmp_path, nested):
    data = _old_pcbp(tmp_path, nested)
    for r, ds, fs in os.walk(data):
        for x in [r, *[os.path.join(r, f) for f in fs]]:
            os.chown(x, 1000, 1000)
            os.chmod(x, 0o700 if os.path.isdir(x) else 0o600)
    _run(tmp_path)
    m = tmp_path / "new" / "pcbp" / "models" / "model_BTC_USD.json"
    assert m.exists(), "the model is at the volume root, even when the old data was one folder down"
    assert (m.stat().st_uid, m.stat().st_gid) == (900, 900)
    assert (data / "models" / "model_BTC_USD.json").stat().st_uid == 1000, "the original is untouched"


@needs_root
def test_an_already_migrated_volume_is_repaired(tmp_path):
    _old_pcbp(tmp_path, nested=False)
    _run(tmp_path)
    new = tmp_path / "new" / "pcbp"
    for r, _ds, fs in os.walk(new):
        for x in [r, *[os.path.join(r, f) for f in fs]]:
            os.chown(x, 1000, 1000)
    out = _run(tmp_path)
    assert "gave" in out and "uid 900" in out
    assert (new / "models" / "model_BTC_USD.json").stat().st_uid == 900
