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
MTF_DIM = 40  # pcbp.mtf: 5 candle sizes x 8 measurements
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
        if self.n_features not in (FEATURE_DIM, FEATURE_DIM + MTF_DIM):
            raise ValueError(f"PCBP checkpoint has {self.n_features} inputs (expected {FEATURE_DIM} or {FEATURE_DIM + MTF_DIM})")
        self.mtf = self.n_features == FEATURE_DIM + MTF_DIM
        self.w = np.asarray(d["w"], dtype=float)
        self.b = float(d["b"])
        self.f_mean = np.asarray(d["f_mean"], dtype=float)
        self.f_m2 = np.asarray(d["f_m2"], dtype=float)
        try:  # one count for every input, or one per input (inputs added later have their own)
            fc = np.broadcast_to(np.asarray(d.get("f_count", 1.0), dtype=float), (self.n_features,)).copy()
        except (TypeError, ValueError):
            fc = np.ones(self.n_features)
        self.f_count = np.where(np.isfinite(fc) & (fc > 0), fc, 1.0)
        N = self.n_features
        if (self.w.shape != (N,) or self.f_mean.shape != (N,)
                or self.f_m2.shape != (N,) or not np.isfinite(self.w).all()
                or not np.isfinite(self.f_mean).all() or not np.isfinite(self.f_m2).all() or not math.isfinite(self.b)):
            raise ValueError("PCBP checkpoint has the wrong shape or non-finite values")
        self.kind = "neural" if d.get("kind") == "neural" else "linear"
        self.W, self.Bh, self.v, self.y_scale = [], [], None, 0.0
        if self.kind == "neural":
            hid = [int(h) for h in d.get("hidden") or []]
            sizes = [N, *hid]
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
        var = self.f_m2 / np.maximum(self.f_count - 1.0, 1.0)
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


def diagnose(data_dir: str | Path) -> str:
    """Why no PCBP model could be read, in plain words (for the dashboard)."""
    root = Path(data_dir)
    mdir = root / "models"
    try:
        if not root.exists():
            return f"{root} doesn't exist: PCBP's data volume isn't mounted into the hub"
        listing = sorted(os.listdir(root))
    except PermissionError:
        st = root.stat()
        return f"no permission to open {root} (owned by uid {st.st_uid}, mode {oct(st.st_mode & 0o777)}; the hub runs as uid {os.getuid()})"
    if not mdir.is_dir():
        found = ", ".join(listing[:8]) or "nothing"
        return (f"{mdir} doesn't exist; {root} holds: {found}. PCBP hasn't saved a model yet, or its data was "
                f"copied into a subfolder")
    try:
        files = sorted(p for p in mdir.glob("model_*.json"))
    except PermissionError:
        st = mdir.stat()
        return f"no permission to open {mdir} (owned by uid {st.st_uid}; the hub runs as uid {os.getuid()})"
    if not files:
        return f"{mdir} has no model_<coin>.json files yet (PCBP saves them once it has bars)"
    problems = []
    for p in files[:6]:
        try:
            PCBPModel(json.loads(p.read_text(encoding="utf-8")), str(p), os.path.getmtime(p))
        except PermissionError:
            st = p.stat()
            problems.append(f"{p.name}: no permission (owned by uid {st.st_uid}, mode {oct(st.st_mode & 0o777)}; "
                            f"the hub runs as uid {os.getuid()})")
        except Exception as e:  # noqa: BLE001
            problems.append(f"{p.name}: can't be read as a PCBP model ({type(e).__name__}: {str(e)[:120]})")
    return "; ".join(problems) or "unknown"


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


# ---------------------------------------------------------------- PCBP's multi-timeframe view (pcbp/mtf.py)
MTF_TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
MTF_NAMES = ["r1", "r4", "r16", "vol16", "rsi14", "ema20_d", "range_pos20", "vol_z"]
MTF_KEEP = 120


def _mclip(x: float) -> float:
    return float(np.clip(x, -50.0, 50.0)) if math.isfinite(x) else 0.0


