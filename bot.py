"""Telegram bot. Long polling, so nothing on this computer is exposed to the internet.
Answers only the one paired chat. It never places orders."""
import getpass, json, os, re, secrets, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
import evolve, records, signal_gbpusd as sig

CONF = Path(__file__).parent / "telegram.json"
API = os.environ.get("TG_API", "https://api.telegram.org")
HELP = """Ask "trade?" or /trade - verdict now
/trade 1.2980 - same, using your MT5 price
/levels - show levels even when it's NO TRADE
Send a SCREENSHOT of an open GBPUSD position (chart or Trade tab) - keep or close?
Send a screenshot of MT5 History (or a statement file) - saves your real trades
/stats - your real results and what they say
/adjust - test strategy changes against history (you approve any change)
/strategy - current settings and changes   /undo - undo the last change
/review - how the bot's own signals did
/balance 1000   /risk 0.5   /ccy GBP   /servertime 14:05   /settings"""

PENDING = {}          # id -> pending item waiting for a button (lost on restart, which is fine)


def redact(x):
    return re.sub(r"\d{6,}:[A-Za-z0-9_-]{20,}", "<token>", repr(x))


def load():
    if not CONF.exists():
        sys.exit("Not set up yet. Run: ./gbpusd bot-setup")
    return json.loads(CONF.read_text())


def save(c):
    tmp = CONF.with_suffix(".tmp")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps(c))
    tmp.replace(CONF)


def call(token, method, _timeout=40, **kw):
    req = urllib.request.Request(f"{API}/bot{token}/{method}", json.dumps(kw).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=_timeout) as r:
        return json.load(r)["result"]


KEYBOARD = {"keyboard": [["Trade?", "/levels"], ["/stats", "/review"]], "resize_keyboard": True}


def send(c, text, buttons=None):
    """buttons: list of rows of (label, callback data)."""
    markup = {"inline_keyboard": [[{"text": a, "callback_data": b} for a, b in row] for row in buttons]} if buttons else KEYBOARD
    call(c["token"], "sendMessage", chat_id=c["chat"], text=text[:4000], reply_markup=markup)


def push(text):
    c = load()
    send(c, text)


def settings(c):
    off = c.get("server_offset")
    return (f"Balance {c['balance']:g} {c['ccy']}, risk {c['risk']:g}% per trade, MT5 server time "
            + (f"GMT{off:+d}" if off is not None else f"not set (assuming GMT+{records.guess_offset()}; send /servertime HH:MM)"))


def offset(c):
    return c["server_offset"] if c.get("server_offset") is not None else records.guess_offset()


def download(c, file_id):
    f = call(c["token"], "getFile", file_id=file_id)
    if f.get("file_size", 0) > 15_000_000:
        raise ValueError("that file is over 15 MB")
    with urllib.request.urlopen(f"{API}/file/bot{c['token']}/{f['file_path']}", timeout=60) as r:
        return r.read()


