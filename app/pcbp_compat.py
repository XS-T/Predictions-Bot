"""Read-only PCBP compatibility: load PCBP's saved models and reproduce its predictions.

PCBP (github.com/XS-T/PCBP) keeps one online ridge model per coin in
<data_dir>/models/model_<SYM>.json and predicts the log return `horizon_bars` bars ahead from 12 inputs built
from its bar window. This module rebuilds those 12 inputs for a whole series of bars at once (vectorised, so a
month of 1-minute bars takes milliseconds) and applies PCBP's own standardisation and weights.

It never writes PCBP's files. The maths mirrors pcbp/features.py::build_features and pcbp/model.py::predict
(model VERSION 3), plus pcbp/neural.py for PCBP's online neural network (checkpoint kind "neural": the linear
path plus y_scale * a tanh network); tests compare it against predictions made by PCBP's own code.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

FEATURE_DIM = 12
WARMUP = 30  # PCBP needs 30 bars in its window before it predicts


def symbol_from_file(name: str) -> str | None:
    """model_BTC_USD.json -> BTC/USD (PCBP replaces every non-alphanumeric character with '_')."""
    if not (name.startswith("model_") and name.endswith(".json")):
        return None
    key = name[len("model_"):-len(".json")]
    if "_" not in key:
        return None
    base, _, quote = key.rpartition("_")
    return f"{base}/{quote}"


def file_for_symbol(symbol: str) -> str:
    return "model_" + "".join(c if c.isalnum() else "_" for c in symbol) + ".json"


class PCBPModel:
    """The parts of a PCBP checkpoint needed to predict (weights + its running standardisation)."""

    def __init__(self, d: dict, path: str = "", mtime: float = 0.0):
        self.n_features = int(d["n_features"])
        self.w = np.asarray(d["w"], dtype=float)
        self.b = float(d["b"])
        self.f_mean = np.asarray(d["f_mean"], dtype=float)
        self.f_m2 = np.asarray(d["f_m2"], dtype=float)
        self.f_count = float(d.get("f_count", 1.0))
        if not math.isfinite(self.f_count) or self.f_count <= 0:
            self.f_count = 1.0
        if (self.n_features != FEATURE_DIM or self.w.shape != (FEATURE_DIM,) or self.f_mean.shape != (FEATURE_DIM,)
                or self.f_m2.shape != (FEATURE_DIM,) or not np.isfinite(self.w).all()
                or not np.isfinite(self.f_mean).all() or not np.isfinite(self.f_m2).all() or not math.isfinite(self.b)):
            raise ValueError("PCBP checkpoint has the wrong shape or non-finite values")
        self.kind = "neural" if d.get("kind") == "neural" else "linear"
        self.W, self.Bh, self.v, self.y_scale = [], [], None, 0.0
        if self.kind == "neural":
            hid = [int(h) for h in d.get("hidden") or []]
            sizes = [FEATURE_DIM, *hid]
            self.W = [np.asarray(x, dtype=float) for x in d["W"]]
            self.Bh = [np.asarray(x, dtype=float) for x in d["Bh"]]
            self.v = np.asarray(d["v"], dtype=float)
            self.y_scale = float(d.get("y_scale", 0.0))
            if (not hid or len(self.W) != len(hid) or len(self.Bh) != len(hid)
                    or any(w.shape != (a, b) for w, a, b in zip(self.W, sizes, sizes[1:]))
                    or any(b.shape != (h,) for b, h in zip(self.Bh, hid)) or self.v.shape != (hid[-1],)
                    or not all(np.isfinite(x).all() for x in (*self.W, *self.Bh, self.v))
                    or not math.isfinite(self.y_scale)):
                raise ValueError("PCBP neural checkpoint has the wrong shape or non-finite values")
        st = d.get("stats", {}) or {}
        recent = [int(v) for v in st.get("recent_outcomes", []) if v in (0, 1)]
        hits, misses = int(st.get("directional_hits", 0)), int(st.get("directional_misses", 0))
        self.info = {
            "version": d.get("version"), "saved_at": d.get("saved_at"), "path": path, "mtime": mtime,
            "n_updates": int(st.get("n_updates", 0)), "learning_rate": d.get("lr"), "l2_reg": d.get("l2_reg"),
            "accuracy": hits / (hits + misses) if hits + misses else None,
            "rolling_accuracy": sum(recent) / len(recent) if recent else None, "outcomes": hits + misses,
            "kind": self.kind, "hidden": [int(h) for h in d.get("hidden") or []] if self.kind == "neural" else [],
        }

    def standardise(self, X: np.ndarray) -> np.ndarray:
        var = self.f_m2 / max(self.f_count - 1.0, 1.0)
        return np.clip((X - self.f_mean) / np.sqrt(var + 1e-8), -10.0, 10.0)

    def predict(self, X: np.ndarray) -> np.ndarray:
        """Predicted log return over PCBP's horizon, one per row of raw features."""
        Z = self.standardise(X)
        out = Z @ self.w + self.b
        if self.kind == "neural":
            H = Z
            for W, B in zip(self.W, self.Bh):
                H = np.tanh(H @ W + B)
            out = out + self.y_scale * (H @ self.v)
        return out


