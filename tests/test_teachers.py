"""The master learns from its teachers: CPTB's real trades, PCBP's journal, the exam and graduation."""
import json
import sqlite3

import numpy as np
import pandas as pd

from app import config, teachers
from app.advisors import ALL_FEATURES
from app.features import FEATURES


def _cptb_db(rows):
    p = config.CPTB_DATA_DIR / "bot.db"
    p.unlink(missing_ok=True)
    con = sqlite3.connect(p)
    con.execute("create table trades (id integer primary key, symbol text, mode text, qty real, entry_price real, "
                "exit_price real, entry_ts integer, exit_ts integer, fees real, pnl real, pnl_pct real, reason text, excluded boolean)")
    con.executemany("insert into trades (symbol, mode, qty, entry_price, exit_price, entry_ts, exit_ts, fees, pnl, pnl_pct, reason, excluded) "
                    "values (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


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


def test_pcbp_journal_pairs_into_round_trips_with_costs():
    j = config.PCBP_DATA_DIR / "journal.jsonl"
    ev = [{"ts": 100, "type": "trade", "symbol": "BTC/USD", "side": "buy", "qty": 0.01, "price": 100.0},
          {"ts": 160, "type": "trade", "symbol": "BTC/USD", "side": "buy", "qty": 0.01, "price": 110.0},
          {"ts": 200, "type": "veto", "symbol": "BTC/USD"},
          {"ts": 400, "type": "trade", "symbol": "BTC/USD", "side": "sell", "qty": 0.02, "price": 115.5},
          {"ts": 500, "type": "trade", "symbol": "ETH/USD", "side": "sell", "qty": 1, "price": 5}]  # nothing held
    j.write_text("\n".join(json.dumps(e) for e in ev) + "\nnot json\n")
    rt = teachers.pcbp_round_trips(0.003)
    assert len(rt) == 1
    r = rt.iloc[0]
    assert abs(r["entry_price"] - 105.0) < 1e-9 and abs(r["pnl_pct"] - (0.1 - 0.006)) < 1e-9
    assert r["entry_ts"] == 100 and r["fees_estimated"]


def test_exam_grades_each_teacher_on_its_own_hours_and_graduation_needs_a_streak():
    rng = np.random.default_rng(0)
    n = 1500
    y = (rng.random(n) < 0.4).astype(float)
    hold = pd.DataFrame({"y": y, "has_cptb": (rng.random(n) < 0.5).astype(float), "has_pcbp": 1.0,
                         "cptb_p": np.where(rng.random(n) < 0.5, y, rng.random(n)), "pcbp_mean60": rng.normal(size=n)})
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


def test_hub_reproduces_pcbp_neural_predictions_exactly():
    """The fixture was made by PCBP's own NeuralOnlineModel; the hub's read-only copy must predict identically."""
    from pathlib import Path
    from app import pcbp_compat as pc
    fx = json.loads((Path(__file__).parent / "fixtures" / "pcbp_neural_checkpoint.json").read_text())
    m = pc.PCBPModel(fx["checkpoint"])
    assert m.kind == "neural" and m.info["hidden"] == [16, 8]
    got = m.predict(np.asarray(fx["features"]))
    assert np.allclose(got, fx["predictions"], rtol=0, atol=1e-12)
    linear_only = dict(fx["checkpoint"], kind="linear")
    assert not np.allclose(pc.PCBPModel(linear_only).predict(np.asarray(fx["features"])), fx["predictions"]), \
        "the network part really contributes"
    bad = json.loads(json.dumps(fx["checkpoint"]))
    bad["v"] = bad["v"][:-1]
    import pytest
    with pytest.raises(ValueError):
        pc.PCBPModel(bad)


def test_hub_rebuilds_pcbps_multi_timeframe_inputs_and_predictions_exactly():
    """The fixture was made by PCBP's own engine code (its 12 features + the 5m..1d view, with missing minutes);
    the hub's read-only copy must rebuild the same 52 inputs and the same predictions."""
    from pathlib import Path
    import time as _t
    from app import pcbp_compat as pc
    fx = json.loads((Path(__file__).parent / "fixtures" / "pcbp_mtf_checkpoint.json").read_text())
    m = pc.PCBPModel(fx["checkpoint"])
    assert m.mtf and m.n_features == 52
    bars = pd.DataFrame(fx["bars"], columns=["ts", "open", "high", "low", "close", "volume"])
    t0 = _t.time()
    X = pc.model_inputs(m, bars, 60.0)
    took = _t.time() - t0
    for c in fx["check"]:
        assert np.allclose(X[c["i"]], c["x"], rtol=0, atol=1e-9), c["i"]
    rep = pc.replay(m, bars, 5, 60.0)
    got = rep["pred"].to_numpy()[[c["i"] for c in fx["check"]]]
    assert np.allclose(got, [c["pred"] for c in fx["check"]], rtol=0, atol=1e-12)
    assert took < 5, f"rebuilding {len(bars)} bars took {took:.1f}s"