# ---------- pictures and files ----------
def on_file(c, m):
    import vision
    if m.get("photo"):
        ph = max(m["photo"], key=lambda p: p.get("file_size", 0))
        fid, mime, name = ph["file_id"], "image/jpeg", "photo.jpg"
    else:
        d = m["document"]
        fid, mime, name = d["file_id"], d.get("mime_type", ""), d.get("file_name", "file")
    raw = download(c, fid)
    records.private_dirs()
    ext = Path(name).suffix or ".jpg"
    path = records.CHARTS / f"{time.strftime('%Y%m%d-%H%M%S')}{ext}"
    path.touch(mode=0o600)
    path.write_bytes(raw)
    call(c["token"], "sendChatAction", chat_id=c["chat"], action="typing")
    r = vision.read(raw, mime, name, m.get("caption", ""))
    if r.kind == "open_position" and r.positions:
        ps = [p for p in r.positions if "GBPUSD" in (p.symbol or "GBPUSD").upper().replace("/", "")]
        if not ps:
            return "I only check GBPUSD positions, and none is in this picture."
        for p in ps:
            d = 1 if p.direction == "buy" else -1 if p.direction == "sell" else None
            price = (r.bid if d == 1 else r.ask if d == -1 else None) or p.current_price
            item = dict(kind="pos", image=str(path), dir=d, entry=p.entry, stop=p.stop_loss, target=p.take_profit,
                        lots=p.lots, price=price, opened=records.parse_time(p.open_time, offset(c)), timeframe=r.timeframe)
            if d and item["entry"] is None:
                item["entry"] = records.infer_entry(d, p.lots, p.profit, r.bid or p.current_price, r.ask or p.current_price, c["ccy"])
                if item["entry"] is not None:
                    item["entry_note"] = f"worked out from the {p.profit:+.2f} {c['ccy']} profit shown"
                else:
                    s = records.match_signal(d, None, stop=item["stop"], target=item["target"])
                    if s is not None:
                        item["entry"], item["entry_note"] = round(float(s.entry), 5), f"the bot's {s.time.tz_convert(records.LON):%H:%M} signal price"
            ask_confirm(c, item)
        return None
    if r.kind == "trade_history" and r.trades:
        rows = []
        for t in r.trades:
            if t.direction not in ("buy", "sell") or t.open_price is None or t.close_price is None:
                continue
            rows.append(dict(key=records.trade_key(t.model_dump()), symbol=(t.symbol or "").upper(), dir=1 if t.direction == "buy" else -1,
                             lots=t.lots, open_time=records.parse_time(t.open_time, offset(c)), open_price=t.open_price,
                             close_time=records.parse_time(t.close_time, offset(c)), close_price=t.close_price, stop=t.stop_loss,
                             target=t.take_profit, profit=t.profit, costs=(t.swap or 0) + (t.commission or 0)))
        if not rows:
            return "I found trades but none had a direction and both prices. Try a clearer screenshot."
        key = secrets.token_hex(4)
        PENDING[key] = dict(kind="hist", rows=rows)
        lines = [f"{'BUY ' if x['dir'] > 0 else 'SELL'} {x['symbol']} {x['lots'] or '?'} {x['open_price']} -> {x['close_price']} "
                 f"{x['profit'] if x['profit'] is not None else '?'}" for x in rows[:15]]
        more = f"\n...and {len(rows) - 15} more" if len(rows) > 15 else ""
        send(c, f"I read {len(rows)} closed trade(s):\n" + "\n".join(lines) + more + "\n\nSave them to your record?",
             [[("Save", f"save:{key}"), ("Discard", f"drop:{key}")]])
        return None
    return f"I couldn't use that picture: {r.problem or 'it is not an MT5 position or history screen'}."


def card(item):
    d = {1: "BUY", -1: "SELL"}.get(item["dir"], "? side")
    f = lambda x: f"{x:.5f}" if x is not None else "not shown"
    opened = (f"{item['opened'].tz_convert(records.LON):%a %d %b %H:%M} London" if item.get("opened") is not None else "not shown")
    note = f" ({item['entry_note']})" if item.get("entry_note") else ""
    return (f"I read this position:\n{d} {item['lots'] or '?'} lots at {f(item['entry'])}{note}\nStop loss: {f(item['stop'])}\n"
            f"Take profit: {f(item['target'])}\nOpened: {opened}\nPrice in picture: {f(item['price'])}"
            + (f"\nChart: {item['timeframe']}" if item.get("timeframe") else "") + "\n\nIs that right?")


def ask_confirm(c, item):
    key = secrets.token_hex(4)
    PENDING[key] = item
    if item["dir"] is None or item["entry"] is None:
        PENDING["fix"] = key
        need = " and ".join(x for x, ok in (("buy or sell", item["dir"]), ("the entry price", item["entry"])) if ok is None)
        return send(c, card(item) + f"\n\nI still need {need}. Reply like: sell 1.2932 (add sl, tp, lots or opened 11:05 if those are wrong)")
    send(c, card(item), [[("Correct, check it", f"ok:{key}"), ("Fix something", f"fix:{key}")]])


def apply_fix(item, text):
    t = text.lower()
    if re.search(r"\bbuy\b", t): item["dir"] = 1
    if re.search(r"\bsell\b", t): item["dir"] = -1
    for word, field in (("entry", "entry"), ("sl", "stop"), ("stop", "stop"), ("tp", "target"), ("target", "target"), ("lots?", "lots")):
        m = re.search(rf"\b{word}\s*[:=]?\s*(\d+(?:\.\d+)?)", t)
        if m: item[field] = float(m[1])
    m = re.search(r"\b(?:buy|sell)\s+(1\.\d{2,5})", t)
    if m: item["entry"] = float(m[1])
    if m or re.search(r"\bentry\b", t): item.pop("entry_note", None)
    if re.search(r"\bno (sl|stop)\b", t): item["stop"] = None
    if re.search(r"\bno (tp|target)\b", t): item["target"] = None
    m = re.search(r"\bopened\s+(" + records.WHEN + ")", t)
    if m:
        item["opened"] = records.london_time(m[1])
        if item["opened"] is None:
            item["opened_text"] = "time not understood"
    return item