def load_models(data_dir: str | Path) -> dict[str, PCBPModel]:
    """Every readable PCBP model under data_dir/models, keyed by coin. Broken files are skipped, not fatal."""
    out = {}
    mdir = Path(data_dir) / "models"
    if not mdir.is_dir():
        return out
    for p in sorted(mdir.glob("model_*.json")):
        sym = symbol_from_file(p.name)
        if not sym:
            continue
        try:
            out[sym] = PCBPModel(json.loads(p.read_text(encoding="utf-8")), str(p), os.path.getmtime(p))
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
    return out


def _safe(a: np.ndarray) -> np.ndarray:
    a = np.where(np.isfinite(a), a, 0.0)
    return np.clip(a, -50.0, 50.0)


def build_features(bars: pd.DataFrame) -> np.ndarray:
    """PCBP's 12 inputs for EVERY bar (row i uses bars up to and including i). Rows before the 30-bar warm-up
    are NaN. `bars` needs open/high/low/close/volume columns in time order."""
    c = bars["close"].to_numpy(float)
    h = bars["high"].to_numpy(float)
    lo = bars["low"].to_numpy(float)
    v = bars["volume"].to_numpy(float)
    n = len(c)
    F = np.full((n, FEATURE_DIM), np.nan)
    if n < WARMUP:
        return F
    logc = np.log(np.maximum(c, 1e-12))
    r = np.r_[np.nan, np.diff(logc)]            # r[i] = return into bar i
    rs = pd.Series(r)
    m5 = rs.rolling(5).mean().to_numpy()
    m10 = rs.rolling(10).mean().to_numpy()
    s10 = rs.rolling(10).std(ddof=0).to_numpy()
    F[:, 0] = r
    F[:, 1] = m5
    F[:, 2] = m10
    F[:, 3] = s10
    F[:, 4] = (r - m10) / (s10 + 1e-9)
    cs = np.maximum(c, 1e-12)
    F[5:, 5] = np.log(c[5:] / cs[:-5])
    F[20:, 6] = np.log(c[20:] / cs[:-20])
    rng = np.maximum(h - lo, 1e-12)
    F[:, 7] = rng / np.maximum(c, 1e-12)
    F[:, 8] = ((c - lo) / rng - 0.5) * 2.0
    vs = pd.Series(v)
    vm, vsd = vs.rolling(20).mean().to_numpy(), vs.rolling(20).std(ddof=0).to_numpy()
    F[:, 9] = (v - vm) / (vsd + 1e-9)
    # lag-1 autocorrelation over the last 20 returns: a = r[i-19..i-1], b = r[i-18..i]
    if n > 20:
        W = sliding_window_view(r[1:], 20)      # window k covers r[k+1 .. k+20]
        a, b = W[:, :-1], W[:, 1:]
        cov = ((a - a.mean(1, keepdims=True)) * (b - b.mean(1, keepdims=True))).mean(1)
        ac = cov / (a.std(1) * b.std(1) + 1e-12)
        F[20:, 10] = ac
    # RSI(14) on the last 15 closes, mapped to [-1, 1]
    if n > 14:
        d = sliding_window_view(np.diff(c), 14)  # window k covers diffs into bars k+1 .. k+14
        gain = np.where(d > 0, d, 0.0).mean(1)
        loss = np.where(d < 0, -d, 0.0).mean(1)
        with np.errstate(divide="ignore", invalid="ignore"):
            rsi = 100.0 - 100.0 / (1.0 + gain / loss)
        val = np.where(loss < 1e-12, np.where(gain > 0, 1.0, 0.0), (rsi - 50.0) / 50.0)
        F[14:, 11] = val
    F = _safe(F)
    F[:WARMUP - 1] = np.nan
    return F


def replay(model: PCBPModel, bars: pd.DataFrame, horizon_bars: int, bar_seconds: float) -> pd.DataFrame:
    """PCBP's prediction at every bar, plus what actually happened over its horizon (for its track record).
    Columns: ts, pred, actual (NaN until the horizon has passed), matures_at."""
    F = build_features(bars)
    ok = ~np.isnan(F).any(1)
    pred = np.full(len(bars), np.nan)
    if ok.any():
        pred[ok] = model.predict(F[ok])
    ts = bars["ts"].to_numpy(float)
    matures = ts + horizon_bars * bar_seconds
    # PCBP learns from the first bar at or after maturity, against the close it predicted from
    j = np.searchsorted(ts, matures, side="left")
    c = bars["close"].to_numpy(float)
    actual = np.full(len(bars), np.nan)
    has = j < len(ts)
    actual[has] = np.log(np.maximum(c[j[has]], 1e-12) / np.maximum(c[has], 1e-12))
    known_at = np.where(has, ts[np.minimum(j, len(ts) - 1)], np.inf)
    return pd.DataFrame({"ts": ts, "pred": pred, "actual": actual, "known_at": known_at})
