"""The master learns from its teachers: both bots' real trades and predictions, the exam and graduation."""
import json
import sqlite3

import numpy as np
import pandas as pd

from app import config, teachers
from app.advisors import ALL_FEATURES
from app.features import FEATURES


TRADE_COLS = ("symbol, mode, qty, entry_price, exit_price, entry_ts, exit_ts, fees, pnl, pnl_pct, reason, excluded")


def _teacher_db(bot, trades=(), preds=(), champion=None):
    """A teacher's bot.db in the Crypto Bot's schema (CPTB and PCBP run the same code)."""
    d = config.CPTB_DATA_DIR if bot == "cptb" else config.PCBP_DATA_DIR
    d.mkdir(parents=True, exist_ok=True)
    p = d / "bot.db"
    p.unlink(missing_ok=True)
    con = sqlite3.connect(p)
    con.execute("create table trades (id integer primary key, symbol text, mode text, qty real, entry_price real, "
                "exit_price real, entry_ts integer, exit_ts integer, fees real, pnl real, pnl_pct real, reason text, excluded boolean)")
    con.execute("create table predictions (id integer primary key, symbol text, timeframe text, ts integer, created_at integer, "
                "price real, prob_raw real, prob real, model_version integer, horizon integer, resolve_ts integer, "
                "resolved boolean, outcome integer, net_return real)")  # older schema: no abstain_reason / excluded
    con.execute("create table models (id integer primary key, path text, timeframe text, horizon integer, metrics text, "
                "created_at integer, status text)")
    con.execute("create table settings (key text primary key, value text)")
    con.executemany(f"insert into trades ({TRADE_COLS}) values (?,?,?,?,?,?,?,?,?,?,?,?)", trades)
    con.executemany("insert into predictions (symbol, timeframe, ts, created_at, price, prob_raw, prob, model_version, horizon, "
                    "resolve_ts, resolved, outcome, net_return) values (?,?,?,?,?,?,?,?,?,?,?,?,?)", preds)
    if champion:
        con.execute("insert into models (id, path, timeframe, horizon, metrics, created_at, status) values (?,?,?,?,?,?, 'champion')",
                    champion)
    con.executemany("insert into settings values (?,?)", [("timeframe", json.dumps("4h")),
                                                          ("symbols", json.dumps(["BTC/USD", "ETH/USD"]))])
    con.commit()
    con.close()


def _cptb_db(rows):
    _teacher_db("cptb", rows)


def _frame(sym, start, n, tfs):
    rng = np.random.default_rng(1)
    d = {k: rng.normal(size=n) for k in ALL_FEATURES}
    d.update(ts=start + np.arange(n) * tfs, symbol=sym, source="candle")
    return pd.DataFrame(d)


def test_cptb_trades_become_lessons_seen_through_the_masters_eyes():
    tfs, t0 = 3600, 1_700_000_000
    data = _frame("BTC/USD", t0, 200, tfs)
    entry = t0 + 50 * tfs + 1800  # mid-candle: the master's last closed candle is #49
    _cptb_db([("BTC/USD", "paper", 0.01, 60000, 61200, entry, entry + 86400, 1.0, 11.0, 0.018, "take profit", 0),
              ("BTC/USD", "live", 0.01, 60000, 59000, entry + 3600, entry + 90000, 1.0, -11.0, -0.017, "stop", 0),
              ("BTC/USD", "paper", 0.01, 60000, 70000, entry, entry + 86400, 1.0, 99.0, 0.16, "flagged", 1),
              ("DOGE/USD", "paper", 1, 0.1, 0.11, entry, entry + 86400, 0, 1, 0.1, "no candles", 0),
              ("BTC/USD", "paper", 0.01, 60000, 61000, t0 + 400 * tfs, t0 + 401 * tfs, 0, 1, 0.01, "after data", 0)])
    rows, info = teachers.teacher_trade_samples(data, {"min_edge": 0.006}, tfs)
    assert info["cptb_trades_seen"] == 4, "excluded trades are never lessons"
    assert len(rows) == 2, "a trade with no candle the master saw near its entry is skipped"
    first = rows.sort_values("fwd_ret", ascending=False).iloc[0]
    assert first["ts"] == t0 + 49 * tfs, "features from the last candle that had closed when CPTB bought"
    assert first["y"] == 1.0 and first["source"] == "teacher_cptb_paper"
    assert set(rows["source"]) == {"teacher_cptb_paper", "teacher_cptb_live"}
    for k in FEATURES[:5]:
        assert first[k] == data.loc[49, k]
    off, _ = teachers.teacher_trade_samples(data, {"min_edge": 0.006, "learn_from_teacher_trades": False}, tfs)
    assert off.empty


