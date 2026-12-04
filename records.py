"""Your real trades, position checks and the pictures behind them. Kept in data/ (git-ignored)."""
import os, re
from pathlib import Path
import numpy as np, pandas as pd
import strategy as S

HERE = Path(__file__).parent
DATA = HERE / "data"
CHARTS = DATA / "charts"
TRADES = DATA / "trades.csv"
CHECKS = DATA / "checks.csv"
JOURNAL = HERE / "journal.csv"
LON = "Europe/London"
TCOLS = ["key", "symbol", "dir", "lots", "open_time", "open_price", "close_time", "close_price",
         "stop", "target", "profit", "costs", "added"]


def private_dirs():
    os.umask(0o077)            # files written from now on: owner only
    for d in (DATA, CHARTS):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)


# ---------- time ----------
def guess_offset(now=None):
    """Most MT5 brokers run server time at GMT+2 in winter, GMT+3 in summer (US daylight saving)."""
    now = now or pd.Timestamp.now("UTC")
    return 3 if now.tz_convert("America/New_York").dst() else 2


def parse_time(s, offset_h, now=None):
    """MT5 time text (server time) -> UTC. Accepts '2026.12.04 13:05:22', '2026-12-04 13:05', '13:05'."""
    if not s:
        return None
    now = now or pd.Timestamp.now("UTC")
    s = s.strip().replace(".", "-")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", s)
    try:
        if m:
            server_now = now + pd.Timedelta(hours=offset_h)
            t = server_now.normalize().tz_localize(None) + pd.Timedelta(hours=int(m[1]), minutes=int(m[2]))
            if t > server_now.tz_localize(None) + pd.Timedelta(minutes=5):
                t -= pd.Timedelta(days=1)
        else:
            t = pd.Timestamp(s)
            if t.tzinfo is not None:
                return t.tz_convert("UTC")
        return (t - pd.Timedelta(hours=offset_h)).tz_localize("UTC")
    except (ValueError, TypeError):
        return None


DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WHEN = r"((?:today|yesterday|mon|tue|wed|thu|fri|sat|sun)[a-z]*\s+|\d{1,2}/\d{1,2}\s+)?(\d{1,2})[:.](\d{2})"


