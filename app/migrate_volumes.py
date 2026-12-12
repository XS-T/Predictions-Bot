"""One-time data migration for the combined stack (runs as the `migrate` service before the bots start).

For each bot (CPTB, PCBP, this hub) it looks at two volumes:
  /old/<bot>  the bot's existing data volume from its old, separate stack (mounted READ-ONLY, never changed)
  /new/<bot>  the volume the combined stack uses

  * new volume already has data           -> left exactly as it is (never overwritten)
  * old volume has data, new one is empty -> copied once: SQLite databases through SQLite's backup API (a
                                             consistent copy), everything else file by file with the same
                                             owner and permissions; verified, then moved into place
  * neither has data                      -> fresh start: the new folder is handed to the bot's user

The copy goes to a temporary folder inside the new volume first and is only moved into place once it's
complete and verified, so a failed run leaves nothing half-copied (the next deploy simply tries again).
If the old bot still looks like it's running (its files changed in the last two minutes), nothing is copied
and the stack stops with an explanation: two copies of a bot must never trade at the same time.

Exit code 0 = done or nothing to do; 1 = a problem the log explains (the bots don't start until it's fixed).
A record of every migration is kept in the hub's volume under .migration/.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT_OLD = Path(os.getenv("MIGRATE_OLD_ROOT", "/old"))
ROOT_NEW = Path(os.getenv("MIGRATE_NEW_ROOT", "/new"))
TMP = ".hub-migrate-tmp"
RECORDS = ".migration"
SQLITE_MAGIC = b"SQLite format 3\x00"
ACTIVE_WINDOW = float(os.getenv("MIGRATE_ACTIVE_WINDOW", "120"))  # seconds

# bot -> (default uid, default gid) of the user its container runs as
BOTS = {
    "hub": (900, 900),      # Predictions Bot
    "cptb": (10001, 10001),
    "pcbp": (10001, 10001), # PCBP runs the same Crypto Bot image as CPTB
}
SET_ASIDE = ".pcbp-1min-program"   # files of the old 1-minute PCBP program, moved here (kept, never deleted)
IGNORE = {TMP, RECORDS, "lost+found", SET_ASIDE}


def log(msg: str):
    print(f"[migrate] {msg}", flush=True)


def entries(d: Path) -> list[str]:
    try:
        return sorted(x for x in os.listdir(d) if x not in IGNORE)
    except FileNotFoundError:
        return []


def is_sqlite(p: Path) -> bool:
    try:
        with open(p, "rb") as f:
            return f.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def sqlite_source(p: Path) -> sqlite3.Connection:
    """Read-only connection to a SQLite file on a read-only mount (works with or without leftover WAL files)."""
    try:
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=30)
        con.execute("select count(*) from sqlite_master").fetchone()
        return con
    except sqlite3.OperationalError:
        if Path(str(p) + "-wal").exists():
            raise
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro&immutable=1", uri=True, timeout=30)
        con.execute("select count(*) from sqlite_master").fetchone()
        return con


def table_counts(con: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
    return {n: con.execute(f'select count(*) from "{n}"').fetchone()[0] for n in names}


def copy_owner(src: Path, dst: Path):
    st = os.lstat(src)
    os.lchown(dst, st.st_uid, st.st_gid)
    if not dst.is_symlink():
        os.chmod(dst, st.st_mode & 0o7777)


def readable_by_hub(new: Path) -> int:
    """The hub reads CPTB's and PCBP's databases and models through a read-only mount, as another user. Make the
    folders and those files world-readable (never secret.key or the initial password)."""
    fixed = 0
    for root, dirs, files in os.walk(new):
        rel_root = Path(root).relative_to(new)
        if rel_root.parts and rel_root.parts[0] in IGNORE:
            dirs[:] = []
            continue
        targets = [(Path(root), 0o755)]
        for f in files:
            rel = rel_root / f
            if (len(rel.parts) == 1 and f.startswith("bot.db")) or (rel.parts[0] == "models" and f.endswith(".joblib")):
                targets.append((Path(root) / f, 0o644))
        for p, need in targets:
            try:
                st = os.lstat(p)
                if not p.is_symlink() and st.st_mode & need != need:
                    os.chmod(p, (st.st_mode | need) & 0o7777)
                    fixed += 1
            except OSError:
                continue
    return fixed


def repair_owner(new: Path, uid: int, gid: int) -> int:
    """Give everything in a bot's volume to the user that bot runs as, readable and writable by it. Old volumes can
    come from containers that ran as another user; their files would then be unreadable to the bot (and to the hub,
    which reads PCBP's models). Only changes what's wrong; returns how many paths it fixed."""
    fixed = 0
    for root, dirs, files in os.walk(new):
        for name in [None, *dirs, *files]:
            p = Path(root) if name is None else Path(root) / name
            try:
                st = os.lstat(p)
                changed = False
                if (st.st_uid, st.st_gid) != (uid, gid):
                    os.lchown(p, uid, gid)
                    changed = True
                if not p.is_symlink():
                    need = 0o700 if p.is_dir() else 0o600
                    if st.st_mode & need != need:
                        os.chmod(p, (st.st_mode | need) & 0o7777)
                        changed = True
                fixed += changed
            except OSError:
                continue
    return fixed


# a bot's data folder is recognised by these; an old volume may hold it one level down (e.g. data/models)
MARKERS = {"hub": ("bot.db",), "cptb": ("bot.db",), "pcbp": ("bot.db",)}

# what the old 1-minute PCBP program kept in its data folder (the Crypto Bot keeps bot.db, secret.key, models/*.joblib)
ONE_MIN_FILES = ("journal.jsonl", "equity.jsonl", "risk_state.json", "control.json", "control.json.tmp")
ONE_MIN_PREFIXES = ("window_", "pending_", "mtf_", "open_trade_", "predictions_")


def _is_1min_file(rel: Path) -> bool:
    if len(rel.parts) == 1:
        n = rel.name
        return n in ONE_MIN_FILES or (n.startswith(ONE_MIN_PREFIXES) and n.endswith((".json", ".jsonl")))
    if rel.parts[0] == "models":
        return (len(rel.parts) == 2 and rel.name.startswith("model_") and rel.suffix == ".json") or rel.parts[1] == "backup"
    return False


def set_aside_1min_program(new: Path, uid: int, gid: int) -> int:
    """PCBP now runs the Crypto Bot code. Files the old 1-minute PCBP program wrote into this volume would sit
    beside (or instead of) the Crypto Bot's data; move them into SET_ASIDE so nothing reads them by mistake. They
    are kept, never deleted. Crypto Bot files (bot.db, secret.key, models/*.joblib) are never touched."""
    moved = 0
    dest_root = new / SET_ASIDE
    for root, dirs, files in os.walk(new):
        rel_root = Path(root).relative_to(new)
        if rel_root.parts and rel_root.parts[0] in IGNORE:
            dirs[:] = []
            continue
        if rel_root == Path("models") and "backup" in dirs:
            dirs.remove("backup")
            src = new / "models" / "backup"
            dst = dest_root / "models" / "backup"
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                dst = dst.with_name(f"backup-{int(time.time())}")
            os.rename(src, dst)
            moved += 1
        for f in files:
            rel = rel_root / f
            if not _is_1min_file(rel):
                continue
            dst = dest_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                dst = dst.with_name(f"{dst.stem}.{int(time.time())}{dst.suffix}")
            os.rename(new / rel, dst)
            moved += 1
    if moved:
        for root, dirs, files in os.walk(dest_root):
            for name in [None, *dirs, *files]:
                p = Path(root) if name is None else Path(root) / name
                try:
                    os.lchown(p, uid, gid)
                except OSError:
                    pass
    return moved


def lift_nested(bot: str, new: Path) -> str | None:
    """An earlier copy may have put a bot's data one level down (data/bot.db). Move it to the volume root, where
    the bot looks, unless the root already has its own database."""
    if any((new / m).exists() for m in MARKERS[bot]):
        return None
    for sub in ("data", "app/data"):
        src = new / sub
        if any((src / m).exists() for m in MARKERS[bot]):
            for name in os.listdir(src):
                target = new / name
                if target.exists():
                    if target.is_dir() and (src / name).is_dir():
                        for inner in os.listdir(src / name):
                            if not (target / inner).exists():
                                os.rename(src / name / inner, target / inner)
                        continue
                    continue
                os.rename(src / name, target)
            return sub
    return None


def data_root(bot: str, old: Path) -> Path:
    if any((old / m).exists() for m in MARKERS[bot]):
        return old
    for sub in ("data", "app/data"):
        if any((old / sub / m).exists() for m in MARKERS[bot]):
            log(f"{bot}: its data is in '{sub}/' inside the old volume; copying from there")
            return old / sub
    return old


def recently_active(old: Path) -> list[str]:
    """Files the old bot changed in the last ACTIVE_WINDOW seconds (a sign it's still running)."""
    now, hits = time.time(), []
    for root, _dirs, files in os.walk(old):
        for f in files:
            if f.endswith("-shm"):
                continue  # SQLite's shared-memory file is touched by readers too
            p = Path(root) / f
            try:
                if now - p.stat().st_mtime < ACTIVE_WINDOW:
                    hits.append(str(p.relative_to(old)))
            except OSError:
                pass
    return hits


def copy_bot(old: Path, new: Path) -> dict:
    """Copy old -> new/TMP, verify, then move into place. Returns a summary."""
    tmp = new / TMP
    if tmp.exists():
        shutil.rmtree(tmp)  # an earlier attempt didn't finish: start over cleanly
    tmp.mkdir()
    files = dbs = 0
    size = 0
    checks = {}
    for root, dirs, fnames in os.walk(old):
        rel = Path(root).relative_to(old)
        dirs[:] = [d for d in dirs if not (rel == Path(".") and d in IGNORE)]
        tdir = tmp / rel
        tdir.mkdir(parents=True, exist_ok=True)
        copy_owner(Path(root), tdir)
        for f in fnames:
            src, dst = Path(root) / f, tdir / f
            if rel == Path(".") and f in IGNORE:
                continue
            if f.endswith(("-wal", "-shm", "-journal")) and (Path(root) / f.rsplit("-", 1)[0]).exists():
                continue  # folded into the database copy below
            if src.is_symlink():
                os.symlink(os.readlink(src), dst)
            elif is_sqlite(src):
                s_con = sqlite_source(src)
                d_con = sqlite3.connect(dst)
                s_con.backup(d_con)
                before = table_counts(s_con)
                ok = d_con.execute("pragma integrity_check").fetchone()[0]
                after = table_counts(d_con)
                d_con.close()
                s_con.close()
                if ok != "ok" or before != after:
                    raise RuntimeError(f"database check failed for {rel / f}: integrity={ok}, rows {before} -> {after}")
                checks[str(rel / f)] = {"tables": len(after), "rows": sum(after.values())}
                dbs += 1
            elif src.is_file():
                shutil.copyfile(src, dst)
                if dst.stat().st_size != src.stat().st_size:
                    raise RuntimeError(f"size mismatch copying {rel / f}")
                os.utime(dst, (src.stat().st_atime, src.stat().st_mtime))
            else:
                continue  # sockets, fifos: nothing a bot keeps
            copy_owner(src, dst)
            files += 1
            size += dst.lstat().st_size
    # verified: move everything from the temp folder into the volume root
    for name in os.listdir(tmp):
        os.rename(tmp / name, new / name)
    tmp.rmdir()
    copy_owner(old, new)
    return {"files": files, "databases": dbs, "bytes": size, "database_checks": checks}


def migrate_one(bot: str, records: Path) -> bool:
    old, new = ROOT_OLD / bot, ROOT_NEW / bot
    uid, gid = (int(os.getenv(f"{bot.upper()}_UID", BOTS[bot][0])), int(os.getenv(f"{bot.upper()}_GID", BOTS[bot][1])))
    record = records / f"{bot}.json"
    if not new.exists():
        log(f"{bot}: no volume mounted at {new}, skipping")
        return True
    if (new / TMP).exists() and not entries(new):
        shutil.rmtree(new / TMP)
        log(f"{bot}: cleared an unfinished earlier attempt")
    if bot == "pcbp":
        n = set_aside_1min_program(new, uid, gid)
        if n:
            log(f"pcbp: moved {n} file(s) of the old 1-minute PCBP program into {SET_ASIDE}/ (kept; PCBP now runs the "
                f"Crypto Bot code and doesn't read them)")
        sub = lift_nested(bot, new)
        if sub:
            log(f"pcbp: its Crypto Bot data was in '{sub}/' inside its volume; moved it to the top, where the bot reads it")
        if not (new / "bot.db").exists() and entries(new) and set(entries(new)) <= {"models"} \
                and not any((new / "models").iterdir()):
            os.rmdir(new / "models")   # only the 1-minute program's empty models/ is left: treat as empty
    if entries(new):
        log(f"{bot}: its volume already has data, leaving it as it is")
        n = repair_owner(new, uid, gid)
        if n:
            log(f"{bot}: gave {n} file(s)/folder(s) to uid {uid} so the bot can read and write them")
        if bot in ("cptb", "pcbp") and readable_by_hub(new):
            log(f"{bot}: made its database and models readable to the hub (read-only)")
        if not record.exists():
            write_record(record, {"bot": bot, "result": "kept existing data", "at": time.time()})
        return True
    if bot == "pcbp" and entries(old) and not (data_root(bot, old) / "bot.db").exists():
        log("pcbp: the old volume holds no Crypto Bot database (bot.db), only files of the old 1-minute PCBP program; "
            "those aren't copied. If your PCBP history is elsewhere, set OLD_PCBP_VOLUME to that volume and redeploy.")
        old = old / ".nothing"   # treated as empty below
    if not entries(old):
        os.chown(new, uid, gid)
        os.chmod(new, 0o755)
        log(f"{bot}: nothing to migrate (fresh start); folder handed to uid {uid}")
        if not record.exists():
            write_record(record, {"bot": bot, "result": "fresh start", "at": time.time()})
        return True
    active = recently_active(old)
    if active and os.getenv("MIGRATE_IGNORE_RUNNING", "").lower() not in ("1", "yes", "true"):
        log(f"{bot}: the OLD {bot.upper()} still looks like it's running ({', '.join(active[:3])} changed in the "
            f"last {int(ACTIVE_WINDOW)}s). Stop or remove its old stack (KEEP its volume), wait two minutes and "
            f"redeploy. Nothing was copied.")
        return False
    log(f"{bot}: copying its existing data (the original is mounted read-only and isn't changed)...")
    t0 = time.time()
    try:
        summary = copy_bot(data_root(bot, old), new)
        summary["ownership_fixed"] = repair_owner(new, uid, gid)
        if bot in ("cptb", "pcbp"):
            readable_by_hub(new)
    except Exception as e:
        log(f"{bot}: migration FAILED: {type(e).__name__}: {e}. Nothing was moved into place; "
            f"the original data is untouched. Fix the cause and redeploy.")
        shutil.rmtree(new / TMP, ignore_errors=True)
        return False
    summary.update(bot=bot, result="copied from the old volume", source=os.getenv(f"OLD_{bot.upper()}_VOLUME", ""),
                   at=time.time(), seconds=round(time.time() - t0, 1))
    write_record(record, summary)
    log(f"{bot}: copied {summary['files']} files ({summary['bytes'] / 1e6:.1f} MB, {summary['databases']} "
        f"database(s) checked row by row) in {summary['seconds']}s")
    return True


def write_record(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    hub_uid, hub_gid = BOTS["hub"]
    os.chown(path.parent, hub_uid, hub_gid)
    os.chown(path, hub_uid, hub_gid)


def main() -> int:
    records = ROOT_NEW / "hub" / RECORDS
    ok = True
    # the hub first, so its migration records land in its (possibly just-copied) volume
    for bot in ("hub", "cptb", "pcbp"):
        ok = migrate_one(bot, records) and ok
    log("done" if ok else "stopped: see the messages above. The bots won't start until this succeeds.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
