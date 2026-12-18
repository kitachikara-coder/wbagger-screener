# 全市場日足（生値）→ グロース＋スタンダードの調整済みパネルと S高フラグ
import pandas as pd, numpy as np, glob, os, json
ROOT='/sessions/dreamy-relaxed-newton/mnt/株式投資'
fs=sorted(glob.glob(ROOT+'/data/value/bars/*.parquet'))
L=[]
for f in fs:
    d=pd.read_parquet(f); d['date']=os.path.basename(f)[:10]; L.append(d)
df=pd.concat(L,ignore_index=True)
v=pd.read_csv(ROOT+'/docs/value_screen.csv',dtype=str)[['code','name','market','sector']]
df=df.merge(v,on='code',how='inner')
df=df[df.market.isin(['グロース','スタンダード'])].copy()
df=df.sort_values(['code','date']).reset_index(drop=True)
df['AdjFactor']=df['AdjFactor'].fillna(1.0)
# 値幅制限（基準値段＝前日終値。権利落ち日は前日終値×係数）
BR=[(100,30),(200,50),(500,80),(700,100),(1000,150),(1500,300),(2000,400),(3000,500),(5000,700),(7000,1000),(10000,1500),(15000,3000),(20000,4000),(30000,5000),(50000,7000),(70000,10000),(100000,15000),(150000,30000),(200000,40000),(300000,50000),(500000,70000),(700000,100000),(1000000,150000)]
def width(p):
    for b,w in BR:
        if p<b: return w
    return np.nan
g=df.groupby('code',sort=False)
# 取引の無い日（C が NaN）は直前の終値を基準に
df['Cff']=g['C'].ffill()
prev=df.groupby('code',sort=False)['Cff'].shift(1)
base=prev*df['AdjFactor']
df['base']=base
df['limit']=base+base.map(lambda x: width(x) if x==x else np.nan)
df['sh']=(df['H']>=df['limit']-1e-6)&df['H'].notna()
df['sh_stick']=df['sh']&(df['C']>=df['H']-1e-9)
# 調整（その日より後の係数の積を掛ける）
df['_f']=df['AdjFactor']
rev=df.iloc[::-1].groupby('code',sort=False)['_f'].cumprod().iloc[::-1]
df['cum']=rev/df['_f']   # その日より後の係数の積
for c in 'OHLC': df['a'+c]=df[c]*df['cum']
df['aV']=df['Vo']/df['cum']
df['to']=df['C']*df['Vo']/1e8
df.drop(columns=['_f']).to_parquet('panel.parquet')
print(df.shape, df.code.nunique(), df.date.min(), df.date.max(), int(df.sh.sum()))
# 突き合わせ: latest.json（2026-12-01 時点・直近20営業日）
l=json.load(open(ROOT+'/wbagger-screener/docs/data/latest.json'))
dates=sorted(df.date.unique()); i=dates.index(l['data_date']); win=dates[i-19:i+1]
mine=df[df.date.isin(win)&df.sh].groupby('code').date.max().to_dict()
theirs={c['code']:c['sh_date'] for c in l['candidates']}
print('window',win[0],win[-1],'mine',len(mine),'theirs',len(theirs))
print('only mine',sorted(set(mine)-set(theirs))); print('only theirs',sorted(set(theirs)-set(mine)))
print('date mismatch',[(c,mine[c],theirs[c]) for c in mine if c in theirs and mine[c]!=theirs[c]])
