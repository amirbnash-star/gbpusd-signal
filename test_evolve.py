import json, tempfile, time
from pathlib import Path
import backtest as B, evolve, strategy as S
D = Path(tempfile.mkdtemp()); S.SETTINGS = D / "s.json"; B.OUT = D / "edge.json"
import records; records.DATA = D; records.CHARTS = D / "c"; records.TRADES = D / "t.csv"; records.JOURNAL = D / "j.csv"
t0 = time.time(); text, props = evolve.explore(); print(text); print(f"[{time.time()-t0:.0f}s] proposals:", [p[0] for p in props])
base = evolve.current()
print(evolve.save({"THRESHOLD": 0.40}, "test change")); assert S.THRESHOLD == 0.40 and json.loads(B.OUT.read_text())["settings"]["THRESHOLD"] == 0.40
print(evolve.save({"RR": 2.5}, "test change 2")); assert S.RR == 2.5 and S.THRESHOLD == 0.40
print(evolve.undo()); assert S.RR == base["RR"] and S.THRESHOLD == 0.40
print(evolve.undo()); assert evolve.current() == base and not S.SETTINGS.exists()
print("evolve: ok")
