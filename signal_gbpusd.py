#!/usr/bin/env python3
"""GBPUSD signal. Example:  ./gbpusd --balance 500 --risk 0.5"""
import argparse, json, math
from pathlib import Path
import numpy as np, pandas as pd
import data, strategy as S

HERE = Path(__file__).parent
JOURNAL = HERE / "journal.csv"
NEWS_BLOCK_H = 4      # no new trades this close to high-impact news (not backtested: no free news history)
COLS = ["time", "dir", "entry", "stop", "target", "lots", "score", "verdict"]


def size(balance, ccy, risk_pct, dist, price, leverage, fixed_lot=None):
    """Account in GBP or USD. 1 lot = 100,000 GBP; 1 pip = $10 per lot."""
    to_acc = 1 / price if ccy == "GBP" else 1.0
    pip_val = 10 * to_acc
    pips = dist / S.PIP + S.COST_PIPS
    lots = fixed_lot if fixed_lot else math.floor(balance * risk_pct / 100 / (pips * pip_val) * 100 + 1e-9) / 100
    margin = lots * 100_000 / leverage * (1 if ccy == "GBP" else price)
    return lots, lots * pips * pip_val, lots * (dist * S.RR / S.PIP - S.COST_PIPS) * pip_val, margin, pips * pip_val * .01


def blockers(events, now, row, quote_age_min):
    b = []
    if quote_age_min > 90:
        b.append(f"price is {quote_age_min/60:.1f}h old (market closed or feed stale)")
    lon = now.tz_convert("Europe/London")
    if lon.day_of_week >= 5:
        b.append("weekend")
    elif not (S.SESSION_START <= lon.hour < S.SESSION_END) or (lon.day_of_week == 4 and lon.hour >= 15):
        b.append(f"outside {S.SESSION_START:02d}:00-{S.SESSION_END:02d}:00 London (Fri 15:00): the strategy's trading window")
    if events is None:
        b.append("economic calendar unavailable: cannot rule out a news release")
    for e in events or []:
        mins = (e["t"] - now).total_seconds() / 60
        if -30 <= mins <= NEWS_BLOCK_H * 60:
            b.append(f"high-impact news within {NEWS_BLOCK_H}h: {e['country']} {e['title']} at {e['t'].tz_convert('Europe/London'):%H:%M}")
    if np.isfinite(row.rvol) and row.rvol < 0.5:
        b.append(f"futures volume only {row.rvol:.0%} of normal for this hour")
    return b


def review_text():
    if not JOURNAL.exists():
        return "No signals logged yet."
    hourly, _ = data.gbpusd_1h()
    m5 = data.yahoo("GBPUSD=X", "5m", "60d")
    out, rs = [], []
    for x in pd.read_csv(JOURNAL, parse_dates=["time"]).itertuples():
        r, how = outcome(x, hourly, m5)
        if r is not None:
            rs.append(r)
        out.append(f"{x.time.tz_convert('Europe/London'):%d %b %H:%M} {'BUY' if x.dir>0 else 'SELL'} {x.entry:.5f} {how} {'' if r is None else f'{r:+.2f}R'} ({x.verdict})")
    out = out[-20:]
    if rs:
        out.append(f"\n{len(rs)} closed, average {np.mean(rs):+.2f}R, win rate {np.mean(np.array(rs)>0):.0%}. "
                   + ("Too few to judge; aim for 50+." if len(rs) < 50 else ""))
    return "\n".join(out)


def outcome(x, hourly, m5):
    """Net R of a logged signal, or None while open. 5-minute bars where available (60 days)."""
    if m5 is not None and x.time >= m5.index[0]:
        bars, n = m5, S.MAX_HOURS * 12
    else:
        bars, n = hourly, S.MAX_HOURS
    r, _, how = S.resolve(bars, bars.index.searchsorted(x.time), x.dir, x.entry, x.stop, x.target, n)
    return (None, "open") if r is None else (r - S.COST_PIPS * S.PIP / abs(x.entry - x.stop), how)


def time_exit(now):
    """MAX_HOURS of market time: skips Friday 22:00 - Sunday 22:00 London."""
    end = now.tz_convert("Europe/London") + pd.Timedelta(hours=S.MAX_HOURS)
    wd, h = end.day_of_week, end.hour
    return end + pd.Timedelta(days=2) if wd == 5 or (wd == 4 and h >= 22) or (wd == 6 and h < 22) else end


