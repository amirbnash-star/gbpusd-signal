"""Telegram bot. Long polling, so nothing on this computer is exposed to the internet.
Answers only the one paired chat. It never places orders."""
import getpass, json, os, re, secrets, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path
import signal_gbpusd as sig

CONF = Path(__file__).parent / "telegram.json"
API = os.environ.get("TG_API", "https://api.telegram.org")
HELP = """Ask "trade?" or /trade - verdict now
/trade 1.2980 - same, using your MT5 price
/levels - show levels even when it's NO TRADE
/review - how past signals did
/balance 1000   /risk 0.5   /ccy GBP   /settings"""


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


def send(c, text):
    call(c["token"], "sendMessage", chat_id=c["chat"], text=text[:4000],
         reply_markup={"keyboard": [["Trade?", "/levels"], ["/review", "/settings"]], "resize_keyboard": True})


def push(text):
    c = load()
    send(c, text)


def settings(c):
    return f"Balance {c['balance']:g} {c['ccy']}, risk {c['risk']:g}% per trade"


def reply(c, text):
    t = text.strip().lower()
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
    if t.startswith("/settings"): return settings(c)
    if t.startswith("/review"): return sig.review_text()
    levels = t.startswith("/levels")
    if levels or re.search(r"\b(trade|signal|buy|sell)\b", t):
        m = re.search(r"\b([01]\.\d{2,5})\b", t)
        e = sig.evaluate(c["balance"], c["risk"], c["ccy"], price_in=float(m[1]) if m else None, log=not levels)
        return sig.short(e, levels)
    return HELP


def handle(c, u):
    m = u.get("message") or {}
    if (m.get("chat") or {}).get("id") != c["chat"] or not m.get("text"):
        return                       # strangers get silence
    if time.time() - m.get("date", 0) > 300:
        return send(c, "I was offline when you asked, so I skipped that. Ask again for a current signal.")
    try:
        out = reply(c, m["text"])
    except ValueError as x:
        out = f"Can't do that: {x}"
    except (Exception, SystemExit) as x:
        out = f"NO TRADE: could not produce a signal ({type(x).__name__}). Try again in a minute."
        print(redact(x), flush=True)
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
