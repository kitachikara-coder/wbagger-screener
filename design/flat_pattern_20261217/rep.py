import pandas as pd, numpy as np, sys
tag=sys.argv[1] if len(sys.argv)>1 else '0.15_15_0.5'
E=pd.read_parquet(f'eps_{tag}.parquet'); R=pd.read_parquet(f'rows_{tag}.parquet')
pd.set_option('display.width',200)
print('== A. 第1波',len(E),'件  銘柄',E.code.nunique(),' 期間',E.t0.min(),E.t0.max())
print('S高の数/波', E.nsh.value_counts().sort_index().to_dict())
print('急騰幅 四分位',E.surge.quantile([.25,.5,.75]).round(3).tolist(),' 山まで日数 中央',E.pk_days.median())
print('急落（半分戻し）した割合',round(E.crash.mean(),3),' 山→急落 日数 四分位',E.crash_days.quantile([.25,.5,.75]).tolist())
print('== B. 再S高の累積発生率（第1波の最終S高日から N営業日以内・追跡できる波だけ）')
for N in (20,40,60,90,120,180):
    s=E[E.follow>=N]; r=((s.gap<=N)).mean()
    # 基準: 同じ日付の範囲で、前60日 S高なしの銘柄日が N日以内に S高する率
    b=R[(R.fwd>=N)]; q=b[(b.L>=0)]
    base_all=(b.nxt<=N).mean()
    print(f' N={N:3d} 波 {len(s):4d}  再S高 {r:6.1%}   基準(全銘柄・全日) {base_all:6.1%}')
# 静かな銘柄の基準
print('== B2. 基準の内訳（N=60）')
b=R[R.fwd>=60]
print(' 全日',f"{(b.nxt<=60).mean():.1%}",' 第1波の後10-120日',f"{(b[b.post].nxt<=60).mean():.1%}",' 状態',f"{(b[b.state].nxt<=60).mean():.1%}",' post∧¬state',f"{(b[b.post&~b.state].nxt<=60).mean():.1%}",' B2(S高なし横ばい)',f"{(b[b.b2].nxt<=60).mean():.1%}")
print('== C. 間隔（第2波があった波）',E.gap.notna().sum(),'件')
G=E[E.gap.notna()]
print(' 四分位',G.gap.quantile([.1,.25,.5,.75,.9]).tolist())
print(pd.cut(G.gap,[5,10,20,40,60,90,120,400]).value_counts().sort_index().to_string())
print('== D. 第2波の直前の形')
G=G.assign(flat15=G.flat_pre>=15)
print(' 急落済み',f"{G.crash.mean():.1%}",' 平行線15日以上',f"{G.flat15.mean():.1%}",' 両方（本人のパターン）',f"{(G.crash&G.flat15).mean():.1%}", ' 件',int((G.crash&G.flat15).sum()))
print(' 直前の位置（0=急騰前・1=山）四分位',G.pos_pre.quantile([.25,.5,.75]).round(2).tolist(),' 山からの下げ 四分位',G.dd_pre.quantile([.25,.5,.75]).round(3).tolist())
print(' 平行線の長さ（全第2波）四分位',G.flat_pre.quantile([.1,.25,.5,.75,.9]).tolist())
P=G[G.crash&G.flat15]
print(' パターン該当の 平行線の長さ 四分位',P.flat_pre.quantile([.1,.25,.5,.75,.9]).tolist(),' 間隔 四分位',P.gap.quantile([.25,.5,.75]).tolist())
print(pd.cut(P.flat_pre,[14,20,30,40,60,90,400]).value_counts().sort_index().to_string())
print('== 静かさの3分位 × 再S高(60日)')
s=E[E.follow>=60].copy(); s['q3']=pd.qcut(s.quiet,3,labels=['静か','中','荒い'])
print(s.groupby('q3',observed=True).agg(n=('gap','size'),quiet_med=('quiet','median'),re60=('gap',lambda x:(x<=60).mean()),surge=('surge','median'),crash=('crash','mean')).round(3).to_string())
print('== 急騰幅の3分位 × 再S高(60日)')
s['s3']=pd.qcut(s.surge,3,labels=['小','中','大'])
print(s.groupby('s3',observed=True).agg(n=('gap','size'),surge_med=('surge','median'),re60=('gap',lambda x:(x<=60).mean()),crash=('crash','mean')).round(3).to_string())
print(' 張り付き/一時 × 再S高60', s.groupby('stick').gap.apply(lambda x:(x<=60).mean()).round(3).to_dict(), s.stick.value_counts().to_dict())