def evaluate(balance, risk=0.5, ccy="GBP", leverage=30, lot=None, price_in=None, log=True):
    if not balance or balance <= 0:
        raise ValueError("balance must be above 0")
    if not 0 < risk <= 2:
        raise ValueError("risk must be above 0 and at most 2 (%)")
    data.WARN.clear()
    now = pd.Timestamp.now("UTC")
    df, (last, qt) = data.gbpusd_1h()
    f = S.features(df, data.volume_1h(), data.rate_diff(), data.cot())
    row, ev = f.iloc[-1], data.calendar()
    price = price_in or last
    if abs(price / last - 1) > .01:
        raise ValueError(f"price {price} is over 1% from the feed ({last:.5f}); check it")
    age = (now - qt).total_seconds() / 60
    d = 1 if row.score > 0 else -1
    stop, target, dist = S.plan(d, price, row)
    tol = 0.1 * dist                                  # entry zone; lots sized for its worst edge
    lots, loss, _, margin, min_risk = size(balance, ccy, risk, dist + tol, price, leverage, lot)
    gain = size(balance, ccy, risk, dist, price, leverage, lots)[2] if lots else 0.0
    block = blockers(ev, now, row, age)
    if lots < .01:
        block.append(f"account too small: 0.01 lot would risk {min_risk:.2f} {ccy} ({min_risk/balance:.1%}) on this stop")
    if margin > balance * .5:
        block.append("margin would use over half the account")
    if lot and loss > balance * .02:
        block.append(f"that lot size risks {loss/balance:.1%} of the account (limit 2%)")
    setup = abs(row.score) >= S.THRESHOLD
    ef = HERE / "cache" / "edge.json"
    edge = json.loads(ef.read_text()) if ef.exists() else None
    if not setup: verdict = "NO TRADE - no clear setup"
    elif block: verdict = "NO TRADE - setup exists but conditions block it"
    elif edge and edge["proven"]: verdict = "TRADE"
    else: verdict = "DEMO ONLY - setup exists, but strategy edge is not proven"
    if setup and not block and log:
        # like the backtest: one position at a time
        old = pd.read_csv(JOURNAL, parse_dates=["time"]) if JOURNAL.exists() else None
        if old is None or outcome(old.iloc[-1], df, data.yahoo("GBPUSD=X", "5m", "60d"))[0] is not None:
            rec = pd.DataFrame([[now.floor("s"), d, price, stop, target, lots, row.score, verdict.split(" - ")[0]]], columns=COLS)
            rec.to_csv(JOURNAL, mode="a", header=not JOURNAL.exists(), index=False)
    return dict(now=now, row=row, ev=ev, price=price, age=age, d=d, stop=stop, target=target, dist=dist, tol=tol,
                lots=lots, loss=loss, gain=gain, margin=margin, block=block, setup=setup, edge=edge, verdict=verdict,
                balance=balance, risk=risk, ccy=ccy, given=price_in is not None, warn=list(data.WARN))


