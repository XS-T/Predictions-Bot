"""migrate: PCBP's volume ends up holding the Crypto Bot's data (PCBP runs that code), owned by the user it runs as
and readable by the hub; files of the old 1-minute PCBP program are set aside, never deleted."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import migrate_volumes as mv

ROOT = Path(__file__).resolve().parents[1]
needs_root = pytest.mark.skipif(os.geteuid() != 0, reason="changing file owners needs root (migrate runs as root)")


def _crypto_bot_data(d: Path, models=("model_1796669776.joblib",)):
    """What the Crypto Bot keeps: bot.db, secret.key, models/*.joblib."""
    (d / "models").mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / "bot.db")
    con.execute("create table predictions (id integer primary key, symbol text)")
    con.executemany("insert into predictions (symbol) values (?)", [("BTC/USD",)] * 2058)
    con.commit()
    con.close()
    (d / "secret.key").write_bytes(b"k" * 32)
    os.chmod(d / "secret.key", 0o600)
    for m in models:
        (d / "models" / m).write_bytes(b"joblib-bytes")


def _one_min_program(d: Path):
    """What the old 1-minute PCBP program wrote."""
    (d / "models" / "backup").mkdir(parents=True, exist_ok=True)
    (d / "models" / "model_BTCUSD.json").write_text(json.dumps({"kind": "neural"}))
    (d / "models" / "backup" / "model_BTCUSD.migrated.1.json").write_text("{}")
    (d / "journal.jsonl").write_text('{"ts": 1, "type": "trade"}\n')
    (d / "pending_BTCUSD.json").write_text("[]")
    (d / "risk_state.json").write_text("{}")


def _layout(base: Path):
    for b in ("hub", "cptb", "pcbp"):
        (base / "new" / b).mkdir(parents=True, exist_ok=True)
        (base / "old" / b).mkdir(parents=True, exist_ok=True)


def _age(base: Path):
    t = time.time() - 3600  # not "still running"
    for r, _d, fs in os.walk(base / "old"):
        for f in fs:
            os.utime(Path(r) / f, (t, t))


def _run(base: Path) -> str:
    env = {**os.environ, "MIGRATE_OLD_ROOT": str(base / "old"), "MIGRATE_NEW_ROOT": str(base / "new")}
    out = subprocess.run([sys.executable, "-m", "app.migrate_volumes"], env=env, cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    return out.stdout


def _rows(db: Path) -> int:
    con = sqlite3.connect(db)
    try:
        return con.execute("select count(*) from predictions").fetchone()[0]
    finally:
        con.close()


def test_data_root_finds_a_nested_folder(tmp_path):
    _layout(tmp_path)
    _crypto_bot_data(tmp_path / "old" / "pcbp" / "data")
    assert mv.data_root("pcbp", tmp_path / "old" / "pcbp") == tmp_path / "old" / "pcbp" / "data"
    assert mv.data_root("hub", tmp_path / "old" / "hub") == tmp_path / "old" / "hub"  # nothing there: unchanged


def test_1min_files_are_recognised_and_crypto_bot_files_are_not():
    for f in ("journal.jsonl", "equity.jsonl", "risk_state.json", "control.json", "window_BTCUSD.json",
              "pending_ETHUSD.json", "mtf_BTCUSD.json", "open_trade_BTCUSD.json", "predictions_BTCUSD.jsonl",
              "models/model_BTCUSD.json", "models/backup/x.json"):
        assert mv._is_1min_file(Path(f)), f
    for f in ("bot.db", "bot.db-wal", "secret.key", "initial_password.txt", "models/model_1796669776.joblib"):
        assert not mv._is_1min_file(Path(f)), f


@needs_root
@pytest.mark.parametrize("nested", [False, True])
def test_old_crypto_bot_data_is_copied_into_pcbp(tmp_path, nested):
    _layout(tmp_path)
    data = tmp_path / "old" / "pcbp" / ("data" if nested else "")
    _crypto_bot_data(data)
    for r, ds, fs in os.walk(data):
        for x in [r, *[os.path.join(r, f) for f in fs]]:
            os.chown(x, 1000, 1000)
            if not x.endswith("secret.key"):
                os.chmod(x, 0o700 if os.path.isdir(x) else 0o600)
    _age(tmp_path)
    _run(tmp_path)
    new = tmp_path / "new" / "pcbp"
    assert _rows(new / "bot.db") == 2058, "the database is at the volume root with every row"
    m = new / "models" / "model_1796669776.joblib"
    assert (m.stat().st_uid, m.stat().st_gid) == (10001, 10001), "owned by the Crypto Bot's user"
    assert m.stat().st_mode & 0o044 and (new / "bot.db").stat().st_mode & 0o044, "the hub can read them"
    assert (new / "secret.key").stat().st_mode & 0o077 == 0, "the secret stays private"
    assert (data / "models" / "model_1796669776.joblib").stat().st_uid == 1000, "the original is untouched"


@needs_root
def test_mixed_volume_keeps_crypto_bot_data_and_sets_the_1min_program_aside(tmp_path):
    """The real case: PCBP's volume holds the Crypto Bot's data and the 1-minute program wrote beside it."""
    _layout(tmp_path)
    new = tmp_path / "new" / "pcbp"
    _crypto_bot_data(new)
    _one_min_program(new)
    for r, _ds, fs in os.walk(new):
        for x in [r, *[os.path.join(r, f) for f in fs]]:
            os.chown(x, 900, 900)
    out = _run(tmp_path)
    assert "1-minute PCBP program" in out and "leaving it as it is" in out
    aside = new / mv.SET_ASIDE
    assert (aside / "journal.jsonl").exists() and (aside / "models" / "model_BTCUSD.json").exists()
    assert (aside / "models" / "backup" / "model_BTCUSD.migrated.1.json").exists(), "kept, never deleted"
    assert not (new / "journal.jsonl").exists() and not (new / "models" / "model_BTCUSD.json").exists()
    assert sorted(os.listdir(new / "models")) == ["model_1796669776.joblib"]
    assert _rows(new / "bot.db") == 2058 and (new / "bot.db").stat().st_uid == 10001
    again = _run(tmp_path)
    assert "1-minute" not in again, "running again changes nothing"


@needs_root
def test_volume_with_only_the_1min_program_is_filled_from_the_old_volume(tmp_path):
    _layout(tmp_path)
    _one_min_program(tmp_path / "new" / "pcbp")
    _crypto_bot_data(tmp_path / "old" / "pcbp")
    _age(tmp_path)
    out = _run(tmp_path)
    assert "copied" in out
    new = tmp_path / "new" / "pcbp"
    assert _rows(new / "bot.db") == 2058 and (new / "models" / "model_1796669776.joblib").exists()
    assert (new / mv.SET_ASIDE / "journal.jsonl").exists()


@needs_root
def test_data_one_folder_down_in_the_new_volume_is_lifted(tmp_path):
    _layout(tmp_path)
    new = tmp_path / "new" / "pcbp"
    _crypto_bot_data(new / "data")
    out = _run(tmp_path)
    assert "moved it to the top" in out
    assert _rows(new / "bot.db") == 2058 and (new / "models" / "model_1796669776.joblib").exists()


@needs_root
def test_hub_can_read_the_migrated_pcbp_volume(tmp_path, monkeypatch):
    from app import advisors, config
    _layout(tmp_path)
    new = tmp_path / "new" / "pcbp"
    _crypto_bot_data(new)
    for r, _ds, fs in os.walk(new):
        for x in [r, *[os.path.join(r, f) for f in fs]]:
            os.chmod(x, 0o700 if os.path.isdir(x) else 0o600)
    _run(tmp_path)
    monkeypatch.setattr(config, "PCBP_DATA_DIR", new)
    for up in [tmp_path, *tmp_path.parents]:  # pytest's own temp folders are private; let uid 900 walk down to ours
        if str(up) in ("/", "/tmp"):
            break
        os.chmod(up, os.stat(up).st_mode | 0o011)
    for up in (tmp_path / "new",):
        os.chmod(up, 0o755)
    code = ("import os,sqlite3,sys; os.setgid(900); os.setuid(900); "
            f"c=sqlite3.connect('file:{new}/bot.db?mode=ro', uri=True); print(c.execute('select count(*) from predictions').fetchone()[0]); "
            f"print(len(open('{new}/models/model_1796669776.joblib','rb').read()))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["2058", "12"], "the hub's user (uid 900) reads PCBP's database and models"
    assert advisors.teacher_dir("pcbp") == new


@needs_root
def test_an_old_volume_with_only_the_1min_program_is_not_copied(tmp_path):
    _layout(tmp_path)
    _one_min_program(tmp_path / "old" / "pcbp")
    _age(tmp_path)
    out = _run(tmp_path)
    assert "no Crypto Bot database" in out and "fresh start" in out
    assert os.listdir(tmp_path / "new" / "pcbp") == []