def test_pcbp_trades_teach_too_like_cptbs():
    tfs, t0 = 3600, 1_700_000_000
    data = _frame("BTC/USD", t0, 200, tfs)
    entry = t0 + 50 * tfs + 1800
    _teacher_db("cptb", [("BTC/USD", "paper", 0.01, 60000, 61200, entry, entry + 86400, 1.0, 11.0, 0.018, "take profit", 0)])
    _teacher_db("pcbp", [("BTC/USD", "paper", 0.01, 60000, 59000, entry, entry + 86400, 1.0, -11.0, -0.017, "stop", 0),
                         ("BTC/USD", "live", 0.01, 60000, 61500, entry + 3600, entry + 90000, 1.0, 14.0, 0.023, "target", 0)])
    rows, info = teachers.teacher_trade_samples(data, {"min_edge": 0.006}, tfs)
    assert info["cptb_trades_seen"] == 1 and info["pcbp_trades_seen"] == 2
    assert set(rows["source"]) == {"teacher_cptb_paper", "teacher_pcbp_paper", "teacher_pcbp_live"}
    loss = rows[rows["source"] == "teacher_pcbp_paper"].iloc[0]
    assert loss["y"] == 0.0 and loss["ts"] == t0 + 49 * tfs
    r = teachers.results(days=100000)
    assert r["bots"]["pcbp"]["n"] == 2 and r["bots"]["cptb"]["n"] == 1


def test_both_teachers_opinions_are_read_from_their_own_predictions():
    from app import advisors
    t0 = 1_700_000_000 - (1_700_000_000 % 14400)
    preds = [("BTC/USD", "4h", t0 + i * 14400, t0 + i * 14400 + 60, 60000, 0.6 + 0.01 * i, 0.5, 54, 6,
              t0 + i * 14400 + 86400, 1, i % 2, 0.01) for i in range(10)]
    _teacher_db("cptb", preds=preds[:5])
    _teacher_db("pcbp", preds=preds, champion=(54, "/data/models/model_1.joblib", "4h", 6,
                                               json.dumps({"holdout": {"auc": 0.561}, "trained_until": t0}), t0))
    advisors._cache.clear()
    snap = advisors.snapshot("pcbp")
    assert snap is not None, advisors.status.get("pcbp")
    assert advisors.status["pcbp"]["predictions"] == 10 and advisors.status["pcbp"]["champion"]["version"] == 54
    T = np.array([t0 + 9 * 14400 + 3600])   # an hour after its last call
    f = advisors.teacher_features("pcbp", "BTC/USD", T, snap, lookback=50)
    assert abs(f["pcbp_p"].iloc[0] - 0.69) < 1e-9, "its raw probability at its latest call"
    assert f["has_pcbp"].iloc[0] == 1.0
    assert abs(f["pcbp_age_h"].iloc[0] - (3600 - 60) / 3600) < 1e-6
    early = advisors.teacher_features("pcbp", "BTC/USD", np.array([t0 - 3600]), snap, lookback=50)
    assert early["has_pcbp"].iloc[0] == 0.0, "no opinion before its first prediction"
    future = advisors.teacher_features("cptb", "BTC/USD", T, advisors.snapshot("cptb"), lookback=50)
    assert future["has_cptb"].iloc[0] == 0.0, "CPTB's last call (21h earlier) is too old to count on 4h candles"
    assert np.isnan(f["pcbp_acc"].iloc[0]), "only 4 outcomes were known by then: too few for a track record"
    later = advisors.teacher_features("pcbp", "BTC/USD", np.array([t0 + 20 * 14400]), snap, lookback=50)
    assert abs(later["pcbp_acc"].iloc[0] - 0.5) < 1e-9, "track record once all 10 were known: right on 5"


def test_exam_grades_each_teacher_on_its_own_hours_and_graduation_needs_a_streak():
    rng = np.random.default_rng(0)
    n = 1500
    y = (rng.random(n) < 0.4).astype(float)
    hold = pd.DataFrame({"y": y, "has_cptb": (rng.random(n) < 0.5).astype(float), "has_pcbp": 1.0,
                         "cptb_p": np.where(rng.random(n) < 0.5, y, rng.random(n)), "pcbp_p": rng.random(n)})
    hold.loc[hold["has_cptb"] == 0, "cptb_p"] = np.nan
    strong = y * 0.6 + rng.random(n) * 0.4
    e = teachers.exam(hold, strong, strong, strong)
    assert e["teachers"]["cptb"]["rows"] == int(hold["has_cptb"].sum())
    assert e["teachers"]["pcbp"]["teacher"] < 0.56, "PCBP's noise here scores like a coin flip"
    assert e["teachers"]["pcbp"]["master_beats_teacher"] is True
    weak = rng.random(n)
    e2 = teachers.exam(hold, weak, weak, weak)
    assert e2["teachers"]["cptb"]["master_beats_teacher"] is False and not e2["passed"]
    g = teachers.graduation([{"judged": 2, "passed": True}, {"judged": 0}, {"judged": 2, "passed": True},
                             {"judged": 2, "passed": True}, {"judged": 2, "passed": False}])
    assert g["streak"] == 3 and g["graduated"], "runs without teacher data don't break the streak"
    assert not teachers.graduation([{"judged": 2, "passed": True}, {"judged": 2, "passed": False}])["graduated"]