def short(e, levels=False):
    """Phone-sized message. Levels appear only for a live setup, or when asked for explicitly."""
    lon = e["now"].tz_convert("Europe/London")
    live = e["setup"] and not e["block"]
    side = "BUY" if e["d"] > 0 else "SELL"
    s = e["row"].score
    if not live: head = "\U0001F534 NO TRADE"
    elif e["verdict"] == "TRADE": head = f"\U0001F7E2 TRADE: {side}"
    else: head = f"\U0001F7E1 DEMO ACCOUNT ONLY: {side}"
    o = [f"{head}  GBPUSD", f"{lon:%a %d %b %Y %H:%M} London | price {e['price']:.5f}" + ("" if e["given"] else f" (feed, {max(e['age'],0):.0f} min old)"), ""]
    if live or levels:
        if not live:
            o.append(f"HYPOTHETICAL {side}, do not place:")
        o += [f"Entry zone: {e['price']-e['tol']:.5f} - {e['price']+e['tol']:.5f}",
              f"Stop loss: {e['stop']:.5f} ({e['dist']/S.PIP:.0f} pips)",
              f"Take profit: {e['target']:.5f} ({e['dist']*S.RR/S.PIP:.0f} pips)",
              f"Lots: {e['lots']:.2f} (balance {e['balance']:g} {e['ccy']}, risk {e['risk']:g}%)",
              f"If stopped: -{e['loss']:.2f} {e['ccy']} at most, barring slippage or gaps | at TP: about +{e['gain']:.2f}",
              f"Margin: {e['margin']:.2f} {e['ccy']}"]
        if live:
            if time_exit(e["now"]) - e["now"] > pd.Timedelta(hours=S.MAX_HOURS + 1):
                o.append("If not closed by Friday night it is held over the weekend: Monday's open can jump past the stop")
            o += [f"Valid until: {lon.floor('h') + pd.Timedelta(hours=1):%H:%M} London",
                  f"Close by: {time_exit(e['now']):%a %d %b %H:%M} London if neither is hit",
                  f"Skip if: price is outside the zone or spread is over {S.COST_PIPS} pips"]
        o.append("")
    o.append(f"Score {s:+.2f} (needs {'+' if e['d']>0 else '-'}{S.THRESHOLD})" + ("" if live else f", leaning {side.lower()}"))
    o += [f"Blocked: {b}" for b in e["block"]]
    up = [x for x in e["ev"] or [] if e["now"] < x["t"] < e["now"] + pd.Timedelta(hours=S.MAX_HOURS)]
    o += [f"News: {x['t'].tz_convert('Europe/London'):%a %H:%M} {x['country']} {x['title']}" for x in up[:4]]
    if e["edge"] and not e["edge"]["proven"] and live:
        o.append(f"Backtest average {e['edge']['all']['exp']:+.3f}R per trade: not proven profitable")
    o += [f"Warning: {w}" for w in e["warn"]]
    return "\n".join(o)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("command", nargs="?", default="signal", choices=["signal", "backtest", "review", "bot", "bot-setup", "start", "stop"])
    p.add_argument("--balance", type=float, help="account balance")
    p.add_argument("--risk", type=float, default=0.5, help="%% of balance to lose if stopped (max 2)")
    p.add_argument("--lot", type=float, help="use this lot size instead of --risk")
    p.add_argument("--ccy", choices=["GBP", "USD"], default="GBP")
    p.add_argument("--leverage", type=float, default=30)
    p.add_argument("--price", type=float, help="current MT5 price; levels are built from it")
    p.add_argument("--no-log", action="store_true")
    p.add_argument("--telegram", action="store_true", help="also send the short version to Telegram")
    a = p.parse_args()
    if a.command == "backtest":
        import backtest; return backtest.main()
    if a.command == "review":
        return print(review_text())
    if a.command in ("start", "stop"):
        import bot; return bot.start(a.price) if a.command == "start" else bot.stop()
    if a.command.startswith("bot"):
        import bot; return bot.setup() if a.command == "bot-setup" else bot.run()
    if not a.balance:
        p.error("--balance is required, e.g. --balance 500")
    try:
        e = evaluate(a.balance, a.risk, a.ccy, a.leverage, a.lot, a.price, not a.no_log)
    except ValueError as x:
        p.error(str(x))
    now, row, ev, price, d, stop, target, dist, lots, loss, gain, margin, block, setup, edge, verdict = (
        e[k] for k in "now row ev price d stop target dist lots loss gain margin block setup edge verdict".split())
    if a.telegram:
        import bot; bot.push(short(e))

    L = 64
    print("=" * L)
    print(f" GBPUSD {price:.5f}   {now.tz_convert('Europe/London'):%a %d %b %H:%M} London   {row.session}")
    print(f" {verdict}")
    print("=" * L)
    for b in block: print(f"  x {b}")
    print(f"\nScore {row.score:+.2f}  (needs {S.THRESHOLD:+.2f} to buy, {-S.THRESHOLD:+.2f} to sell)")
    for g in dict.fromkeys(S.GROUP.values()):
        print(f"  {g:<12}" + "  ".join(f"{k} {row[k] if np.isfinite(row[k]) else 0:+.1f}" for k in S.WEIGHTS if S.GROUP[k] == g))
    fmt = lambda x, s: format(x, s) if np.isfinite(x) else "n/a"
    print(f"\nContext  RSI {row.rsi:.0f} | hourly ATR {row.atr/S.PIP:.0f} pips | volume {fmt(row.rvol,'.0%')} of normal")
    print(f"         UK-US 5y gap {fmt(row.rate_gap,'+.2f')} (20-day change {fmt(row.rate_chg,'+.2f')}) | speculators net {fmt(row.cot_net,'+.0%')} of open interest")
    print(f"         5-day range {row.range_low:.5f} - {row.range_high:.5f} | swings {row.swing_low:.5f} / {row.swing_high:.5f}")
    print(f"\n{'PLAN' if setup and not block else 'HYPOTHETICAL plan (do not trade)'}  {'BUY' if d>0 else 'SELL'}")
    print(f"  Entry {price:.5f}   Stop {stop:.5f} ({dist/S.PIP:.0f} pips)   Target {target:.5f} ({dist*S.RR/S.PIP:.0f} pips)")
    print(f"  Lots {lots:.2f}   loss if stopped {loss:.2f} {a.ccy} ({loss/a.balance:.2%})   gain at target {gain:.2f}   margin {margin:.2f}")
    print(f"  Close by hand after {S.MAX_HOURS}h if neither level is hit. Likely 24h range: +/-{row.atr*math.sqrt(24)/S.PIP:.0f} pips (rough)")
    print(f"  Needs to win more than {(dist/S.PIP+S.COST_PIPS)/(dist*(1+S.RR)/S.PIP):.0%} of the time to break even at stop/target exits")
    up = [e for e in ev or [] if e["t"] > now]
    if up:
        print("\nUpcoming high-impact news")
        for e in up[:6]: print(f"  {e['t'].tz_convert('Europe/London'):%a %H:%M} {e['country']} {e['title']}  fcst {e['forecast'] or '-'} prev {e['previous'] or '-'}")
    hs = data.headlines()
    if hs:
        print("\nHeadlines (context only, not scored)")
        for h in hs: print("  -", "".join(c for c in h if c.isprintable())[:110])
    if edge:
        e = edge["all"]
        print(f"\nBacktest: {e['n']} trades, {e['win']:.0%} wins, {e['exp']:+.3f}R per trade (95% range {e['lo']:+.3f} to {e['hi']:+.3f}), worst run {e['streak']} losses")
    else:
        print("\nBacktest not run yet: ./gbpusd backtest")
    for w in data.WARN: print("!", w)


if __name__ == "__main__":
    main()