def mtf_candle_features(o, h, lo, c, v) -> list[float]:
    """Mirror of pcbp.mtf.candle_features (same order of operations, so the numbers match exactly)."""
    n = len(c)
    out = [0.0] * len(MTF_NAMES)
    if n < 2:
        return out
    lc = np.log(np.maximum(c, 1e-12))
    lr = np.diff(lc)
    out[0] = _mclip(lc[-1] - lc[-2])
    if n > 4:
        out[1] = _mclip(lc[-1] - lc[-5])
    if n > 16:
        out[2] = _mclip(lc[-1] - lc[-17])
        out[3] = _mclip(float(np.std(lr[-16:], ddof=1)))
    if n > 15:
        up = dn = 0.0
        a = 1.0 / 14
        first = True
        for d in lr:
            u, w = max(d, 0.0), max(-d, 0.0)
            if first:
                up, dn, first = u, w, False
            else:
                up, dn = up + a * (u - up), dn + a * (w - dn)
        out[4] = 0.5 if dn <= 0 and up <= 0 else (1.0 if dn <= 0 else _mclip(1 - 1 / (1 + up / dn)))
    if n >= 20:
        ema = c[0]
        k = 2.0 / 21
        for x in c[1:]:
            ema = ema + k * (x - ema)
        out[5] = _mclip(c[-1] / ema - 1)
        hi, low = float(np.max(h[-20:])), float(np.min(lo[-20:]))
        out[6] = _mclip((c[-1] - low) / (hi - low)) if hi > low else 0.5
        lv = np.log1p(np.maximum(v[-20:], 0.0))
        sd = float(np.std(lv, ddof=1))
        out[7] = _mclip((lv[-1] - lv.mean()) / sd) if sd > 0 else 0.0
    return out


def mtf_features(bars: pd.DataFrame, bar_seconds: float) -> np.ndarray:
    """PCBP's 40 multi-timeframe inputs for EVERY bar, rebuilt from the bars the way pcbp.mtf.MultiTimeframe does it
    live: a candle closes when its last bar arrives (or a later candle starts), features use the last 120 closed
    candles, and a size whose newest closed candle is more than 3 candles old gives zeros."""
    ts = bars["ts"].to_numpy(float)
    cols = [bars[k].to_numpy(float) for k in ("open", "high", "low", "close", "volume")]
    n = len(ts)
    out = np.zeros((n, MTF_DIM))
    for j, (tf, sec) in enumerate(MTF_TIMEFRAMES.items()):
        closed: list[list[float]] = []
        partial = None
        cache_key, cache_val = None, [0.0] * len(MTF_NAMES)
        last = -math.inf
        for i in range(n):
            t = ts[i]
            if t <= last:
                continue
            last = t
            o, h, lo, c, v = (x[i] for x in cols)
            start = float(int(t // sec) * sec)
            if partial is not None and partial[0] != start:
                if not closed or partial[0] > closed[-1][0]:
                    closed.append(partial)
                partial = None
            if partial is None:
                if not (closed and start <= closed[-1][0]):
                    partial = [start, o, h, lo, c, v]
            else:
                partial[2], partial[3], partial[4], partial[5] = max(partial[2], h), min(partial[3], lo), c, partial[5] + v
            if partial is not None and t + bar_seconds >= start + sec:
                if not closed or partial[0] > closed[-1][0]:
                    closed.append(partial)
                partial = None
            if len(closed) > MTF_KEEP:
                del closed[: len(closed) - MTF_KEEP]
            dec = t + bar_seconds
            rows = closed  # every closed candle ended by dec (closing happens at the bar that completes it)
            if rows and dec - (rows[-1][0] + sec) > 3 * sec:
                vals = [0.0] * len(MTF_NAMES)
            else:
                key = (len(rows), rows[-1][0] if rows else None)
                if key != cache_key:
                    a = np.asarray(rows, dtype=float) if rows else np.zeros((0, 6))
                    cache_val = mtf_candle_features(a[:, 1], a[:, 2], a[:, 3], a[:, 4], a[:, 5]) if len(a) \
                        else [0.0] * len(MTF_NAMES)
                    cache_key = key
                vals = cache_val
            out[i, j * len(MTF_NAMES):(j + 1) * len(MTF_NAMES)] = vals
    return out


def model_inputs(model: "PCBPModel", bars: pd.DataFrame, bar_seconds: float) -> np.ndarray:
    F = build_features(bars)
    if getattr(model, "mtf", False):
        F = np.hstack([F, mtf_features(bars, bar_seconds)])
    return F


def replay(model: PCBPModel, bars: pd.DataFrame, horizon_bars: int, bar_seconds: float) -> pd.DataFrame:
    """PCBP's prediction at every bar, plus what actually happened over its horizon (for its track record).
    Columns: ts, pred, actual (NaN until the horizon has passed), matures_at."""
    F = model_inputs(model, bars, bar_seconds)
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
