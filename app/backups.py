"""Backups of all three bots' data, made by the hub (it can read CPTB's and PCBP's volumes, read-only).

  /backups/<YYYY-MM-DD_HHMMSS>/hub.tar.gz, cptb.tar.gz, pcbp.tar.gz, manifest.json

Each SQLite database goes in through SQLite's backup API (a consistent copy even while the bot writes to it) and
is integrity-checked; other files keep their owner and permissions. The manifest records sizes, SHA-256 sums and
database row counts. Old backups are pruned after `backup_keep_days`. Files the hub isn't allowed to read (CPTB's
session key: it only signs logins and is recreated if missing) are listed in the manifest as skipped.
1-minute candles are left out of the database copies: they're most of each database's size and every bot downloads
them from Alpaca again after a restore. Archives are streamed from disk, never read into memory.

Restore (stack stopped, run as root; see the runbook in deploy/README.md):
  python -m app.backups restore <backup name> <hub|cptb|pcbp> <target folder>
The target's current contents are moved to <target>/.pre-restore-<timestamp>/ first, so a restore is reversible.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from . import config

BACKUP_DIR = Path(os.getenv("BACKUP_DIR", "/backups"))
SQLITE_MAGIC = b"SQLite format 3\x00"
SKIP_DIRS = {".hub-migrate-tmp", "lost+found"}
_state = {"running": False, "last": None}
_lock = threading.Lock()


def sources() -> dict[str, Path]:
    return {"hub": config.DATA_DIR, "cptb": config.CPTB_DATA_DIR, "pcbp": config.PCBP_DATA_DIR}


def _is_sqlite(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def _sqlite_ro(p: Path) -> sqlite3.Connection:
    try:
        c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=30)
        c.execute("select count(*) from sqlite_master").fetchone()
        return c
    except sqlite3.OperationalError:
        if Path(str(p) + "-wal").exists():
            raise
        c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro&immutable=1", uri=True, timeout=30)
        c.execute("select count(*) from sqlite_master").fetchone()
        return c


def _rows(con) -> dict[str, int]:
    names = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    return {n: con.execute(f'select count(*) from "{n}"').fetchone()[0] for n in names}


def _add_file(tar: tarfile.TarFile, path: Path, arc: str, content: Path | None = None):
    """Add `path` (its owner, mode and time) to the archive, with the bytes of `content` if given (a database
    copy). Streamed from disk: a bot's database can be gigabytes, and reading it into memory could get the hub
    killed for memory in the middle of the night."""
    st = os.lstat(path)
    ti = tarfile.TarInfo(arc)
    ti.uid, ti.gid, ti.mode, ti.mtime = st.st_uid, st.st_gid, st.st_mode & 0o7777, int(st.st_mtime)
    src = content or path
    ti.size = os.path.getsize(src)
    with open(src, "rb") as f:
        tar.addfile(ti, f)
    return ti.size


# re-downloaded from Alpaca after a restore, and most of a database's size: left out of backups
REFETCHABLE_TABLES = ("minute_candles",)


def _drop_refetchable(con: sqlite3.Connection) -> dict:
    have = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    left_out = {}
    for t in REFETCHABLE_TABLES:
        if t in have:
            left_out[t] = con.execute(f"select count(*) from {t}").fetchone()[0]
            con.execute(f"delete from {t}")
    if left_out:
        con.commit()
        con.execute("vacuum")
    return left_out


def archive(bot: str, src: Path, dest: Path) -> dict:
    """One bot's folder -> dest (tar.gz). Returns its manifest entry."""
    info = {"bot": bot, "source": str(src), "files": 0, "bytes": 0, "databases": {}, "skipped": []}
    if not src.is_dir():
        info["skipped"].append(f"{src} not mounted")
        return info
    tmp = dest.with_suffix(".partial")
    with tarfile.open(tmp, "w:gz") as tar:
        for root, dirs, files in os.walk(src):
            rel_root = Path(root).relative_to(src)
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".pre-restore-"))
            if rel_root != Path("."):
                st = os.lstat(root)
                ti = tarfile.TarInfo(str(rel_root))
                ti.type, ti.uid, ti.gid, ti.mode, ti.mtime = tarfile.DIRTYPE, st.st_uid, st.st_gid, st.st_mode & 0o7777, int(st.st_mtime)
                tar.addfile(ti)
            for f in sorted(files):
                p, arc = Path(root) / f, str(rel_root / f)
                if f.endswith(("-wal", "-shm", "-journal", ".partial", ".tmp")) or not p.is_file() or p.is_symlink():
                    continue
                if not os.access(p, os.R_OK):
                    info["skipped"].append(f"{arc} (not readable by the hub)")
                    continue
                try:
                    if _is_sqlite(p):
                        # the copy goes next to the archives (on disk), never to /tmp, which may be memory
                        with tempfile.TemporaryDirectory(dir=dest.parent) as td:
                            copy = Path(td) / "db"
                            s, d = _sqlite_ro(p), sqlite3.connect(copy)
                            s.backup(d)
                            s.close()
                            ok = d.execute("pragma integrity_check").fetchone()[0]
                            left_out = _drop_refetchable(d)
                            rows = _rows(d)
                            d.close()
                            if ok != "ok":
                                raise RuntimeError(f"integrity check failed for {arc}: {ok}")
                            info["bytes"] += _add_file(tar, p, arc, copy)
                            info["databases"][arc] = {"tables": len(rows), "rows": sum(rows.values())}
                            if left_out:
                                info["databases"][arc]["left_out"] = left_out
                    else:
                        info["bytes"] += _add_file(tar, p, arc)
                    info["files"] += 1
                except (OSError, sqlite3.Error) as e:
                    info["skipped"].append(f"{arc} ({type(e).__name__}: {e})"[:200])
    os.replace(tmp, dest)
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    info.update(archive=dest.name, archive_bytes=dest.stat().st_size, sha256=h.hexdigest())
    with tarfile.open(dest, "r:gz") as t:  # verify it reads back
        info["verified_members"] = len(t.getmembers())
    return info


