import pandas as pd, numpy as np, sys, warnings; warnings.filterwarnings('ignore')
pd.set_option('display.width',220); pd.set_option('display.unicode.east_asian_width',True)
for EV in ('sh','up10'):
    E=pd.read_parquet(f'eps_{EV}.parquet'); R=pd.read_parquet(f'rows_{EV}.parquet')
    R['tp']=np.where(R.br.isna(),np.nan,(R.br=='TP').astype(float))
    for N in (20,40,60): R[f's{N}']=np.where(R.fwd>=N,(R.nxt<=N).astype(float),np.nan)
    R['r20']=R.r20.astype(float); R['r60']=R.r60.astype(float)
    print('\n########',EV,' 第1波',len(E),' 銘柄',E.code.nunique(),' 急騰幅 中央',round(E.surge.median(),3))
    print('再発の累積率 / 基準')
    for N in (20,40,60,90,120,180):
        s=E[E.follow>=N]; b=R[R.fwd>=N]
        print(f' N={N:3d} n={len(s):4d} 再発 {(s.gap<=N).mean():6.1%} 基準 {(b.nxt<=N).mean():6.1%}')
    G=E[E.gap.notna()]; Pp=G[G.crash&(G.flat_pre>=15)]
    print(' 第2波',len(G),' パターン該当',len(Pp),f'{len(Pp)/len(G):.1%}',' 平行線 四分位',Pp.flat_pre.quantile([.25,.5,.75]).tolist(),' 間隔 四分位',Pp.gap.quantile([.25,.5,.75]).tolist())
    base=R.groupby('d')[['s20','s60','r20','r60','tp','brr','f20']].mean()
    print(' 状態別（銘柄×日）')
    for nm,m in (('B0 全日',R.d>=0),('状態',R.state),('S高/急騰後・状態でない',R.post&~R.state),('B2 なし横ばい',R.b2),('状態∧代金1億以上',R.state&(R.to20>=1)),('全日∧代金1億以上',R.to20>=1)):
        s=R[m]; print(f"  {nm:20s} n={len(s):7d} 再発20 {s.s20.mean():6.1%} 再発60 {s.s60.mean():6.1%} | +20%到達 20日 {s.r20.mean():6.1%} 60日 {s.r60.mean():6.1%} | +20先 {s.tp.mean():6.1%} 損益 {s.brr.mean():+6.2%} 20日後 {s.f20.mean():+6.2%}")
    z=(R[R.state].groupby('d')[base.columns].mean()-base).dropna(how='all')
    print('  状態−全日（同じ日の中）',{c:(round(z[c].mean(),4),round(z[c].mean()/(z[c].std(ddof=1)/np.sqrt(z[c].notna().sum())),1)) for c in base.columns})
    F=R[R.state].sort_values('d').groupby(['code','ep']).head(1); D=F.set_index('d')[list(base.columns)]-base.reindex(F.d).values
    print('  最初の1日 n',len(F),{c:round(F[c].mean(),4) for c in base.columns}); print('   差',D.mean().round(4).to_dict()); print('   t',(D.mean()/(D.std(ddof=1)/np.sqrt(D.notna().sum()))).round(1).to_dict())
    # 層別
    s=E[E.follow>=60].copy(); s['re60']=(s.gap<=60).astype(float)
    s['市場']=s.market
    s['株価']=pd.cut(s.px,[0,300,1000,3000,1e9],labels=['<300','300-1000','1000-3000','3000+'],right=False)
    s['時価総額']=pd.cut(s.mcap,[0,50,100,300,1e9],labels=['<50億','50-100','100-300','300億+'],right=False)
    s['代金']=pd.cut(s.to20,[0,0.1,0.3,1,1e9],labels=['<0.1億','0.1-0.3','0.3-1','1億+'],right=False)
    s['急騰幅']=pd.qcut(s.surge,3,labels=['小','中','大'])
    s['波の日数']=np.where(s.nsh>=3,'3+',s.nsh.astype(str))
    s['静かさ']=pd.qcut(s.quiet,3,labels=['静か','中','荒い'])
    s['初日張り付き']=s.stick
    print(' -- 層別: 60営業日以内の再発率（全体',f'{s.re60.mean():.1%}',' n',len(s),')')
    for k in ['市場','株価','時価総額','代金','急騰幅','波の日数','静かさ','初日張り付き']:
        t=s.groupby(k,observed=True).re60.agg(['size','mean']); print('  ',k,' / '.join(f"{i}: {r['mean']:.1%}(n{int(r['size'])})" for i,r in t.iterrows()))
    t=s.groupby('sector').re60.agg(['size','mean']).sort_values('size',ascending=False).head(8)
    print('   業種',' / '.join(f"{i}: {r['mean']:.1%}(n{int(r['size'])})" for i,r in t.iterrows()))
