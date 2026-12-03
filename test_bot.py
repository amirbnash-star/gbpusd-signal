import json, os, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
Q, SENT = [], []
class H(BaseHTTPRequestHandler):
    def log_message(s,*a): pass
    def do_POST(s):
        kw=json.loads(s.rfile.read(int(s.headers["Content-Length"]))); m=s.path.split("/")[-1]; r={}
        if m=="getUpdates": r=[u for u in Q if u["update_id"]>=kw["offset"]]
        if m=="sendMessage": SENT.append(kw)
        b=json.dumps({"ok":True,"result":r}).encode(); s.send_response(200); s.end_headers(); s.wfile.write(b)
srv=HTTPServer(("127.0.0.1",0),H); threading.Thread(target=srv.serve_forever,daemon=True).start()
os.environ["TG_API"]=f"http://127.0.0.1:{srv.server_port}"
import bot, signal_gbpusd as sig, strategy as S, pandas as pd
D=Path(tempfile.mkdtemp()); bot.CONF=D/"t.json"; sig.JOURNAL=D/"j.csv"
bot.save(dict(token="x",chat=7,balance=1000,risk=.5,ccy="GBP"))
assert oct(bot.CONF.stat().st_mode)[-3:]=="600"
def ask(t,chat=7,age=0):
    SENT.clear(); Q[:]=[dict(update_id=1,message=dict(chat=dict(id=chat),text=t,date=time.time()-age))]
    bot.run(once=True); return SENT[0]["text"] if SENT else None
assert ask("trade?",chat=8) is None
assert "offline" in ask("trade?",age=900)
assert "at most 2" in ask("/risk 5") and "500" in ask("/balance 500") and bot.load()["balance"]==500
ask("/balance 1000")
assert "over 1%" in ask("trade 1.5000") and "/trade" in ask("hello")
a=ask("Should I trade or not?"); print(a,"\n-----")
print(ask("/levels"),"\n-----")
assert not sig.JOURNAL.exists() or "NO TRADE" not in a
S.THRESHOLD=.01; sig.blockers=lambda *x:[]
a=ask("trade?"); print(a,"\n-----"); assert all(k in a for k in("Entry zone","Stop loss","Take profit","Lots","Valid until","Close by"))
ask("trade?"); assert len(pd.read_csv(sig.JOURNAL))==1     # still open -> not logged twice
assert "open" in ask("/review")
def boom(*a,**k): raise RuntimeError
sig.evaluate=boom; assert ask("trade?").startswith("NO TRADE")
T=lambda s:pd.Timestamp(s,tz="Europe/London").tz_convert("UTC")
assert f"{sig.time_exit(T('2026-12-04 12:00')):%a %H}"=="Mon 12" and f"{sig.time_exit(T('2026-12-03 15:00')):%a %H}"=="Fri 15"
assert "AAAA" not in bot.redact(ValueError("bot123456789:"+"A"*35))
print("bot: ok")
