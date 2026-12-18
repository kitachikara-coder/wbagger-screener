import pandas as pd, numpy as np, sys
tag=sys.argv[1] if len(sys.argv)>1 else '0.15_15_0.5'
R=pd.read_parquet(f'rows_{tag}.parquet'); short=len(sys.argv)>2
R['tp']=(R.br=='TP'); R['sl']=(R.br=='SL')
for N in (20,40,60): R[f's{N}']=np.where(R.fwd>=N,(R.nxt<=N).astype(float),np.nan)
R.loc[R.br.isna(),['tp','sl']]=np.nan
R['tp']=R.tp.astype(float); R['sl']=R.sl.astype(float)
def daydiff(a,b,col):
    x=R[a].groupby('d')[col].mean(); y=R[b].groupby('d')[col].mean()
    z=(x-y).dropna(); 
    return z.mean(), z.mean()/(z.std(ddof=1)/np.sqrt(len(z))) if len(z)>2 else np.nan, len(z)
def line(name,m):
    s=R[m]
    return f"{name:22s} n={len(s):7d} S高20 {s.s20.mean():6.1%} S高40 {s.s40.mean():6.1%} S高60 {s.s60.mean():6.1%} | +20%先 {s.tp.mean():6.1%} -8%先 {s.sl.mean():6.1%} 平均 {s.brr.mean():+7.2%} | 20日後 {s.f20.mean():+7.2%} 中央 {s.f20.median():+7.2%}"
allm=R.d>=0
for liq,lm in (('全部',allm),('代金1億以上',R.to20>=1)):
    print('==',liq)
    for nm,m in (('B0 全銘柄・全日',lm),('状態（急落後の平行線）',lm&R.state),('B1 第1波後・状態でない',lm&R.post&~R.state),('B2 S高なしの横ばい',lm&R.b2)):
        print(line(nm,m))
    if short: continue
    for b,bn in ((lm,'B0'),(lm&R.post&~R.state,'B1'),(lm&R.b2,'B2')):
        print('  同じ日の中の差 状態−'+bn, ' / '.join(f"{c}: {daydiff(lm&R.state,b,c)[0]:+.3f}(t{daydiff(lm&R.state,b,c)[1]:+.1f})" for c in ('s20','s60','tp','sl','brr','f20')))
if not short:
    print('== 最初に該当した1日だけ（銘柄×波）')
    F=R[R.state].sort_values('d').groupby(['code','ep']).head(1)
    print(' n',len(F), f"S高20 {F.s20.mean():.1%} S高40 {F.s40.mean():.1%} S高60 {F.s60.mean():.1%} +20%先 {F.tp.mean():.1%} -8%先 {F.sl.mean():.1%} 平均 {F.brr.mean():+.2%} 20日後 {F.f20.mean():+.2%}")
    # 同じ日の全銘柄の平均を引く
    base=R.groupby('d')[['s20','s60','tp','sl','brr','f20']].mean()
    D=F.set_index('d')[['s20','s60','tp','sl','brr','f20']]-base.reindex(F.d).values
    print(' 同じ日の全銘柄との差', (D.mean()).round(4).to_dict(), 't', (D.mean()/(D.std(ddof=1)/np.sqrt(D.notna().sum()))).round(2).to_dict())
    print('== 状態の日を 平行線の長さ L で分ける（その後20日に S高）')
    S=R[R.state].copy(); S['Lb']=pd.cut(S.L,[14,20,30,45,60,90,400])
    print(S.groupby('Lb',observed=True).agg(n=('s20','size'),s20=('s20','mean'),s60=('s60','mean'),tp=('tp','mean'),sl=('sl','mean'),brr=('brr','mean'),f20=('f20','mean')).round(4).to_string())
    print('== 第1波後の日を「状態でない理由」で分ける')
    E=pd.read_parquet(f'eps_{tag}.parquet')
    R2=R[R.post].copy(); R2['crash']=R2.ep.map(E.crash)
    R2['k']=np.where(R2.state,'状態',np.where(R2.L>=15,'横ばいだが半分戻していない',np.where(R2.crash,'半分戻したが横ばいでない(以前含む)','どちらでもない')))
    print(R2.groupby('k').agg(n=('s20','size'),s20=('s20','mean'),s60=('s60','mean'),tp=('tp','mean'),sl=('sl','mean'),brr=('brr','mean'),f20=('f20','mean')).round(4).to_string())
