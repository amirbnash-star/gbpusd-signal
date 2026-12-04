"""Tests a small, fixed menu of setting changes. Proposes one only if it does better in BOTH halves of history.
Nothing changes until the user approves; every change is saved with its reason and can be undone."""
import contextlib, io, json
import pandas as pd
import backtest as B, data, records, strategy as S

MIN_TRADES = 100
MENU = [("signal threshold 0.30 (more trades)", {"THRESHOLD": 0.30}),
        ("signal threshold 0.40 (fewer trades)", {"THRESHOLD": 0.40}),
        ("signal threshold 0.45 (fewer trades)", {"THRESHOLD": 0.45}),
        ("target 1.5x the stop", {"RR": 1.5}),
        ("target 2.5x the stop", {"RR": 2.5}),
        ("close after 12h", {"MAX_HOURS": 12}),
        ("close after 48h", {"MAX_HOURS": 48}),
        ("new trades 07:00-12:00 only", {"SESSION_START": 7, "SESSION_END": 12}),
        ("new trades 12:00-17:00 only", {"SESSION_START": 12, "SESSION_END": 17})]


@contextlib.contextmanager
def using(values):
    old = {k: getattr(S, k) for k in S.TUNABLE}
    for k, v in values.items():
        setattr(S, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(S, k, v)


def current():
    return {k: getattr(S, k) for k in S.TUNABLE}


def explore():
    """Returns (report text, proposals list of (label, values, reason))."""
    df, _ = data.gbpusd_1h(3600)
    f = S.features(df, data.volume_1h(), data.rate_diff(), data.cot())
    cut = df.index[int(len(df) * .6)]

    def score(values):
        with using(values):
            g = f.assign(session_ok=S.session_mask(df.index))
            t = B.run(df, g)
        a, b = B.stats(t[t.time < cut]), B.stats(t[t.time >= cut])
        return dict(n=len(t), first=a["exp"], last=b["exp"], all=B.stats(t)["exp"])

    base = score({})
    rows, props = [], []
    for label, change in MENU:
        if all(getattr(S, k) == v for k, v in change.items()):
            continue
        r = score(change)
        better = r["n"] >= MIN_TRADES and r["first"] > base["first"] + .02 and r["last"] > base["last"] + .02
        rows.append((label, r, better))
        if better:
            props.append((label, change, f"{label}: {r['first']:+.3f}R / {r['last']:+.3f}R vs {base['first']:+.3f}R / {base['last']:+.3f}R"))
    props.sort(key=lambda p: -next(r["all"] for lab, r, _ in rows if lab == p[0]))

    o = [f"STRATEGY CHECK on {df.index[0]:%b %Y} - {df.index[-1]:%b %Y} (avg R per trade: older 60% / newer 40%)",
         f"Current: {base['first']:+.3f} / {base['last']:+.3f}  ({base['n']} trades)"]
    for label, r, better in rows:
        o.append(f"{'+' if better else ' '} {label}: {r['first']:+.3f} / {r['last']:+.3f} ({r['n']})")
    slip, n = records.slippage()
    if slip is not None and slip > 0.3:
        cost = round(S.DEFAULTS["COST_PIPS"] + slip, 1)
        if abs(cost - S.COST_PIPS) >= .2:
            props.insert(0, (f"cost {cost} pips per trade", {"COST_PIPS": cost},
                             f"your fills were {slip:.1f} pips worse than signals on average ({n} trades)"))
            o.append(f"Your real fills: {slip:.1f} pips worse than the signal price on average ({n} trades)")
    elif n:
        o.append(f"Real fills matched to signals: {n} (10 needed to measure costs)")
    o.append("")
    if props:
        o.append("A change is marked + only if it beat the current settings in both periods. "
                 f"With {len(rows)} variants tried, one can win by luck: treat it as a candidate and keep demo/small size.")
    else:
        o.append("No change did better in both periods. Keeping the current settings is the evidence-based choice.")
    return "\n".join(o), props


def save(values, reason):
    records.private_dirs()
    hist = json.loads(S.SETTINGS.read_text())["history"] if S.SETTINGS.exists() else []
    new = {**current(), **values}
    hist.append(dict(time=str(pd.Timestamp.now("UTC").floor("s")), reason=reason, values=new))
    S.SETTINGS.write_text(json.dumps(dict(current=new, history=hist), indent=1))
    S.load_settings()
    with contextlib.redirect_stdout(io.StringIO()):     # re-measure the edge under the new settings
        B.main()
    e = json.loads(B.OUT.read_text())
    return (f"Saved. Backtest now: {e['all']['n']} trades, {e['all']['exp']:+.3f}R per trade, "
            f"edge {'supported' if e['proven'] else 'NOT proven (still demo only)'}.")


def undo():
    if not S.SETTINGS.exists():
        return "Nothing to undo: you're on the original settings."
    hist = json.loads(S.SETTINGS.read_text())["history"]
    if len(hist) <= 1:
        S.SETTINGS.unlink()
        S.load_settings()
        msg = "Back to the original settings."
    else:
        hist.pop()
        S.SETTINGS.write_text(json.dumps(dict(current=hist[-1]["values"], history=hist), indent=1))
        S.load_settings()
        msg = f"Undone. Now: {hist[-1]['reason']}."
    with contextlib.redirect_stdout(io.StringIO()):
        B.main()
    return msg


def describe():
    c = current()
    o = [f"Signal threshold {c['THRESHOLD']}, target {c['RR']}x stop, close after {c['MAX_HOURS']}h, "
         f"new trades {c['SESSION_START']:02d}:00-{c['SESSION_END']:02d}:00, cost {c['COST_PIPS']} pips"]
    if S.SETTINGS.exists():
        for h in json.loads(S.SETTINGS.read_text())["history"][-5:]:
            o.append(f"{h['time'][:16]}  {h['reason']}")
    return "\n".join(o)
