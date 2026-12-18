import pandas as pd, numpy as np, json, sys
df=pd.read_parquet('panel.parquet')
dates=sorted(df.date.unique()); di={d:i for i,d in enumerate(dates)}; ND=len(dates)
FLAT_W=float(sys.argv[1]) if len(sys.argv)>1 else 0.15
FLAT_N=int(sys.argv[2]) if len(sys.argv)>2 else 15
RETR=float(sys.argv[3]) if len(sys.argv)>3 else 0.5
QUIET=60; GAP=5; AGE_LO,AGE_HI=10,120
EV=sys.argv[4] if len(sys.argv)>4 else 'sh'
df['up10']=df.sh|((df.aC/df.groupby('code',sort=False).aC.shift(1)-1)>=0.10)
V=pd.read_csv('/sessions/dreamy-relaxed-newton/mnt/株式投資/docs/value_screen.csv',dtype=str).set_index('code'); MC=pd.to_numeric(V.mcap_oku,errors='coerce'); PXN=pd.to_numeric(V.price,errors='coerce')
def flat_span(c,cap=260):
    n=len(c); out=np.zeros(n,int)
    for t in range(n):
        if not c[t]==c[t]: continue
        mx=mn=c[t]; L=1
        for k in range(t-1,max(-1,t-cap),-1):
            x=c[k]
            if x!=x: break
            mx=max(mx,x); mn=min(mn,x)
            if mx/mn-1>FLAT_W: break
            L+=1
        out[t]=L
    return out
def bracket(o,h,l,c,i,tp=.20,sl=-.08,hold=20,cost=.0025):
    # i: シグナル日。翌営業日の始値で買い
    e=i+1
    if e>=len(o) or not o[e]==o[e]: return None
    if e+hold-1>=len(o): return None
    p=o[e]; up=p*(1+tp); dn=p*(1+sl)
    for k in range(e,e+hold):
        if not h[k]==h[k]: continue
        if k>e and o[k]<=dn: return ('SL',o[k]/p-1-cost)
        if k>e and o[k]>=up: return ('TP',o[k]/p-1-cost)
        if l[k]<=dn: return ('SL',sl-cost)
        if h[k]>=up: return ('TP',tp-cost)
    k=e+hold-1; cc=c[k] if c[k]==c[k] else np.nan
    return ('TO',cc/p-1-cost)
eps=[]; rows=[]
for code,g in df.groupby('code',sort=False):
    g=g.reset_index(drop=True); n=len(g)
    if n<QUIET+30: continue
    idx=np.array([di[d] for d in g.date]); 
    o,h,l,c=(g['a'+x].to_numpy() for x in 'OHLC'); cf=pd.Series(c).ffill().to_numpy()
    sh=g[EV].to_numpy(); raw=g.C.ffill().to_numpy(); to20=g.to.rolling(20,min_periods=10).mean().to_numpy()
    L=flat_span(cf)
    shi=np.flatnonzero(sh)
    # クラスター
    cl=[]
    for i in shi:
        if cl and i-cl[-1][-1]<=GAP: cl[-1].append(i)
        else: cl.append([i])
    # 将来の S高まで
    nxt=np.full(n,10**6); last=10**6
    for i in range(n-1,-1,-1):
        nxt[i]=last-i if last<10**6 else 10**6
        if sh[i]: last=i
    prv=np.full(n,10**6); last=-10**6
    for i in range(n):
        prv[i]=i-last if last>-10**6 else 10**6
        if sh[i]: last=i
    state=np.zeros(n,bool); post=np.zeros(n,bool); epid=np.full(n,-1); crt=np.zeros(n,bool)
    for j,cc in enumerate(cl):
        t0,te=cc[0],cc[-1]
        if t0<QUIET: continue
        if j>0 and t0-cl[j-1][-1]<=QUIET: continue
        B=cf[t0-1]; pe=min(n-1,te+10)
        t2=cl[j+1][0] if j+1<len(cl) else None
        if t2 is not None: pe=min(pe,t2-1)
        tpk=t0+int(np.nanargmax(h[t0:pe+1])); P=h[tpk]
        q=np.nanmax(h[t0-QUIET:t0])/np.nanmin(l[t0-QUIET:t0])-1
        end=(t2-1) if t2 is not None else n-1
        thr=B+RETR*(P-B)
        after=np.flatnonzero(cf[tpk+1:end+1]<=thr)
        tcr=(tpk+1+after[0]) if len(after) else None
        mdd=(np.nanmin(cf[tpk:end+1])/P-1) if end>=tpk else np.nan
        e=dict(code=code,name=g.name[0],market=g.market[0],t0=g.date[t0],te=g.date[te],nsh=len(cc),stick=bool(g.sh_stick[t0]),sector=g.sector[0],px=raw[t0-1],mcap=(MC.get(code,np.nan)*cf[t0-1]/cf[n-1]) if cf[n-1]==cf[n-1] else np.nan,
               quiet=q,surge=P/B-1,pk_days=tpk-t0,crash=tcr is not None,crash_days=(tcr-tpk) if tcr is not None else np.nan,mdd=mdd,
               follow=n-1-te,gap=(t2-te) if t2 is not None else np.nan,t2=g.date[t2] if t2 is not None else None,
               to20=to20[t0-1])
        if t2 is not None:
            e.update(flat_pre=L[t2-1],pos_pre=(cf[t2-1]-B)/(P-B),dd_pre=cf[t2-1]/P-1)
        e.update(B=B,P=P,tpk=g.date[tpk],tcr=g.date[tcr] if tcr is not None else None,L_last=int(L[n-1]),c_last=cf[n-1],last=g.date[n-1],to_last=to20[n-1])
        eps.append(e); eid=len(eps)-1
        # 状態
        for t in range(te+AGE_LO,min(end,te+AGE_HI)+1):
            post[t]=True; epid[t]=eid
            if tcr is not None and t>=tcr:
                crt[t]=True
                if L[t]>=FLAT_N: state[t]=True
    b2=(prv>120)&(L>=FLAT_N)&(np.arange(n)>=120)
    hs=pd.Series(h)
    fm20=hs[::-1].rolling(20,min_periods=1).max()[::-1].shift(-1).to_numpy(); fm60=hs[::-1].rolling(60,min_periods=1).max()[::-1].shift(-1).to_numpy()
    for t in range(QUIET,n):
        br=bracket(o,h,l,c,t)
        f20=(cf[t+21]/o[t+1]-1) if t+21<n and o[t+1]==o[t+1] else np.nan
        on=o[t+1] if t+1<n else np.nan
        r20=(fm20[t]/on-1>=0.20) if (t+20<n and on==on) else np.nan; r60=(fm60[t]/on-1>=0.20) if (t+60<n and on==on) else np.nan
        f60=(cf[t+61]/o[t+1]-1) if t+61<n and o[t+1]==o[t+1] else np.nan
        rows.append((code,idx[t],bool(state[t]),bool(post[t]),bool(b2[t]),epid[t],nxt[t],n-1-t,to20[t],
                     br[0] if br else None, br[1] if br else np.nan,f20,L[t],f60,bool(crt[t]),r20,r60))
E=pd.DataFrame(eps); R=pd.DataFrame(rows,columns='code d state post b2 ep nxt fwd to20 br brr f20 L f60 crt r20 r60'.split())
E.to_parquet(f'eps_{EV}.parquet'); R.to_parquet(f'rows_{EV}.parquet')
print('episodes',len(E),'stock-days',len(R),'state days',int(R.state.sum()),'post days',int(R.post.sum()))
