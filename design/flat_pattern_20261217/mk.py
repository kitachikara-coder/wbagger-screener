import pandas as pd, numpy as np, html, unicodedata
E=pd.read_parquet('eps_0.15_15_0.5.parquet'); P=pd.read_parquet('panel.parquet')
nk=lambda s: unicodedata.normalize('NFKC',s)
def chart(e,W=340,H=150):
    g=P[P.code==e.code].reset_index(drop=True); d=g.date.tolist()
    i0=d.index(e.t0); i2=d.index(e.t2); a=max(0,i0-40); b=min(len(g)-1,i2+8)
    c=g.aC.ffill().to_numpy()[a:b+1]; n=len(c); lo,hi=np.nanmin(c),np.nanmax(c)
    x=lambda k:8+(W-16)*k/(n-1); y=lambda v:H-22-(H-40)*(v-lo)/(hi-lo)
    pts=' '.join(f'{x(k):.1f},{y(v):.1f}' for k,v in enumerate(c))
    fl=int(e.flat_pre); fa=i2-fl-a; fb=i2-1-a
    s=f'<svg viewBox="0 0 {W} {H}" width="100%"><rect x="{x(fa):.1f}" y="14" width="{x(fb)-x(fa):.1f}" height="{H-36}" fill="#fbf1dd"/>'
    s+=f'<polyline points="{pts}" fill="none" stroke="#5c6080" stroke-width="1.3"/>'
    for k in np.flatnonzero(g.sh.to_numpy()[a:b+1]):
        s+=f'<circle cx="{x(k):.1f}" cy="{y(c[k]):.1f}" r="3.2" fill="#c27a00"/>'
    s+=f'<text x="{(x(fa)+x(fb))/2:.1f}" y="11" font-size="10" fill="#c27a00" text-anchor="middle">平行線 {fl}日</text>'
    s+=f'<text x="8" y="{H-6}" font-size="10" fill="#7b7f9e">{d[a][2:]}</text><text x="{W-8}" y="{H-6}" font-size="10" fill="#7b7f9e" text-anchor="end">{d[b][2:]}</text></svg>'
    return s
G=E[E.gap.notna()&E.crash&(E.flat_pre>=15)].sort_values('to20',ascending=False).head(6)
ex=''.join(f'<div class="ex"><b>{e.code} {html.escape(nk(e.name))}</b><span>急騰 +{e.surge:.0%} → 再S高の直前は山から {e.dd_pre:+.0%}・間隔 {int(e.gap)}営業日</span>{chart(e)}</div>' for e in G.itertuples())
cur=E[E.t2.isna()&E.crash&(E.follow>=10)&(E.follow<=120)&(E.L_last>=15)].copy()
cur['dd']=cur.c_last/cur.P-1
n_all=len(cur); cur=cur[cur.to_last>=0.3].sort_values('to_last',ascending=False)
rows=''.join(f'<tr><td>{r.code}</td><td class="l">{html.escape(nk(r.name))}</td><td class="l">{r.market}</td><td>{r.t0[5:].replace("-","/")}（{r.nsh}回）</td><td>+{r.surge:.0%}</td><td>{r.dd:+.0%}</td><td>{int(r.L_last)}</td><td>{int(r.follow)}</td><td>{r.to_last:.1f}</td></tr>' for r in cur.itertuples())
T=open('tpl.html',encoding='utf-8').read()
open('/sessions/dreamy-relaxed-newton/mnt/株式投資/wbagger-screener/design/S高後の平行線パターン_検証_20261217.html','w',encoding='utf-8').write(T.replace('__EX__',ex).replace('__ROWS__',rows).replace('__NALL__',str(n_all)).replace('__NSHOW__',str(len(cur))))
print(n_all,len(cur))
