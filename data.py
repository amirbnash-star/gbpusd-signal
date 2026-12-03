"""Free data sources. Each fetch is cached; a source that fails returns None (or old cache, flagged)."""
import io, json, time, urllib.parse, subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
import pandas as pd

CACHE = Path(__file__).parent / "cache"
CACHE.mkdir(exist_ok=True)
WARN = []   # problems shown to the user


def _get(name, url, max_age):
    f = CACHE / name
    if f.exists() and time.time() - f.stat().st_mtime < max_age:
        return f.read_bytes()
    try:
        # curl over HTTP/1.1: FRED breaks HTTP/2 streams
        b = subprocess.run(["curl", "-sSfL", "--http1.1", "--retry", "2", "-m", "40"] + ([] if "stlouisfed" in url else ["-A", "Mozilla/5.0"]) + [url],
                           capture_output=True, check=True).stdout
        f.write_bytes(b)
        return b
    except subprocess.CalledProcessError as e:
        msg = e.stderr.decode().strip()
        if f.exists():
            hrs = (time.time() - f.stat().st_mtime) / 3600
            WARN.append(f"{name}: download failed, using {hrs:.0f}h-old copy ({msg})")
            return f.read_bytes()
        WARN.append(f"{name}: unavailable ({msg})")
        return None


def yahoo(symbol, interval, rng, max_age=60):
    q = urllib.parse.quote(symbol)
    b = _get(f"y_{symbol}_{interval}.json".replace("=", "_"),
             f"https://query1.finance.yahoo.com/v8/finance/chart/{q}?interval={interval}&range={rng}", max_age)
    if b is None:
        return None
    r = json.loads(b)["chart"]["result"][0]
    df = pd.DataFrame(r["indicators"]["quote"][0], index=pd.to_datetime(r["timestamp"], unit="s", utc=True))
    df = df[["open", "high", "low", "close", "volume"]]
    return df.dropna(subset=["close"])[~df.dropna(subset=["close"]).index.duplicated()]


def gbpusd_1h(max_age=60):
    """Completed hourly bars only, plus the latest quote (price, time)."""
    df = yahoo("GBPUSD=X", "1h", "730d", max_age)
    if df is None:
        raise SystemExit("No GBPUSD price data - cannot produce a signal.")
    quote = (float(df.close.iloc[-1]), df.index[-1])
    df = df[df.index == df.index.floor("h")]
    df = df[df.index + pd.Timedelta(hours=1) <= pd.Timestamp.now("UTC")]
    # bad ticks: wick more than 1.5% outside the body
    body_hi, body_lo = df[["open", "close"]].max(axis=1), df[["open", "close"]].min(axis=1)
    df["high"] = df.high.where(df.high < body_hi * 1.015, body_hi)
    df["low"] = df.low.where(df.low > body_lo * 0.985, body_lo)
    return df, quote


def volume_1h(max_age=600):
    """Spot FX has no central volume; CME pound futures do."""
    df = yahoo("6B=F", "1h", "730d", max_age)
    return None if df is None else df.volume[df.index == df.index.floor("h")]


def rate_diff():
    """UK minus US 5y yield, indexed by the date it could have been KNOWN (2 day lag)."""
    us = _get("fred_dgs5.csv", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS5&cosd=2023-01-01", 6 * 3600)
    uk = _get("boe_5y.csv", "https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes"
              "&Datefrom=01/Jan/2023&Dateto=now&SeriesCodes=IUDSNZC&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N", 6 * 3600)
    if us is None or uk is None:
        return None
    try:
        a = pd.read_csv(io.BytesIO(us), index_col=0)
        b = pd.read_csv(io.BytesIO(uk), index_col=0)
        a.index, b.index = pd.to_datetime(a.index), pd.to_datetime(b.index, format="%d %b %Y")
        a, b = (pd.to_numeric(x.iloc[:, 0], errors="coerce") for x in (a, b))
        d = (b - a).dropna()
        d.index = d.index.tz_localize("UTC") + pd.Timedelta(days=2)
        return d
    except Exception as e:
        WARN.append(f"yields: could not parse ({e})")
        return None


def cot():
    """Speculators' net position / open interest. Tuesday data, published Friday -> 4 day lag."""
    q = urllib.parse.urlencode({"$where": "cftc_contract_market_code='096742'", "$limit": 260,
                                "$order": "report_date_as_yyyy_mm_dd DESC"})
    b = _get("cot.json", f"https://publicreporting.cftc.gov/resource/6dca-aqww.json?{q}", 12 * 3600)
    if b is None:
        return None
    d = pd.DataFrame(json.loads(b))
    d.index = pd.to_datetime(d.report_date_as_yyyy_mm_dd).dt.tz_localize("UTC") + pd.Timedelta(days=4)
    n = lambda c: pd.to_numeric(d[c])
    s = (n("noncomm_positions_long_all") - n("noncomm_positions_short_all")) / n("open_interest_all")
    return s.sort_index()


def calendar():
    b = _get("calendar.json", "https://nfs.faireconomy.media/ff_calendar_thisweek.json", 3600)
    if b is None:
        return None
    ev = [e for e in json.loads(b) if e["country"] in ("GBP", "USD") and e["impact"] == "High"]
    for e in ev:
        e["t"] = pd.Timestamp(e["date"]).tz_convert("UTC")
    return ev


def headlines(n=6):
    b = _get("news.xml", "https://news.google.com/rss/search?q=GBPUSD+when:1d&hl=en-GB&gl=GB&ceid=GB:en", 900)
    if b is None:
        return None
    try:
        return [i.findtext("title") for i in ET.fromstring(b).iter("item")][:n]
    except ET.ParseError:
        return None
