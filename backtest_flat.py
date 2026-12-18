#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backtest_flat.py : 「S高 → 急騰 → 急落 → 平行線 → 再S高」パターンの長期検証（B群・一回限り）

依頼書 docs/handover/Code依頼_S高後の平行線パターンの長期検証_20261218.md。
定義は design/flat_pattern_20261217/DEFS.md（2026-12-17 に固定）。判定は flat_pattern.py の1か所だけ。

  --fetch   日付指定（/equities/bars/daily?date=）で全市場を1日ずつ、古い日から取る。
            銘柄一覧（/equities/master?date=）は月初の営業日ごと＋2022-04-04（市場再編の日）。
            キャッシュは data/flat_cache/（.gitignore）。取得済みの日は飛ばす＝途中で止まっても続きから
  （引数なし） キャッシュから集計 → docs/data/backtest_flat.json・docs/backtest_flat.html

週次・日次では回さない（.github/workflows には足さない）。screener.py は import しない。
株価の生データはコミットしない（公開リポジトリ）。コミットするのは集計した数字と報告だけ。
API キーは環境変数 JQUANTS_API_KEY から読む（コード・ログに書かない）。
投資助言ではない。最終判断・発注は本人が行う。
"""

import numbers
import os
import sys
import json
import time
import html
import unicodedata
import datetime as dt
from typing import Any, Dict, List, Optional

import numpy as np
import requests

import flat_pattern as fp

API_BASE = "https://api.jquants.com/v2"
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "flat_cache")
BARS_DIR = os.path.join(CACHE, "bars")
MASTER_DIR = os.path.join(CACHE, "master")
CAL_PATH = os.path.join(CACHE, "calendar.json")
LOG_PATH = os.path.join(CACHE, "fetch_log.json")

END = "2026-12-11"           # 取得の最後の日（Cowork の17か月版と同じ）
VALID_TO = "2025-06-30"      # 検証の期間の最後（定義を作るときに見ていない期間）
REF_FROM = "2025-07-01"      # ここから後は参考（定義を作るときに見た期間）
REORG_DAY = "2022-04-04"     # 東証の市場再編の日。月初（4/1）と違うので一覧を1回足す
YEARS_BACK = 10              # 契約で取れるのは「今日から10年」（2026-12-18 に実測・毎日ずれる）

BAR_COLS = ["Code", "O", "H", "L", "C", "UL", "Vo", "Va", "MktCap", "AdjFactor"]
MASTER_COLS = ["Date", "Code", "CoName", "MktNm", "ProdCat", "S33Nm"]


class JQuants:
    """backtest_dip.py の JQuants と同じ作り（import はしない）。回数を数える n だけ足した。"""

    def __init__(self, api_key: str, min_interval: float = 1.05):
        self.s = requests.Session()
        self.key = api_key
        self.min_interval = min_interval
        self._last = 0.0
        self.n = 0

    def _throttle(self):
        gap = time.time() - self._last
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last = time.time()

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        params = dict(params or {})
        headers = {"x-api-key": self.key}
        out: List[Dict[str, Any]] = []
        for _ in range(300):
            self._throttle()
            for attempt in range(4):
                self.n += 1
                r = self.s.get(f"{API_BASE}{path}", params=params, headers=headers, timeout=120)
                if r.status_code == 200:
                    break
                if r.status_code in (429, 500, 502, 503):
                    time.sleep(2 * (attempt + 1))
                    continue
                r.raise_for_status()
            else:
                r.raise_for_status()
            body = r.json()
            out.extend(body.get("data", []) or [])
            pk = body.get("pagination_key")
            if not pk:
                break
            params["pagination_key"] = pk
        return out


# ---------------------------------------------------------------- 取得

def _atomic_parquet(df, path: str):
    tmp = path + ".tmp"
    df.to_parquet(tmp, index=False, compression="zstd")
    os.replace(tmp, path)


def bars_frame(rows: List[Dict[str, Any]]):
    import pandas as pd
    df = pd.DataFrame(rows)
    for c in BAR_COLS:
        if c not in df.columns:
            df[c] = None
    df = df[BAR_COLS].copy()
    df["Code"] = df["Code"].astype(str)
    for c in BAR_COLS[1:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def master_frame(rows: List[Dict[str, Any]]):
    import pandas as pd
    df = pd.DataFrame(rows)
    for c in MASTER_COLS:
        if c not in df.columns:
            df[c] = None
    return df[MASTER_COLS].astype(str)


def window_start(today: dt.date) -> str:
    """契約で取れる最初の日（今日から10年前。2/29 は 2/28 に寄せる）。"""
    try:
        d = today.replace(year=today.year - YEARS_BACK)
    except ValueError:
        d = today.replace(year=today.year - YEARS_BACK, day=28)
    return d.isoformat()


def business_days(cal: List[Dict[str, Any]], lo: str, hi: str) -> List[str]:
    # HolDiv: 1＝営業日・2＝半日立会（今は無い）・0／3＝非営業日
    return sorted(r["Date"] for r in cal if str(r.get("HolDiv")) in ("1", "2") and lo <= r["Date"] <= hi)


def master_days(days: List[str]) -> List[str]:
    """月初の営業日ごと＋市場再編の日（その日が営業日なら）。"""
    first = {}
    for d in days:
        first.setdefault(d[:7], d)
    out = set(first.values())
    if REORG_DAY in days:
        out.add(REORG_DAY)
    return sorted(out)


def fetch(jq: JQuants, today: Optional[dt.date] = None) -> Dict[str, Any]:
    os.makedirs(BARS_DIR, exist_ok=True)
    os.makedirs(MASTER_DIR, exist_ok=True)
    today = today or dt.date.today()
    lo = window_start(today)
    t0 = time.time()
    cal = jq.get("/markets/calendar", {"from": lo, "to": END})
    with open(CAL_PATH, "w", encoding="utf-8") as f:
        json.dump(cal, f, ensure_ascii=False)
    days = business_days(cal, lo, END)
    log: Dict[str, Any] = {"window_start": lo, "first_day": days[0], "last_day": days[-1],
                           "n_days": len(days), "started": dt.datetime.now().isoformat(timespec="seconds"),
                           "empty": [], "failed": [], "skipped_cached": 0}
    print(f"営業日 {len(days)}（{days[0]}〜{days[-1]}）", flush=True)
    # 日足: 古い日から（10年の窓は毎日ずれるので、古い日を先に確保する）
    for i, d in enumerate(days):
        path = os.path.join(BARS_DIR, f"{d}.parquet")
        if os.path.exists(path):
            log["skipped_cached"] += 1
            continue
        try:
            rows = jq.get("/equities/bars/daily", {"date": d})
        except requests.HTTPError as e:
            log["failed"].append([d, str(e)[:120]])
            print(f"失敗 {d}: {str(e)[:120]}", flush=True)
            continue
        if not rows:
            log["empty"].append(d)
            print(f"空 {d}", flush=True)
            continue
        _atomic_parquet(bars_frame(rows), path)
        if (i + 1) % 50 == 0:
            el = time.time() - t0
            print(f"{i + 1}/{len(days)} {d} 回数 {jq.n} 経過 {el / 60:.1f}分", flush=True)
    # 銘柄一覧（当時の市場区分）
    for d in master_days(days):
        path = os.path.join(MASTER_DIR, f"{d}.parquet")
        if os.path.exists(path):
            continue
        try:
            rows = jq.get("/equities/master", {"date": d})
        except requests.HTTPError as e:
            log["failed"].append(["master " + d, str(e)[:120]])
            continue
        if rows:
            _atomic_parquet(master_frame(rows), path)
        else:
            log["empty"].append("master " + d)
    log.update(requests=jq.n, seconds=round(time.time() - t0, 1),
               finished=dt.datetime.now().isoformat(timespec="seconds"),
               bars_files=len(os.listdir(BARS_DIR)), master_files=len(os.listdir(MASTER_DIR)))
    # 何度も走らせたときの合計も残す（見積りと実績の報告のため）
    prev = {}
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH, encoding="utf-8") as f:
            prev = json.load(f)
    log["runs"] = prev.get("runs", []) + [{"started": log["started"], "requests": jq.n, "seconds": log["seconds"]}]
    with open(LOG_PATH, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=1)
    print(f"完了: 回数 {jq.n}・{log['seconds'] / 60:.1f}分・日足 {log['bars_files']}・一覧 {log['master_files']}"
          f"・空 {len(log['empty'])}・失敗 {len(log['failed'])}", flush=True)
    return log


# ---------------------------------------------------------------- パネル（キャッシュ → 銘柄ごとの配列）

MKT_MAP = {"グロース": "グロース", "マザーズ": "グロース", "スタンダード": "スタンダード",
           # 2022-04 の市場再編の前の読み替え（依頼書「最初に確かめること」2・本人了承 2026-12-18）
           "JASDAQスタンダード": "スタンダード", "JASDAQグロース": "スタンダード", "東証二部": "スタンダード"}
MKT_CODE = {None: 0, "グロース": 1, "スタンダード": 2}
MKT_NAME = {0: "", 1: "グロース", 2: "スタンダード"}
STOCK_PRODCAT = "011"        # 内国株（親の value_screen と同じ）。普通株はさらにコードの5桁目が 0
MIN_ROWS = fp.QUIET + 30     # 参考実装と同じ: 日足が90本に足りない銘柄は数えない
HALF_SPLIT = "2021-04"       # (b) 前半＝〜2021-03・後半＝2021-04〜（検証の期間の真ん中の月。結果を見る前に固定 2026-12-18）
REC_N = (20, 40, 60, 90, 120, 180)
L_BINS = [14, 20, 30, 45, 60, 90, 400]
LIQ_OKU = 1.0                # (e) 20日平均売買代金 1億円以上
SEED = 1218
VARIANTS = [("w0.10", 0.10, fp.FLAT_N, fp.RETR), ("w0.20", 0.20, fp.FLAT_N, fp.RETR),
            ("n10", fp.FLAT_W, 10, fp.RETR), ("n20", fp.FLAT_W, 20, fp.RETR),
            ("r1/3", fp.FLAT_W, fp.FLAT_N, 1.0 / 3.0), ("r2/3", fp.FLAT_W, fp.FLAT_N, 2.0 / 3.0)]
# 値幅制限の表（再現の段階でだけ使う＝参考実装 prep.py と同じ。本番の S高は UL）
LIMIT_TABLE = [(100, 30), (200, 50), (500, 80), (700, 100), (1000, 150), (1500, 300), (2000, 400), (3000, 500),
               (5000, 700), (7000, 1000), (10000, 1500), (15000, 3000), (20000, 4000), (30000, 5000),
               (50000, 7000), (70000, 10000), (100000, 15000), (150000, 30000), (200000, 40000),
               (300000, 50000), (500000, 70000), (700000, 100000), (1000000, 150000)]


def norm_text(s) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip()


def norm_mkt(s) -> Optional[str]:
    return MKT_MAP.get(norm_text(s).replace(" ", ""))


def cached_days(lo: str = "0000-00-00", hi: str = END) -> List[str]:
    fs = sorted(f[:10] for f in os.listdir(BARS_DIR) if f.endswith(".parquet"))
    return [d for d in fs if lo <= d <= hi]


def load_bars(days: List[str], keep: Optional[set] = None):
    """日足のキャッシュ（1日1ファイル）を (銘柄, 日) の順の1つの表に。keep があればその銘柄だけ。
    銘柄は番号 ci（codes[ci] がコード）・日は番号 d（days[d] が日付）で持つ（8GB のメモリに収めるため）。"""
    import pandas as pd
    ids: Dict[str, int] = {}
    parts = []
    for i, d in enumerate(days):
        x = pd.read_parquet(os.path.join(BARS_DIR, f"{d}.parquet"))
        if keep is not None:
            x = x[x["Code"].isin(keep)]
        codes = x["Code"].astype(str).to_numpy()
        ci = np.fromiter((ids.setdefault(c, len(ids)) for c in codes), dtype=np.int32, count=len(codes))
        parts.append(pd.DataFrame({
            "ci": ci, "d": np.full(len(x), i, dtype=np.int16),
            "O": x["O"].to_numpy(float), "H": x["H"].to_numpy(float), "L": x["L"].to_numpy(float),
            "C": x["C"].to_numpy(float), "UL": x["UL"].fillna(0).to_numpy().astype(np.int8),
            "Vo": x["Vo"].to_numpy(np.float64), "MktCap": x["MktCap"].to_numpy(np.float32),
            "AdjFactor": x["AdjFactor"].to_numpy(float)}))
    df = pd.concat(parts, ignore_index=True)
    df.sort_values(["ci", "d"], inplace=True, kind="stable")
    df.reset_index(drop=True, inplace=True)
    codes = np.array(sorted(ids, key=ids.get))
    return df, codes


def load_masters():
    import pandas as pd
    fs = sorted(f[:10] for f in os.listdir(MASTER_DIR) if f.endswith(".parquet"))
    parts = []
    for i, d in enumerate(fs):
        m = pd.read_parquet(os.path.join(MASTER_DIR, f"{d}.parquet"))
        m["mi"] = i
        parts.append(m)
    return fs, pd.concat(parts, ignore_index=True)


def attach_population(df, codes, days) -> Dict[str, Any]:
    """当時の市場区分（月初の銘柄一覧の as-of）で母集団の印 pop・区分 mkt・業種 sec を付ける。
    その日より前の最後の一覧に無い銘柄（月の途中の上場）は、最初に載った一覧の区分を使う。
    母集団＝グロース＋スタンダード相当（読み替えは MKT_MAP）・内国株（ProdCat 011）・普通株（コードの5桁目が 0）。"""
    mdates, M = load_masters()
    code_id = {c: i for i, c in enumerate(codes)}
    M = M[M["Code"].isin(code_id)].copy()
    M["ci"] = M["Code"].map(code_id).astype(np.int64)
    M["mk"] = M["MktNm"].map(lambda s: MKT_CODE[norm_mkt(s)]).astype(np.int8)
    M["ok"] = (M["ProdCat"].astype(str) == STOCK_PRODCAT).to_numpy() & (M["mk"] > 0).to_numpy() & \
        M["Code"].str.endswith("0").to_numpy() & (M["Code"].str.len() == 5).to_numpy()
    M["sec"] = M["S33Nm"].map(norm_text)
    M["name"] = M["CoName"].map(norm_text)
    mi_of_day = np.searchsorted(np.array(mdates), np.array(days), side="right") - 1
    assert (mi_of_day >= 0).all(), "最初の日より前に銘柄一覧が無い"
    key = df["ci"].to_numpy().astype(np.int64) * 1000 + mi_of_day[df["d"].to_numpy()]
    uk, inv = np.unique(key, return_inverse=True)
    mkey = (M["ci"].to_numpy() * 1000 + M["mi"].to_numpy()).astype(np.int64)
    row_of = dict(zip(mkey.tolist(), range(len(M))))
    present: Dict[int, np.ndarray] = {}
    for ci, mi in zip(M["ci"].to_numpy(), M["mi"].to_numpy()):
        present.setdefault(int(ci), []).append(int(mi))
    present = {k: np.array(sorted(v)) for k, v in present.items()}
    rec = np.full(len(uk), -1, dtype=np.int64)
    n_forward = 0
    for j, k in enumerate(uk.tolist()):
        ci, mi = divmod(k, 1000)
        r = row_of.get(k)
        if r is None:
            arr = present.get(ci)
            if arr is not None:
                pos = int(np.searchsorted(arr, mi, side="right"))
                if pos < len(arr):
                    r = row_of.get(ci * 1000 + int(arr[pos]))
                    n_forward += 1
        if r is not None:
            rec[j] = r
    has = rec >= 0
    mk = np.zeros(len(uk), np.int8)
    ok = np.zeros(len(uk), bool)
    mk[has] = M["mk"].to_numpy()[rec[has]]
    ok[has] = M["ok"].to_numpy()[rec[has]]
    secs = sorted(set(M["sec"]))
    sec_id = {s: i for i, s in enumerate(secs)}
    sec = np.full(len(uk), -1, np.int16)
    sec[has] = M["sec"].map(sec_id).to_numpy()[rec[has]]
    df["pop"] = ok[inv]
    df["mkt"] = mk[inv]
    df["sec"] = sec[inv]
    names = {}
    for c, nm in zip(M["ci"].to_numpy(), M["name"].to_numpy()):
        names[int(c)] = nm
    return dict(sectors=secs, names=names, n_forward=n_forward, masters=len(mdates))


def limit_width(p):
    bounds = np.array([b for b, _ in LIMIT_TABLE], float)
    widths = np.array([w for _, w in LIMIT_TABLE] + [np.nan], float)
    p = np.asarray(p, float)
    idx = np.searchsorted(bounds, p, side="right")
    out = widths[np.minimum(idx, len(bounds))]
    out[np.isnan(p)] = np.nan
    return out


def prepare(df, stop_high: str = "UL") -> Dict[str, np.ndarray]:
    """銘柄ごとの配列（調整済みの四本値・S高・張り付き・売買代金）。
    調整は「その日より後の AdjFactor の積を掛ける」（権利落ち日より前のバーに係数・参考実装 prep.py と同じ向き）。
    stop_high='UL' は J-Quants の UL（本番）。'table' は値幅制限の表（再現の段階でだけ）。"""
    ci = df["ci"].to_numpy()
    b = np.flatnonzero(np.diff(ci)) + 1
    starts, ends = np.r_[0, b], np.r_[b, len(ci)]
    f = df["AdjFactor"].to_numpy(float).copy()
    f[np.isnan(f)] = 1.0
    cum = np.empty_like(f)
    for s_, e_ in zip(starts, ends):
        rev = np.cumprod(f[s_:e_][::-1])[::-1]
        cum[s_:e_] = rev / f[s_:e_]
    O, H, L, C = (df[k].to_numpy(float) for k in "OHLC")
    P = dict(starts=starts, ends=ends, ci=ci, d=df["d"].to_numpy(),
             aO=O * cum, aH=H * cum, aL=L * cum, aC=C * cum, C=C)
    if stop_high == "UL":
        sh = df["UL"].to_numpy() == 1
    else:
        cff = np.empty_like(C)
        for s_, e_ in zip(starts, ends):
            cff[s_:e_] = fp.ffill(C[s_:e_])
        prev = np.r_[np.nan, cff[:-1]]
        prev[starts] = np.nan
        base = prev * f
        with np.errstate(invalid="ignore"):
            sh = (H >= base + limit_width(base) - 1e-6) & ~np.isnan(H)
    P["sh"] = sh
    with np.errstate(invalid="ignore"):
        P["stick"] = sh & (C >= H - 1e-9)
    P["to"] = C * df["Vo"].to_numpy(float) / 1e8
    for k in ("pop", "mkt", "sec", "MktCap"):
        if k in df:
            P[k] = df[k].to_numpy()
    return P


def run_def(P: Dict[str, np.ndarray], ev_kind: str, variants: bool = True) -> Dict[str, Any]:
    """1つの定義（ev_kind: 'sh'＝S高・'up10'＝急騰）で、母集団の銘柄×日の行 R と第1波の表 E を作る。
    R は 60本目からの日（参考実装と同じ）のうち母集団の日だけ。E は全部の第1波（母集団かは pop0）。"""
    import pandas as pd
    R: Dict[str, list] = {k: [] for k in ("ci", "d", "state", "post", "crt", "b2", "ep", "nxt", "fwd", "to20",
                                         "kind", "brr", "f20", "r20", "r60", "L")}
    SV: Dict[str, list] = {v[0]: [] for v in VARIANTS} if variants else {}
    E: List[Dict[str, Any]] = []
    widths = sorted({fp.FLAT_W} | ({v[1] for v in VARIANTS} if variants else set()))
    retrs = sorted({fp.RETR} | ({v[3] for v in VARIANTS} if variants else set()))
    for s_, e_ in zip(P["starts"], P["ends"]):
        n = int(e_ - s_)
        pop = P["pop"][s_:e_]
        if n < MIN_ROWS or not pop[fp.QUIET:].any():
            continue
        ao, ah, al, ac = (P[k][s_:e_] for k in ("aO", "aH", "aL", "aC"))
        sh = P["sh"][s_:e_]
        ev = sh if ev_kind == "sh" else fp.surge_days(ac, sh)
        cf = fp.ffill(ac)
        Ls = {w: fp.flat_span(cf, w) for w in widths}
        wv = {r: fp.first_waves(ah, al, cf, ev, retr=r) for r in retrs}
        L = Ls[fp.FLAT_W]
        st = fp.state_arrays(n, wv[fp.RETR], L)
        nxt = fp.next_event_in(ev)
        prv = fp.prev_event_ago(ev)
        kind, brr = fp.bracket_all(ao, ah, al, ac)
        t = np.arange(n)
        on = np.r_[ao[1:], np.nan]
        f20 = np.full(n, np.nan)
        k21 = t + 21 < n
        with np.errstate(invalid="ignore", divide="ignore"):
            f20[k21] = cf[t[k21] + 21] / on[k21] - 1
        hs = pd.Series(ah)
        fm20 = hs[::-1].rolling(20, min_periods=1).max()[::-1].shift(-1).to_numpy()
        fm60 = hs[::-1].rolling(60, min_periods=1).max()[::-1].shift(-1).to_numpy()
        with np.errstate(invalid="ignore", divide="ignore"):
            r20 = np.where((t + 20 < n) & ~np.isnan(on), (fm20 / on - 1 >= 0.20).astype(float), np.nan)
            r60 = np.where((t + 60 < n) & ~np.isnan(on), (fm60 / on - 1 >= 0.20).astype(float), np.nan)
        to = P["to"][s_:e_]
        to20 = pd.Series(to).rolling(20, min_periods=10).mean().to_numpy()
        b2 = (prv > 120) & (L >= fp.FLAT_N) & (t >= 120)
        rows = np.arange(fp.QUIET, n)
        rows = rows[pop[rows]]
        base = len(E)
        ep = st["wave"].copy()
        ep[ep >= 0] += base
        dd = P["d"][s_:e_]
        for k, v in (("ci", np.full(len(rows), P["ci"][s_], np.int32)), ("d", dd[rows]),
                     ("state", st["state"][rows]), ("post", st["post"][rows]), ("crt", st["crashed"][rows]),
                     ("b2", b2[rows]), ("ep", ep[rows].astype(np.int32)),
                     ("nxt", np.minimum(nxt[rows], 10 ** 6).astype(np.int32)), ("fwd", (n - 1 - rows).astype(np.int32)),
                     ("to20", to20[rows]), ("kind", kind[rows]), ("brr", brr[rows]),
                     ("f20", f20[rows]), ("r20", r20[rows].astype(np.float32)), ("r60", r60[rows].astype(np.float32)),
                     ("L", np.minimum(L[rows], 32000).astype(np.int16))):
            R[k].append(v)
        for name, w, fn, r in (VARIANTS if variants else []):
            SV[name].append(fp.state_arrays(n, wv[r], Ls[w], flat_n=fn)["state"][rows])
        rawc = fp.ffill(P["C"][s_:e_])
        mcap = fp.ffill(P["MktCap"][s_:e_].astype(float)) if "MktCap" in P else np.full(n, np.nan)
        mkt = P["mkt"][s_:e_] if "mkt" in P else np.zeros(n, np.int8)
        sec = P["sec"][s_:e_] if "sec" in P else np.full(n, -1)
        stick = P["stick"][s_:e_]
        for w in wv[fp.RETR]:
            t0, te, t2, tpk, tcr, end = w["t0"], w["te"], w["t2"], w["tpk"], w["tcr"], w["end"]
            e = dict(ci=int(P["ci"][s_]), d0=int(dd[t0]), de=int(dd[te]), d2=int(dd[t2]) if t2 is not None else -1,
                     dpk=int(dd[tpk]), dcr=int(dd[tcr]) if tcr is not None else -1,
                     pop0=bool(pop[t0]), mkt=int(mkt[t0]), sec=int(sec[t0]), nsh=w["nsh"],
                     stick=bool(stick[t0]), px=float(rawc[t0 - 1]), mcap=float(mcap[t0 - 1]) / 100.0,
                     quiet=w["quiet"], surge=w["surge"], pk_days=tpk - t0, crash=tcr is not None,
                     crash_days=(tcr - tpk) if tcr is not None else np.nan,
                     follow=n - 1 - te, gap=(t2 - te) if t2 is not None else np.nan,
                     flat_pre=int(L[t2 - 1]) if t2 is not None else np.nan,
                     dd_pre=(cf[t2 - 1] / w["P"] - 1) if t2 is not None else np.nan,
                     to20=float(to20[t0 - 1]), L_last=int(L[n - 1]), n=n)
            E.append(e)
    Rdf = pd.DataFrame({k: (np.concatenate(v) if v else np.array([])) for k, v in R.items()})
    for name in SV:
        Rdf["sv_" + name] = np.concatenate(SV[name]) if SV[name] else np.array([], bool)
    Edf = pd.DataFrame(E)
    # 派生の列（参考実装 rep2.py と同じ）
    for N in (20, 40, 60):
        Rdf[f"s{N}"] = np.where(Rdf["fwd"] >= N, (Rdf["nxt"] <= N).astype(np.float64), np.nan)
    Rdf["tp"] = np.where(Rdf["kind"] == fp.KIND_NONE, np.nan, (Rdf["kind"] == fp.KIND_TP).astype(float))
    Rdf["sl"] = np.where(Rdf["kind"] == fp.KIND_NONE, np.nan, (Rdf["kind"] == fp.KIND_SL).astype(float))
    return dict(R=Rdf, E=Edf)


# ---------------------------------------------------------------- 集計

OUT_COLS = ["s20", "s60", "r20", "r60", "tp", "sl", "brr", "f20"]


def _t(x) -> float:
    x = np.asarray(x, float)
    x = x[~np.isnan(x)]
    if x.size < 3:
        return float("nan")
    sd = x.std(ddof=1)
    return float(x.mean() / (sd / np.sqrt(x.size))) if sd > 0 else float("nan")


def _r(x, k=4):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if x != x else round(x, k)


def sameday(R, a, b, col: str, month_of_d: np.ndarray, split: Optional[str] = None) -> Dict[str, Any]:
    """同じ日の中の差（a の平均 − b の平均）を日ごとに → 月ごとに平均して、月を1つの標本に（重なりを外す）。"""
    xa = R.loc[a, col].groupby(R.loc[a, "d"]).mean()
    xb = R.loc[b, col].groupby(R.loc[b, "d"]).mean()
    z = (xa - xb).dropna()
    if z.empty:
        return dict(diff=None, t=None, months=0, days=0)
    mon = month_of_d[z.index.to_numpy()]
    m = z.groupby(mon).mean()
    out = dict(diff=_r(m.mean(), 5), t=_r(_t(m.to_numpy()), 2), months=int(len(m)), days=int(len(z)),
               day_diff=_r(z.mean(), 5), day_t=_r(_t(z.to_numpy()), 2))
    if split:
        m1, m2 = m[m.index < split], m[m.index >= split]
        out.update(first=_r(m1.mean(), 5), first_t=_r(_t(m1.to_numpy()), 2), first_months=int(len(m1)),
                   second=_r(m2.mean(), 5), second_t=_r(_t(m2.to_numpy()), 2), second_months=int(len(m2)))
    return out


def first_day(R, pmask, month_of_d) -> Dict[str, Any]:
    """銘柄×波で最初に状態になった1日だけ。同じ日の全銘柄（母集団）の平均との差。"""
    S = R[R["state"]].sort_values("d", kind="stable").groupby(["ci", "ep"]).head(1)
    S = S[pmask.loc[S.index].to_numpy()]
    base = R[pmask].groupby("d")["brr"].mean()
    diff = S["brr"].to_numpy() - base.reindex(S["d"]).to_numpy()
    ok = ~np.isnan(diff)
    mon = pd_months(month_of_d[S["d"].to_numpy()[ok]], diff[ok])
    return dict(n=int(len(S)), n_brr=int(ok.sum()), brr=_r(np.nanmean(S["brr"]), 5), diff=_r(np.nanmean(diff), 5),
                t_rows=_r(_t(diff), 2), t_months=_r(_t(mon), 2), months=int(len(mon)),
                tp=_r(np.nanmean(S["tp"]), 4), sl=_r(np.nanmean(S["sl"]), 4), s20=_r(np.nanmean(S["s20"]), 4),
                s60=_r(np.nanmean(S["s60"]), 4))


def pd_months(months, values) -> np.ndarray:
    import pandas as pd
    if len(values) == 0:
        return np.array([])
    return pd.Series(values).groupby(np.asarray(months)).mean().to_numpy()


def group_row(R, m) -> Dict[str, Any]:
    s = R.loc[m, OUT_COLS]
    out = {"n": int(m.sum())}
    for c in OUT_COLS:
        out[c] = _r(s[c].astype(np.float64).mean(), 5)
    return out


def recurrence(E, R, emask, rmask) -> List[Dict[str, Any]]:
    out = []
    for N in REC_N:
        s = E[emask & (E["follow"] >= N)]
        b = R[rmask & (R["fwd"] >= N)]
        out.append(dict(N=N, waves=int(len(s)), rate=_r((s["gap"] <= N).mean(), 5),
                        base_n=int(len(b)), base=_r((b["nxt"] <= N).mean(), 5)))
    return out


def by_year(E, R, emask, rmask, year_of_d) -> List[Dict[str, Any]]:
    ey = year_of_d[E["d0"].to_numpy()]
    ry = year_of_d[R["d"].to_numpy()]
    out = []
    for y in sorted(set(ey[emask.to_numpy()]) | set(ry[rmask.to_numpy()])):
        row: Dict[str, Any] = {"year": int(y)}
        for N in (20, 60, 120):
            s = E[emask & (ey == y) & (E["follow"] >= N)]
            b = R[rmask & (ry == y) & (R["fwd"] >= N)]
            row[f"waves{N}"] = int(len(s))
            row[f"re{N}"] = _r((s["gap"] <= N).mean(), 5) if len(s) else None
            row[f"base{N}"] = _r((b["nxt"] <= N).mean(), 5) if len(b) else None
        out.append(row)
    return out


def second_wave(E, emask) -> Dict[str, Any]:
    G = E[emask & E["gap"].notna()]
    pat = G[G["crash"] & (G["flat_pre"] >= fp.FLAT_N)]
    def q(s, qs):
        return [_r(v, 1) for v in s.quantile(qs).tolist()] if len(s) else []
    hist = []
    for lo, hi in ((15, 20), (21, 30), (31, 40), (41, 60), (61, 90), (91, 10 ** 6)):
        hist.append(dict(lo=lo, hi=hi, n=int(((pat["flat_pre"] >= lo) & (pat["flat_pre"] <= hi)).sum())))
    ghist = []
    for lo, hi in ((6, 10), (11, 20), (21, 40), (41, 60), (61, 90), (91, 120), (121, 10 ** 6)):
        ghist.append(dict(lo=lo, hi=hi, n=int(((G["gap"] >= lo) & (G["gap"] <= hi)).sum())))
    return dict(second=int(len(G)), pattern=int(len(pat)), share=_r(len(pat) / len(G), 5) if len(G) else None,
                crashed=_r(G["crash"].mean(), 4) if len(G) else None,
                flat15=_r((G["flat_pre"] >= fp.FLAT_N).mean(), 4) if len(G) else None,
                flat_q=q(pat["flat_pre"], [.25, .5, .75]), flat_q10=q(pat["flat_pre"], [.1, .9]),
                gap_q=q(pat["gap"], [.25, .5, .75]), gap_q_all=q(G["gap"], [.25, .5, .75]),
                flat_hist=hist, gap_hist=ghist)


def L_table(R, m) -> List[Dict[str, Any]]:
    S = R[m & R["state"]]
    out = []
    for lo, hi in zip(L_BINS[:-1], L_BINS[1:]):
        x = S[(S["L"] > lo) & (S["L"] <= hi)]
        row = {"lo": lo + 1, "hi": hi, "n": int(len(x))}
        for c in ("s20", "s60", "tp", "sl", "brr", "f20"):
            row[c] = _r(x[c].mean(), 5) if len(x) else None
        out.append(row)
    return out


PX_BINS = ([0, 300, 1000, 3000, 1e12], ["300円未満", "300〜1,000", "1,000〜3,000", "3,000以上"])
MCAP_BINS = ([0, 50, 100, 300, 1e12], ["50億未満", "50〜100億", "100〜300億", "300億以上"])
TO_BINS = ([0, 0.1, 0.3, 1, 1e12], ["0.1億未満", "0.1〜0.3億", "0.3〜1億", "1億以上"])


def layers(E, R, emask, rmask, sectors, month_of_d) -> Dict[str, Any]:
    """DEFS.md の「特徴の層別」の切り口だけ（記述・判定には使わない）。
    再発率は60営業日を追跡できる波。損益はその層の波の「状態」の日（同じ日の全銘柄の平均との差）。"""
    import pandas as pd
    W = E[emask].copy()
    F = W[W["follow"] >= 60]
    sq = F["surge"].quantile([1 / 3, 2 / 3]).tolist() if len(F) else [np.nan, np.nan]
    qq = F["quiet"].quantile([1 / 3, 2 / 3]).tolist() if len(F) else [np.nan, np.nan]
    W["市場"] = W["mkt"].map(MKT_NAME)
    W["株価"] = pd.cut(W["px"], PX_BINS[0], labels=PX_BINS[1], right=False)
    W["時価総額"] = pd.cut(W["mcap"], MCAP_BINS[0], labels=MCAP_BINS[1], right=False)
    W["代金"] = pd.cut(W["to20"], TO_BINS[0], labels=TO_BINS[1], right=False)
    W["急騰幅"] = pd.cut(W["surge"], [-np.inf, sq[0], sq[1], np.inf], labels=["小", "中", "大"], right=True)
    W["波の日数"] = np.where(W["nsh"] >= 3, "3以上", W["nsh"].astype(str))
    W["静かさ"] = pd.cut(W["quiet"], [-np.inf, qq[0], qq[1], np.inf], labels=["静か", "中", "荒い"], right=True)
    W["初日張り付き"] = np.where(W["stick"], "張り付き", "一時")
    W["業種"] = W["sec"].map(lambda i: sectors[i] if 0 <= i < len(sectors) else "")
    top8 = W.loc[W["follow"] >= 60, "業種"].value_counts().head(8).index.tolist()
    base = R[rmask].groupby("d")["brr"].mean()
    S = R[rmask & R["state"]][["ep", "d", "brr"]].copy()
    S["diff"] = S["brr"].to_numpy() - base.reindex(S["d"]).to_numpy()
    out: Dict[str, Any] = {"surge_cut": [_r(v, 3) for v in sq], "quiet_cut": [_r(v, 3) for v in qq]}
    for key in ("市場", "株価", "時価総額", "代金", "急騰幅", "波の日数", "静かさ", "初日張り付き", "業種"):
        rows = []
        labels = top8 if key == "業種" else [x for x in pd.unique(W[key].dropna()) if x != ""]
        if key in ("株価", "時価総額", "代金", "急騰幅", "静かさ"):
            labels = list(W[key].cat.categories)
        elif key == "波の日数":
            labels = ["1", "2", "3以上"]
        elif key == "市場":
            labels = ["グロース", "スタンダード"]
        elif key == "初日張り付き":
            labels = ["張り付き", "一時"]
        for lab in labels:
            ws = W[W[key] == lab]
            f = ws[ws["follow"] >= 60]
            ss = S[S["ep"].isin(ws.index)]
            rows.append(dict(label=str(lab), waves=int(len(f)), re60=_r((f["gap"] <= 60).mean(), 4) if len(f) else None,
                             state_days=int(len(ss)), brr=_r(ss["brr"].mean(), 5) if len(ss) else None,
                             diff=_r(ss["diff"].mean(), 5) if len(ss) else None,
                             diff_t=_r(_t(pd_months(month_of_d[ss["d"].to_numpy()], ss["diff"].to_numpy())), 2)
                             if len(ss) else None))
        out[key] = rows
    return out


def period_bounds(days: List[str], lo: str, hi: str):
    dv = np.array(days)
    return int(np.searchsorted(dv, lo, side="left")), int(np.searchsorted(dv, hi, side="right")) - 1


def summarize_def(res: Dict[str, Any], days: List[str], sectors: List[str], variants: bool) -> Dict[str, Any]:
    R, E = res["R"], res["E"]
    month_of_d = np.array([d[:7] for d in days])
    year_of_d = np.array([int(d[:4]) for d in days])
    out: Dict[str, Any] = {}
    for pname, lo, hi in (("valid", days[0], VALID_TO), ("ref", REF_FROM, END), ("all", days[0], END)):
        dl, dh = period_bounds(days, lo, hi)
        rm = (R["d"] >= dl) & (R["d"] <= dh)
        em = E["pop0"] & (E["d0"] >= dl) & (E["d0"] <= dh)
        groups = {"B0": rm, "state": rm & R["state"], "B1": rm & R["post"] & ~R["state"], "B2": rm & R["b2"],
                  "state_liq": rm & R["state"] & (R["to20"] >= LIQ_OKU), "B0_liq": rm & (R["to20"] >= LIQ_OKU)}
        g = {k: group_row(R, m) for k, m in groups.items()}
        diffs = {}
        for b in ("B0", "B1", "B2"):
            diffs[b] = {c: sameday(R, groups["state"], groups[b], c, month_of_d,
                                   split=HALF_SPLIT if (b == "B0" and c == "brr" and pname == "valid") else None)
                        for c in ("brr", "s20", "s60", "tp", "sl", "f20")}
        o = dict(period=[days[dl], days[dh]], days=dh - dl + 1, waves=int(em.sum()),
                 stocks=int(E.loc[em, "ci"].nunique()), groups=g, diffs=diffs,
                 liq=sameday(R, groups["state_liq"], groups["B0_liq"], "brr", month_of_d),
                 first_day=first_day(R, rm, month_of_d), recurrence=recurrence(E, R, em, rm),
                 second=second_wave(E, em), L=L_table(R, rm))
        if variants:
            o["sens"] = {name: sameday(R, rm & R["sv_" + name], rm, "brr", month_of_d) for name, *_ in VARIANTS}
        if pname != "all":
            o["layers"] = layers(E, R, em, rm, sectors, month_of_d)
        else:
            o["by_year"] = by_year(E, R, em, rm, year_of_d)
        out[pname] = o
    return out


def _pos(x) -> bool:
    return x is not None and x == x and x > 0


def judge(sh: Dict[str, Any], up: Dict[str, Any]) -> Dict[str, Any]:
    """依頼書 B-3 の (a)〜(f)。主の数字＝状態の日に翌営業日の始値で買った平均損益 − 同じ日の全銘柄の平均を、
    月ごとに平均して月を1つの標本にした値（S高の定義・検証の期間）。すべて ○ のときだけ「有利さがある」。"""
    v, u = sh["valid"], up["valid"]
    a = v["diffs"]["B0"]["brr"]
    ua = u["diffs"]["B0"]["brr"]
    J = {
        "a": dict(ok=_pos(a["diff"]) and a["t"] is not None and a["t"] >= 2, diff=a["diff"], t=a["t"], months=a["months"]),
        "b": dict(ok=_pos(a.get("first")) and _pos(a.get("second")), first=a.get("first"), first_t=a.get("first_t"),
                  second=a.get("second"), second_t=a.get("second_t"),
                  first_months=a.get("first_months"), second_months=a.get("second_months")),
        "c": dict(ok=_pos(v["first_day"]["diff"]), diff=v["first_day"]["diff"], n=v["first_day"]["n"],
                  t=v["first_day"]["t_months"]),
        "d": dict(ok=all(_pos(s["diff"]) for s in v["sens"].values()),
                  cells={k: dict(diff=s["diff"], t=s["t"]) for k, s in v["sens"].items()}),
        "e": dict(ok=_pos(v["liq"]["diff"]), diff=v["liq"]["diff"], t=v["liq"]["t"], n=v["groups"]["state_liq"]["n"]),
        "f": dict(ok=_pos(a["diff"]) and _pos(ua["diff"]), sh=a["diff"], up=ua["diff"], up_t=ua["t"]),
    }
    J["all_ok"] = all(J[k]["ok"] for k in "abcdef")
    J["verdict"] = "有利さがある" if J["all_ok"] else "確認できない"
    return J


# ---------------------------------------------------------------- 再現（B-2）

POP_ASOF = "2026-12-11"
POP_COMMIT = "970a14b"       # 親リポジトリで docs/value_screen.csv が 2026-12-11 の評価になったコミット
POP_CACHE = os.path.join(CACHE, "population_20261211.csv")


def population_from_csv(path: str):
    """Cowork の17か月版の母集団: 親の docs/value_screen.csv（2026-12-11 評価）のグロース＋スタンダード。
    親のファイルが別の評価日に変わっていたら、親の git の POP_COMMIT から読む。読んだ4列はキャッシュに写す。"""
    import io
    import subprocess
    import pandas as pd
    if os.path.exists(POP_CACHE):
        v = pd.read_csv(POP_CACHE, dtype=str)
    else:
        v = pd.read_csv(path, dtype=str, encoding="utf-8-sig")
        if set(v["asof"].dropna()) != {POP_ASOF}:
            raw = subprocess.run(["git", "-C", os.path.dirname(os.path.dirname(path)), "show",
                                  f"{POP_COMMIT}:docs/value_screen.csv"], capture_output=True, check=True).stdout
            v = pd.read_csv(io.BytesIO(raw), dtype=str, encoding="utf-8-sig")
        assert set(v["asof"].dropna()) == {POP_ASOF}, "母集団の評価日が 2026-12-11 でない"
        v = v[["code", "name", "market", "sector"]]
        os.makedirs(CACHE, exist_ok=True)
        v.to_csv(POP_CACHE, index=False)
    v = v[v["market"].isin(["グロース", "スタンダード"])]
    return {c + "0": (m, norm_text(s), norm_text(nm)) for c, m, s, nm in zip(v["code"], v["market"], v["sector"], v["name"])}


def reproduce(pop_csv: str) -> Dict[str, Any]:
    """同じ期間（2025-07-01〜2026-12-11）・同じ母集団（今も上場・今の区分）で Cowork の数字を再現する。
    段階2＝S高を値幅制限の表で（参考実装と同じ）・段階3＝S高を UL で（本番）。"""
    pop = population_from_csv(pop_csv)
    days = cached_days(REF_FROM, END)
    df, codes = load_bars(days, keep=set(pop))
    sectors = sorted({s for _, s, _ in pop.values()})
    sid = {s: i for i, s in enumerate(sectors)}
    df["pop"] = True
    df["mkt"] = np.array([MKT_CODE[pop[c][0]] for c in codes], np.int8)[df["ci"].to_numpy()]
    df["sec"] = np.array([sid[pop[c][1]] for c in codes], np.int16)[df["ci"].to_numpy()]
    out: Dict[str, Any] = {"days": len(days), "period": [days[0], days[-1]], "codes_in_csv": len(pop),
                           "codes_with_bars": int(df["ci"].nunique())}
    waves_by: Dict[str, Dict] = {}
    for step, how in (("table", "table"), ("ul", "UL")):
        P = prepare(df, stop_high=how)
        for ev in ("sh", "up10"):
            res = run_def(P, ev, variants=False)
            R, E = res["R"], res["E"]
            G = E[E["gap"].notna()]
            pat = G[G["crash"] & (G["flat_pre"] >= fp.FLAT_N)]
            out[f"{step}_{ev}"] = dict(
                waves=int(len(E)), stocks=int(E["ci"].nunique()) if len(E) else 0,
                recurrence={str(r["N"]): r["rate"] for r in recurrence(E, R, E["pop0"], R["d"] >= 0)},
                base={str(r["N"]): r["base"] for r in recurrence(E, R, E["pop0"], R["d"] >= 0)},
                second=int(len(G)), pattern=int(len(pat)), share=_r(len(pat) / len(G), 5) if len(G) else None,
                flat_q=[_r(x, 1) for x in pat["flat_pre"].quantile([.25, .5, .75]).tolist()],
                state_days=int(R["state"].sum()), state_brr=_r(R.loc[R["state"], "brr"].mean(), 5),
                base_days=int(len(R)), base_brr=_r(R["brr"].mean(), 5),
                sh_days=int(P["sh"].sum()))
            if ev == "sh":
                waves_by[how] = {(int(c), int(d0)): (int(n), bool(g == g)) for c, d0, n, g in
                                 zip(E["ci"], E["d0"], E["nsh"], E["gap"])}
        if how == "table":
            sh_table = P["sh"].copy()
        else:
            sh_ul = P["sh"]
    # 表と UL の判定が食い違う行（S高の数え方の差の中身）。生の値は出力しない（公開リポジトリ）＝理由ごとの行数だけ
    out["sh_table_only"] = int((sh_table & ~sh_ul).sum())
    out["sh_ul_only"] = int((sh_ul & ~sh_table).sum())
    ci = df["ci"].to_numpy()
    starts = np.r_[0, np.flatnonzero(np.diff(ci)) + 1]
    out["sh_diff_kinds"] = classify_sh_diff(df, starts, sh_table, sh_ul, days)
    wt, wu = waves_by["table"], waves_by["UL"]
    out["sh_wave_diff"] = {lab: [dict(code=str(codes[c])[:4], date=days[d0], nsh=wv[k][0], second=wv[k][1])
                                 for k in sorted(set(wv) - set(other)) for c, d0 in [k]]
                           for lab, wv, other in (("table_only", wt, wu), ("ul_only", wu, wt))}
    return out


# ---------------------------------------------------------------- 検算

def check_lookahead(df, P, days, codes, n_pick: int = 200) -> Dict[str, Any]:
    """乱数で選んだ銘柄×日（状態の日100＋全部の日100）について、その日より後のバーを消して作り直しても
    状態・急落済み・平行線の長さが変わらないか。調整（AdjFactor）も切った日足から作り直す。"""
    rng = np.random.default_rng(SEED)
    res = run_cache.get("sh")
    R = res["R"]
    st_rows = np.flatnonzero(R["state"].to_numpy())
    all_rows = np.arange(len(R))
    pick = np.r_[rng.choice(st_rows, min(n_pick // 2, len(st_rows)), replace=False),
                 rng.choice(all_rows, n_pick - min(n_pick // 2, len(st_rows)), replace=False)]
    span = {int(P["ci"][s_]): (int(s_), int(e_)) for s_, e_ in zip(P["starts"], P["ends"])}
    bad = []
    for r in pick:
        ci, d = int(R["ci"].iat[r]), int(R["d"].iat[r])
        s_, e_ = span[ci]
        dd = P["d"][s_:e_]
        t = int(np.searchsorted(dd, d))
        full = analyze_raw(df, s_, e_)
        cut = analyze_raw(df, s_, s_ + t + 1)
        for k in ("state", "post", "crashed", "L"):
            if full[k][t] != cut[k][t]:
                bad.append(dict(code=str(codes[ci]), k=k, d=days[d], full=str(full[k][t]), cut=str(cut[k][t])))
    return dict(checked=int(len(pick)), state_days=int(min(n_pick // 2, len(st_rows))), mismatches=len(bad), examples=bad[:5])


def analyze_raw(df, s_: int, e_: int) -> Dict[str, Any]:
    f = df["AdjFactor"].to_numpy(float)[s_:e_].copy()
    f[np.isnan(f)] = 1.0
    cum = np.cumprod(f[::-1])[::-1] / f
    h, l, c = (df[k].to_numpy(float)[s_:e_] * cum for k in "HLC")
    ev = df["UL"].to_numpy()[s_:e_] == 1
    return fp.analyze(h, l, c, ev)


NAIVE_KEYS = ("waves", "waves_valid", "re60", "state_days", "state_days_valid")


def _decimals(x: float) -> int:
    """小数の桁数（丸めた値の repr から）。指数表記なら比べる桁を落とさない側に 12。"""
    s = repr(float(x))
    if "e" in s or "E" in s:
        return 12
    return len(s.split(".")[1]) if "." in s else 0


def naive_matches(naive: Dict[str, Any], pipe: Dict[str, Any], keys=NAIVE_KEYS) -> bool:
    """別の書き方と本体の突き合わせ。件数は完全一致、割合は桁数の少ない方に両方を丸めてから比べる
    （別の書き方は小数4桁・本体の再発率は小数5桁で持つ）。"""
    for k in keys:
        a, b = naive.get(k), pipe.get(k)
        if a is None or b is None:
            if not (a is None and b is None):
                return False
            continue
        if isinstance(a, numbers.Integral) and isinstance(b, numbers.Integral):
            if int(a) != int(b):
                return False
            continue
        n = min(_decimals(a), _decimals(b))
        if round(float(a), n) != round(float(b), n):
            return False
    return True


def check_naive(P, days) -> Dict[str, Any]:
    """関数（flat_pattern）を使わない素朴な書き方で、S高・主の定義の 第1波の数・60営業日の再発率・状態の日数を数える。"""
    n_waves = n60 = hit60 = n_state = 0
    vd = period_bounds(days, days[0], VALID_TO)[1]
    v_waves = v_state = 0
    for s_, e_ in zip(P["starts"], P["ends"]):
        n = int(e_ - s_)
        pop = P["pop"][s_:e_]
        if n < 90 or not pop[60:].any():
            continue
        h, c = P["aH"][s_:e_], P["aC"][s_:e_]
        dd = P["d"][s_:e_]
        sh = P["sh"][s_:e_]
        cf = []
        last = float("nan")
        for x in c:
            if x == x:
                last = x
            cf.append(last)
        evs = [i for i in range(n) if sh[i]]
        cl: List[List[int]] = []
        for i in evs:
            if cl and i - cl[-1][-1] <= 5:
                cl[-1].append(i)
            else:
                cl.append([i])
        for j in range(len(cl)):
            t0, te = cl[j][0], cl[j][-1]
            if t0 < 60 or (j > 0 and t0 - cl[j - 1][-1] <= 60):
                continue
            t2 = cl[j + 1][0] if j + 1 < len(cl) else None
            pe = min(n - 1, te + 10, (t2 - 1) if t2 is not None else 10 ** 9)
            P_, tpk = -1.0, None
            for k in range(t0, pe + 1):
                if h[k] == h[k] and h[k] > P_:
                    P_, tpk = h[k], k
            B = cf[t0 - 1]
            thr = B + 0.5 * (P_ - B)
            end = (t2 - 1) if t2 is not None else n - 1
            tcr = None
            for k in range(tpk + 1, end + 1):
                if cf[k] <= thr:
                    tcr = k
                    break
            if pop[t0]:
                n_waves += 1
                if dd[t0] <= vd:
                    v_waves += 1
                if n - 1 - te >= 60:
                    n60 += 1
                    if t2 is not None and t2 - te <= 60:
                        hit60 += 1
            for t in range(te + 10, min(end, te + 120) + 1):
                if tcr is None or t < tcr or not pop[t] or t < 60:
                    continue
                if cf[t] != cf[t]:
                    continue
                mx = mn = cf[t]
                L = 1
                k = t - 1
                while k >= 0 and k > t - 260 and L < 15:
                    x = cf[k]
                    if x != x:
                        break
                    mx, mn = max(mx, x), min(mn, x)
                    if mx / mn - 1 > 0.15:
                        break
                    L += 1
                    k -= 1
                if L >= 15:
                    n_state += 1
                    if dd[t] <= vd:
                        v_state += 1
    return dict(waves=n_waves, waves_valid=v_waves, re60=_r(hit60 / n60, 4) if n60 else None, re60_n=n60,
                state_days=n_state, state_days_valid=v_state)


def check_hand(res, codes, days, code: str = "68550") -> List[Dict[str, Any]]:
    E = res["E"]
    ci = int(np.flatnonzero(codes == code)[0]) if (codes == code).any() else -1
    out = []
    for _, w in E[E["ci"] == ci].iterrows():
        dname = lambda k: days[int(w[k])] if int(w[k]) >= 0 else None
        out.append(dict(t0=dname("d0"), te=dname("de"), peak=dname("dpk"), crash=dname("dcr"), t2=dname("d2"),
                        nsh=int(w["nsh"]), surge=_r(w["surge"], 3), gap=None if w["gap"] != w["gap"] else int(w["gap"]),
                        flat_pre=None if w["flat_pre"] != w["flat_pre"] else int(w["flat_pre"]),
                        dd_pre=_r(w["dd_pre"], 3), pop0=bool(w["pop0"])))
    return out


T2_FROM = "2019-07-16"   # 受渡しが T+2 になった日（権利落ち日＝月末の受渡し日の前営業日）


def exdiv_days(days: List[str]) -> set:
    """月末を基準日とする権利落ち日（T+2 の後は月の最後から2番目の営業日・その前は3番目）。【推測】の分類にだけ使う。"""
    by_m: Dict[str, List[str]] = {}
    for d in days:
        by_m.setdefault(d[:7], []).append(d)
    out = set()
    for m, ds in by_m.items():
        k = 2 if ds[-1] >= T2_FROM else 3
        if len(ds) >= k and m < days[-1][:7]:
            out.add(ds[-k])
    return out


SH_DIFF_KINDS = (("first", "銘柄の最初の日（前日終値が無いので表では決められない）"),
                 ("adj", "分割・併合・ライツの権利落ちの日（表は AdjFactor で割り戻した基準・取引所の基準値段とずれる）"),
                 ("over", "表だけ: 高値が通常の上限を超えた（値幅が拡大された日・拡大後の上限には届かず UL なし）"),
                 ("exdiv", "UL だけ: 月末の権利落ち日に、前日終値からの上限より下で UL（基準値段が配当の分だけ低い）【推測】"),
                 ("below", "UL だけ: それ以外の日に、前日終値からの上限より下で UL"),
                 ("eq", "表だけ: 高値＝通常の上限なのに UL なし"),
                 ("other", "その他"))


def classify_sh_diff(df, starts, sh_table, sh_ul, days: List[str], mask=None) -> Dict[str, Dict[str, int]]:
    """S高の判定が表と UL で違う行を、理由ごとに数える（判定は変えない・差の説明だけ）。"""
    C = df["C"].to_numpy(float)
    H = df["H"].to_numpy(float)
    f = df["AdjFactor"].to_numpy(float).copy()
    f[np.isnan(f)] = 1.0
    cff = np.empty_like(C)
    ends = np.r_[starts[1:], len(C)]
    for s_, e_ in zip(starts, ends):
        cff[s_:e_] = fp.ffill(C[s_:e_])
    prev = np.r_[np.nan, cff[:-1]]
    prev[starts] = np.nan
    base = prev * f
    with np.errstate(invalid="ignore"):
        lim = base + limit_width(base)
    exd = np.isin(np.asarray(days, dtype=object)[df["d"].to_numpy()], sorted(exdiv_days(days)))
    diff = sh_table != sh_ul
    if mask is not None:
        diff &= mask
    t_only, u_only = diff & sh_table, diff & sh_ul
    kind = np.full(len(C), "", dtype=object)
    first = diff & np.isnan(prev)
    adj = diff & ~first & (np.abs(f - 1) > 1e-12)
    rest = diff & ~first & ~adj
    with np.errstate(invalid="ignore"):
        kind[first] = "first"
        kind[adj] = "adj"
        kind[rest & t_only & (H > lim + 1e-6)] = "over"
        kind[rest & t_only & (np.abs(H - lim) <= 1e-6)] = "eq"
        kind[rest & u_only & (H < lim - 1e-6) & exd] = "exdiv"
        kind[rest & u_only & (H < lim - 1e-6) & ~exd] = "below"
    kind[diff & (kind == "")] = "other"
    out = {}
    for k, _ in SH_DIFF_KINDS:
        sel = kind == k
        out[k] = dict(table_only=int((sel & t_only).sum()), ul_only=int((sel & u_only).sum()))
    return out


def ul_vs_table(df, P_ul, days: List[str]) -> Dict[str, Any]:
    """母集団の行で、UL と値幅制限の表の判定がどれだけ違うか（拡大された値幅の日）。"""
    P_t = prepare(df, stop_high="table")
    pop = P_ul["pop"]
    a, b = P_ul["sh"] & pop, P_t["sh"] & pop
    C = df["C"].to_numpy(float)
    H = df["H"].to_numpy(float)
    # 通常の上限を超えた高値で UL＝1（拡大後の上限に届いた日）
    f = df["AdjFactor"].to_numpy(float).copy()
    f[np.isnan(f)] = 1.0
    cff = np.empty_like(C)
    for s_, e_ in zip(P_ul["starts"], P_ul["ends"]):
        cff[s_:e_] = fp.ffill(C[s_:e_])
    prev = np.r_[np.nan, cff[:-1]]
    prev[P_ul["starts"]] = np.nan
    base = prev * f
    with np.errstate(invalid="ignore"):
        over = H > base + limit_width(base) + 1e-6      # 通常の上限を超えた高値（値幅が拡大された日）
    return dict(ul=int(a.sum()), table=int(b.sum()), both=int((a & b).sum()), ul_only=int((a & ~b).sum()),
                table_only=int((b & ~a).sum()), ul_over_normal=int((a & over).sum()),
                table_over_normal=int((b & over).sum()),
                kinds=classify_sh_diff(df, P_ul["starts"], P_t["sh"], P_ul["sh"], days, mask=pop))


run_cache: Dict[str, Any] = {}


# ---------------------------------------------------------------- 出力

# Cowork の17か月版（依頼書 B-2 の表）。再現の表に並べるためだけに使う
COWORK_17M = {
    "sh": dict(waves=961, stocks=723, recurrence={"20": .134, "60": .271, "120": .443, "180": .546},
               base={"20": .049, "60": .123, "120": .207, "180": .269}, second=419, pattern=134, share=.320,
               flat_q=[21, 28, 43], state_days=32985, state_brr=.0009, base_days=614530, base_brr=-.0011),
    "up10": dict(waves=1583, stocks=1104, recurrence={"20": .198, "60": .386, "120": .576, "180": .670},
                 base={"20": .103, "60": .233, "120": .362, "180": .445}, second=855, pattern=327, share=.382,
                 flat_q=[19, 28, 48], state_days=54718, state_brr=.0006, base_days=614530, base_brr=-.0011),
}

def compare_cowork(rep: Dict[str, Any]) -> Dict[str, Any]:
    """段階2（表のやり方）を Cowork の17か月版と、Cowork の表の桁で突き合わせる。"""
    items, bad = 0, []
    for ev in ("sh", "up10"):
        c, t = COWORK_17M[ev], rep[f"table_{ev}"]
        pairs = [(k, c[k], t[k]) for k in ("waves", "stocks", "second", "pattern", "state_days", "base_days")]
        pairs += [(f"{k}{n}", v, round(t[k][n], 3)) for k in ("recurrence", "base") for n, v in c[k].items()]
        pairs += [(k, c[k], round(t[k], dg)) for k, dg in (("share", 3), ("state_brr", 4), ("base_brr", 4))]
        pairs += [("flat_q", [float(x) for x in c["flat_q"]], [float(x) for x in t["flat_q"]])]
        for k, a, b in pairs:
            items += 1
            if a != b:
                bad.append(dict(ev=ev, item=k, cowork=a, table=b))
    return dict(items=items, mismatches=bad)


HEADLINE = "定義は 2026-12-17 に固定・検証の期間は定義を作るときに見ていない期間"

# 結果を見た後に書いた文（2026-12-18・数字は1回目の実行の表から写した。判定・定義・閾値は変えていない）
NOTES: List[str] = [
    "判定は、結果を見る前に決めた (a)〜(f) をすべて満たした（有利さがある）。t が2を超える条件は (a) だけ（t 3.63）で、"
    "ほかは「0より大きい」だけの条件。後半 t 1.80・初日だけ t 1.27・売買代金 1億円以上 t 0.48 は2に届かない",
    "差は出口（+20%／−8%・20営業日）の形から来ている。翌営業日の始値から20営業日目の終値までで比べると、同じ日の差は +0.09%（t 0.82）。"
    "状態の日は +20% に先に届く割合が 12.8%（全銘柄・全日 10.8%）、−8% に先に届く割合も 33.0%（29.7%）で、どちらも高い。"
    "値動きの大きい銘柄の跳ね上がりを +20% の指値で拾った分【推測】",
    "その日の20日平均売買代金が 1億円以上の日だけで比べると、差は +0.09%（t 0.48）。層別（第1波の前日の値・全銘柄・全日との差）では、"
    "売買代金 0.1億円未満 +0.80pt（t 9.00）・1億円以上 −0.95pt（t −3.66）、時価総額 50億円未満 +0.74pt（t 6.94）・300億円以上 −0.91pt（t −2.19）。"
    "有利さの多くは売買代金・時価総額の小さい銘柄で、翌営業日の寄付で買える・+20% の指値で売れる・往復 0.25% で済む、"
    "という前提が最も当てはまりにくい銘柄【推測】",
    "参考の期間（2025-07-01〜・定義を作るときに見た期間）では、差は −0.03%（t −0.11）",
    "同じ日で比べない単純な平均では、状態の日 +0.52%・全銘柄・全日 +0.44%（差 +0.07pt）。"
    "状態の日は、全体の成績が悪い日に多い（同じ日で比べると差が大きくなる）【推測】",
    "上場廃止などで買った後の20営業日分の日足が無い日は、損益を数えない（参考実装と同じ）。"
    "検証の期間で外れたのは 状態の日 0.13%・全銘柄・全日 0.19%",
    "この結果で、ダッシュボードの抽出・並び・既定のフィルタは変えない。反映・出口の工夫・材料での分け方は B群（別の依頼）",
]


def _esc(s) -> str:
    return html.escape(str(s))


def _pct(x, k=1, sign=False) -> str:
    if x is None or x != x:
        return "—"
    return f"{x * 100:+.{k}f}%" if sign else f"{x * 100:.{k}f}%"


def _pt(x, k=2) -> str:
    if x is None or x != x:
        return "—"
    return f"{x * 100:+.{k}f}pt"


def _num(x, k=2, sign=True) -> str:
    if x is None or x != x:
        return "—"
    return f"{x:+.{k}f}" if sign else f"{x:.{k}f}"


def _int(x) -> str:
    return "—" if x is None else f"{int(x):,}"


def _ox(ok: bool) -> str:
    return "○" if ok else "×"


# ---------------------------------------------------------------- 先頭の「結論」（2026-12-18 本人指示・表示だけ）
# 数字はすべて集計（judge・sh・up10）から作る。判定・集計には使わない。
T_SIG = 2.0
YEN_PER_PT = 5000            # 50万円 × 1ポイント（1%）= 5,000円
_TO_YEN = {0.1: "1,000万円", 0.3: "3,000万円", 1: "1億円"}


def _ptj(x) -> str:
    """結論の文のポイント（例 +0.30ポイント）。"""
    return "—" if x is None or x != x else f"{x * 100:+.2f}ポイント"


def _months_between(a: str, b: str) -> int:
    ya, ma = int(a[:4]), int(a[5:7])
    yb, mb = int(b[:4]), int(b[5:7])
    return (yb - ya) * 12 + (mb - ma)


def judge_t_items(J: Dict[str, Any]) -> List[Any]:
    """条件ごとの (名前, [(値の名前, t), …])。条件の値がすべて t ≥ 2 のとき、その条件を「t が2以上」と数える。"""
    return [
        ("(a)", [("(a)", J["a"]["t"])]),
        ("(b)", [("(b) 前半", J["b"]["first_t"]), ("(b) 後半", J["b"]["second_t"])]),
        ("(c)", [("(c)", J["c"]["t"])]),
        ("(d)", [(f"(d) {k}", c["t"]) for k, c in J["d"]["cells"].items()]),
        ("(e)", [("(e)", J["e"]["t"])]),
        ("(f)", [("(f) S高", J["a"]["t"]), ("(f) 急騰", J["f"]["up_t"])]),
    ]


def _sig(t) -> bool:
    return t is not None and t == t and t >= T_SIG


def _liquid_cut_text(rows: List[Dict[str, Any]]) -> Optional[str]:
    """売買代金の層のうち 差 > 0 かつ t ≥ 2 の層。下から続くなら「N円未満」、そうでなければ層の名前を並べる。無ければ None。"""
    hit = [i for i, r in enumerate(rows) if r.get("diff") is not None and r["diff"] > 0 and _sig(r.get("diff_t"))]
    if not hit:
        return None
    if hit == list(range(len(hit))) and len(hit) < len(TO_BINS[0]) - 1:
        cut = TO_BINS[0][len(hit)]
        return _TO_YEN.get(cut, f"{cut}億円") + "未満"
    return "・".join(rows[i]["label"] for i in hit)


def conclusion(out: Dict[str, Any]) -> Dict[str, Any]:
    """ページの先頭の「結論」3行と数字3つ。条件を満たさないときの文もここで決める。"""
    J, sh, up = out["judge"], out["sh"], out["up10"]
    v, rf = sh["valid"], sh["ref"]
    r60 = {r["N"]: r for r in v["recurrence"]}[60]
    u60 = {r["N"]: r for r in up["valid"]["recurrence"]}[60]
    share = v["second"]["share"]
    # ①
    more = r60["rate"] > r60["base"] and u60["rate"] > u60["base"]
    h1 = "ストップ高後の急騰再発は多い" if more else "ストップ高後の急騰再発は、全銘柄と比べて多いとは言えない"
    half = f"約半分（{_pct(share)}）" if 0.4 <= share <= 0.6 else _pct(share)
    l1 = [f"S高した銘柄の {_pct(r60['rate'])} が、60営業日以内にもう一度S高する（全銘柄では {_pct(r60['base'])}）。",
          f"急騰（終値が前日比+10%以上、またはS高）で数えても、急騰した銘柄の {_pct(u60['rate'])} がもう一度急騰する（全銘柄では {_pct(u60['base'])}）。",
          f"再S高の{half}は「急落→平行線」を経ている。"]
    # ②
    d = J["a"]["diff"]
    pt = float(f"{d * 100:.2f}") if d is not None else None
    yen = None if pt is None else pt * YEN_PER_PT
    yen_t = "—" if yen is None else (f"約{abs(yen):,.0f}円の差" if yen >= 0 else f"約{abs(yen):,.0f}円の差（全銘柄より悪い）")
    nfail = sum(not J[k]["ok"] for k in "abcdef")
    if J["all_ok"]:
        h2 = "平行線の間に買うと、計算上は全銘柄よりわずかに良い"
        tail = "事前に決めた6つの条件はすべて満たした。"
    else:
        h2 = "平行線の間に買っても、有利さは確認できない"
        tail = f"事前に決めた6つの条件のうち {nfail}個を満たさなかった＝有利さは確認できない。"
    l2 = [f"1回の売買あたり {_ptj(d)}（50万円なら{yen_t}）。{tail}"]
    # ③
    e, et = J["e"]["diff"], J["e"]["t"]
    rb = rf["diffs"]["B0"]["brr"]
    months = _months_between(rf["period"][0], rf["period"][1])
    if _sig(et):
        h3 = "売買しやすい銘柄でも差がある"
        e_t = f"1億円以上でも {_ptj(e)}（t {_num(et)}）。"
    elif et is not None and et == et and et <= -T_SIG:
        h3 = "ただし、売買しやすい銘柄では全銘柄より悪い"
        e_t = f"1億円以上では {_ptj(e)}（t {_num(et)}）。"
    else:
        h3 = "ただし、売買しやすい銘柄では差が無い"
        e_t = f"1億円以上では {_ptj(e)}（誤差の範囲）。"
    cut = _liquid_cut_text(v["layers"]["代金"])
    where = (f"差が出たのは1日の売買代金（20日平均）が{cut}の銘柄。" if cut and cut.endswith("未満")
             else f"差が出たのは売買代金の層 {cut} の銘柄。" if cut else "差がはっきり出た売買代金の層は無い。")
    if not _sig(rb["t"]) and not (rb["t"] is not None and rb["t"] <= -T_SIG):
        r_t = f"直近{months}か月も {_ptj(rb['diff'])}で差が無い。"
    else:
        r_t = f"直近{months}か月は {_ptj(rb['diff'])}（t {_num(rb['t'])}）。"
    l3 = [where + e_t, r_t]
    # 数字3つ
    items = judge_t_items(J)
    n_ok = sum(J[k]["ok"] for k in "abcdef")
    n_sig = sum(all(_sig(t) for _, t in vals) for _, vals in items)
    below = [name for _, vals in items for name, t in vals if not _sig(t)]
    tiles = [
        dict(v=f"{n_ok}/6", label=f"事前の6条件（うち t が2以上は{n_sig}つ"
             + (f"・2に届かないのは {'・'.join(below)}" if below else "") + "）"),
        dict(v=_pt(d), label=f"基準との差（同じ日の全銘柄の平均との差・月ごと・t {_num(J['a']['t'])}）"),
        dict(v=_pt(e), label="代金1億円以上（" + ("差があるとは言えない" if not _sig(et) and not (et is not None and et <= -T_SIG)
                                                   else f"t {_num(et)}") + "）"),
    ]
    note = (f"①② は検証の期間（{v['period'][0]}〜{v['period'][1]}・定義を作るときに見ていない期間）。"
            f"③ の直近{months}か月は参考の期間（{rf['period'][0]}〜{rf['period'][1]}・定義を作るときに見た期間）。"
            "1回の売買＝翌営業日の始値で買い、+20%／−8% の先着（20営業日・往復0.25%）。")
    return dict(items=[("①", h1, l1), ("②", h2, l2), ("③", h3, l3)], tiles=tiles, note=note,
                n_ok=n_ok, n_sig=n_sig, below=below)


def _conclusion_html(c: Dict[str, Any]) -> str:
    li = "".join(f'<li><span class="cn">{_esc(n)}</span><div><b>{_esc(h)}</b>'
                 + "".join(f"<p>{_esc(x)}</p>" for x in ls) + "</div></li>" for n, h, ls in c["items"])
    tl = "".join(f"<div><b>{_esc(t['v'])}</b><span>{_esc(t['label'])}</span></div>" for t in c["tiles"])
    return (f'<div class="card"><h2>結論</h2><ol class="cl">{li}</ol>'
            f'<div class="k k3">{tl}</div><p class="sub" style="margin:10px 0 0">{_esc(c["note"])}</p></div>')


_CSS = """
body{margin:0;background:#eef0fb;color:#1f2340;font:13.5px/1.7 system-ui,-apple-system,"Hiragino Sans","Yu Gothic UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:18px 14px 60px}
.card{background:#fff;border-radius:16px;box-shadow:0 6px 24px rgba(68,72,140,.08);padding:16px 18px;margin-bottom:14px}
h1{font-size:19px;margin:0 0 4px}h2{font-size:15px;margin:0 0 8px}h3{font-size:13.5px;margin:12px 0 6px}
.sub{color:#7b7f9e;font-size:12px}
table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{padding:6px 8px;border-bottom:1px solid #eef0f7;text-align:right;white-space:nowrap}
th{color:#5c6080;font-weight:600;background:#fafbff}td.l,th.l{text-align:left;white-space:normal}
.k{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.k div{background:#fafbff;border-radius:12px;padding:10px 12px}
.k b{display:block;font-size:20px}.k span{font-size:11.5px;color:#5c6080}
.scroll{overflow-x:auto}.hl{background:#fbf1dd}.v{font-weight:700}.jt td{white-space:normal}.jt td.l{width:48%}.rp td.l{min-width:230px}
ul{margin:4px 0 0 18px;padding:0}
.k3{grid-template-columns:repeat(3,minmax(0,1fr));margin-top:12px}.k3 b{font-size:17px}
.cl{list-style:none;margin:0;padding:0}.cl li{display:flex;gap:10px;padding:8px 0;border-bottom:1px solid #eef0f7}.cl li:last-child{border-bottom:0}
.cl .cn{font-weight:700;font-size:15px;line-height:1.5}.cl b{font-size:14.5px}.cl p{margin:2px 0 0}
@media(max-width:760px){.k{grid-template-columns:repeat(2,1fr)}.k3{grid-template-columns:1fr}}
"""


def _table(head: List[str], rows: List[List[str]], hl: Optional[int] = None) -> str:
    h = "".join(f'<th class="l">{_esc(x)}</th>' if i == 0 else f"<th>{_esc(x)}</th>" for i, x in enumerate(head))
    body = ""
    for j, r in enumerate(rows):
        cls = ' class="hl"' if hl is not None and j == hl else ""
        body += f"<tr{cls}>" + "".join(f'<td class="l">{x}</td>' if i == 0 else f"<td>{x}</td>"
                                       for i, x in enumerate(r)) + "</tr>"
    return f'<div class="scroll"><table><tr>{h}</tr>{body}</table></div>'


def _kinds_table(k: Dict[str, Dict[str, int]]) -> str:
    rows = [[_esc(lab), _int(k[key]["table_only"]), _int(k[key]["ul_only"])] for key, lab in SH_DIFF_KINDS
            if k[key]["table_only"] or k[key]["ul_only"] or key == "other"]
    return _table(["理由", "表だけ S高", "UL だけ S高"], rows)


def _waves_txt(ws: List[Dict[str, Any]]) -> str:
    if not ws:
        return "なし"
    return f"{len(ws)}件（" + "・".join(f"{_esc(w['code'])} {_esc(w['date'])}" for w in ws) + "）"


def write_html(out: Dict[str, Any], path: str):
    J, sh, up, rep, ck, meta = out["judge"], out["sh"], out["up10"], out["reproduce"], out["checks"], out["meta"]
    v, rf = sh["valid"], sh["ref"]
    a = v["diffs"]["B0"]["brr"]
    rec60 = {r["N"]: r for r in v["recurrence"]}[60]
    sw = v["second"]
    P = []
    P.append(f"""<div class="card"><h1>S高 → 急騰 → 急落 → 平行線 → 再S高 の長期検証</h1>
<p style="margin:6px 0"><b>{_esc(HEADLINE)}</b></p>
<div class="sub">定義は <code>design/flat_pattern_20261217/DEFS.md</code>（閾値は変えていない）・検証の期間は {_esc(v['period'][0])}〜{_esc(v['period'][1])}。
2025-07-01 以降（定義を作るときに見た期間）は参考として別の列。母集団は当時のグロース＋スタンダード相当の普通株（上場廃止になった銘柄を含む）。
作成 {_esc(meta['generated'])}・分析補助であり投資助言ではない</div>
</div>""")
    P.append(_conclusion_html(conclusion(out)))
    rows = [
        ["(a) 検証の期間で 差 &gt; 0 かつ 月の t ≥ 2", _ox(J["a"]["ok"]), f"{_pt(J['a']['diff'])}・t {_num(J['a']['t'])}（{J['a']['months']}か月）"],
        ["(b) 前半（〜2021-03）・後半（2021-04〜）のどちらも 差 &gt; 0", _ox(J["b"]["ok"]),
         f"前半 {_pt(J['b']['first'])}（t {_num(J['b']['first_t'])}）・後半 {_pt(J['b']['second'])}（t {_num(J['b']['second_t'])}）"],
        ["(c) 銘柄×波で最初に該当した1日だけでも 差 &gt; 0", _ox(J["c"]["ok"]), f"{_pt(J['c']['diff'])}（{_int(J['c']['n'])}件・月の t {_num(J['c']['t'])}）"],
        ["(d) 感度6通り（幅 10%・20%／日数 10・20／戻し 1/3・2/3）のすべてで 差 &gt; 0", _ox(J["d"]["ok"]),
         "・".join(f"{_esc(k)} {_pt(c['diff'])}" for k, c in J["d"]["cells"].items())],
        ["(e) 20日平均売買代金 1億円以上に絞っても 差 &gt; 0", _ox(J["e"]["ok"]), f"{_pt(J['e']['diff'])}（t {_num(J['e']['t'])}・{_int(J['e']['n'])}日）"],
        ["(f) S高と急騰の両方の定義で 差 &gt; 0", _ox(J["f"]["ok"]), f"S高 {_pt(J['f']['sh'])}・急騰 {_pt(J['f']['up'])}"],
    ]
    P.append(f"""<div class="card"><h2>判定（結果を見る前に固定した (a)〜(f)）</h2>
<div class="jt">{_table(["条件", "結果", "値"], rows)}</div>
<p class="sub">差＝「状態（急落後の平行線）の日に翌営業日の始値で買い、+20%／-8% の先着（20営業日・同じ日は損切り・寄付で超えたら寄値・往復0.25%）の平均損益」−「同じ日の全銘柄（母集団）の平均」。
日ごとに出し、月ごとに平均して、月を1つの標本として平均と t（重なりを外すため）。(a)〜(e) は S高の定義・(f) は急騰の定義でも見る。</p></div>""")
    # 1. 再発
    def rec_rows(S, label):
        rr = {r["N"]: r for r in S["recurrence"]}
        return [[f"{label}（{_int(rr[20]['waves'])}件）"] + [_pct(rr[N]["rate"]) for N in REC_N],
                ["基準（全銘柄・全日）"] + [_pct(rr[N]["base"]) for N in REC_N]]
    if NOTES:
        P.append('<div class="card"><h2>読み方（結果を見た後に書いた・判定は変えていない）</h2><ul>'
                 + "".join(f"<li>{x}</li>" for x in NOTES) + "</ul></div>")
    P.append(f"""<div class="card"><h2>1. 再S高はどのくらい起きるか</h2>
<h3>検証の期間（{_esc(v['period'][0])}〜{_esc(v['period'][1])}）</h3>
{_table(["S高の波が終わってから"] + [f"{N}営業日以内" for N in REC_N], rec_rows(v, "静かな期間の後に S高した銘柄"))}
<h3>参考: 2025-07-01〜（定義を作るときに見た期間）</h3>
{_table(["S高の波が終わってから"] + [f"{N}営業日以内" for N in REC_N], rec_rows(rf, "静かな期間の後に S高した銘柄"))}
<p class="sub">件数は20営業日を追跡できる波の数。N営業日を追跡できない波（期間の終わり・上場廃止の近く）はその列から外す。基準は、同じ期間の母集団の銘柄×日のうち、その後 N営業日に S高日がある割合。</p>
<h3>年ごと（S高の波の始まりの年）</h3>
{_table(["年", "波（60日を追跡）", "20日以内", "基準", "60日以内", "基準", "120日以内", "基準"],
        [[str(y["year"]), _int(y["waves60"]), _pct(y["re20"]), _pct(y["base20"]), _pct(y["re60"]), _pct(y["base60"]),
          _pct(y["re120"]), _pct(y["base120"])] for y in sh["all"]["by_year"]])}
<p class="sub">2016年は 12/19 から・2025年は検証の期間（〜6/30）と参考（7/1〜）にまたがる。</p></div>""")
    # 2. 有利か
    def comp_rows(S):
        g = S["groups"]
        lab = [("state", "急落後の平行線（波の後10〜120営業日・上げ幅の半分以上を戻した・15営業日以上 15%の幅の中）"),
               ("B1", "S高の波の後だが、状態でない"), ("B2", "過去120営業日に S高の無い銘柄の平行線"),
               ("B0", "全銘柄・全日"), ("state_liq", "状態 かつ 20日平均売買代金 1億円以上"),
               ("B0_liq", "全銘柄・全日 かつ 1億円以上")]
        return [[t, _int(g[k]["n"]), _pct(g[k]["s20"]), _pct(g[k]["s60"]), _pct(g[k]["tp"]), _pct(g[k]["sl"]),
                 _pct(g[k]["brr"], 2, True), _pct(g[k]["f20"], 2, True)] for k, t in lab]
    head = ["その日の状態（翌営業日の始値で買う）", "銘柄×日", "20営業日以内にS高", "60営業日以内", "+20%が先", "-8%が先", "平均損益", "20営業日後"]
    def diff_rows(S):
        out = []
        for b, t in (("B0", "状態 − 全銘柄・全日"), ("B1", "状態 − 波の後だが状態でない"), ("B2", "状態 − S高の無い銘柄の平行線")):
            d = S["diffs"][b]
            out.append([t] + [f"{_pt(d[c]['diff'])}（t {_num(d[c]['t'])}）" for c in ("brr", "s20", "s60", "tp", "sl", "f20")])
        return out
    dh = ["同じ日の中の差（月ごとに平均）", "平均損益", "20日以内にS高", "60日以内", "+20%が先", "-8%が先", "20営業日後"]
    fd, fdr = v["first_day"], rf["first_day"]
    P.append(f"""<div class="card"><h2>2. 平行線にいる銘柄を買うと有利か</h2>
<h3>検証の期間</h3>{_table(head, comp_rows(v), hl=0)}
{_table(dh, diff_rows(v))}
<p class="sub">銘柄×波で最初に該当した1日だけ: {_int(fd['n'])}件・平均損益 {_pct(fd['brr'], 2, True)}・同じ日の全銘柄との差 {_pt(fd['diff'])}（月の t {_num(fd['t_months'])}）。</p>
<h3>参考: 2025-07-01〜</h3>{_table(head, comp_rows(rf), hl=0)}
{_table(dh, diff_rows(rf))}
<p class="sub">最初に該当した1日だけ: {_int(fdr['n'])}件・差 {_pt(fdr['diff'])}（月の t {_num(fdr['t_months'])}）。</p></div>""")
    # 3. 平行線の長さ
    def lrows(S):
        return [[f"{r['lo']}〜{r['hi'] if r['hi'] < 400 else ''}営業日", _int(r["n"]), _pct(r["s20"]), _pct(r["s60"]),
                 _pct(r["tp"]), _pct(r["brr"], 2, True)] for r in S["L"]]
    P.append(f"""<div class="card"><h2>3. 平行線が続いた日数ごとの、その後</h2>
{_table(["その日までの平行線の長さ（検証の期間）", "銘柄×日", "20営業日以内にS高", "60営業日以内", "+20%が先", "平均損益"], lrows(v))}
{_table(["参考: 2025-07-01〜", "銘柄×日", "20営業日以内にS高", "60営業日以内", "+20%が先", "平均損益"], lrows(rf))}</div>""")
    # 4. 再S高の前の形
    def srows(S, lab):
        s = S["second"]
        return [lab, _int(s["second"]), _int(s["pattern"]), _pct(s["share"]), " ／ ".join(_num(x, 0, False) for x in s["flat_q"]),
                " ／ ".join(_num(x, 0, False) for x in s["gap_q"])]
    sv, sr = v["second"], rf["second"]
    P.append(f"""<div class="card"><h2>4. 再S高の直前の形</h2>
{_table(["期間", "第2波（再S高）", "うち急落＋15営業日以上の平行線", "割合", "その平行線の長さ 四分位", "間隔 四分位"],
        [srows(v, "検証の期間"), srows(rf, "参考: 2025-07-01〜")])}
{_table(["平行線の長さ（検証の期間・パターン該当）"] + [f"{h['lo']}〜{h['hi'] if h['hi'] < 10 ** 6 else ''}" for h in sv['flat_hist']],
        [["件数"] + [_int(h["n"]) for h in sv["flat_hist"]]])}
{_table(["第1波からの間隔（検証の期間・全第2波）"] + [f"{h['lo']}〜{h['hi'] if h['hi'] < 10 ** 6 else ''}" for h in sv['gap_hist']],
        [["件数"] + [_int(h["n"]) for h in sv["gap_hist"]]])}
<p class="sub">急落済み {_pct(sv['crashed'])}・直前の平行線が15営業日以上 {_pct(sv['flat15'])}（検証の期間の第2波）。期間の端で切れる波は数えない（追跡できる波だけ）規則は17か月版と同じ。</p></div>""")
    # 5. 層別
    def lay(S):
        L_ = S["layers"]
        out = ""
        for key in ("市場", "株価", "時価総額", "代金", "急騰幅", "波の日数", "静かさ", "初日張り付き", "業種"):
            out += "<h3>" + _esc(key) + "</h3>" + _table(
                [key, "波（60日を追跡）", "60営業日以内の再S高", "状態の銘柄×日", "状態の平均損益", "同じ日の全銘柄との差（月の t）"],
                [[_esc(r["label"]), _int(r["waves"]), _pct(r["re60"]), _int(r["state_days"]), _pct(r["brr"], 2, True),
                  f"{_pt(r['diff'])}（{_num(r['diff_t'])}）"] for r in L_[key]])
        return out
    P.append(f"""<div class="card"><h2>5. 再S高が多かったのはどんな銘柄か（検証の期間・記述）</h2>
<p class="sub">DEFS.md の「特徴の層別」の切り口だけ（第1波の前日までにわかる値）。多数の切り口を見ているので、1つだけ高い升を選別条件として読まない。
時価総額は当時の値（日足の MktCap・百万円÷100）。急騰幅・静かさの3分位の境目は検証の期間の波で決めた（急騰幅 {_esc(v['layers']['surge_cut'])}・静かさ {_esc(v['layers']['quiet_cut'])}）。</p>
{lay(v)}</div>""")
    # 6. 急騰
    uv, ur = up["valid"], up["ref"]
    ua = uv["diffs"]["B0"]["brr"]
    P.append(f"""<div class="card"><h2>6. S高ではなく「急騰」（+10%以上 または S高）で見た場合</h2>
{_table(["波が終わってから"] + [f"{N}営業日以内" for N in REC_N], rec_rows(uv, "検証の期間・急騰の第1波") + rec_rows(ur, "参考: 2025-07-01〜"))}
{_table(head, comp_rows(uv), hl=0)}
<p class="sub">状態 − 全銘柄・全日（月ごとに平均）: 平均損益 {_pt(ua['diff'])}（t {_num(ua['t'])}）。再S高の直前の形: 第2波 {_int(uv['second']['second'])}件・うちパターン該当 {_int(uv['second']['pattern'])}件（{_pct(uv['second']['share'])}）。</p></div>""")
    # 7. 再現
    def rp(d, ev):
        return [_int(d["waves"]) + "・" + _int(d["stocks"]),
                " ／ ".join(_pct(d["recurrence"][k]) for k in ("20", "60", "120", "180")),
                " ／ ".join(_pct(d["base"][k]) for k in ("20", "60", "120", "180")),
                f"{_int(d['second'])}・{_int(d['pattern'])}（{_pct(d['share'])}）",
                " ／ ".join(_num(x, 0, False) for x in d["flat_q"]),
                f"{_int(d['state_days'])}・{_pct(d['state_brr'], 2, True)}", f"{_int(d['base_days'])}・{_pct(d['base_brr'], 2, True)}"]
    rh = ["", "第1波（件・銘柄）", "再発 20／60／120／180", "基準 20／60／120／180", "第2波・うちパターン", "平行線 四分位", "状態の銘柄×日・平均損益", "基準の銘柄×日・平均損益"]
    rrows = []
    for ev, lab in (("sh", "S高"), ("up10", "急騰")):
        rrows.append([f"{lab}: Cowork の17か月版"] + rp(COWORK_17M[ev], ev))
        rrows.append([f"{lab}: 取った日足・値幅制限の表（参考実装と同じ判定）"] + rp(rep[f"table_{ev}"], ev))
        rrows.append([f"{lab}: 取った日足・UL（本番）"] + rp(rep[f"ul_{ev}"], ev))
    P.append(f"""<div class="card"><h2>7. 再現（2025-07-01〜2026-12-11・2026-12-11 に上場している銘柄・今の区分）</h2>
<div class="rp">{_table(rh, rrows)}</div>
<p class="sub">Cowork の17か月版と値幅制限の表のやり方: {_int(rep['cowork_check']['items'])}項目のうち不一致 {_int(len(rep['cowork_check']['mismatches']))}（Cowork の表の桁で比べた）。
表と UL の差は、同じ日足・同じ関数で S高の日の判定だけを替えた分。S高の日の判定が違う行: 表だけ S高 {_int(rep['sh_table_only'])}行・UL だけ {_int(rep['sh_ul_only'])}行。理由ごとの行数:</p>
{_kinds_table(rep['sh_diff_kinds'])}
<p class="sub">第1波の単位では、表だけの波 {_waves_txt(rep['sh_wave_diff']['table_only'])}／UL だけの波 {_waves_txt(rep['sh_wave_diff']['ul_only'])}。</p></div>""")
    # 8. 検算
    nv, la, uvt = ck["naive"], ck["lookahead"], ck["ul_vs_table"]
    hand = "".join(f"<li>波 {_esc(w['t0'])}〜{_esc(w['te'])}（S高 {w['nsh']}日）・山 {_esc(w['peak'])}・急落 {_esc(w['crash'] or '—')}・次の波 {_esc(w['t2'] or '—')}"
                   f"・間隔 {_esc(w['gap'] if w['gap'] is not None else '—')}・直前の平行線 {_esc(w['flat_pre'] if w['flat_pre'] is not None else '—')}営業日・急騰幅 {_pct(w['surge'], 0)}</li>"
                   for w in ck["hand"])
    P.append(f"""<div class="card"><h2>8. 検算</h2><ul>
<li>先読みなし: 乱数で選んだ {la['checked']} の銘柄×日（うち状態の日 {la['state_days']}）で、その日より後の日足を消して作り直しても 状態・波の後・急落済み・平行線の長さ が変わらない（不一致 {la['mismatches']}）</li>
<li>別の書き方: 関数を使わない書き方で数えた S高の第1波 {_int(nv['waves'])}件（検証の期間 {_int(nv['waves_valid'])}）・60営業日の再発率 {_pct(nv['re60'])}・状態の銘柄×日 {_int(nv['state_days'])}（検証の期間 {_int(nv['state_days_valid'])}）＝本体と {'一致' if nv['match'] else '不一致'}</li>
<li>S高の数え方: 母集団の行で UL {_int(uvt['ul'])}・値幅制限の表 {_int(uvt['table'])}・両方 {_int(uvt['both'])}・UL だけ {_int(uvt['ul_only'])}・表だけ {_int(uvt['table_only'])}。通常の上限を超えた高値で UL が立った日（値幅が拡大された日に、拡大後の上限に届いた）{_int(uvt['ul_over_normal'])}・表が S高とした日のうち高値が通常の上限を超えていた日 {_int(uvt.get('table_over_normal'))}。表と UL が違う行の理由:{_kinds_table(uvt['kinds'])}</li>
<li>手での確認 6855 日本電子材料: <ul>{hand}</ul></li>
<li>取得: 日足 {_int(out['fetch'].get('bars_files'))}日・銘柄一覧 {_int(out['fetch'].get('master_files'))}回・リクエスト {_int(out['fetch'].get('requests_total'))}回（確認 15回を除く）</li>
</ul></div>""")
    pop = out["population"]
    P.append(f"""<div class="card"><h2>定義と制約</h2><ul>
<li>定義は DEFS.md のまま（閾値を変えていない）。判定は <code>flat_pattern.py</code> の1か所。S高日は J-Quants の UL（その日の高値が制限値段に届いた）</li>
<li>母集団: 月初の銘柄一覧（{pop['masters']}回）の当時の区分で、グロース＋スタンダード相当（マザーズ→グロース、JASDAQ スタンダード・JASDAQ グロース・東証二部→スタンダード）・内国株の普通株。月の途中の上場は最初に載った一覧の区分（{_int(pop['forward'])}組）。
母集団に入った銘柄 {_int(pop['stocks'])}・そのうち 2026-12-11 より前に日足が終わった銘柄（上場廃止など）{_int(pop['ended'])}</li>
<li>日足は 2016-12-19（契約で取れる最初の日）〜2026-12-11。日足が90本に足りない銘柄は数えない（参考実装と同じ）。各銘柄の最初の60本の日は数えない</li>
<li>成績の日（買う日から20営業日）は検証の期間の終わり（2025-06-30）の後にかかることがある（シグナルの日で期間を分けた）</li>
<li>日足だけの判定（ザラ場の順序は分からない・同じ日は損切りとして数える）・スリッページは見ていない・材料（決算・提携など）は分けていない</li>
<li>時価総額の層は当時の MktCap（DEFS.md の概算は今の時価総額が要るので、上場廃止の銘柄では作れない）</li>
</ul><p class="sub">{_esc(meta['note'])}</p></div>""")
    doc = ("<!doctype html><html lang=\"ja\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
           "<title>S高後の平行線パターンの長期検証</title><style>" + _CSS + "</style></head><body><main>" + "\n".join(P) + "</main></body></html>\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)


def _jsonable(x):
    if isinstance(x, dict):
        return {str(k): _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        return None if x != x else round(float(x), 6)
    if isinstance(x, np.bool_):
        return bool(x)
    return x


def analyze_all(pop_csv: str, out_json: str, out_html: str) -> Dict[str, Any]:
    t_start = time.time()
    days = cached_days()
    if not days or days[-1] != END:
        raise SystemExit(f"日足のキャッシュが {END} まで無い（先に --fetch）")
    df, codes = load_bars(days)
    pinfo = attach_population(df, codes, days)
    P = prepare(df, stop_high="UL")
    print(f"パネル {len(df):,}行・銘柄 {len(codes):,}・{days[0]}〜{days[-1]}（{time.time() - t_start:.0f}秒）", flush=True)
    res_sh = run_def(P, "sh", variants=True)
    run_cache["sh"] = res_sh
    S_sh = summarize_def(res_sh, days, pinfo["sectors"], True)
    print(f"S高 集計（{time.time() - t_start:.0f}秒）", flush=True)
    naive = check_naive(P, days)
    allp = S_sh["all"]
    naive["pipeline"] = dict(waves=allp["waves"], waves_valid=S_sh["valid"]["waves"],
                             re60={r["N"]: r for r in allp["recurrence"]}[60]["rate"],
                             state_days=allp["groups"]["state"]["n"], state_days_valid=S_sh["valid"]["groups"]["state"]["n"])
    naive["match"] = naive_matches(naive, naive["pipeline"])
    checks = dict(naive=naive, lookahead=check_lookahead(df, P, days, codes), hand=check_hand(res_sh, codes, days))
    run_cache.clear()
    del res_sh
    checks["ul_vs_table"] = ul_vs_table(df, P, days)
    print(f"検算（{time.time() - t_start:.0f}秒）", flush=True)
    res_up = run_def(P, "up10", variants=False)
    S_up = summarize_def(res_up, days, pinfo["sectors"], False)
    del res_up
    J = judge(S_sh, S_up)
    print(f"急騰 集計・判定 {J['verdict']}（{time.time() - t_start:.0f}秒）", flush=True)
    popmask = df["pop"].to_numpy()
    last_d = df.groupby("ci")["d"].max()
    pop_ci = np.unique(df["ci"].to_numpy()[popmask])
    population = dict(masters=pinfo["masters"], forward=pinfo["n_forward"], stocks=int(len(pop_ci)),
                      ended=int((last_d.reindex(pop_ci) < len(days) - 1).sum()), rows=int(popmask.sum()))
    del df, P
    rep = reproduce(pop_csv)
    rep["cowork_check"] = compare_cowork(rep)
    print(f"再現（{time.time() - t_start:.0f}秒）", flush=True)
    flog = {}
    if os.path.exists(LOG_PATH):
        with open(LOG_PATH, encoding="utf-8") as f:
            flog = json.load(f)
    flog["requests_total"] = sum(r["requests"] for r in flog.get("runs", []))
    out = dict(meta=dict(headline=HEADLINE, generated=dt.date.today().isoformat(), defs="design/flat_pattern_20261217/DEFS.md（2026-12-17 固定）",
                         valid=[days[0], VALID_TO], ref=[REF_FROM, END], half_split=HALF_SPLIT,
                         note="分析補助のための一回限りの検証であり投資助言ではない。最終判断・発注は本人が行う。"),
               judge=J, sh=S_sh, up10=S_up, reproduce=rep, checks=checks, population=population,
               fetch={k: flog.get(k) for k in ("window_start", "first_day", "last_day", "n_days", "bars_files",
                                               "master_files", "requests_total", "empty", "failed", "runs")})
    out = _jsonable(out)
    os.makedirs(os.path.dirname(out_json), exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
        f.write("\n")
    write_html(out, out_html)
    print(f"完了 {time.time() - t_start:.0f}秒 → {out_json}・{out_html}", flush=True)
    return out


def main(argv: List[str]) -> int:
    if "--fetch" in argv:
        key = os.environ.get("JQUANTS_API_KEY", "").strip()
        if not key:
            print("環境変数 JQUANTS_API_KEY が未設定", file=sys.stderr)
            return 2
        fetch(JQuants(key))
        return 0
    pop_csv = os.path.join(os.path.dirname(HERE), "docs", "value_screen.csv")
    out_json = os.path.join(HERE, "docs", "data", "backtest_flat.json")
    out_html = os.path.join(HERE, "docs", "backtest_flat.html")
    for i, a in enumerate(argv):
        if a == "--out-json":
            out_json = argv[i + 1]
        elif a == "--out-html":
            out_html = argv[i + 1]
    analyze_all(pop_csv, out_json, out_html)
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