def run_check(c, item):
    e = sig.evaluate(c["balance"], c["risk"], c["ccy"], log=False)
    head, lines = records.check_position(item, e, c)
    records.log_check(item, head, item.get("image"))
    lon = e["now"].tz_convert(records.LON)
    return f"{head}\nGBPUSD {'BUY' if item['dir'] > 0 else 'SELL'} {item['entry']:.5f} | {lon:%a %d %b %H:%M} London\n\n" + "\n".join(lines)


def on_button(c, q):
    call(c["token"], "answerCallbackQuery", callback_query_id=q["id"])
    action, _, key = q.get("data", "").partition(":")
    item = PENDING.get(key)
    if item is None:
        return "That button has expired. Send the picture or command again."
    if action == "ok":
        PENDING.pop(key)
        return run_check(c, item)
    if action == "fix":
        PENDING["fix"] = key
        return ("Reply with only what's wrong, e.g.: sl 1.2970 tp 1.2860 lots 0.03 opened 11:05\n"
                "Open time is London time; add the day if it wasn't today: opened yesterday 11:05, opened thu 11:05, opened 03/12 11:05. Or: no sl")
    if action == "save":
        PENDING.pop(key)
        n = records.add_trades(item["rows"])
        return f"Saved {n} new trade(s) ({len(item['rows']) - n} already recorded). Send /stats to see your results."
    if action == "drop":
        PENDING.pop(key)
        return "Discarded."
    if action == "apply":
        PENDING.pop(key)
        send(c, "Applying and re-testing... (about a minute)")
        return evolve.save(item["values"], item["reason"])
    if action == "keep":
        PENDING.pop(key)
        return "Kept the current settings."
    return HELP


# ---------- text ----------
def reply(c, text):
    t = text.strip().lower()
    fix = PENDING.get("fix")
    if fix and fix in PENDING and not t.startswith("/") and t not in ("trade?", "trade"):
        PENDING.pop("fix")
        item = apply_fix(PENDING.pop(fix), text)
        ask_confirm(c, item)
        return None
    m = re.match(r"/(balance|risk)\s+([\d.]+)$", t)
    if m:
        v = float(m[2])
        if m[1] == "risk" and not 0 < v <= 2: return "Risk must be above 0 and at most 2."
        if m[1] == "balance" and v <= 0: return "Balance must be above 0."
        c[m[1]] = v
        save(c)
        return settings(c)
    m = re.match(r"/ccy\s+(gbp|usd)$", t)
    if m:
        c["ccy"] = m[1].upper()
        save(c)
        return settings(c)
    m = re.match(r"/servertime\s+(\d{1,2})[:.](\d{2})$", t)
    if m:
        now = time.gmtime()
        diff = (int(m[1]) * 60 + int(m[2]) - (now.tm_hour * 60 + now.tm_min)) % 1440
        c["server_offset"] = int(round((diff if diff <= 720 else diff - 1440) / 60))
        save(c)
        return settings(c)
    if re.match(r"opened\s", t):
        return "Send the position screenshot again and use Fix, or include the time when I ask."
    if t.startswith("/settings"): return settings(c) + "\n" + evolve.describe()
    if t.startswith("/review"): return sig.review_text()
    if t.startswith("/stats"): return records.stats_text(c)
    if t.startswith("/strategy"): return evolve.describe()
    if t.startswith("/undo"):
        send(c, "Undoing and re-testing... (about a minute)")
        return evolve.undo()
    if t.startswith("/adjust"):
        send(c, "Testing strategy variants on 2+ years of prices... (1-3 minutes)")
        text, props = evolve.explore()
        if not props:
            return text
        buttons = []
        for label, values, reason in props[:3]:
            key = secrets.token_hex(4)
            PENDING[key] = dict(kind="apply", values=values, reason=reason)
            buttons.append([(f"Apply: {label}"[:60], f"apply:{key}")])
        key = secrets.token_hex(4)
        PENDING[key] = dict(kind="keep")
        send(c, text, buttons + [[("Keep current settings", f"keep:{key}")]])
        return None
    levels = t.startswith("/levels")
    if levels or re.search(r"\b(trade|signal|buy|sell)\b", t):
        m = re.search(r"\b([01]\.\d{2,5})\b", t)
        e = sig.evaluate(c["balance"], c["risk"], c["ccy"], price_in=float(m[1]) if m else None, log=not levels)
        return sig.short(e, levels)
    return HELP


