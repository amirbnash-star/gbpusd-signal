"""Scoring. Used unchanged by both the live signal and the backtest.
Row t uses only information available at the CLOSE of hourly bar t."""
import json
from pathlib import Path
import numpy as np, pandas as pd

# Weights were chosen before seeing results; don't tune them against the backtest.
WEIGHTS = {"trend_daily": 1.0, "trend_4h": 1.0, "structure": 1.0, "liquidity_sweep": 1.5, "fvg_retest": 1.0,
           "premium_discount": 0.5, "momentum": 0.5, "volume": 0.5, "rates": 0.75, "cot": 0.5}
GROUP = {"trend_daily": "Technical", "trend_4h": "Technical", "momentum": "Technical", "volume": "Volume",
         "structure": "Smart money", "liquidity_sweep": "Smart money", "fvg_retest": "Smart money",
         "premium_discount": "Smart money", "rates": "Fundamental", "cot": "Sentiment"}
THRESHOLD = 0.35      # of a possible -1..+1
RR = 2.0              # target distance / stop distance
MAX_HOURS = 24        # time exit
COST_PIPS = 1.5       # spread + slippage, round trip
K = 3                 # bars each side that confirm a swing
SESSION_START, SESSION_END = 7, 17   # London hours when new trades are allowed
PIP = 0.0001
TUNABLE = ("THRESHOLD", "RR", "MAX_HOURS", "COST_PIPS", "SESSION_START", "SESSION_END")
DEFAULTS = {k: globals()[k] for k in TUNABLE}
SETTINGS = Path(__file__).parent / "data" / "strategy_settings.json"


def load_settings():
    """Apply the saved settings (changed only through /adjust, which keeps a history)."""
    vals = dict(DEFAULTS)
    if SETTINGS.exists():
        vals.update(json.loads(SETTINGS.read_text())["current"])
    globals().update(vals)
    return vals


def session_mask(index):
    """True for bar CLOSE times inside the trading window, weekdays, not after Fri 15:00."""
    lon = (index + pd.Timedelta(hours=1)).tz_convert("Europe/London")
    h, wd = lon.hour, lon.dayofweek
    return (h >= SESSION_START) & (h < SESSION_END) & (wd < 5) & ~((wd == 4) & (h >= 15))


