"""Offline test: fake Telegram and fake Claude API servers. Nothing is sent anywhere."""
import json, os, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import pandas as pd

SENT, CLAUDE, REPLY = [], [], {}
class TG(BaseHTTPRequestHandler):
    def log_message(s, *a): pass
    def _ok(s, body, ctype="application/json"):
        s.send_response(200); s.send_header("Content-Type", ctype); s.end_headers(); s.wfile.write(body)
    def do_GET(s):  # file download
        s._ok(b"\x89PNG fake image", "image/png")
    def do_POST(s):
        body = json.loads(s.rfile.read(int(s.headers["Content-Length"])) or b"{}")
        if s.path.startswith("/v1/messages"):
            CLAUDE.append(body)
            msg = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": "end_turn",
                   "stop_sequence": None, "content": [{"type": "text", "text": json.dumps(REPLY["r"])}],
                   "usage": {"input_tokens": 10, "output_tokens": 10}}
            return s._ok(json.dumps(msg).encode())
        m = s.path.split("/")[-1]; r = {}
        if m == "getUpdates": r = Q[:]; Q.clear()
        if m == "sendMessage": SENT.append(body)
        if m == "getFile": r = {"file_path": "photos/x.png", "file_size": 20}
        s._ok(json.dumps({"ok": True, "result": r}).encode())
srv = HTTPServer(("127.0.0.1", 0), TG); threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_port}"
os.environ.update(TG_API=URL, ANTHROPIC_BASE_URL=URL, ANTHROPIC_API_KEY="test-not-real")
Q = []

import bot, records, evolve, backtest as B, strategy as S, signal_gbpusd as sig
D = Path(tempfile.mkdtemp())
bot.CONF = D / "t.json"; records.DATA = D / "data"; records.CHARTS = D / "data/charts"
records.TRADES = D / "data/trades.csv"; records.CHECKS = D / "data/checks.csv"
records.JOURNAL = sig.JOURNAL = D / "journal.csv"; S.SETTINGS = D / "data/strategy_settings.json"
B.OUT = D / "edge.json"
bot.save(dict(token="x", chat=7, balance=1000, risk=1, ccy="GBP"))
def send(**msg):
    SENT.clear(); Q.append(dict(update_id=1, message=dict(chat=dict(id=7), date=time.time(), **msg))); bot.run(once=True)
    return list(SENT)
def press(data):
    SENT.clear(); Q.append(dict(update_id=2, callback_query=dict(id="q", data=data, **{"from": {"id": 7}}, message=dict(chat=dict(id=7)))))
    bot.run(once=True); return list(SENT)
def btn(m, i=0): return m["reply_markup"]["inline_keyboard"][i][0]["callback_data"]

now = pd.Timestamp.now("UTC")
price = sig.data.gbpusd_1h()[1][0]
srv_open = (now - pd.Timedelta(hours=3) + pd.Timedelta(hours=records.guess_offset())).strftime("%Y.%m.%d %H:%M:%S")
pos = dict(symbol="GBPUSD", direction="sell", lots=0.03, entry=round(price + .0010, 5), stop_loss=round(price + .0045, 5),
           take_profit=round(price - .0060, 5), current_price=round(price, 5), open_time=srv_open, profit=-3.1)
REPLY["r"] = dict(kind="open_position", timeframe="H1", phone_clock=None, bid=None, ask=None, account_currency="GBP", positions=[pos], trades=[], problem=None)

# 1. screenshot -> confirmation card -> keep verdict
s = send(photo=[{"file_id": "a", "file_size": 10}, {"file_id": "b", "file_size": 20}])
card = s[0]["text"]; print(card, "\n----"); assert "SELL 0.03" in card and "London" in card
req = CLAUDE[-1]
assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default" and req["output_config"]["effort"] == "medium"
assert req["output_config"]["format"]["type"] == "json_schema" and req["messages"][0]["content"][0]["type"] == "image"
v = press(btn(s[0]))[0]["text"]; print(v, "\n----"); assert v.startswith("\U0001F7E2 KEEP") and "Close by" in v
assert len(list(records.CHARTS.iterdir())) == 1 and oct(records.CHARTS.stat().st_mode)[-3:] == "700"
assert press(btn(s[0]))[0]["text"].startswith("That button has expired")

