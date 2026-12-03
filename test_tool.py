import numpy as np, pandas as pd, data, strategy as S
from signal_gbpusd import size, blockers
df,_=data.gbpusd_1h(36000); v,r,c=data.volume_1h(36000),data.rate_diff(),data.cot()
assert r is not None and c is not None and v is not None, data.WARN
full=S.features(df,v,r,c)
# look-ahead: truncating all future data must not change any past row
for n in (3000,7777,12345,len(df)-37):
    end=df.index[n-1]+pd.Timedelta(hours=1)
    part=S.features(df.iloc[:n],v[v.index<end],r[r.index<=end],c[c.index<=end])
    pd.testing.assert_frame_equal(part.iloc[-200:],full.iloc[n-200:n],check_exact=False,rtol=1e-9)
print("no look-ahead: ok; inputs non-empty:",{k:float((full[k].fillna(0)!=0).mean().round(2)) for k in S.WEIGHTS})
assert full.score.abs().max()<=1
# sizing: 1000 GBP, 1%, 20 pip stop at 1.25 -> pip 8 GBP/lot, 21.5 pips -> 172/lot -> .05 lots, loss 8.60
l,loss,gain,m,_=size(1000,"GBP",1,.0020,1.25,30); assert l==.05 and abs(loss-8.6)<1e-9 and abs(gain-.05*38.5*8)<1e-9 and abs(m-5000/30)<1e-9
assert size(50,"USD",.5,.0020,1.25,30)[0]==0
def bars(*x): return pd.DataFrame(x,columns=["open","high","low","close"])
assert S.resolve(bars((1,1.03,.98,1)),0,1,1,.99,1.02)[0]==-1            # both touched -> stop
assert abs(S.resolve(bars((1,1.03,.995,1)),0,1,1,.99,1.02)[0]-2)<1e-9
assert abs(S.resolve(bars((1,1.005,.995,1),(.97,.98,.96,.97)),0,1,1,.99,1.02)[0]+3)<1e-9  # gap costs 3R
assert S.resolve(bars((1,1.005,.98,.99)),0,-1,1,1.01,.98)[0]>1.99       # short target
ro=pd.Series(dict(rvol=1.)); e=[dict(t=pd.Timestamp("2026-12-04 13:30Z"),country="USD",title="NFP")]
assert any("NFP" in x for x in blockers(e,pd.Timestamp("2026-12-04 12:00Z"),ro,5))
assert not blockers(e,pd.Timestamp("2026-12-03 12:00Z"),ro,5) and blockers(None,pd.Timestamp("2026-12-03 12:00Z"),ro,5)
print("sizing, exits, news block: ok")