def atr(df, n=14):
    pc = df.close.shift()
    tr = pd.concat([df.high - df.low, (df.high - pc).abs(), (df.low - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def _known(series, when):
    """As-of lookup: last value known at or before each timestamp."""
    return series.sort_index().reindex(series.index.union(when)).sort_index().ffill().reindex(when).to_numpy()


def _higher_tf(df, rule, fast, slow):
    h = df.close.resample(rule).last().dropna()
    f, s = h.ewm(span=fast, adjust=False).mean(), h.ewm(span=slow, adjust=False).mean()
    side = np.sign(h - s) * 0.5 + np.sign(f - s) * 0.5
    side.iloc[:slow] = 0
    side.index = side.index + pd.Timedelta(rule)      # known only once that bar has closed
    return side


def features(df, vol=None, rates=None, cot=None):
    o = pd.DataFrame(index=df.index)
    when = df.index + pd.Timedelta(hours=1)           # bar close time
    a = atr(df)
    o["atr"] = a
    o["trend_daily"] = _known(_higher_tf(df, "1D", 20, 50), when)
    o["trend_4h"] = _known(_higher_tf(df, "4h", 20, 50), when)

    # swings: a bar that is the extreme of K bars each side, known K bars later
    w = 2 * K + 1
    sh = df.high.shift(K).where(df.high.rolling(w).max() == df.high.shift(K)).ffill()
    sl = df.low.shift(K).where(df.low.rolling(w).min() == df.low.shift(K)).ffill()
    o["swing_high"], o["swing_low"] = sh, sl

    # break of structure: the latest close through a swing sets the direction
    up = (df.close > sh) & (df.close.shift() <= sh)
    dn = (df.close < sl) & (df.close.shift() >= sl)
    o["structure"] = pd.Series(np.select([up, dn], [1.0, -1.0], np.nan), df.index).ffill()

    # liquidity sweep: wick through a swing, close back inside (last 6 bars)
    bull = (df.low < sl) & (df.close > sl)
    bear = (df.high > sh) & (df.close < sh)
    o["liquidity_sweep"] = pd.Series(np.select([bull & ~bear, bear & ~bull], [1.0, -1.0], np.nan), df.index).ffill(limit=5)

    # fair value gap: 3-bar imbalance; score when price trades back into it and holds (24 bars)
    hi, lo, cl = df.high.to_numpy(), df.low.to_numpy(), df.close.to_numpy()
    at, fvg = a.to_numpy(), np.zeros(len(df))
    gaps = []
    for i in range(2, len(df)):
        live = []
        for (d, bot, top, born) in gaps:
            if i - born > 24 or (d > 0 and cl[i] < bot) or (d < 0 and cl[i] > top):
                continue
            if lo[i] <= top and hi[i] >= bot:
                fvg[i] = d
            live.append((d, bot, top, born))
        gaps = live
        if lo[i] - hi[i - 2] > 0.2 * at[i]:
            gaps.append((1, hi[i - 2], lo[i], i))
        elif lo[i - 2] - hi[i] > 0.2 * at[i]:
            gaps.append((-1, hi[i], lo[i - 2], i))
    o["fvg_retest"] = fvg

    # premium / discount: position inside the 5 day range (cheap = positive)
    rh, rl = df.high.rolling(120).max(), df.low.rolling(120).min()
    o["range_high"], o["range_low"] = rh, rl
    o["premium_discount"] = (1 - 2 * (df.close - rl) / (rh - rl)).clip(-1, 1)

    d = df.close.diff()
    rs = d.clip(lower=0).ewm(alpha=1 / 14).mean() / (-d.clip(upper=0)).ewm(alpha=1 / 14).mean()
    o["rsi"] = 100 - 100 / (1 + rs)
    o["momentum"] = ((o.rsi - 50) / 20).clip(-1, 1)

    # volume relative to the same hour of day over the previous 20 days
    o["rvol"] = np.nan
    if vol is not None:
        v = vol.replace(0, np.nan).reindex(df.index)
        base = v.groupby(v.index.hour).transform(lambda x: x.shift().rolling(20, min_periods=8).median())
        o["rvol"] = v / base
    o["volume"] = np.where(o.rvol > 1.2, np.sign(df.close - df.open), 0)

    # fundamental: 20 day change in UK-US 5y yield gap; 0.25 points = full score
    o["rate_gap"] = o["rate_chg"] = np.nan
    if rates is not None:
        o["rate_gap"], o["rate_chg"] = _known(rates, when), _known(rates.diff(20), when)
    o["rates"] = (o.rate_chg / 0.25).clip(-1, 1)

    # positioning: follow the 4 week change, fade a 3 year extreme
    o["cot_net"] = o["cot_z"] = np.nan
    o["cot"] = 0.0
    if cot is not None:
        z = (cot - cot.rolling(156, min_periods=52).mean()) / cot.rolling(156, min_periods=52).std()
        s = (cot.diff(4) / 0.15).clip(-1, 1).where(z.abs() < 2, -np.sign(z))
        o["cot_net"], o["cot_z"], o["cot"] = _known(cot, when), _known(z, when), _known(s, when)

    tot = sum(WEIGHTS.values())
    o["score"] = sum(o[k].fillna(0) * w for k, w in WEIGHTS.items()) / tot

    lon = when.tz_convert("Europe/London")
    h, wd = lon.hour, lon.dayofweek
    o["session"] = np.select([h < 7, h < 12, h < 16, h < 21], ["Asia", "London", "London/NY overlap", "New York"], "After hours")
    o["session_ok"] = session_mask(df.index)
    return o


def plan(direction, entry, row):
    """Stop beyond the last swing, kept between 1.2 and 3 ATR; fixed RR target."""
    swing = row.swing_low if direction > 0 else row.swing_high
    dist = direction * (entry - swing) + 0.25 * row.atr
    dist = float(np.clip(dist, 1.2 * row.atr, 3 * row.atr)) if np.isfinite(dist) else 2 * row.atr
    return entry - direction * dist, entry + direction * dist * RR, dist


def resolve(df, i, direction, entry, stop, target, max_bars=None):
    """Walk bars from i. If one bar touches both, the stop counts. Returns (R before costs, bars, how)."""
    risk = abs(entry - stop)
    max_bars = max_bars or MAX_HOURS
    end = min(i + max_bars, len(df))
    for j in range(i, end):
        op, hi, lo = df.open.iloc[j], df.high.iloc[j], df.low.iloc[j]
        if j > i and direction * (op - stop) <= 0:
            return direction * (op - entry) / risk, j - i + 1, "gap stop"
        if (lo <= stop) if direction > 0 else (hi >= stop):
            return -1.0, j - i + 1, "stop"
        if (hi >= target) if direction > 0 else (lo <= target):
            return direction * (target - entry) / risk, j - i + 1, "target"
    if end - i < max_bars:
        return None, end - i, "open"
    return direction * (df.close.iloc[end - 1] - entry) / risk, end - i, "time"


load_settings()