# 2. fix flow: open time -> expired; no stop -> set stop
s = send(photo=[{"file_id": "a"}]); fixmsg = press(s[0]["reply_markup"]["inline_keyboard"][0][1]["callback_data"])[0]["text"]
assert "Reply with only" in fixmsg
t30 = (now - pd.Timedelta(hours=30)).tz_convert("Europe/London")
s = send(text=f"opened {t30:%a %H:%M}"); assert f"{t30:%a %d %b %H:%M}" in s[0]["text"], s[0]["text"]
v = press(btn(s[0]))[0]["text"]; print(v, "\n----")
if records.market_hours(t30.tz_convert("UTC"), now) >= 24: assert v.startswith("\U0001F534 CLOSE"), v
s = send(photo=[{"file_id": "a"}]); press(s[0]["reply_markup"]["inline_keyboard"][0][1]["callback_data"])
s = send(text="no sl"); assert "Stop loss: not shown" in s[0]["text"]
v = press(btn(s[0]))[0]["text"]; assert v.startswith("\U0001F7E0 SET A STOP"), v

# 3. unreadable picture; missing side asks for typing
REPLY["r"] = dict(kind="other", timeframe=None, phone_clock=None, bid=None, ask=None, account_currency=None, positions=[], trades=[], problem="this is a cat")
assert "cat" in send(photo=[{"file_id": "a"}])[0]["text"]
REPLY["r"] = dict(kind="open_position", timeframe=None, phone_clock=None, bid=None, ask=None, account_currency=None, problem=None, trades=[],
                  positions=[{**pos, "direction": None}])
s = send(photo=[{"file_id": "a"}]); assert "I still need buy or sell" in s[0]["text"], s[0]["text"]
s = send(text="sell 1.30000 sl 1.3040 tp 1.2900 lots 0.02"); assert "SELL 0.02 lots at 1.30000" in s[0]["text"]

# 4. history screenshot -> save (dedupe) -> stats
def tr(i, d, op, cp, pr, sl):
    o = now - pd.Timedelta(days=i, hours=5) + pd.Timedelta(hours=records.guess_offset())
    return dict(ticket=str(1000 + i), symbol="GBPUSD", direction=d, lots=0.02, open_time=f"{o:%Y.%m.%d %H:%M:%S}", open_price=op,
                close_time=f"{o + pd.Timedelta(hours=4):%Y.%m.%d %H:%M:%S}", close_price=cp, stop_loss=sl, take_profit=None,
                profit=pr, swap=-0.1, commission=0.0)
trades = [tr(i, "buy" if i % 2 else "sell", 1.3, 1.3 + (.002 if i % 3 else -.004) * (1 if i % 2 else -1), 3.0 if i % 3 else -6.0,
             1.297 if i % 2 else 1.303) for i in range(1, 25)] + [dict(tr(99, "buy", 1, 1, 0, None), direction=None)]
REPLY["r"] = dict(kind="trade_history", timeframe=None, phone_clock=None, bid=None, ask=None, account_currency="GBP", positions=[], trades=trades, problem=None)
s = send(document={"file_id": "d", "mime_type": "image/png", "file_name": "hist.png"}, caption="my history")
assert "24 closed trade" in s[0]["text"] and "more" in s[0]["text"]; assert "my history" in CLAUDE[-1]["messages"][0]["content"][1]["text"]
assert "Saved 24 new" in press(btn(s[0]))[0]["text"]
s = send(document={"file_id": "d", "mime_type": "image/png", "file_name": "hist.png"})
assert "Saved 0 new" in press(btn(s[0]))[0]["text"]
st = send(text="/stats")[0]["text"]; print(st, "\n----"); assert "YOUR GBPUSD TRADES (24" in st and "Buys: 12" in st
assert oct(records.TRADES.stat().st_mode)[-3:] == "600"

