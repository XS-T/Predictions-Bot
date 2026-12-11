"""Teachers: CPTB and PCBP keep running and learning on their own Alpaca accounts. This bot (the master) learns
from everything they do, not just what they say:

* their opinions at every candle (advisors.py: CPTB's predictions, PCBP's models run on short candles);
* their real closed trades on their own Alpaca accounts, as labelled training examples: the market as this bot
  saw it at the moment the teacher bought, and what that trade really earned after the teacher's fills and fees;
* their track records, so the master learns when to trust each one.

Every training run also holds an exam on data none of them trained on, comparing the master on its own, the master
with the teachers' inputs, and each teacher alone. When the master on its own beats every teacher run after run,
it has "graduated": it has absorbed what they know and could trade without them. The teachers keep running either
way, so the master keeps learning from them.

Everything here reads the other bots' data READ-ONLY.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

from . import config
from .advisors import ALL_FEATURES, _cptb_connect
from .features import FEATURES

GRAD_RUNS = 3          # consecutive training runs the master must win on its own
GRAD_MARGIN = 0.005    # by at least this much AUC over each teacher
MIN_COVERED = 100      # exam rows a teacher must have had an opinion on, to be judged


# ------------------------------------------------------------------ the teachers' real trades
def cptb_trades() -> pd.DataFrame:
    """CPTB's closed round trips on its own Alpaca account (paper and live). Empty if CPTB can't be read."""
    try:
        con = _cptb_connect()
        try:
            return pd.read_sql_query("select id, symbol, mode, qty, entry_price, exit_price, entry_ts, exit_ts, fees, "
                                     "pnl, pnl_pct, reason, excluded from trades where exit_ts is not null", con)
        finally:
            con.close()
    except Exception:  # noqa: BLE001  (missing mount, CPTB never traded, schema change: learn without it)
        return pd.DataFrame()


def pcbp_round_trips(cost_per_side: float) -> pd.DataFrame:
    """PCBP's trades from its journal (read-only), paired into round trips per coin: buys build a position at an
    average price, a sell closes all or part of it. PCBP's journal has no fees, so `cost_per_side` (this bot's
    Alpaca fee + spread estimate) is taken off each side; those rows say fees_estimated."""
    p = Path(config.PCBP_DATA_DIR) / "journal.jsonl"
    if not p.is_file():
        return pd.DataFrame()
    events = []
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                if '"trade"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("type") == "trade" and e.get("side") in ("buy", "sell"):
                    events.append(e)
    except OSError:
        return pd.DataFrame()
    pos: dict[str, dict] = {}
    rows = []
    for e in sorted(events, key=lambda e: e.get("ts") or 0):
        sym, side = e.get("symbol"), e["side"]
        try:
            qty, price, ts = abs(float(e.get("qty") or 0)), float(e.get("price") or 0), float(e.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if not sym or qty <= 0 or price <= 0:
            continue
        cur = pos.setdefault(sym, {"qty": 0.0, "cost": 0.0, "since": ts})
        if side == "buy":
            if cur["qty"] <= 1e-12:
                cur["since"] = ts
            cur["qty"] += qty
            cur["cost"] += qty * price
        elif cur["qty"] > 1e-12:
            q = min(qty, cur["qty"])
            avg = cur["cost"] / cur["qty"]
            gross = price / avg - 1
            rows.append({"symbol": sym, "mode": e.get("mode", "paper"), "qty": q, "entry_price": avg, "exit_price": price,
                         "entry_ts": cur["since"], "exit_ts": ts, "pnl_pct": gross - 2 * cost_per_side,
                         "pnl": q * avg * (gross - 2 * cost_per_side), "fees_estimated": True})
            cur["cost"] -= q * avg
            cur["qty"] -= q
    return pd.DataFrame(rows)


def teacher_trade_samples(data: pd.DataFrame, st: dict, tfs: int) -> tuple[pd.DataFrame, dict]:
    """CPTB's real trades as training rows for the master. Features = the master's own view of the market at the
    last candle that had closed when CPTB bought; label = whether CPTB's real trade beat the master's minimum edge.

    PCBP's trades are kept out of training: it holds for minutes, the master for up to `horizon_hours`, so its
    results don't describe the trade the master is learning to make. They're on the scoreboard instead."""
    info = {"cptb_trades_seen": 0, "cptb_trades_used": 0}
    if not st.get("learn_from_teacher_trades", True) or data.empty:
        return pd.DataFrame(), info
    T = cptb_trades()
    if T.empty:
        return pd.DataFrame(), info
    T = T[(T["excluded"].fillna(0).astype(int) == 0) & T["pnl_pct"].notna() & T["entry_ts"].notna()]
    info["cptb_trades_seen"] = int(len(T))
    out = []
    for sym, g in T.groupby("symbol"):
        rows = data[data["symbol"] == sym].sort_values("ts")
        if rows.empty:
            continue
        closes = (rows["ts"] + tfs).to_numpy(float)
        idx = np.searchsorted(closes, g["entry_ts"].to_numpy(float), side="right") - 1
        for (_, t), i in zip(g.iterrows(), idx):
            if i < 0 or float(t["entry_ts"]) - closes[i] > 2 * tfs:  # no recent candle: not the market it saw
                continue
            r = rows.iloc[i]
            if any(pd.isna(r.get(k)) for k in FEATURES[:20]):
                continue
            out.append({**{k: r.get(k) for k in ALL_FEATURES}, "ts": int(r["ts"]), "symbol": sym,
                        "fwd_ret": float(t["pnl_pct"]), "y": float(t["pnl_pct"] > st["min_edge"]),
                        "source": f"teacher_cptb_{t['mode'] or 'paper'}"})
    info["cptb_trades_used"] = len(out)
    return pd.DataFrame(out), info


# ------------------------------------------------------------------ the exam
def _auc(y, s) -> float | None:
    y, s = np.asarray(y, float), np.asarray(s, float)
    ok = np.isfinite(s)
    if ok.sum() < MIN_COVERED or len(np.unique(y[ok])) < 2:
        return None
    return round(float(roc_auc_score(y[ok], s[ok])), 4)


def exam(hold: pd.DataFrame, p_alone: np.ndarray, p_with: np.ndarray, p_master: np.ndarray) -> dict:
    """Everyone graded on the same unseen candles, on the master's own definition of a win (its horizon, its
    costs, its stops). For each teacher, only the hours it had an opinion on, so nobody is graded on silence."""
    y = hold["y"].to_numpy(float)
    res = {"rows": int(len(hold)), "master": _auc(y, p_master), "master_alone": _auc(y, p_alone),
           "master_with_teachers": _auc(y, p_with), "teachers": {}}
    for name, has, score in (("cptb", "has_cptb", "cptb_p"), ("pcbp", "has_pcbp", "pcbp_mean60")):
        m = (hold[has].to_numpy(float) > 0) & np.isfinite(hold[score].to_numpy(float))
        t = {"rows": int(m.sum())}
        if m.sum() >= MIN_COVERED and len(np.unique(y[m])) > 1:
            t["teacher"] = _auc(y[m], hold[score].to_numpy(float)[m])
            t["master_alone"] = _auc(y[m], p_alone[m])
            t["master_with_teachers"] = _auc(y[m], p_with[m])
            if t["teacher"] is not None and t["master_alone"] is not None:
                t["master_beats_teacher"] = bool(t["master_alone"] >= t["teacher"] + GRAD_MARGIN)
        else:
            t["note"] = f"needs {MIN_COVERED}+ unseen hours with an opinion from it (has {int(m.sum())})"
        res["teachers"][name] = t
    judged = [t for t in res["teachers"].values() if "master_beats_teacher" in t]
    res["judged"] = len(judged)
    res["passed"] = bool(judged) and all(t["master_beats_teacher"] for t in judged) and len(judged) == 2
    return res


def graduation(history: list[dict]) -> dict:
    """history: exam results of past training runs, newest first. Graduated after GRAD_RUNS passes in a row."""
    streak = 0
    for h in history:
        if not h or not h.get("judged"):
            continue  # runs without enough teacher data don't break or extend the streak
        if h.get("passed"):
            streak += 1
        else:
            break
    return {"streak": streak, "needed": GRAD_RUNS, "graduated": streak >= GRAD_RUNS,
            "rule": f"the master on its own beats each teacher by {GRAD_MARGIN} AUC or more on unseen data, "
                    f"{GRAD_RUNS} training runs in a row"}


# ------------------------------------------------------------------ real results, side by side
def _summ(df: pd.DataFrame, since: float) -> dict:
    if df.empty:
        return {"n": 0}
    d = df[df["exit_ts"] >= since]
    if d.empty:
        return {"n": 0}
    r = d["pnl_pct"].astype(float)
    return {"n": int(len(d)), "win_rate": round(float((r > 0).mean()), 4), "avg_net": round(float(r.mean()), 5),
            "total_pnl": round(float(d["pnl"].astype(float).sum()), 2),
            "avg_hold_h": round(float(((d["exit_ts"] - d["entry_ts"]) / 3600).mean()), 2)}


def results(days: int = 30, cost_per_side: float = 0.003) -> dict:
    """Closed-trade results of all three bots over the same window, each on its own Alpaca account."""
    from sqlalchemy import select
    from .db import Trade, session
    since = time.time() - days * 86400
    with session() as s:
        own = pd.DataFrame([{"symbol": t.symbol, "mode": t.mode, "entry_ts": t.entry_ts, "exit_ts": t.exit_ts,
                             "pnl": t.pnl, "pnl_pct": t.pnl_pct} for t in
                            s.scalars(select(Trade).where(Trade.excluded.is_not(True))).all()])
    c = cptb_trades()
    if not c.empty:
        c = c[c["excluded"].fillna(0).astype(int) == 0]
    p = pcbp_round_trips(cost_per_side)
    out = {"days": days, "bots": {"hub": _summ(own, since), "cptb": _summ(c, since), "pcbp": _summ(p, since)}}
    out["bots"]["pcbp"]["fees_estimated"] = True
    return out