def london_time(s, now=None):
    """User-typed London time -> UTC. '11:05' (most recent), 'yesterday 11:05', 'thu 11:05', '03/12 11:05'."""
    m = re.fullmatch(WHEN, s.strip().lower())
    if not m:
        return None
    now = now or pd.Timestamp.now("UTC")
    today = now.tz_convert(LON).tz_localize(None).normalize()
    day, back = (m[1] or "").strip(), 0
    if day.startswith("yesterday"):
        back = 1
    elif day[:3] in DAYS:
        back = (today.dayofweek - DAYS.index(day[:3])) % 7
    elif "/" in day:
        dd, mm = map(int, day.split("/"))
        try:
            d = pd.Timestamp(year=today.year, month=mm, day=dd)
        except ValueError:
            return None
        back = (today - (d if d <= today else d.replace(year=today.year - 1))).days
    t = (today - pd.Timedelta(days=back) + pd.Timedelta(hours=int(m[2]), minutes=int(m[3])))
    t = t.tz_localize(LON, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")
    if not day and t > now + pd.Timedelta(minutes=5):
        t -= pd.Timedelta(days=1)
    return t if t <= now + pd.Timedelta(minutes=5) else None


def market_hours(a, b):
    """Hours between a and b, not counting the weekend close (Fri 22:00 - Sun 22:00 London)."""
    if b <= a:
        return 0.0
    total = (b - a).total_seconds() / 3600
    day = a.tz_convert(LON).normalize().tz_localize(None) - pd.Timedelta(days=7)
    while pd.Timestamp(day).tz_localize(LON) < b:
        if day.dayofweek == 4:
            cs = (day + pd.Timedelta(hours=22)).tz_localize(LON)
            ce = (day + pd.Timedelta(days=2, hours=22)).tz_localize(LON)
            lo, hi = max(a, cs), min(b, ce)
            if hi > lo:
                total -= (hi - lo).total_seconds() / 3600
        day += pd.Timedelta(days=1)
    return total


def add_market_hours(t, hours):
    end = t + pd.Timedelta(hours=hours)
    for _ in range(5):
        short = hours - market_hours(t, end)
        if short <= 1e-9:
            break
        end += pd.Timedelta(hours=short)
    return end


# ---------- bot signals ----------
def signals():
    if not JOURNAL.exists():
        return pd.DataFrame(columns=["time", "dir", "entry", "stop", "target", "lots", "score", "verdict"])
    j = pd.read_csv(JOURNAL)
    j["time"] = pd.to_datetime(j.time, utc=True, format="mixed")
    return j


def match_signal(direction, entry, opened=None, now=None, j=None, stop=None, target=None):
    """The bot signal this trade most likely followed: same side, and either stop AND target within 1.5 pips of the
    signal's, or entry within 15 pips; opened up to 3h after the signal."""
    j = signals() if j is None else j
    now = now or pd.Timestamp.now("UTC")
    ref = opened if opened is not None else now
    lo = ref - pd.Timedelta(hours=3 if opened is not None else S.MAX_HOURS * 2)
    j = j[(j.dir == direction) & (j.time >= lo) & (j.time <= ref + pd.Timedelta(minutes=10))]
    if stop is not None and target is not None:
        m = j[((j.stop - stop).abs() <= 1.5 * S.PIP) & ((j.target - target).abs() <= 1.5 * S.PIP)]
        if not m.empty:
            return m.iloc[-1]
    if entry is None:
        return None
    m = j[(j.entry - entry).abs() <= 15 * S.PIP]
    return None if m.empty else m.iloc[-1]


def infer_entry(direction, lots, profit, bid, ask, ccy):
    """Entry price from the floating profit MT5 shows. A buy closes at the bid, a sell at the ask."""
    close = bid if direction > 0 else ask
    if not (lots and profit is not None and close):
        return None
    return round(close - direction * profit / pip_value(lots, ccy, close) * S.PIP, 5)


# ---------- position check ----------
def pip_value(lots, ccy, price):
    return lots * 10 * (1 / price if ccy == "GBP" else 1.0)


def check_position(p, e, conf, now=None):
    """p: dir (+1/-1), entry, stop, target, lots, opened (UTC or None), price (screenshot or None).
    e: evaluate() result for the current market. Returns (headline, lines)."""
    now = now or e["now"]
    feed = e["price"]
    d, entry, stop, target = p["dir"], p["entry"], p.get("stop"), p.get("target")
    sig = match_signal(d, entry, p.get("opened"), now, stop=stop, target=target)
    opened = p.get("opened") if p.get("opened") is not None else (sig.time if sig is not None else None)
    side = "BUY" if d > 0 else "SELL"
    tol = 2 * S.PIP
    out = []

    if p.get("price") and abs(p["price"] - feed) > 20 * S.PIP:
        out.append(f"Your screenshot shows {p['price']:.5f}, the feed shows {feed:.5f}: the screenshot may be old")
    hit_stop = stop is not None and d * (feed - stop) <= tol
    hit_tp = target is not None and d * (target - feed) <= tol
    hours = market_hours(opened, now) if opened is not None else None
    expiry = add_market_hours(opened, S.MAX_HOURS) if opened is not None else None

    if stop is None:
        planned = sig.stop if sig is not None else S.plan(d, entry, e["row"])[0]
        head = f"\U0001F7E0 SET A STOP LOSS NOW at {planned:.5f}"
        out.append("This position has no stop loss: one bad move or a weekend gap can take far more than you planned")
    elif hit_stop or hit_tp:
        head = f"\U0001F7E0 CHECK MT5: price {feed:.5f} has reached your {'stop' if hit_stop else 'target'}"
        out.append("It should have closed. If it is still open, close it (your broker's price can differ slightly)")
    elif hours is not None and hours >= S.MAX_HOURS:
        head = "\U0001F534 CLOSE: this trade has expired"
        out.append(f"Open {hours:.0f} market hours; the plan's limit is {S.MAX_HOURS}h (expired {expiry.tz_convert(LON):%a %H:%M} London)")
    elif hours is None:
        head = "\U0001F7E1 KEEP FOR NOW: open time unknown"
        out.append("I can't tell when it expires. Reply with the open time in London time, e.g. opened 11:05")
    else:
        head = "\U0001F7E2 KEEP: stop and target stay as they are"
        left = S.MAX_HOURS - hours
        out.append(f"Close by {expiry.tz_convert(LON):%a %d %b %H:%M} London if neither is hit ({left:.0f} market hours left)")

    pips = d * (feed - entry) / S.PIP
    lots = p.get("lots")
    money = f", about {pips * pip_value(lots, conf['ccy'], feed) * 1:+.2f} {conf['ccy']}" if lots else ""
    r = f", {d * (feed - entry) / abs(entry - stop):+.2f}R" if stop is not None and stop != entry else ""
    out.append(f"Now {feed:.5f}: {pips:+.0f} pips{money}{r}")
    if stop is not None and lots:
        risk = abs(entry - stop) / S.PIP * pip_value(lots, conf["ccy"], feed)
        out.append(f"Loss if stopped: {risk:.2f} {conf['ccy']} ({risk / conf['balance']:.1%} of {conf['balance']:g})"
                   + ("  - above the 2% limit" if risk > conf["balance"] * .02 else ""))
    if sig is not None:
        if p.get("opened") is None:
            out.append("Open time taken from the signal; send the Trade tab (tap the position) for the exact time")
        out.append(f"Follows the bot's {sig.time.tz_convert(LON):%a %H:%M} signal ({'BUY' if sig.dir > 0 else 'SELL'} {sig.entry:.5f}, {sig.verdict})")
        for name, mine, plan in (("stop", stop, sig.stop), ("target", target, sig.target)):
            if mine is not None and abs(mine - plan) > 3 * S.PIP:
                wider = d * (plan - mine) > 0 if name == "stop" else d * (mine - plan) > 0
                out.append(f"Your {name} {mine:.5f} is {abs(mine - plan) / S.PIP:.0f} pips {'further' if wider else 'closer'} than the plan's {plan:.5f}")
        if sig.verdict != "TRADE":
            out.append(f"That signal was {sig.verdict}: the strategy is not proven, so this is real money on an untested edge")
    else:
        out.append("Not from a bot signal: checked with the same rules")
    s = e["row"].score
    if abs(s) >= S.THRESHOLD:
        out.append(f"Strategy now: {'agrees' if np.sign(s) == d else 'points the OTHER way'} (score {s:+.2f})"
                   + ("; closing early on this is not a tested rule" if np.sign(s) != d else ""))
    end = expiry or now + pd.Timedelta(hours=S.MAX_HOURS)
    news = [x for x in e["ev"] or [] if now < x["t"] < end]
    for x in news[:3]:
        out.append(f"News before it ends: {x['t'].tz_convert(LON):%a %H:%M} {x['country']} {x['title']}")
    if expiry is not None and expiry - now > pd.Timedelta(hours=S.MAX_HOURS) + pd.Timedelta(hours=1):
        out.append("It stays open over the weekend: Monday's open can jump past your stop")
    return head, out


def log_check(p, head, image):
    private_dirs()
    row = pd.DataFrame([dict(time=pd.Timestamp.now("UTC").floor("s"), dir=p["dir"], entry=p["entry"], stop=p.get("stop"),
                             target=p.get("target"), lots=p.get("lots"), opened=p.get("opened"), verdict=head[2:].split(":")[0],
                             image=Path(image).name if image else "")])
    row.to_csv(CHECKS, mode="a", header=not CHECKS.exists(), index=False)


# ---------- trade history ----------
def load_trades():
    if not TRADES.exists():
        return pd.DataFrame(columns=TCOLS)
    t = pd.read_csv(TRADES, dtype={"key": str})
    for c in ("open_time", "close_time", "added"):
        t[c] = pd.to_datetime(t[c], utc=True, format="mixed")
    return t


def add_trades(rows):
    """rows: dicts with TCOLS fields. Duplicates (same ticket, or same close time and prices) are skipped."""
    private_dirs()
    old = load_trades()
    new = pd.DataFrame(rows, columns=TCOLS)
    new["added"] = pd.Timestamp.now("UTC").floor("s")
    allt = pd.concat([old, new[~new.key.isin(old.key)]], ignore_index=True).drop_duplicates("key")
    allt.sort_values("close_time").to_csv(TRADES, index=False)
    return len(allt) - len(old)


def trade_key(t):
    if t.get("ticket"):
        return "T" + re.sub(r"\D", "", str(t["ticket"]))
    return f"{t.get('close_time')}|{t.get('open_price')}|{t.get('close_price')}|{t.get('lots')}"


def _streak(x):
    m = c = 0
    for v in x:
        c = c + 1 if v < 0 else 0
        m = max(m, c)
    return m


def _line(name, g):
    w = g.net > 0
    return f"{name}: {len(g)} trades, {w.mean():.0%} won, net {g.net.sum():+.2f}"


def stats_text(conf):
    t = load_trades()
    t = t[t.symbol.fillna("").str.upper().str.contains("GBPUSD")] if len(t) else t
    if t.empty:
        return ("No real trades saved yet. In MT5 on your phone open History, then Positions, "
                "screenshot the list and send it here. Tap a trade to show its SL, TP and open time for better stats.")
    t = t.copy()
    t["net"] = t.profit.fillna(0) + t.costs.fillna(0)
    wins, losses = t[t.net > 0], t[t.net < 0]
    pf = wins.net.sum() / -losses.net.sum() if len(losses) else float("inf")
    o = [f"YOUR GBPUSD TRADES ({len(t)}, {t.close_time.min().tz_convert(LON):%d %b} - {t.close_time.max().tz_convert(LON):%d %b %Y})",
         f"Won {len(wins) / len(t):.0%} | net {t.net.sum():+.2f} {conf['ccy']} | per trade {t.net.mean():+.2f}",
         f"Average win {wins.net.mean() if len(wins) else 0:+.2f} | average loss {losses.net.mean() if len(losses) else 0:+.2f} | profit factor {pf:.2f}",
         f"Longest losing run: {_streak(t.net)}"]
    has_stop = t.stop.notna() & t.open_price.notna() & t.close_price.notna() & (t.stop != t.open_price)
    if has_stop.any():
        x = t[has_stop]
        rr = x.dir * (x.close_price - x.open_price) / (x.open_price - x.stop).abs()
        o.append(f"In R (trades with a stop, {len(x)}): average {rr.mean():+.2f}R; backtest expects about "
                 f"{_edge_exp():+.2f}R")
    o.append(f"No stop loss recorded: {int((~has_stop).sum())} of {len(t)}")
    o.append("")
    for dname, g in t.groupby("dir"):
        o.append(_line("Buys" if dname > 0 else "Sells", g))
    if t.open_time.notna().any():
        x = t[t.open_time.notna()].copy()
        h = x.open_time.dt.tz_convert(LON).dt.hour
        x["sess"] = np.select([h < 7, h < 12, h < 16, h < 21], ["Asia (00-07)", "London (07-12)", "Overlap (12-16)", "New York (16-21)"], "Late (21-24)")
        for sname, g in x.groupby("sess"):
            o.append(_line(sname, g))
        x["held"] = (x.close_time - x.open_time).dt.total_seconds() / 3600
        o.append(f"Held: median {x.held.median():.1f}h; {int((x.held > S.MAX_HOURS).sum())} past the {S.MAX_HOURS}h limit")
        j = signals()
        x["followed"] = [match_signal(r.dir, r.open_price, r.open_time, j=j) is not None for r in x.itertuples()]
        for fname, g in x.groupby("followed"):
            o.append(_line("Bot signals" if fname else "Your own trades", g))
    o += ["", "What the data says:"] + (advice(t) or ["Nothing clear yet. Patterns need at least 10 trades in a group."])
    return "\n".join(o)


def _edge_exp():
    import json
    f = HERE / "cache" / "edge.json"
    return json.loads(f.read_text())["all"]["exp"] if f.exists() else float("nan")


def advice(t):
    """Plain observations, each only with enough trades behind it. Nothing here changes the strategy."""
    a = []
    wins, losses = t[t.net > 0], t[t.net < 0]
    if len(t) >= 10 and len(wins) and len(losses) and -losses.net.mean() > 1.5 * wins.net.mean() and len(wins) / len(t) < .6:
        a.append(f"- Losses average {-losses.net.mean() / wins.net.mean():.1f}x your wins: losers run longer than winners. Keep the stop where the plan puts it")
    nostop = t.stop.isna().sum()
    if nostop >= 3:
        a.append(f"- {nostop} trades had no stop recorded. Always set the stop when you open")
    if t.open_time.notna().sum() >= 20:
        x = t[t.open_time.notna()]
        h = x.open_time.dt.tz_convert(LON).dt.hour
        out = x[(h < S.SESSION_START) | (h >= S.SESSION_END)]
        if len(out) >= 10 and out.net.sum() < 0:
            a.append(f"- {len(out)} trades opened outside {S.SESSION_START:02d}:00-{S.SESSION_END:02d}:00 London lost {out.net.sum():+.2f} in total")
        j = signals()
        own = x[[match_signal(r.dir, r.open_price, r.open_time, j=j) is None for r in x.itertuples()]]
        fol = x.drop(own.index)
        if len(own) >= 10 and len(fol) >= 10 and own.net.mean() < fol.net.mean():
            a.append(f"- Your own trades average {own.net.mean():+.2f} against {fol.net.mean():+.2f} for bot signals")
    wid = []
    if t.open_time.notna().any():
        j = signals()
        for x in t[t.open_time.notna() & t.stop.notna()].itertuples():
            m = match_signal(x.dir, x.open_price, x.open_time, j=j)
            if m is not None and -x.dir * (x.stop - m.stop) > 3 * S.PIP:      # sell: higher stop is further away
                wid.append(-x.dir * (x.stop - m.stop) / S.PIP)
    if wid:
        a.append(f"- In {len(wid)} bot-signal trade(s) your stop was further away than the plan (by {np.mean(wid):.0f} pips on "
                 "average). A wider stop makes each loss bigger than the strategy was tested with")
    if t.lots.notna().sum() >= 10 and t.lots.max() > 3 * t.lots.min():
        a.append(f"- Lot sizes ranged {t.lots.min():.2f}-{t.lots.max():.2f}: size from the stop and balance, not the feeling")
    return a


def slippage():
    """Average pips your fills were worse than the bot's signal price (needs 10 followed trades)."""
    t = load_trades()
    if t.empty:
        return None, 0
    j = signals()
    s = [r.dir * (r.open_price - m.entry) / S.PIP for r in t[t.open_time.notna()].itertuples()
         if (m := match_signal(r.dir, r.open_price, r.open_time, j=j)) is not None]
    return (float(np.mean(s)), len(s)) if len(s) >= 10 else (None, len(s))