# 5. statement file types
import vision
html = "<html><body><table><tr><td>GBPUSD</td><td>buy</td></tr></table><script>x</script></body></html>".encode("utf-16")
c = vision._content(html, "text/html", "ReportHistory.html"); assert "GBPUSD | buy" in c["text"] and "script" not in c["text"]
try: vision._content(b"x", "application/vnd.ms-excel", "a.xlsx"); raise AssertionError
except ValueError: pass

# 6. other commands
send(text="/servertime " + (now + pd.Timedelta(hours=2)).strftime("%H:%M")); assert bot.load()["server_offset"] == 2
assert "Something failed" not in send(text="/strategy")[0]["text"]
assert "Nothing to undo" in send(text="/undo")[-1]["text"]

# 7. time maths
T = lambda s: pd.Timestamp(s, tz="Europe/London").tz_convert("UTC")
assert records.market_hours(T("2026-12-04 20:00"), T("2026-12-07 00:00")) == 4.0   # Fri 20-22 + Sun 22-24
assert records.add_market_hours(T("2026-12-04 12:00"), 24) == T("2026-12-07 12:00")
assert records.parse_time("2026.12.04 14:05:00", 2) == pd.Timestamp("2026-12-04 12:05", tz="UTC")
L = lambda s: records.london_time(s, now=T("2026-12-04 13:00"))
assert L("11:05") == T("2026-12-04 11:05") and L("14:00") == T("2026-12-03 14:00")
assert L("yesterday 11:05") == T("2026-12-03 11:05") and L("thu 09:00") == T("2026-12-03 09:00") and L("mon 09:00") == T("2026-11-30 09:00")
assert L("03/12 11:05") == T("2026-12-03 11:05") and L("tomorrow 1") is None
# 8. real case from 04 Dec: chart with no entry price -> entry from floating profit, matched to the bot signal by SL/TP
pd.DataFrame([dict(time=now - pd.Timedelta(minutes=5), dir=-1, entry=1.2983, stop=1.30019, target=1.29451, lots=.05, score=-.43, verdict="DEMO ONLY")]).to_csv(records.JOURNAL, index=False)
assert records.infer_entry(-1, .01, -.28, 1.29898, 1.29901, "GBP") == 1.29865
REPLY["r"] = dict(kind="open_position", timeframe="M30", phone_clock="14:39", bid=1.29898, ask=1.29901, account_currency="GBP", trades=[], problem=None,
                  positions=[dict(symbol="GBPUSD", direction="sell", lots=.01, entry=None, stop_loss=1.30019, take_profit=1.29451, current_price=1.29898, open_time=None, profit=-.28)])
s = send(photo=[{"file_id": "a"}]); assert "at 1.29865 (worked out from the -0.28 GBP" in s[0]["text"], s[0]["text"]
v = press(btn(s[0]))[0]["text"]; assert "Follows the bot's" in v and "Open time taken from the signal" in v and "expired" not in v, v
REPLY["r"]["positions"][0]["profit"] = None
s = send(photo=[{"file_id": "a"}]); assert "at 1.29830 (the bot's" in s[0]["text"], s[0]["text"]
j = pd.DataFrame([dict(time=pd.Timestamp("2026-12-04 11:05:35Z"), dir=-1, entry=1.29319, stop=1.29684, target=1.28589, lots=.03, score=-.37, verdict="DEMO ONLY")])
j.to_csv(records.JOURNAL, index=False); records.TRADES.unlink()
records.add_trades([dict(key="T58131885", symbol="GBPUSD", dir=-1, lots=.01, open_time=pd.Timestamp("2026-12-04 11:06:41Z"), open_price=1.29302,
                         close_time=pd.Timestamp("2026-12-04 13:30:05Z"), close_price=1.29905, stop=1.299, target=1.28589, profit=-4.64, costs=-.04)])
st = records.stats_text(dict(ccy="GBP", balance=1000)); assert "further away than the plan (by 22 pips" in st, st
print("features: ok")