def handle(c, u):
    q = u.get("callback_query")
    m = u.get("message") or (q or {}).get("message") or {}
    if (m.get("chat") or {}).get("id") != c["chat"] or (q and q.get("from", {}).get("id") != c["chat"]):
        return                       # strangers get silence
    if not q and time.time() - m.get("date", 0) > 300:
        return send(c, "I was offline when you sent that, so I skipped it. Send it again for a current answer.")
    try:
        if q:
            out = on_button(c, q)
        elif m.get("photo") or m.get("document"):
            out = on_file(c, m)
        elif m.get("text"):
            out = reply(c, m["text"])
        else:
            return
    except ValueError as x:
        out = f"Can't do that: {x}"
    except (Exception, SystemExit) as x:
        out = f"NO TRADE: something failed ({type(x).__name__}), so no advice. Try again in a minute."
        print(redact(x), flush=True)
    if out:
        send(c, out)


def run(once=False):
    c, off = load(), 0
    while True:
        try:
            for u in call(c["token"], "getUpdates", offset=off, timeout=30):
                off = u["update_id"] + 1
                handle(c, u)
        except urllib.error.HTTPError as x:
            if x.code in (401, 404):
                sys.exit("Telegram rejected the token. Run ./gbpusd bot-setup again.")
            print("telegram", x.code, flush=True); time.sleep(5)
        except Exception as x:        # network down, laptop asleep
            print("network:", type(x).__name__, flush=True); time.sleep(5)
        if once: return off


def _service(*x):
    return subprocess.run(["systemctl", "--user", *x], capture_output=True, text=True)


def start(price=None):
    """Start the bot service, send a fresh report to Telegram, and print it."""
    c = load()
    _service("start", "gbpusd-bot")
    time.sleep(3)
    print("Bot service:", _service("is-active", "gbpusd-bot").stdout.strip() or "unknown")
    try:
        text = sig.short(sig.evaluate(c["balance"], c["risk"], c["ccy"], price_in=price))
    except (Exception, SystemExit) as x:
        text = f"NO TRADE: could not produce a signal ({redact(x)})"
    try:
        send(c, "Trader app started.\n\n" + text)
        print("Telegram: report sent")
    except Exception as x:
        print("Telegram: could not send:", redact(x))
    print("Settings:", settings(c), "\n")
    print(text)


def stop():
    _service("stop", "gbpusd-bot")
    print("Bot service:", _service("is-active", "gbpusd-bot").stdout.strip())


def setup():
    token = getpass.getpass("Bot token from @BotFather (hidden as you paste): ").strip()
    try:
        me = call(token, "getMe")
    except Exception:
        sys.exit("Telegram rejected that token, or there is no internet.")
    bal = float(input("Account balance, e.g. 1000: "))
    if bal <= 0: sys.exit("Balance must be above 0.")
    ccy = (input("Account currency GBP or USD [GBP]: ").strip() or "GBP").upper()
    if ccy not in ("GBP", "USD"): sys.exit("Currency must be GBP or USD.")
    code = f"{secrets.randbelow(10**6):06d}"
    print(f"\nIn Telegram open @{me['username']}, press Start, and send this code: {code}\nWaiting up to 5 minutes...")
    off, end, chat = 0, time.time() + 300, None
    while chat is None and time.time() < end:
        for u in call(token, "getUpdates", offset=off, timeout=20):
            off = u["update_id"] + 1
            m = u.get("message") or {}
            if m.get("text", "").strip() == code and m["chat"]["type"] == "private":
                chat = m["chat"]["id"]
    if chat is None: sys.exit("No code received. Run setup again.")
    call(token, "getUpdates", offset=off, timeout=0)
    c = dict(token=token, chat=chat, balance=bal, risk=0.5, ccy=ccy)
    save(c)
    send(c, "Paired. " + settings(c) + "\n\n" + HELP)
    if os.environ.get("TG_NO_SERVICE"): return
    unit = Path.home() / ".config/systemd/user/gbpusd-bot.service"
    unit.parent.mkdir(parents=True, exist_ok=True)
    here = Path(__file__).parent
    unit.write_text(f"""[Unit]
Description=GBPUSD Telegram signal bot
[Service]
ExecStart={here}/gbpusd bot
Restart=on-failure
RestartSec=15
UMask=0077
NoNewPrivileges=true
[Install]
WantedBy=default.target
""")
    ok = all(subprocess.run(["systemctl", "--user", *x]).returncode == 0 for x in
             (["daemon-reload"], ["enable", "gbpusd-bot"], ["restart", "gbpusd-bot"]))
    print("Bot is running and will start when you log in." if ok else "Could not start the service; run: ./gbpusd bot")