def run_backup(reason: str = "scheduled") -> dict:
    """Back up every bot now. Returns the manifest (also written next to the archives)."""
    with _lock:
        if _state["running"]:
            raise RuntimeError("a backup is already running")
        _state["running"] = True
    t0 = time.time()
    name = time.strftime("%Y-%m-%d_%H%M%S")
    out = BACKUP_DIR / name
    manifest = {"name": name, "reason": reason, "started_at": t0, "bots": {}, "ok": False}
    try:
        out.mkdir(parents=True, exist_ok=False)
        for bot, src in sources().items():
            manifest["bots"][bot] = archive(bot, Path(src), out / f"{bot}.tar.gz")
        manifest["ok"] = all(b.get("archive") for b in manifest["bots"].values() if "not mounted" not in " ".join(b["skipped"]))
        manifest["seconds"] = round(time.time() - t0, 1)
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
        prune()
        return manifest
    except Exception as e:
        manifest["error"] = f"{type(e).__name__}: {e}"
        try:
            (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
        except OSError:
            pass
        return manifest
    finally:
        with _lock:
            _state["running"], _state["last"] = False, manifest


def prune(keep_days: int | None = None):
    from .db import get_setting
    keep = int(keep_days if keep_days is not None else get_setting("backup_keep_days", 14))
    cutoff = time.time() - keep * 86400
    sets = list_backups()
    for b in sets[3:]:  # always keep the newest three, whatever the age
        if b["started_at"] and b["started_at"] < cutoff:
            shutil.rmtree(BACKUP_DIR / b["name"], ignore_errors=True)


def list_backups() -> list[dict]:
    out = []
    if not BACKUP_DIR.is_dir():
        return out
    for d in sorted(BACKUP_DIR.iterdir(), reverse=True):
        mf = d / "manifest.json"
        if not d.is_dir() or not mf.exists():
            continue
        try:
            m = json.loads(mf.read_text())
        except (OSError, ValueError):
            continue
        out.append({"name": d.name, "started_at": m.get("started_at"), "ok": m.get("ok"), "reason": m.get("reason"),
                    "seconds": m.get("seconds"), "error": m.get("error"),
                    "bots": {k: {"files": v.get("files"), "bytes": v.get("archive_bytes"), "archive": v.get("archive"),
                                 "databases": v.get("databases"), "skipped": v.get("skipped")}
                             for k, v in (m.get("bots") or {}).items()}})
    return out


def status() -> dict:
    sets = list_backups()
    try:
        du = shutil.disk_usage(BACKUP_DIR)
        disk = {"free": du.free, "total": du.total}
    except OSError:
        disk = None
    return {"dir": str(BACKUP_DIR), "running": _state["running"], "latest": sets[0] if sets else None,
            "count": len(sets), "disk": disk}


def restore(name: str, bot: str, target: Path) -> dict:
    """Restore one bot's archive into `target` (its data folder). Run with the bot stopped, as root."""
    arc = BACKUP_DIR / name / f"{bot}.tar.gz"
    if not arc.exists():
        raise SystemExit(f"no backup {arc}")
    target.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    keep = target / f".pre-restore-{stamp}"
    moved = [x for x in os.listdir(target) if not x.startswith(".pre-restore-") and x != "lost+found"]
    if moved:
        keep.mkdir()
        for x in moved:
            os.rename(target / x, keep / x)
    with tarfile.open(arc, "r:gz") as t:
        for m in t.getmembers():  # refuse anything that would land outside the target
            dest = (target / m.name).resolve()
            if not str(dest).startswith(str(target.resolve())) or m.issym() or m.islnk():
                raise SystemExit(f"unsafe entry in archive: {m.name}")
        t.extractall(target, numeric_owner=True, filter="fully_trusted" if hasattr(tarfile, "data_filter") else None)
    return {"restored": str(arc), "into": str(target), "previous_contents": str(keep) if moved else None}


if __name__ == "__main__":  # python -m app.backups restore <name> <bot> <target>  |  python -m app.backups run
    args = sys.argv[1:]
    if args[:1] == ["run"]:
        print(json.dumps(run_backup("manual (command line)"), indent=2))
    elif args[:1] == ["restore"] and len(args) == 4:
        print(json.dumps(restore(args[1], args[2], Path(args[3])), indent=2))
    elif args[:1] == ["list"]:
        for b in list_backups():
            print(b["name"], "ok" if b["ok"] else "FAILED", {k: v["bytes"] for k, v in b["bots"].items()})
    else:
        raise SystemExit("usage: python -m app.backups run | list | restore <name> <hub|cptb|pcbp> <target folder>")
