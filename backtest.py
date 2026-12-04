import json
from pathlib import Path
import numpy as np, pandas as pd
import data, strategy as S

OUT = Path(__file__).parent / "cache" / "edge.json"


def run(df, f, thr=None, pick=None):
    """One position at a time, entered at the next bar's open. pick(i)->direction overrides the score."""
    thr = thr or S.THRESHOLD
    trades, i, n = [], 60 * 24, len(df)
    score, ok = f.score.to_numpy(), f.session_ok.to_numpy()
    while i < n - 1:
        if ok[i] and abs(score[i]) >= thr:
            d = int(np.sign(score[i])) if pick is None else pick(i)
            e = df.open.iloc[i + 1]
            st, tg, dist = S.plan(d, e, f.iloc[i])
            r, bars, how = S.resolve(df, i + 1, d, e, st, tg)
            if r is None:
                break
            trades.append((df.index[i + 1], d, r - S.COST_PIPS * S.PIP / dist, how, dist / S.PIP))
            i += bars
        else:
            i += 1
    return pd.DataFrame(trades, columns=["time", "dir", "R", "how", "stop_pips"])


def stats(t, seed=0):
    if len(t) < 10:
        return dict(n=len(t), exp=float("nan"), lo=float("nan"), hi=float("nan"), win=0., pf=0., dd=0., streak=0)
    r = t.R.to_numpy()
    boot = np.random.default_rng(seed).choice(r, (4000, len(r))).mean(axis=1)
    eq = np.r_[0, np.cumsum(r)]
    streak = m = 0
    for x in r:
        streak = streak + 1 if x < 0 else 0
        m = max(m, streak)
    return dict(n=len(r), exp=float(r.mean()), lo=float(np.quantile(boot, .025)), hi=float(np.quantile(boot, .975)),
                win=float((r > 0).mean()), pf=float(r[r > 0].sum() / -r[r < 0].sum()),
                dd=float((np.maximum.accumulate(eq) - eq).max()), streak=m)


def main():
    df, _ = data.gbpusd_1h(3600)
    f = S.features(df, data.volume_1h(), data.rate_diff(), data.cot())
    t = run(df, f)
    cut = df.index[int(len(df) * .6)]
    print(f"GBPUSD 1h  {df.index[0]:%d %b %Y} - {df.index[-1]:%d %b %Y}   cost {S.COST_PIPS} pips per trade, {S.RR}R target\n")
    print(f"{'period':<22}{'trades':>7}{'win%':>7}{'avg R':>8}{'95% range':>18}{'PF':>7}{'max DD':>9}{'losing run':>12}")
    res = {}
    for name, x in (("first 60%", t[t.time < cut]), ("last 40%", t[t.time >= cut]), ("all", t),
                    ("all, longs", t[t.dir > 0]), ("all, shorts", t[t.dir < 0])):
        s = res[name] = stats(x)
        print(f"{name:<22}{s['n']:>7}{s['win']*100:>7.1f}{s['exp']:>+8.3f}{s['lo']:>+9.3f} to{s['hi']:>+6.3f}{s['pf']:>7.2f}{s['dd']:>8.1f}R{s['streak']:>12}")
    g = np.random.default_rng(1)
    rnd = [run(df, f, pick=lambda i: int(g.choice([-1, 1]))).R.mean() for _ in range(40)]
    beat = float(np.mean(np.array(rnd) >= res["all"]["exp"]))
    print(f"\nCoin-flip direction, same times/exits (40 runs): avg R {np.mean(rnd):+.3f}; "
          f"{beat:.0%} of coin-flip runs did as well as the strategy or better.")
    print("Exits:", t.how.value_counts().to_dict())
    h = res["last 40%"]
    proven = bool(h["lo"] > 0 and res["all"]["lo"] > 0 and beat <= .05 and not data.WARN)
    print("\nEDGE:", "supported by this test" if proven else "NOT PROVEN - signals should be paper traded (demo account)")
    OUT.write_text(json.dumps(dict(settings={k: getattr(S, k) for k in S.TUNABLE}, proven=proven, all=res["all"], holdout=h, coinflip=float(np.mean(rnd)), run=str(pd.Timestamp.now("UTC")))))
    for w in data.WARN: print("!", w)


if __name__ == "__main__":
    main()
