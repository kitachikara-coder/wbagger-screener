#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
wbagger-screener : J-Quants API v2 ベースの「ストップ高後の押し目」スクリーニング
- 認証: APIキー方式（x-api-key ヘッダ。ダッシュボードで発行）
- 対象市場: 東証グロース＋スタンダード（criteria.yaml の markets で変更可）
- 母集団 = 直近20営業日内にストップ高(UL=1)があった銘柄（当日S高も含む）
- 層A（ふるい一覧）: S高日 / 高値からの日数・下落率 / 出来高枯れ比 / 売買代金 などの「事実」だけを並べる
- 層B（銘柄カード）: チャートで見えない情報（材料・需給・決算日・過去の類似局面）
- docs/data/latest.json と docs/index.html を生成
- 監視ページ docs/flat.html・docs/data/flat.json（S高・急騰の後に急落して横ばいの銘柄。表示のみ・2026-12-18）

**合成スコア・◎○△の総合判定は作らない。** 買うべきかを機械に決めさせず、
本人が「今この銘柄を自分なら買うか」を判断するための材料を並べるのが目的。

J-Quants v2 列名(実測): bars/daily(C,O,H,L,UL,LL,Vo,Va,MktCap,AdjO,AdjH,AdjL,AdjC,AdjVo) /
  master(CoName,MktNm,S33,S33Nm,S17,S17Nm) /
  fins/summary(CurPerType,DiscDate,Sales,OP,NP,Eq,EqAR,CFO,FOP,ShOutFY,TrShFY) /
  markets/margin-interest(PubDate,Date,Code,IssType,LongVol,ShrtVol,LongStdVol,ShrtStdVol,LongNegVol,ShrtNegVol。
    2026-09-28 から日次の行。Date は申込日、PubDate は翌営業日)
投資助言ではない。最終判断は自己責任。
"""

import os
import re
import sys
import json
import time
import unicodedata
import datetime as dt
from html import escape as html_escape
from typing import Any, Dict, List, Optional, Tuple

import requests

import flat_monitor          # 平行線の表示（カード ⑤ の「今回のS高の前」・監視ページ）。判定は flat_pattern.py だけ

try:
    import yaml
except ImportError:
    yaml = None

API_BASE = "https://api.jquants.com/v2"
JST = dt.timezone(dt.timedelta(hours=9))
CHART_POINTS = 120  # チャート表示日数

HERE = os.path.dirname(os.path.abspath(__file__))
MANUAL_DIR = os.path.join(HERE, "manual")       # 手入力 manual/{code}.yaml
DOCS_DIR = os.path.join(HERE, "docs")
NA = "—"                 # 算出不能・取得不可（U+2014）。手入力待ちの「未」とは区別する
MATERIAL_UNSET = "未"    # 材料分類の未入力

# 材料分類（手入力の選択肢。表示順もこの順）
MATERIAL_CLASSES = ["上方修正", "大型契約・提携", "テーマ連想", "仕手・材料不明"]

# S高種別。UL=1 は「上限に触れた」フラグなので、引け張り付きとは限らない
SH_STICK = "張り付き"     # S高日の終値 = 当日高値
SH_TOUCH = "一時"         # 上限に触れたが引けで戻された
SH_KINDS = [SH_STICK, SH_TOUCH]

# 論理APIコール数（jq.get 1回=1。内部ページングは含まない。実測用）
REQ = {"n": 0}

DEFAULT_CRITERIA = {
    "markets": ["グロース", "スタンダード"],
    "market_cap_oku_min": 10,
    "market_cap_oku_max": 300,
    "change_pct_min": 5.0,
    "volume_spike_min": 3.0,
    "op_margin_min": 0.13,
    "equity_ratio_min": 40.0,
    "roe_min": 8.0,
    "ma_avg_window": 20,
    "taboo_equity_ratio_max": 30.0,
    "margin_long_k_max": 1000,
    # --- ストップ高押し目版で追加（既存キーは後方互換のため削除しない） ---
    "sh_window": 20,              # S高日を探す直近営業日数（追加API = この日数ぶん）
    "earnings_skip_bdays": 5,     # 「決算跨ぎ除外」フィルタの既定日数（フィルタ自体は既定OFF）
    # B群ゲート: backtest_dip.py が「+5%到達率・平均損益とも無選別ベンチ超え」を
    # 満たすまで true にしないこと（docs/handover/Code依頼_..._20260912.md V0節）
    "dip_default_filter": False,
    "dip_dd_band": [-20.0, -10.0],  # 上記が true のときだけ使う下落率レンジ(%)
    "dip_dry_max": 30.0,            # 上記が true のときだけ使う出来高枯れ比 上限(%)
}


def load_criteria() -> Dict[str, Any]:
    path = os.path.join(os.path.dirname(__file__), "criteria.yaml")
    crit = dict(DEFAULT_CRITERIA)
    if yaml and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                crit.update(yaml.safe_load(f) or {})
        except Exception as e:
            print(f"[warn] criteria.yaml 読み込み失敗: {e}")
    # 後方互換: market_name 単体指定にも対応
    if "market_name" in crit and "markets" not in crit:
        crit["markets"] = [crit["market_name"]]
    if isinstance(crit.get("markets"), str):
        crit["markets"] = [crit["markets"]]
    return crit


# ----------------------------------------------------------------------
# J-Quants v2 クライアント（APIキー方式）
# ----------------------------------------------------------------------
class JQuants:
    def __init__(self, api_key: str, min_interval: float = 1.05):
        self.session = requests.Session()
        self.api_key = api_key
        self.min_interval = min_interval
        self._last = 0.0

    def _throttle(self):
        gap = time.time() - self._last
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last = time.time()

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        params = dict(params or {})
        headers = {"x-api-key": self.api_key}
        out: List[Dict[str, Any]] = []
        for _ in range(200):
            self._throttle()
            for attempt in range(4):
                resp = self.session.get(f"{API_BASE}{path}", params=params,
                                        headers=headers, timeout=60)
                if resp.status_code == 200:
                    break
                if resp.status_code in (429, 500, 502, 503):
                    time.sleep(2 * (attempt + 1))
                    continue
                resp.raise_for_status()
            else:
                resp.raise_for_status()
            body = resp.json()
            out.extend(body.get("data", []) or [])
            pk = body.get("pagination_key")
            if not pk:
                break
            params["pagination_key"] = pk
        return out


# ----------------------------------------------------------------------
# 指標
# ----------------------------------------------------------------------
def fnum(x: Any) -> Optional[float]:
    if x is None or x == "":
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def sma(values: List[float], n: int) -> Optional[float]:
    if len(values) < n:
        return None
    return sum(values[-n:]) / n


def sma_series(values: List[float], n: int) -> List[Optional[float]]:
    res: List[Optional[float]] = [None] * len(values)
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            res[i] = s / n
    return res


def ema_series(values: List[float], n: int) -> List[Optional[float]]:
    res: List[Optional[float]] = [None] * len(values)
    if len(values) < n:
        return res
    k = 2 / (n + 1)
    e = sum(values[:n]) / n
    res[n - 1] = e
    for i in range(n, len(values)):
        e = values[i] * k + e * (1 - k)
        res[i] = e
    return res


def macd_series(closes: List[float]):
    e12, e26 = ema_series(closes, 12), ema_series(closes, 26)
    macd = [(a - b) if (a is not None and b is not None) else None
            for a, b in zip(e12, e26)]
    sig: List[Optional[float]] = [None] * len(macd)
    s = next((i for i, m in enumerate(macd) if m is not None), None)
    if s is not None:
        es = ema_series([m for m in macd[s:]], 9)
        for i, v in enumerate(es):
            sig[s + i] = v
    hist = [(m - g) if (m is not None and g is not None) else None
            for m, g in zip(macd, sig)]
    return macd, sig, hist


def rci_series(closes: List[float], n: int) -> List[Optional[float]]:
    res: List[Optional[float]] = [None] * len(closes)
    denom = n * (n * n - 1)
    for i in range(n - 1, len(closes)):
        w = closes[i - n + 1:i + 1]               # 古い→新しい
        order = sorted(range(n), key=lambda k: w[k], reverse=True)
        price_rank = [0] * n
        for pos, idx in enumerate(order):
            price_rank[idx] = pos + 1               # 高い=1
        sumd2 = 0.0
        for j in range(n):
            date_rank = n - j                       # 新しい=1
            d = date_rank - price_rank[j]
            sumd2 += d * d
        res[i] = round((1 - 6 * sumd2 / denom) * 100, 1)
    return res


def disp_code(code: str) -> str:
    if len(code) == 5 and code.endswith("0"):
        return code[:4]
    return code


def r2(v, nd=1):
    return None if v is None else round(v, nd)


# ----------------------------------------------------------------------
# データ取得
# ----------------------------------------------------------------------
def api(jq: JQuants, path: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """jq.get の薄いラッパ。論理リクエスト数を数えるだけ（JQuants本体は凍結）。"""
    REQ["n"] += 1
    return jq.get(path, params)


def bars_by_date(jq: JQuants, date_str: str,
                 cache: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> List[Dict[str, Any]]:
    """日付一括の日足。cache を渡すと同一日の再取得をしない（target/prev の重複取得を防ぐ）。"""
    if cache is not None and date_str in cache:
        return cache[date_str]
    rows = api(jq, "/equities/bars/daily", {"date": date_str})
    if cache is not None:
        cache[date_str] = rows
    return rows


def latest_trading_date(jq: JQuants, max_back: int = 8, cache=None) -> Optional[str]:
    # 当日(夕方の更新後)から遡って、最新の取引日を探す
    today = dt.datetime.now(JST).date()
    for i in range(0, max_back + 2):
        ds = (today - dt.timedelta(days=i)).strftime("%Y-%m-%d")
        if bars_by_date(jq, ds, cache):
            return ds
    return None


def prev_trading_date(jq: JQuants, base: str, cache=None) -> Optional[str]:
    b = dt.datetime.strptime(base, "%Y-%m-%d").date()
    for i in range(1, 9):
        ds = (b - dt.timedelta(days=i)).strftime("%Y-%m-%d")
        if bars_by_date(jq, ds, cache):
            return ds
    return None


def normalize_sector(name: Any) -> str:
    """33業種名の正規化。master の S33Nm は半角中黒（例「情報･通信業」）で返ることがある。"""
    if not name:
        return ""
    return unicodedata.normalize("NFKC", str(name)).strip().replace("･", "・")


def market_universe(jq: JQuants, target: str, markets: List[str],
                    prodcat: Optional[Dict[str, str]] = None):
    """(対象市場のコード集合, 全銘柄の社名, 対象市場の市場名, 全銘柄の33業種名) を返す。

    社名・業種は市場を問わず全銘柄ぶん持つ（層Bのセクター連動が全市場を母数にするため）。
    prodcat に辞書を渡すと、全銘柄の商品区分（ProdCat・011＝内国株）を入れて返す（監視ページの母集団・追加API 0）。
    """
    info = api(jq, "/equities/master", {"date": target})
    if not info:
        info = api(jq, "/equities/master")
    codes, names, mkt, sec = set(), {}, {}, {}
    for r in info:
        names[r["Code"]] = r.get("CoName", "")
        sec[r["Code"]] = normalize_sector(r.get("S33Nm"))
        if prodcat is not None:
            prodcat[r["Code"]] = str(r.get("ProdCat") or "")
        mn = str(r.get("MktNm", ""))
        if any(m in mn for m in markets):
            codes.add(r["Code"])
            mkt[r["Code"]] = mn
    print(f"[ok] 対象市場 {markets} 銘柄数: {len(codes)} / master総数: {len(names)}")
    return codes, names, mkt, sec


def recent_stop_high(jq: JQuants, uni_codes: set, target: str, window: int = 20,
                     cache=None) -> Dict[str, Dict[str, Any]]:
    """直近 window 営業日（target を含む）に UL=1 があった銘柄を集める。

    戻り値 {code: {"sh_date","sh_vol","sh_close","sh_kind"}}。新しい日から遡るので、
    同一銘柄が複数回S高していれば **最新のS高日** が採用される。
    追加APIは「実際に走査した営業日数 − キャッシュ済みの日数」。
    """
    found: Dict[str, Dict[str, Any]] = {}
    base = dt.datetime.strptime(target, "%Y-%m-%d").date()
    scanned: List[str] = []
    # 土日は問い合わせない。祝日連休で空振りしても走査が止まらないよう暦日に余裕を持たせる
    budget = window * 2 + 12
    i = 0
    while len(scanned) < window and i < budget:
        d = base - dt.timedelta(days=i)
        i += 1
        if d.weekday() >= 5:          # 5=土, 6=日
            continue
        ds = d.strftime("%Y-%m-%d")
        rows = bars_by_date(jq, ds, cache)
        if not rows:                  # 祝日・未配信
            continue
        scanned.append(ds)
        for r in rows:
            code = r.get("Code")
            if not code or code in found:
                continue
            if uni_codes and code not in uni_codes:
                continue
            if str(r.get("UL")) != "1":
                continue
            found[code] = {"sh_date": ds,
                           "sh_vol": fnum(r.get("AdjVo")),
                           "sh_close": fnum(r.get("AdjC")),
                           # 生値の H/C で判定する（UL が生値ベースのフラグのため）
                           "sh_kind": stop_high_kind(r.get("H"), r.get("C"))}
    print(f"[ok] S高探索: 直近{len(scanned)}営業日({scanned[-1] if scanned else '—'}〜{target}) "
          f"→ {len(found)}銘柄")
    if len(scanned) < window:
        print(f"  [warn] 走査できた営業日が {len(scanned)}/{window} 日にとどまった（暦日上限）")
    return found


def stop_high_kind(high: Any, close: Any, eps: float = 1e-9) -> Optional[str]:
    """S高日のバーを「張り付き／一時」に分ける。**調整前の生値 H・C を渡すこと。**

    `UL` は生値ベースのフラグなので、調整後(Adj*)の系列と混ぜない。
    - 張り付き: 終値が当日高値と同値（`C >= H - eps`）＝引けまで上限で買われ続けた
    - 一時    : `C < H`＝上限に触れたが引けで戻された
    - `H` か `C` が欠損なら **None**（画面は「—」）。「一時」に倒さない

    浮動小数の等値比較を避けるため eps を引く。
    「高値の99.5%以上なら張り付き」のようなしきい値は**入れない**（検証していない）。
    どちらが有利かは未検証なので、この値は表示のみで並び順・配点には使わない。
    """
    h, c = fnum(high), fnum(close)
    if h is None or c is None:
        return None
    return SH_STICK if c >= h - eps else SH_TOUCH


def dip_metrics(dates: List[str], highs: List[Optional[float]], closes: List[Optional[float]],
                vols: List[Optional[float]], sh_date: str) -> Dict[str, Any]:
    """S高日を起点にした押し目の熟成度。日足は昇順、最終要素が当日。

    - 高値からの日数 : S高日以降の最高値を **最後に** 付けた日から当日までの営業日数（添字差）
    - 高値からの下落率: 当日終値 ÷ 期間最高値 − 1（%）
    - 出来高枯れ比   : 当日出来高 ÷ S高日出来高（%）／ 直近5日平均 ÷ S高日（%）
    S高日当日は 日数0・下落率0(終値=高値のとき)・枯れ比100% になる。
    算出できない項目は None（0% と誤表示しないこと）。
    """
    out = {"sh_idx": None, "peak": None, "peak_date": None,
           "days_from_peak": None, "dd_pct": None, "dry_pct": None, "dry5_pct": None}
    if not dates or sh_date not in dates:
        return out
    s = len(dates) - 1 - dates[::-1].index(sh_date)   # 同一日が重複しても最後を採る
    t = len(dates) - 1
    if s > t:
        return out
    out["sh_idx"] = s

    peak, peak_idx = None, None
    for i in range(s, t + 1):
        h = highs[i] if i < len(highs) else None
        if h is None:
            continue
        if peak is None or h >= peak:     # 同値なら新しい方（=最後に高値を付けた日）
            peak, peak_idx = h, i
    if peak is not None and peak > 0:
        out["peak"], out["peak_date"] = peak, dates[peak_idx]
        out["days_from_peak"] = t - peak_idx
        c = closes[t] if t < len(closes) else None
        if c is not None:
            out["dd_pct"] = (c / peak - 1) * 100

    shv = vols[s] if s < len(vols) else None
    if shv:                                # 0 / None はゼロ除算を避けて None
        cv = vols[t] if t < len(vols) else None
        if cv is not None:
            out["dry_pct"] = cv / shv * 100
        last5 = [v for v in vols[max(0, t - 4):t + 1] if v is not None]
        if last5:
            out["dry5_pct"] = (sum(last5) / len(last5)) / shv * 100
    return out


def turnover_oku20(closes: List[Optional[float]], vols: List[Optional[float]],
                   window: int = 20) -> Optional[float]:
    """20日平均売買代金(億円)。定義は本体 kabu-monitor と同じ mean(AdjC × AdjVo, 20日)。
       当日を含む直近20本。20本に満たなければ None。"""
    n = min(len(closes), len(vols))
    if n < window:
        return None
    vals = []
    for i in range(n - window, n):
        c, v = closes[i], vols[i]
        if c is None or v is None:
            return None
        vals.append(c * v)
    return sum(vals) / window / 1e8


def bdays_between(d0: dt.date, d1: dt.date) -> Optional[int]:
    """d0 の翌営業日を1日目とした d1 までの営業日数。**土日のみ考慮・祝日未対応**（多めに出る）。
       d1 == d0 は 0、過去日は None。"""
    if not isinstance(d0, dt.date) or not isinstance(d1, dt.date) or d1 < d0:
        return None
    n, d = 0, d0
    while d < d1:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def _norm_date(v: Any) -> Optional[dt.date]:
    """YAML値・API値を date に正規化（date/datetime/'YYYY-MM-DD' のどれでも受ける）。"""
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v).strip())
    except (ValueError, TypeError):
        return None


def load_manual(code: str, base_dir: Optional[str] = None) -> Dict[str, Any]:
    """manual/{4桁コード}.yaml を読む。無ければ/読めなければ {}（画面は「未」「—」で埋まる）。
       earnings_date は date に正規化して返す。"""
    path = os.path.join(base_dir or MANUAL_DIR, "%s.yaml" % disp_code(str(code).strip()))
    if yaml is None or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            m = yaml.safe_load(f) or {}
    except Exception as e:
        print(f"  [warn] {path} 読込失敗({e})。手入力は無視します")
        return {}
    if not isinstance(m, dict):
        print(f"  [warn] {path} の最上位が辞書ではありません。手入力は無視します")
        return {}
    if "earnings_date" in m:
        m["earnings_date"] = _norm_date(m["earnings_date"])
    return m


def pick_next_earnings(rows: List[Dict[str, Any]], today: dt.date) -> Dict[str, str]:
    """earnings-calendar の行から {Code: 'YYYY-MM-DD'}。同一コードが複数あれば
    **最も近い未来（today 以降）** を採る。未来の予定が1件も無いコードは載せない。"""
    cal: Dict[str, str] = {}
    for r in rows or []:
        d, c = _norm_date(r.get("Date")), str(r.get("Code") or "").strip()
        if not d or not c or d < today:
            continue
        iso = d.isoformat()
        if c not in cal or iso < cal[c]:
            cal[c] = iso
    return cal


def earnings_map(jq: JQuants, today: Optional[dt.date] = None) -> Dict[str, str]:
    """決算発表予定 {5桁Code: 'YYYY-MM-DD'}。API 1回。

    ⚠ 実測(2026-09-12): /equities/earnings-calendar は date/from/to/code を**全て無視**し、
    翌営業日発表分だけを返す限定フィード。よって「収録が無い＝発表予定なし」ではない。
    層Aの「決算日まで」は手入力 manual/{code}.yaml の earnings_date が主で、本APIは補助。
    """
    today = today or dt.datetime.now(JST).date()
    try:
        rows = api(jq, "/equities/earnings-calendar", {})
    except Exception as e:
        print(f"[warn] earnings-calendar 取得失敗: {e}")
        return {}
    cal = pick_next_earnings(rows, today)
    print(f"[ok] 決算発表予定(翌営業日分のみの限定フィード): 受信{len(rows or [])}件 → 未来{len(cal)}件")
    return cal


def earn_info(manual: Dict[str, Any], code: str, ecal: Optional[Dict[str, str]],
              today: dt.date) -> Tuple[Optional[str], Optional[str], Optional[int]]:
    """決算発表日 (日付, 出所, 営業日数)。手入力を優先し、無ければ earnings-calendar（翌営業日分のみの限定フィード）。
    一覧のカードと監視ページが同じ規則で出す。"""
    m_ed = _norm_date(manual.get("earnings_date"))
    if m_ed is not None:
        edate = m_ed.isoformat()
        src = "確定" if manual.get("earnings_date_confirmed") else "推定"
    elif (ecal or {}).get(code):
        # 契約 P2:「YAML優先 → なければ earnings-calendar（"推定" と明示）」
        edate, src = ecal[code], "推定(API)"
    else:
        edate, src = None, None
    return edate, src, days_to_earnings(edate, today)


def days_to_earnings(edate: Any, today: dt.date) -> Optional[int]:
    """決算発表日までの営業日数。予定日なし／過去日は None（=不明）。当日は 0。"""
    d = _norm_date(edate)
    if d is None:
        return None
    return bdays_between(today, d)


# ----------------------------------------------------------------------
# 層B（銘柄カード）— チャートで見えない情報
# ----------------------------------------------------------------------
def _margin_by_date(rows: Optional[List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    """Date（申込日）→ 行。同一 Date に IssType 違いの行が来た場合は最後の1行を採る。
    日付として読めない行は捨てる（週に割り振れないため）。"""
    by_date: Dict[str, Dict[str, Any]] = {}
    for r in rows or []:
        d = str(r.get("Date") or "").strip()
        try:
            dt.date.fromisoformat(d)
        except ValueError:
            continue
        by_date[d] = r
    return by_date


def _week_monday(d: str) -> dt.date:
    """月曜始まりの週の月曜。"""
    x = dt.date.fromisoformat(d)
    return x - dt.timedelta(days=x.weekday())


def _margin_row(d: str, r: Dict[str, Any]) -> Dict[str, Any]:
    lv, sv = fnum(r.get("LongVol")), fnum(r.get("ShrtVol"))
    neg = fnum(r.get("LongNegVol"))
    return {"date": d, "long": lv, "short": sv,
            "ratio": (lv / sv) if (lv is not None and sv) else None,
            "std_ratio": ((fnum(r.get("LongStdVol")) / fnum(r.get("ShrtStdVol")))
                          if (fnum(r.get("LongStdVol")) is not None
                              and fnum(r.get("ShrtStdVol"))) else None),
            "neg_pct": (neg / lv * 100) if (neg is not None and lv) else None,
            "d_long": None, "d_ratio": None}


def parse_margin(rows: List[Dict[str, Any]], weeks: int = 3,
                 target: Optional[str] = None) -> List[Dict[str, Any]]:
    """信用取引残高の「週末の行」の直近 weeks 週。

    J-Quants は 2026-09-28 から日次の行（Date＝申込日・翌営業日に公表）を返す。それより前は週1行（金曜）。
    どちらでも同じ規則で、月曜始まりの週ごとに**その週の最後の行**を週末の行とする
    （金曜が休場ならその前の営業日。休場日の表は使わない）。
    **基準日（target）と同じ週の行は、日付が金曜のときだけ週末の行とみなす**（週の途中の値を「週末」と呼ばない）。
    基準日より後の週の行（fetch_margin は to=基準日 で取るので来ない）も金曜だけ。
    target が無い・読めないときは、取得できたいちばん新しい行の日付を基準日の代わりに使う。
    最新の行は margin_latest() が別に返す。

    前週比は1つ前の週（週の月曜どうしの差がちょうど7日）の週末の行との差。週が抜けていれば None
    （黙って2週分を前週比にしない）。表の外の週も比べる相手に使う（表の先頭の行にも前週比が出る）。
    信用倍率 = LongVol ÷ ShrtVol。**日証金の貸借倍率とは別物**（あちらは非配信）。
    ShrtVol が 0 / 欠損の週は倍率だけ None にして、週そのものは残す
    （「売残ゼロ」は消してよい情報ではないため）。
    株数は株式分割・併合があっても遡って調整されない（J-Quants の仕様）。
    """
    by_date = _margin_by_date(rows)
    if not by_date:
        return []
    try:
        cur_week = _week_monday(str(target))
    except ValueError:
        cur_week = _week_monday(max(by_date))
    ends: List[str] = []                      # 週ごとの最後の行の日付（古い順）
    for d in sorted(by_date):
        if ends and _week_monday(ends[-1]) == _week_monday(d):
            ends[-1] = d
        else:
            ends.append(d)
    # 基準日の週（とそれより後の週）は、最後の行が金曜のときだけ週末とみなす
    ends = [d for d in ends
            if _week_monday(d) < cur_week or dt.date.fromisoformat(d).weekday() == 4]
    out = [_margin_row(d, by_date[d]) for d in ends]
    for i in range(1, len(out)):
        prev_w, cur = out[i - 1], out[i]
        if (_week_monday(cur["date"]) - _week_monday(prev_w["date"])).days != 7:
            continue
        if cur["long"] is not None and prev_w["long"] is not None:
            cur["d_long"] = cur["long"] - prev_w["long"]
        if cur["ratio"] is not None and prev_w["ratio"] is not None:
            cur["d_ratio"] = cur["ratio"] - prev_w["ratio"]
    return out[-max(1, weeks):]


def margin_latest(rows: List[Dict[str, Any]],
                  weeks_rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """取得できたいちばん新しい行。表（parse_margin の週末の行）の最後と同じ日なら None（出さない）。

    d_long は先週末比＝最新の行の買い残 − 表の最後の週末の買い残。表の最後の行が最新の行の
    1つ前の週（週の月曜どうしの差がちょうど7日）の週末でなければ None（週が抜けていれば
    前週比を出さないのと同じ考え方。黙って2週以上前との差を「先週末比」と呼ばない）。
    どちらかの買い残が欠損でも None。
    pub は公表日（PubDate。2026-09-25 申込分より前は null → None）。
    """
    by_date = _margin_by_date(rows)
    if not by_date:
        return None
    d = max(by_date)
    if weeks_rows and weeks_rows[-1]["date"] == d:
        return None
    r = by_date[d]
    row = _margin_row(d, r)
    last = weeks_rows[-1] if weeks_rows else None
    base = (last["long"] if (last is not None and
                             (_week_monday(d) - _week_monday(last["date"])).days == 7) else None)
    return {"date": d, "pub": (str(r.get("PubDate") or "").strip() or None),
            "long": row["long"], "short": row["short"], "ratio": row["ratio"],
            "d_long": (row["long"] - base) if (row["long"] is not None and base is not None) else None}


def fetch_margin(jq: JQuants, code: str, target: Optional[str] = None,
                 weeks: int = 3) -> Tuple[List[Dict[str, Any]], str, Optional[Dict[str, Any]]]:
    """(週末の行の直近weeks週, 取得できなかった理由, 最新の行) を返す。取得できたら理由は空文字。

    最新の行（margin_latest）は表の最後と同じ日なら None。週末の行がまだ無くても最新の行があれば
    理由は空文字（2026-12-02 から。照会のパス・code/from/to・1銘柄1回は変えていない）。

    403/401 は「プラン外」、それ以外の HTTP エラーと通信断は「取得失敗」、
    200 でも中身が空なら「データ無し」と、**理由を区別して**返す
    （画面で「—」の意味が分かるようにするため）。
    """
    params: Dict[str, Any] = {"code": code}
    if target:
        try:
            frm = (dt.datetime.strptime(target, "%Y-%m-%d").date()
                   - dt.timedelta(days=30 * (weeks + 2))).strftime("%Y-%m-%d")
            params.update({"from": frm, "to": target})
        except ValueError:
            return [], "取得失敗(基準日の書式が不正)", None
    try:
        rows = api(jq, "/markets/margin-interest", params)
    except requests.HTTPError as e:
        st = getattr(getattr(e, "response", None), "status_code", None)
        if st in (401, 403):
            return [], "プラン外（Standard以上が必要）", None
        return [], f"取得失敗(HTTP {st})", None
    except Exception as e:
        return [], f"取得失敗({type(e).__name__})", None
    if not rows:
        return [], "データ無し", None
    parsed = parse_margin(rows, weeks, target)
    latest = margin_latest(rows, parsed)
    return (parsed, "" if (parsed or latest) else "データ無し", latest)


def volume_profile(dates: List[str], vols: List[Optional[float]],
                   sh_idx: Optional[int], n: int = 10) -> List[Dict[str, Any]]:
    """S高日=100 とした直近 n 営業日の出来高。S高日が窓の外でも基準は S高日のまま。"""
    if sh_idx is None or not dates:
        return []
    base = vols[sh_idx] if sh_idx < len(vols) else None
    out = []
    for i in range(max(0, len(dates) - n), len(dates)):
        v = vols[i] if i < len(vols) else None
        out.append({"d": dates[i][5:].replace("-", "/"),
                    "pct": (v / base * 100) if (base and v is not None) else None,
                    "sh": i == sh_idx})
    return out


def dip_volume_split(closes: List[Optional[float]], vols: List[Optional[float]],
                     sh_idx: Optional[int]) -> Dict[str, Any]:
    """S高日の翌日以降を、前日比マイナスの日とプラスの日に分けた平均出来高。

    「下げる日ほど商いが細っているか」を数字で見るための素材。解釈は載せない。
    """
    out = {"down_avg": None, "up_avg": None, "down_n": 0, "up_n": 0}
    if sh_idx is None:
        return out
    down, up = [], []
    for i in range(max(1, sh_idx + 1), min(len(closes), len(vols))):
        c, p, v = closes[i], closes[i - 1], vols[i]
        if c is None or p is None or v is None:
            continue
        if c > p:
            up.append(v)
        elif c < p:
            down.append(v)
        # 前日比ちょうど0の日は「下落日」でも「反発日」でもないので数えない
    if down:
        out["down_avg"], out["down_n"] = sum(down) / len(down), len(down)
    if up:
        out["up_avg"], out["up_n"] = sum(up) / len(up), len(up)
    return out


def position_summary(closes: List[Optional[float]], dd_pct: Optional[float]) -> str:
    """「5MA下・25MA上・75MA上・高値-14.2%」の1行。チャートで見える内容の要約なので短く。"""
    vals = [c for c in closes if c is not None]
    if not vals:
        return NA
    price, parts = vals[-1], []
    for n in (5, 25, 75):
        m = sma(vals, n)
        parts.append(f"{n}MA{'上' if price > m else '下'}" if m is not None else f"{n}MA{NA}")
    parts.append(f"高値{dd_pct:+.1f}%" if dd_pct is not None else f"高値{NA}")
    return "・".join(parts)


def sector_comove(code: str, sec: Dict[str, str], chg_all: Dict[str, float],
                  thr: float = 3.0) -> Dict[str, Any]:
    """同一33業種のうち、当日 前日比 ≥ thr% だった銘柄数（母数つき）。追加API 0。

    母数は全市場（グロース＋スタンダードに限らない）。業種の広がりを見るため。
    """
    name = sec.get(code, "")
    out = {"name": name, "hot": None, "total": None, "thr": thr}
    if not name:
        return out
    # 自分自身は分子にも母数にも入れない（S高銘柄は必ず上昇側なので、入れると必ず1本水増しされる）
    peers = [c for c, sname in sec.items()
             if sname == name and c in chg_all and c != code]
    if not peers:
        return out
    out["total"] = len(peers)
    out["hot"] = sum(1 for c in peers if chg_all[c] >= thr)
    return out


def past_sh_episodes(dates: List[str], highs: List[Optional[float]],
                     closes: List[Optional[float]], uls: List[bool],
                     gap: int = 20, fwd: int = 5, limit: int = 6) -> List[Dict[str, Any]]:
    """同一銘柄の過去のS高エピソード（S高日 → 最大押し → 最大押しから fwd 営業日後の騰落）。

    **参考表示のみ。予測には使わない。**

    - 最大押しは **その時点までの最高値からの下押し** を走査して最悪値を採る。
      単に「期間の最安値 ÷ 期間の最高値」にすると、安値が高値より**前**にある場合に
      起きていない下落を作ってしまう
    - その後の騰落は **最大押しをつけた日を起点**に fwd 営業日後の終値で測る
      （「押したあと戻ったか」を見たいので、S高日起点ではない）
    - 連続したS高は **エピソード開始から gap 本以内**なら同じエピソードとして扱う
      （直前のS高からの間隔で数えると、gap 未満の間隔が続く銘柄が永久に1エピソードになる）
    - 直近 gap 本に入るエピソード（＝進行中の分）はまだ結果が出ていないので出さない
    """
    n = min(len(dates), len(highs), len(closes), len(uls))
    eps: List[Dict[str, Any]] = []
    start = None
    for i in range(n):
        if not uls[i]:
            continue
        if start is not None and i - start < gap:
            continue                     # 同一エピソード内の連続S高（start は更新しない）
        start = i
        if i >= n - gap:                 # 進行中のエピソードは結果が確定していない
            continue
        peak, dd, dd_idx = None, None, None
        for k in range(i, min(n, i + gap + 1)):
            h = highs[k]
            if h is not None and (peak is None or h > peak):
                peak = h
            c = closes[k]
            if peak and c is not None:
                cur = (c / peak - 1) * 100
                if dd is None or cur < dd:
                    dd, dd_idx = cur, k
        r = None
        if dd_idx is not None:
            c0 = closes[dd_idx]
            j = dd_idx + fwd
            cf = closes[j] if j < n else None
            if c0 and cf:
                r = (cf / c0 - 1) * 100
        eps.append({"d": dates[i], "dd": dd,
                    "dd_date": dates[dd_idx] if dd_idx is not None else None, "r5": r})
    return eps[-limit:]


# ----------------------------------------------------------------------
# 画面の表示だけに使う値（白カード型・2026-12-02）。latest.json には出さない
# ----------------------------------------------------------------------
SPARK_BEFORE = 5      # 一覧のミニチャートの始点 = S高日の何本前から
LIQ_OKU_DEFAULT = 1.0  # トグル「代金1億円以上」の決め打ち（「数値で絞る」に入れた値が優先）
# DATA[*].chart の1本ぶんの並び（build_series の出力キー。凍結関数の出力をこの順で配列に詰める）
CHART_KEYS = ["d", "o", "h", "l", "c", "ma5", "ma25", "ma75",
              "macd", "sig", "hist", "rci9", "rci26"]
_TABOO_EQ = re.compile(r"^自己資本比率(-?[\d.]+)%")
_TABOO_CF = re.compile(r"^営業CF(\d+)期連続マイナス$")


def _last_index(dates: List[str], day: Optional[str]) -> Optional[int]:
    """dates の中で day が最後に出てくる添字（dip_metrics と同じ規則）。無ければ None。"""
    if not day or not dates or day not in dates:
        return None
    return len(dates) - 1 - dates[::-1].index(day)


def since_bars(dates: List[str], sh_date: Optional[str]) -> Optional[int]:
    """S高日のバーから当日（日足の最後のバー）までの本数。当日S高は 0。

    S高日は **日付（YYYY-MM-DD）で引く**（試作は MM/DD のラベル一致だった）。
    数えるのは日足の本数＝実際に取引があった日なので、祝日・休場日は数に入らない
    （`bdays_between` は土日だけを除くので祝日をまたぐと多めに出るが、こちらはずれない）。
    S高日が日足に無ければ None（画面は「—」）。
    """
    i = _last_index(dates, sh_date)
    return None if i is None else len(dates) - 1 - i


def spark_points(dates: List[str], closes: List[Optional[float]], sh_date: Optional[str],
                 before: int = SPARK_BEFORE):
    """一覧のミニチャート: S高日の before 本前〜当日の調整後終値と、その中の S高日の位置。

    S高日が日足に無い・点が2本未満・欠損を含むなら (None, None)（画面は「—」）。
    """
    i = _last_index(dates, sh_date)
    if i is None:
        return None, None
    start = max(0, i - before)
    pts = closes[start:]
    if len(pts) < 2 or any(c is None for c in pts):
        return None, None
    return [round(c, 1) for c in pts], i - start


def chart_sh_index(n_bars: int, sh_idx: Optional[int], npoints: int = CHART_POINTS) -> Optional[int]:
    """日足チャート（build_series が直近 npoints 本に切る）の中での S高日の位置。窓の外なら None。"""
    if sh_idx is None or n_bars <= 0:
        return None
    k = sh_idx - max(0, n_bars - npoints)
    return k if 0 <= k < min(n_bars, npoints) else None


def display_name(name: Any) -> str:
    """画面に出す銘柄名。NFKC で全角の英数・記号を半角に寄せる（表示だけ。latest.json の name は変えない）。"""
    return unicodedata.normalize("NFKC", str(name or ""))


def taboo_badges(reason: Any) -> List[List[str]]:
    """タブーの理由（" / " 区切り）を一覧用の短い表示 [短い表示, 全文] に縮める。

    - 「自己資本比率20.0%≤30.0%」→「自己資本 20.0%」
    - 「営業CF3期連続マイナス」→「営業CF 3期赤字」
    - 形の分からない理由は全文のまま（縮めて意味を変えない）
    理由の文そのもの（taboo_reason）は変えない。全文は title とカードに出す。
    """
    out = []
    for part in str(reason or "").split(" / "):
        part = part.strip()
        if not part:
            continue
        m, c = _TABOO_EQ.match(part), _TABOO_CF.match(part)
        short = (f"自己資本 {m.group(1)}%" if m else
                 f"営業CF {c.group(1)}期赤字" if c else part)
        out.append([short, part])
    return out


def pack_chart(points: Any) -> List[List[Any]]:
    """build_series の出力（dict の並び）を CHART_KEYS の順の配列に詰める（HTML の肥大を抑える）。"""
    return [[p.get(k) for k in CHART_KEYS] for p in (points or [])]


# ----------------------------------------------------------------------
# P3: 判断ログ（買う / 見送り を自分で記録し、5営業日後の実績と突き合わせる）
# ----------------------------------------------------------------------
DECISIONS_REL = os.path.join("data", "decisions.json")
# 直近の読み込みで起きた不具合（画面に赤字で出す。Actions のログだけに出して黙らせない）
DEC_ERR = {"msg": ""}
DECISION_HOLD = 5          # 突合する営業日数
DECISION_MAX_FETCH = 30    # 当日の候補に居ないコードを追加取得する上限（超えた分は理由を出す）


def load_decisions(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """docs/data/decisions.json を読む。無い・空・壊れていても [] を返して止めない。

    1件ずつ検証し、date と code が読めない行だけを捨てる（1行の書き損じで全部を失わない）。
    """
    path = path or os.path.join(DOCS_DIR, DECISIONS_REL)
    DEC_ERR["msg"] = ""
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        DEC_ERR["msg"] = (f"decisions.json を読めませんでした（{e}）。"
                          f"貼った行のカンマ抜け・余分なカンマを確認すること。"
                          f"直るまで判断ログは全件表示されません")
        print(f"[warn] {path} が読めません({e})。判断ログは空として続行します")
        return []
    items = raw.get("decisions") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        DEC_ERR["msg"] = "decisions.json の decisions が配列ではありません"
        print(f"[warn] {path} の decisions が配列ではありません。判断ログは空として続行します")
        return []
    out, bad = [], 0
    for r in items:
        if not isinstance(r, dict):
            bad += 1
            continue
        d, c = _norm_date(r.get("date")), str(r.get("code") or "").strip()
        if d is None or not c:
            bad += 1
            continue
        out.append({"date": d.isoformat(), "code": disp_code(c),
                    "action": str(r.get("action") or "").strip() or "buy",
                    "reason": str(r.get("reason") or "").strip(),
                    "price": fnum(r.get("price"))})
    if bad:
        DEC_ERR["msg"] = f"判断ログの {bad}件は date か code が読めないため無視しました"
        print(f"[warn] 判断ログの {bad}件は date/code が読めないため無視しました")
    out.sort(key=lambda r: (r["date"], r["code"]))
    return out


def settle_decision(dec: Dict[str, Any], dates: List[str], closes: List[Optional[float]],
                    today: str, hold: int = DECISION_HOLD) -> Dict[str, Any]:
    """判断日の hold 営業日後の終値と price を比べる。日足は昇順・調整済みを渡すこと。

    - 判断日が休場なら「その日以降で最初の営業日」を起点にする
    - **判断日が系列の左端より前なら unknown**。系列の先頭で決済すると、1年前の判断を
      直近の値動きで「実績確定」にしてしまう
    - hold 営業日ぶんのバーがまだ無ければ「経過待ち」（残り日数つき）
    - price が無ければ起点日の終値を建値とみなす（見送りの記録で price を省けるように）
    """
    out = {"status": "unknown", "base_date": None, "entry": None,
           "exit_date": None, "exit": None, "pnl_pct": None, "left": None, "reason": ""}
    if not dates:
        out["reason"] = "日足なし"
        return out
    if dec["date"] < dates[0]:
        out["reason"] = f"判断日が日足の取得範囲より前（{dates[0]} 以降しか無い）"
        return out
    if today and dates[-1] < today:
        out["reason"] = f"日足が古い（最終 {dates[-1]}／基準日 {today}）"
        return out
    i = next((k for k, d in enumerate(dates) if d >= dec["date"]), None)
    if i is None:
        out["reason"] = "判断日が日足の範囲外"
        return out
    entry = dec.get("price")
    if entry is None:
        entry = closes[i] if i < len(closes) else None
    if entry is None or entry <= 0:
        out["reason"] = "建値が不明"
        return out
    out["base_date"], out["entry"] = dates[i], entry
    j = i + hold
    if j >= len(dates):
        # まだ hold 営業日ぶんのバーが無い（today より先の話）
        out["status"] = "pending"
        out["left"] = hold - (len(dates) - 1 - i)
        return out
    c = closes[j]
    if c is None:
        out["reason"] = "手仕舞い日の終値なし"
        return out
    out["status"] = "done"
    out["exit_date"], out["exit"] = dates[j], c
    out["pnl_pct"] = (c / entry - 1) * 100
    return out


def settle_decisions(jq: JQuants, decisions: List[Dict[str, Any]],
                     series_by_code: Dict[str, Tuple[List[str], List[Optional[float]]]],
                     target: str, max_fetch: int = DECISION_MAX_FETCH) -> List[Dict[str, Any]]:
    """判断ログに実績を付ける。当日の候補に無いコードだけ日足を追加取得する。

    追加取得は max_fetch 件まで。打ち切った分は結果に理由を残す（黙って落とさない）。
    """
    # 取得の優先順位は「その銘柄で最も新しい判断日」の降順。コード文字列順で切ると、
    # 記録が増えたとき新しい判断がいつまでも実績待ちのまま残る
    latest: Dict[str, str] = {}
    for d in decisions:
        if d["code"] not in series_by_code:
            latest[d["code"]] = max(latest.get(d["code"], ""), d["date"])
    need = sorted(latest, key=lambda c: (latest[c], c), reverse=True)
    fetched, skipped, failed = 0, [], {}
    frm = (dt.datetime.strptime(target, "%Y-%m-%d").date()
           - dt.timedelta(days=400)).strftime("%Y-%m-%d")
    for code in need:
        if fetched >= max_fetch:
            skipped.append(code)
            continue
        try:
            rows = api(jq, "/equities/bars/daily", {"code": code, "from": frm, "to": target})
        except Exception as e:
            failed[code] = f"日足の取得に失敗({type(e).__name__})"
            print(f"  [warn] 判断ログ {code} の日足取得に失敗: {e}")
            fetched += 1                 # 失敗も1回ぶん数える（毎日ここで詰まらないように）
            continue
        rows = [r for r in rows if fnum(r.get("AdjC")) is not None]
        rows.sort(key=lambda r: r.get("Date", ""))
        series_by_code[code] = ([r.get("Date", "") for r in rows],
                                [fnum(r.get("AdjC")) for r in rows])
        fetched += 1
    if skipped:
        print(f"[warn] 判断ログの {len(skipped)}件は追加取得の上限({max_fetch})を超えたため"
              f"実績を出せません: {', '.join(skipped)}")
    out = []
    for d in decisions:
        dates, closes = series_by_code.get(d["code"], ([], []))
        r = dict(d)
        blank = {"status": "unknown", "base_date": None, "entry": None, "exit_date": None,
                 "exit": None, "pnl_pct": None, "left": None}
        if d["code"] in skipped:
            r["outcome"] = dict(blank, reason=f"追加取得の上限({max_fetch})超過")
        elif d["code"] in failed:
            r["outcome"] = dict(blank, reason=failed[d["code"]])
        else:
            r["outcome"] = settle_decision(d, dates, closes, target)
            if isinstance(r["outcome"].get("pnl_pct"), float):
                r["outcome"]["pnl_pct"] = round(r["outcome"]["pnl_pct"], 2)
        out.append(r)
    if decisions:
        done = sum(1 for r in out if r["outcome"]["status"] == "done")
        pend = sum(1 for r in out if r["outcome"]["status"] == "pending")
        print(f"[ok] 判断ログ {len(out)}件（実績確定 {done} / 経過待ち {pend} / "
              f"不明 {len(out) - done - pend}）・追加取得 {fetched}回")
    return out


def build_shortlist(jq: JQuants, target: str, prev: str, uni_codes: set,
                    sh_map: Dict[str, Dict[str, Any]], crit: Dict[str, Any],
                    cache=None) -> Tuple[List[Dict[str, Any]], Dict[str, float]]:
    """母集団 = 直近S高銘柄（sh_map）。当日バーが無い銘柄（売買停止等）は落とす。

    併せて当日の前日比を全銘柄ぶん計算して返す（層Bのセクター連動で使う・追加API 0）。
    """
    cur = {r["Code"]: r for r in bars_by_date(jq, target, cache)}
    prv = {r["Code"]: r for r in bars_by_date(jq, prev, cache)}
    # 前日比は権利落ち・分割を跨ぐと生値同士では出せない。当日行の AdjFactor で前日終値を
    # 割り戻す（2026-09-11 の 14470 で実測: 生値 -3.51% / 正しくは +44.65% / 本式 +44.63%）。
    # AdjFactor が取れない行はセクター連動の母数から外す（推測で数字を作らない）。
    chg_all: Dict[str, float] = {}
    for code, row in cur.items():
        c, p = fnum(row.get("C")), fnum(prv.get(code, {}).get("C"))
        af = fnum(row.get("AdjFactor"))
        if af is None:
            af = 1.0 if row.get("AdjFactor") is None else None
        if c is not None and p and af:
            chg_all[code] = (c / (p * af) - 1) * 100

    shortlist, dropped = [], 0
    for code, sh in sh_map.items():
        row = cur.get(code)
        if row is None:
            dropped += 1
            continue
        close = fnum(row.get("C"))
        if close is None:
            dropped += 1
            continue
        shortlist.append({"code": code, "close": close,
                          "change_pct": (round(chg_all[code], 2) if code in chg_all else None),
                          "stop_high": str(row.get("UL")) == "1",
                          "volume": fnum(row.get("Vo")),
                          "sh_date": sh["sh_date"], "sh_vol": sh.get("sh_vol"),
                          "sh_close": sh.get("sh_close"), "sh_kind": sh.get("sh_kind")})
    today_sh = sum(1 for s in shortlist if s["sh_date"] == target)
    print(f"[ok] 母集団(直近{crit['sh_window']}営業日にS高): {len(shortlist)}件"
          f"（うち当日S高 {today_sh}件 / 押し目進行中 {len(shortlist) - today_sh}件"
          f"{f' / 当日バー無しで除外 {dropped}件' if dropped else ''}）")
    return shortlist, chg_all


def fy_rows(stmts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    fy = [s for s in stmts if str(s.get("CurPerType", "")).upper() == "FY"]
    fy.sort(key=lambda s: s.get("DiscDate", ""))
    return fy


def build_series(dates, opens, highs, lows, closes, npoints=CHART_POINTS) -> List[Dict[str, Any]]:
    ma5, ma25, ma75 = sma_series(closes, 5), sma_series(closes, 25), sma_series(closes, 75)
    macd, sig, hist = macd_series(closes)
    rci9, rci26 = rci_series(closes, 9), rci_series(closes, 26)
    n = len(closes)
    start = max(0, n - npoints)
    out = []
    for i in range(start, n):
        dlabel = dates[i][5:].replace("-", "/") if dates[i] else ""
        out.append({"d": dlabel,
                    "o": r2(opens[i], 1), "h": r2(highs[i], 1),
                    "l": r2(lows[i], 1), "c": r2(closes[i], 1),
                    "ma5": r2(ma5[i], 1), "ma25": r2(ma25[i], 1), "ma75": r2(ma75[i], 1),
                    "macd": r2(macd[i], 2), "sig": r2(sig[i], 2), "hist": r2(hist[i], 2),
                    "rci9": r2(rci9[i], 1), "rci26": r2(rci26[i], 1)})
    return out


def resample_weekly(dates, opens, highs, lows, closes):
    """日足を週足OHLCに再集計（ISO週）。"""
    wd, wo, wh, wl, wc = [], [], [], [], []
    cur = None
    bo = bh = bl = bc = bdate = None
    for i, ds in enumerate(dates):
        if not ds:
            continue
        y, wk, _ = dt.date.fromisoformat(ds).isocalendar()
        key = (y, wk)
        if key != cur:
            if cur is not None:
                wd.append(bdate); wo.append(bo); wh.append(bh); wl.append(bl); wc.append(bc)
            cur = key
            bo, bh, bl, bc, bdate = opens[i], highs[i], lows[i], closes[i], ds
        else:
            if highs[i] is not None:
                bh = highs[i] if bh is None else max(bh, highs[i])
            if lows[i] is not None:
                bl = lows[i] if bl is None else min(bl, lows[i])
            if closes[i] is not None:
                bc = closes[i]
            if bo is None:
                bo = opens[i]
            bdate = ds
    if cur is not None:
        wd.append(bdate); wo.append(bo); wh.append(bh); wl.append(bl); wc.append(bc)
    return wd, wo, wh, wl, wc


def card_before(rows: List[Dict[str, Any]], sh_date: Optional[str]) -> Dict[str, Any]:
    """カード ⑤ の「今回のS高の前」（flat_monitor.before_wave）。rows は取引の無い日も含む日足（古い順）。
    計算で落ちても銘柄ごと落とさない（項目を「—」にして error に理由）。追加API 0。"""
    try:
        return flat_monitor.before_wave([h.get("Date", "") for h in rows],
                                        [fnum(h.get("AdjH")) for h in rows], [fnum(h.get("AdjL")) for h in rows],
                                        [fnum(h.get("AdjC")) for h in rows],
                                        [str(h.get("UL")) == "1" for h in rows], sh_date)
    except Exception as e:
        print(f"  [warn] 今回のS高の前を計算できない: {e}")
        return {"t0": None, "nsh": None, "quiet_pct": None, "flat": None, "flat_open": False,
                "prev": None, "bars": len(rows), "error": str(e)[:200]}


def analyze_candidate(jq: JQuants, item: Dict[str, Any], names: Dict[str, str],
                      mkt: Dict[str, str], crit: Dict[str, Any],
                      sec: Optional[Dict[str, str]] = None,
                      ecal: Optional[Dict[str, str]] = None,
                      chg_all: Optional[Dict[str, float]] = None,
                      manual_dir: Optional[str] = None) -> Dict[str, Any]:
    code = item["code"]
    today = dt.datetime.strptime(item["date_target"], "%Y-%m-%d").date()
    rec = {
        "code": disp_code(code), "raw_code": code,
        "name": names.get(code, ""), "market": mkt.get(code, ""),
        "sector": (sec or {}).get(code, ""),
        "price": item["close"], "change_pct": item["change_pct"],
        "stop_high": item["stop_high"],
        # --- 層A: 押し目の熟成度（事実のみ） ---
        "sh_date": item.get("sh_date"), "sh_kind": item.get("sh_kind"),
        "sh_vol": item.get("sh_vol"),
        "days_from_peak": None, "dd_pct": None, "dry_pct": None, "dry5_pct": None,
        "peak": None, "peak_date": None, "turnover_oku": None,
        "earn_date": None, "earn_src": None, "earn_bdays": None,
        "material_class": MATERIAL_UNSET,
        # --- 層B（チャートで見えない情報。P2で埋める） ---
        "volume_x": None, "market_cap_oku": None,
        "ma_perfect_order": None, "macd_cross": None,
        "op_margin": None, "equity_ratio": None, "roe": None,
        "profit_trend": None, "taboo_hit": None, "taboo_reason": "",
        "margin_long_k": None, "stop_loss": None, "manual_note": "",
        "note_data": "", "chart": [], "card": {},
    }

    manual = load_manual(code, manual_dir)
    mc = str(manual.get("material_class") or "").strip()
    rec["material_class"] = mc if mc else MATERIAL_UNSET

    # 決算発表日: 手入力を優先し、無ければ earnings-calendar（翌営業日分のみの限定フィード）
    rec["earn_date"], rec["earn_src"], rec["earn_bdays"] = earn_info(manual, code, ecal, today)

    frm = (today - dt.timedelta(days=760)).strftime("%Y-%m-%d")
    hist = api(jq, "/equities/bars/daily",
               {"code": code, "from": frm, "to": item["date_target"]})
    # 取引の無い日（四本値が空の行）も含めた営業日の並び。カード ⑤ の「今回のS高の前」（波・平行線）は
    # DEFS.md の営業日で数えるのでこちらを使う。下の一覧・チャートの系列は今までどおり取引のあった日だけ
    days_all = sorted(hist, key=lambda h: h.get("Date", ""))
    hist = [h for h in hist if fnum(h.get("AdjC")) is not None]
    hist.sort(key=lambda h: h.get("Date", ""))
    dates = [h.get("Date", "") for h in hist]
    opens = [fnum(h.get("AdjO")) for h in hist]
    highs = [fnum(h.get("AdjH")) for h in hist]
    lows = [fnum(h.get("AdjL")) for h in hist]
    closes = [fnum(h.get("AdjC")) for h in hist]
    vols = [fnum(h.get("AdjVo")) or 0 for h in hist]
    uls = [str(h.get("UL")) == "1" for h in hist]

    # 押し目の熟成度。調整済み系列から一貫して算出する（S高日の出来高も同系列から採る）
    dm = {"sh_idx": None}
    if item.get("sh_date"):
        dm = dip_metrics(dates, highs, closes, vols, item["sh_date"])
        for k in ("days_from_peak", "dd_pct", "dry_pct", "dry5_pct", "peak", "peak_date"):
            rec[k] = r2(dm[k], 2) if isinstance(dm[k], float) else dm[k]
        if dm["sh_idx"] is None:
            rec["note_data"] = "S高日が日足に無い（調整/配信の齟齬）"
        else:
            rec["sh_vol"] = vols[dm["sh_idx"]]      # 調整済み系列に揃える
    rec["turnover_oku"] = r2(turnover_oku20(closes, vols), 2)

    # 前日比は調整済み系列から出し直す。日付一括の生値 C 同士で割ると、
    # 権利落ち日に「動いていないのに -50%」が出る（本体 kabu-monitor で実害の記録あり）
    if closes and closes[-1] is not None:
        # 株価も調整済みに揃える。判断ログの決済が AdjC なので、画面の値をそのまま
        # 建値に写して損益が壊れる、という食い違いを作らない
        rec["price"] = round(closes[-1], 1)
    if len(closes) >= 2 and closes[-1] is not None and closes[-2]:
        rec["change_pct"] = round((closes[-1] / closes[-2] - 1) * 100, 2)

    if len(closes) >= 5:
        ma5, ma25 = sma(closes, 5), sma(closes, 25)
        ma75, ma200 = sma(closes, 75), sma(closes, 200)
        price = closes[-1]
        if None not in (ma5, ma25, ma75, ma200):
            rec["ma_perfect_order"] = price > ma5 > ma25 > ma75 > ma200
        rec["stop_loss"] = round(min(closes[-5:]))
        macd, sig, _ = macd_series(closes)
        if macd[-1] is not None and sig[-1] is not None:
            rec["macd_cross"] = macd[-1] > sig[-1]
        wd, wo, wh, wl, wc = resample_weekly(dates, opens, highs, lows, closes)
        rec["chart"] = {"d": build_series(dates, opens, highs, lows, closes),
                        "w": build_series(wd, wo, wh, wl, wc)}
    if len(vols) > crit["ma_avg_window"]:
        base = sum(vols[-(crit["ma_avg_window"] + 1):-1]) / crit["ma_avg_window"]
        if base > 0 and vols[-1]:
            rec["volume_x"] = round(vols[-1] / base, 1)

    stmts = api(jq, "/fins/summary", {"code": code})
    fy = fy_rows(stmts)
    st = fy[-1] if fy else (stmts[-1] if stmts else None)
    if st:
        sales, op, np_ = fnum(st.get("Sales")), fnum(st.get("OP")), fnum(st.get("NP"))
        eq, eqar = fnum(st.get("Eq")), fnum(st.get("EqAR"))
        if eqar is not None:
            eqar *= 100
        f_op = fnum(st.get("FOP"))
        shares = fnum(st.get("ShOutFY"))
        treasury = fnum(st.get("TrShFY")) or 0
        if sales and op is not None:
            rec["op_margin"] = round(op / sales, 3)
        if eqar is not None:
            rec["equity_ratio"] = round(eqar, 1)
        if eq and np_ is not None and eq != 0:
            rec["roe"] = round(np_ / eq * 100, 1)
        ops = [fnum(r.get("OP")) for r in fy if fnum(r.get("OP")) is not None]
        if len(ops) >= 2:
            rec["profit_trend"] = "増益" if ops[-1] > ops[-2] else "減益/横ばい"
        elif f_op is not None and op is not None:
            rec["profit_trend"] = "増益" if f_op > op else "減益/横ばい"
        if shares:
            rec["market_cap_oku"] = round(item["close"] * (shares - treasury) / 1e8, 1)
        reasons = []
        if rec["equity_ratio"] is not None and \
                rec["equity_ratio"] <= crit["taboo_equity_ratio_max"]:
            reasons.append(f"自己資本比率{rec['equity_ratio']}%≤{crit['taboo_equity_ratio_max']}%")
        cfs = [fnum(r.get("CFO")) for r in fy if fnum(r.get("CFO")) is not None][-3:]
        if len(cfs) == 3 and all(c < 0 for c in cfs):
            reasons.append("営業CF3期連続マイナス")
        rec["taboo_hit"] = len(reasons) > 0
        rec["taboo_reason"] = " / ".join(reasons)

    # 信用取引残高（G2 修正: v2 の実名は LongVol / ShrtVol）。2026-09-28 から日次の行なので、
    # 表は週末の行（mweeks）、取得できたいちばん新しい行は mlatest（表の最後と同じ日なら None）。
    mweeks, mreason, mlatest = fetch_margin(jq, code, item["date_target"])
    # margin_long_k と買残÷浮動株は「取得できたいちばん新しい行」の買い残（改修前と同じ値）
    mnewest = mlatest or (mweeks[-1] if mweeks else None)
    if mnewest and mnewest["long"] is not None:
        rec["margin_long_k"] = round(mnewest["long"] / 1000, 1)

    # 買残÷浮動株（浮動株はJ-Quants非配信。手入力がある銘柄だけ）
    float_pct = None
    try:
        fs = manual.get("float_shares")
        fs = float(fs) if fs not in (None, "") else None
    except (TypeError, ValueError):
        fs = None
    if fs and fs > 0 and mnewest and mnewest["long"] is not None:
        float_pct = mnewest["long"] / fs * 100

    sh_idx = dm["sh_idx"] if item.get("sh_date") else None
    rec["card"] = {
        "material": str(manual.get("material") or "").strip(),
        "material_class": rec["material_class"],
        "continuity": str(manual.get("continuity") or "").strip(),
        "note": str(manual.get("note") or "").strip(),
        "earn": {"date": rec["earn_date"], "src": rec["earn_src"], "bdays": rec["earn_bdays"]},
        "margin": {"weeks": [{k: (r2(w[k], 3) if isinstance(w[k], float) else w[k])
                              for k in ("date", "long", "short", "ratio", "d_long", "d_ratio")}
                             for w in mweeks],
                   "reason": mreason, "float_pct": r2(float_pct, 1),
                   "latest": ({k: (r2(mlatest[k], 3) if isinstance(mlatest[k], float) else mlatest[k])
                               for k in ("date", "pub", "long", "short", "ratio", "d_long")}
                              if mlatest else None)},
        "vol_profile": [{"d": p["d"], "pct": r2(p["pct"], 1), "sh": p["sh"]}
                        for p in volume_profile(dates, vols, sh_idx)],
        "vol_split": {k: (r2(v, 0) if isinstance(v, float) else v)
                      for k, v in dip_volume_split(closes, vols, sh_idx).items()},
        "pos": position_summary(closes, rec["dd_pct"]),
        "sector": sector_comove(code, sec or {}, chg_all or {}),
        "episodes": [{"d": e["d"], "dd": r2(e["dd"], 1), "r5": r2(e["r5"], 1)}
                     for e in past_sh_episodes(dates, highs, closes, uls)],
        "funda": {"eqar": rec["equity_ratio"], "opm": rec["op_margin"], "roe": rec["roe"],
                  "trend": rec["profit_trend"], "cap": rec["market_cap_oku"],
                  "volx": rec["volume_x"], "po": rec["ma_perfect_order"],
                  "macd": rec["macd_cross"], "stop_loss": rec["stop_loss"]},
        "taboo": rec["taboo_reason"], "taboo_hit": rec["taboo_hit"],
        "before": card_before(days_all, item.get("sh_date")),   # 2026-12-18 追加（⑤ の先頭・表示のみ）
    }
    # 画面の表示だけに使う値（一覧の「S高からの日数」・ミニチャート・チャートの S高日の位置）。
    # latest.json には出さない（render が落とす）
    sp, si = spark_points(dates, closes, item.get("sh_date"))
    rec["_view"] = {"since": since_bars(dates, item.get("sh_date")), "sp": sp, "si": si,
                    "shd": chart_sh_index(len(closes), sh_idx) if rec["chart"] else None}
    rec["_series"] = (dates, closes)     # 判断ログの突合で使い回す（追加API 0）。latest.json には出さない
    return rec


# 旧 label()（初動入口◎/押し目待ち○/監視△）は撤去した。
# 理由: 「買うべき」を機械に判定させないという本プロジェクトの目的と矛盾するため
# （依頼書 G3）。代わりに「S高からN日・高値-X%・枯れ比Y%」という事実列を並べる。


# ----------------------------------------------------------------------
# 出力
# ----------------------------------------------------------------------
# ----------------------------------------------------------------------
# 画面（白カード型・2026-12-02）。仕様の正は design/mock_template_20261130.html（本人承認）。
# どれも f-string ではないので波括弧のエスケープは不要。
#   _PAGE_HEAD … CSS とページの骨組み。@@名前@@ を render() が置き換える（置き換えるのは自前の値だけ）
#   _CHART_JS  … チャート（素の SVG）。2026-12-02 に Chart.js（CDN）から置き換えた（凍結を本人承認で解除）
#   _TABLE_JS  … 一覧・絞り込み・銘柄カード（右から出るパネル）・判断ログ
# DATA/ROWS/TARGET などの定数は render() が <script> の先頭に書く（`const DATA = …;\nconst ROWS = …;\nconst TARGET`
# の並びはテストが区切りに使っているので変えない）。<script> 要素は 定数・チャート・表 の3つだけ。
# ----------------------------------------------------------------------
# 2つのページ（index.html・flat.html）で共有する頭と CSS と左レール（2026-12-18 に _PAGE_HEAD から切り出した。
# index.html の出力は、レールのリンク1本と spark の帯の CSS 1行のほかは切り出す前と同じ）
_HTML_OPEN = r"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>@@TITLE@@</title>
<style>
"""
_STYLE = r""":root{--bg:#eef0fb;--card:#fff;--ink:#1f2340;--ink2:#5c6080;--ink3:#9a9ebb;--note:#7b7f9e;--line:#e6e8f3;--row:#eef0f7;
--ctrl:#fafbff;--hover:#f6f6fd;--up:#0a8a5c;--dn:#d8442f;--rail:#2b2f55;--accent:#c27a00;--soft:#fbf1dd;--bar2:#7c86c9;
--shadow:0 6px 24px rgba(68,72,140,.08);--r:16px}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:13px/1.5 system-ui,-apple-system,"Hiragino Sans","Yu Gothic UI",sans-serif}
.rail{position:fixed;left:0;top:0;bottom:0;width:64px;background:var(--rail);display:flex;flex-direction:column;align-items:center;padding:14px 0;gap:8px;z-index:5}
.rail a{width:48px;height:48px;border-radius:14px;display:flex;align-items:center;justify-content:center;color:#fff;text-decoration:none;font-size:11px;font-weight:700;text-align:center;line-height:1.15;opacity:.75}
.rail a:hover{background:rgba(255,255,255,.12);opacity:1}
.rail a.on{background:var(--accent);opacity:1;box-shadow:0 4px 12px rgba(0,0,0,.25)}
main{margin-left:64px;padding:18px 20px 60px;max-width:1500px}
.card{background:var(--card);border-radius:var(--r);box-shadow:var(--shadow);padding:16px 18px;margin-bottom:14px}
.head{display:flex;flex-wrap:wrap;gap:10px 18px;align-items:baseline}
.head h1{font-size:19px;margin:0}
.chip{display:inline-block;background:var(--soft);color:var(--accent);font-weight:700;font-size:11px;padding:2px 9px;border-radius:99px}
.head .meta{color:var(--ink2);font-size:12px}
.head .meta b{color:var(--dn)}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:14px}
.kpi{background:var(--card);border-radius:var(--r);box-shadow:var(--shadow);padding:12px 16px}
.kpi .l{color:var(--ink2);font-size:11.5px}
.kpi .v{font-size:24px;font-weight:700;line-height:1.25}
.kpi .v small{font-size:12px;color:var(--ink2);font-weight:500;margin-left:4px}
.kpi .s{color:var(--note);font-size:11.5px}
.seg{display:inline-flex;background:var(--bg);border-radius:10px;padding:3px;gap:2px;flex-wrap:wrap}
.seg button{border:0;background:transparent;padding:6px 12px;border-radius:8px;font:inherit;color:var(--ink2);cursor:pointer;white-space:nowrap}
.seg button b{font-weight:700;color:var(--ink3);margin-left:4px;font-size:11.5px}
.seg button.on{background:var(--card);color:var(--ink);font-weight:700;box-shadow:0 1px 4px rgba(68,72,140,.15)}
.seg button.on b{color:var(--accent)}
.filt{display:flex;flex-wrap:wrap;gap:10px 14px;align-items:center}
.filt .lb{color:var(--ink2);font-size:11.5px;margin-right:4px}
.tg{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);background:var(--ctrl);border-radius:99px;padding:5px 12px;cursor:pointer;user-select:none;color:var(--ink2)}
.tg.on{border-color:var(--accent);background:var(--soft);color:var(--ink);font-weight:600}
.tg i{width:8px;height:8px;border-radius:50%;background:var(--ink3);display:inline-block}
.tg.on i{background:var(--accent)}
.tg:focus-visible,.seg button:focus-visible,.ib:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
input[type=text],input[type=number],input[type=date],select{font:inherit;color:var(--ink);background:var(--ctrl);border:1px solid var(--line);border-radius:9px;padding:6px 9px}
input[type=number]{width:74px}
#f-q{width:170px}
details.more{margin-top:10px}
details.more summary,details.notefull summary{cursor:pointer;color:var(--ink2);font-size:12px}
.legend{color:var(--note);font-size:11.5px;margin-top:10px;line-height:1.7}
.legend b{color:var(--ink2)}
details.notefull{margin-top:6px}
.note{color:var(--note);font-size:11.5px;line-height:1.8;margin-top:6px}
.note b{color:var(--ink2)}
.note code,.ref code{background:var(--bg);border-radius:5px;padding:0 4px;font-size:11px;color:var(--ink2)}
.twrap{overflow-x:auto}
table.t{border-collapse:collapse;width:100%;min-width:900px}
table.t th{position:sticky;top:0;background:var(--card);color:var(--ink3);font-weight:600;font-size:11.5px;text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);white-space:nowrap}
table.t th.s{cursor:pointer}
table.t th.s:hover{color:var(--ink)}
table.t th .ar{color:var(--accent)}
table.t td{padding:9px 10px;border-bottom:1px solid var(--row);vertical-align:middle}
table.t tbody tr[data-rc]{cursor:pointer}
table.t tbody tr[data-rc]:hover{background:var(--hover)}
table.t tbody tr.sel{background:var(--soft)}
table.t tbody tr.tb .nm b,table.t tbody tr.tb .big{color:var(--ink2)}
.nm b{font-size:14px;display:block;max-width:230px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.nm .sub{display:block;max-width:230px;overflow:hidden;text-overflow:ellipsis}
.sub{color:var(--note);font-size:11.5px;white-space:nowrap}
.big{font-size:15px;font-weight:700;font-variant-numeric:tabular-nums}
.num{font-variant-numeric:tabular-nums}
.bar{height:6px;background:var(--row);border-radius:4px;margin:4px 0 3px;width:110px;overflow:hidden;position:relative}
.bar span{display:block;height:100%;border-radius:4px}
.bar.dd span{background:var(--bar2)}
.bar.dry span{background:var(--accent)}
.bar.dry.over span{background:repeating-linear-gradient(45deg,var(--accent),var(--accent) 4px,#e3b866 4px,#e3b866 8px)}
.bd{display:inline-block;font-size:11px;font-weight:700;padding:1px 8px;border-radius:99px;white-space:nowrap}
.k-stick{background:#e8ebfb;color:#3d4aa8}
.k-touch{background:#f1f1f6;color:#6b6f8c;border:1px dashed #b9bcd6}
.m-up{background:#e3f0ff;color:#1c5fb8}.m-deal{background:#e2f5f1;color:#0f7a68}.m-theme{background:#f1eafd;color:#6a3fc0}
.m-unk{background:#eeeef2;color:#5c6080}.m-none{background:transparent;color:var(--ink3);border:1px dashed var(--ink3)}
.w-earn{background:#fde8e4;color:#b8321f}.w-tb{background:#fff1ee;color:#b8321f;border:1px solid #f3c6bd}
.up{color:var(--up)}.dn{color:var(--dn)}.na{color:var(--ink3)}
.muted{color:var(--ink3)}.warn{color:var(--dn)}.good{color:var(--up)}
svg.spark{display:block}
svg.spark polyline{fill:none;stroke:var(--ink2);stroke-width:1.5}
svg.spark .spm{stroke:var(--accent);stroke-width:1;stroke-dasharray:2 2}
svg.spark .spd{fill:var(--accent)}svg.spark .spe{fill:var(--ink)}
svg.spark .spb{fill:#e8ebfb}
.empty{padding:28px;text-align:center;color:var(--note)}
.card h2{font-size:14px;margin:0 0 8px}
/* 銘柄カード（右から出るパネル） */
#ov{position:fixed;inset:0;background:rgba(31,35,64,.28);opacity:0;pointer-events:none;transition:.18s;z-index:8}
#ov.on{opacity:1;pointer-events:auto}
#dw{position:fixed;top:0;right:0;bottom:0;width:min(760px,100%);background:var(--bg);transform:translateX(102%);transition:.2s;z-index:9;overflow-y:auto;padding:14px 16px 40px;box-shadow:-10px 0 30px rgba(31,35,64,.18)}
#dw.on{transform:none}
.dh{display:flex;align-items:flex-start;gap:10px;margin-bottom:10px}
.dh h2{margin:0;font-size:18px}
.dh .px{font-size:15px;font-weight:700}
.dh .sp{flex:1}
.dh .dbt{display:flex;gap:6px;flex:none}
.ib{border:1px solid var(--line);background:var(--card);border-radius:10px;padding:6px 11px;font:inherit;color:var(--ink2);cursor:pointer;white-space:nowrap}
.ib:hover{color:var(--ink)}
.steps{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:12px}
.step{background:var(--card);border-radius:12px;padding:9px 11px;position:relative;box-shadow:var(--shadow)}
.step .l{font-size:11px;color:var(--ink2)}.step .v{font-size:15px;font-weight:700}.step .s{font-size:11px;color:var(--note)}
.step:not(:last-child)::after{content:"›";position:absolute;right:-9px;top:50%;transform:translateY(-50%);color:var(--ink3);font-size:16px;z-index:1}
.sec{background:var(--card);border-radius:var(--r);box-shadow:var(--shadow);padding:13px 15px;margin-bottom:12px}
.sec h3{margin:0 0 8px;font-size:13px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.sec h3 .n{background:var(--accent);color:#fff;border-radius:50%;width:20px;height:20px;display:inline-flex;align-items:center;justify-content:center;font-size:11px}
.sec h3 .hint{font-weight:400;color:var(--note);font-size:11.5px}
.mat{white-space:pre-wrap;line-height:1.7;margin-top:8px}
.kv{display:grid;grid-template-columns:minmax(110px,max-content) 1fr;gap:4px 10px;margin-top:8px}
.kv span{color:var(--ink2)}
.kv b{font-weight:500}
.unset{border:1px dashed var(--ink3);border-radius:10px;padding:10px 12px;color:var(--ink2);background:var(--ctrl);margin-top:6px}
.ref{color:var(--note);font-size:11.5px;line-height:1.7;margin-top:8px}
.ref b{color:var(--ink2)}
.g2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:14px}
.tfb{display:inline-flex;gap:4px;margin-left:auto}
.tfb button{border:1px solid var(--line);background:var(--ctrl);border-radius:8px;padding:3px 10px;font:inherit;cursor:pointer;color:var(--ink2)}
.tfb button.on{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:700}
.cl{font-size:11px;color:var(--ink2);margin:8px 0 6px;display:flex;flex-wrap:wrap;align-items:center}
.cl:first-child{margin-top:2px}
.cl i{display:inline-block;width:14px;height:3px;border-radius:2px;vertical-align:middle;margin:0 4px 0 10px}
.cl .rt{margin-left:auto;color:var(--note)}
svg.ch{display:block;width:100%}
svg.ch text{font-size:10px;fill:#7b7f9e}
table.m{border-collapse:collapse;width:100%}
table.m th,table.m td{padding:5px 8px;border-bottom:1px solid var(--row);text-align:right;font-variant-numeric:tabular-nums}
table.m th{color:var(--ink3);font-weight:600;font-size:11.5px}
table.m th:first-child,table.m td:first-child{text-align:left}
table.m.dl th,table.m.dl td{text-align:left}
table.m.mg th,table.m.mg td{padding-left:4px;padding-right:4px}
.vp{display:flex;align-items:flex-end;gap:4px;height:92px;border-bottom:1px solid var(--line);position:relative;margin-top:6px}
.vp div{flex:1;background:#c9cde6;border-radius:3px 3px 0 0;position:relative}
.vp div.sh{background:var(--accent)}
.vp div.now{background:var(--ink)}
.vpl{display:flex;gap:4px;font-size:9.5px;color:var(--note);margin-top:3px}
.vpl span{flex:1;text-align:center;overflow:hidden}
.hb{display:grid;grid-template-columns:86px 1fr 96px;gap:6px;align-items:center;margin-top:6px}
.hb .b{height:10px;border-radius:5px;background:var(--row);overflow:hidden}
.hb .b span{display:block;height:100%;border-radius:5px}
.pos{display:flex;flex-wrap:wrap;gap:6px}
.pos span{background:var(--bg);border-radius:8px;padding:3px 9px;font-size:12px}
.fg{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:10px}
.fg div{background:var(--bg);border-radius:10px;padding:7px 9px}
.fg .l{font-size:11px;color:var(--ink2)}.fg .v{font-weight:700;font-size:14px}
.log label{margin-right:12px}
.log input[type=text]{width:100%;margin:8px 0}
.log .filt{gap:8px 12px}
.log #d-msg{display:block;background:var(--bg);border-radius:8px;padding:8px;font-size:11.5px;word-break:break-all;margin-top:8px;min-height:18px}
#declog{font-size:12px;color:var(--ink2)}
.foot{color:var(--note);font-size:11.5px;line-height:1.8}
@media(max-width:860px){
 .rail{position:static;width:auto;height:auto;flex-direction:row;padding:8px 10px;justify-content:flex-start}
 .rail a{height:38px;width:auto;padding:0 12px}
 main{margin-left:0;padding:12px 10px 60px}
 .kpis{grid-template-columns:1fr 1fr}
 .c-sp,.c-to,.c-wr{display:none}
 table.t{min-width:0}
 .bar{width:64px}
 .nm b,.nm .sub{max-width:150px}
 table.t td,table.t th{padding:8px 6px}
 .steps{grid-template-columns:1fr 1fr}.step::after{display:none}
 .g2{grid-template-columns:1fr}.fg{grid-template-columns:1fr 1fr}
 .dh{flex-wrap:wrap}.dh .dbt{flex-basis:100%;justify-content:flex-end}
}
"""
# 左レール（公開ページ共通・5本）。識別色は --accent のまま
RAIL_PAGES = [("./", "S高<br>押し目"), ("./flat.html", "平行線"), ("./backtest_dip.html", "押し目<br>検証"),
              ("./backtest.html", "S高<br>検証"), ("https://kitachikara-coder.github.io/kabu-charts/", "kabu<br>charts")]


def rail_html(active: str) -> str:
    """左レール。active（"./" か "./flat.html"）のリンクに class="on" と aria-current を付ける。"""
    out = ['<nav class="rail" aria-label="ページ">']
    for href, label in RAIL_PAGES:
        if href == active:
            out.append(f'  <a class="on" href="{href}" aria-current="page">{label}</a>')
        else:
            out.append(f'  <a href="{href}">{label}</a>')
    out.append("</nav>")
    return "\n".join(out)


_PAGE_HEAD = _HTML_OPEN.replace("@@TITLE@@", "ストップ高後の押し目 (wbagger-screener)") + _STYLE + r"""</style></head><body>
@@RAIL@@
<main>
  <div class="card head">
    <h1>ストップ高後の押し目</h1><span class="chip">東証グロース＋スタンダード</span>
    <span class="meta" id="meta">データ基準日 @@TARGET@@（終値） ／ 生成 @@GENERATED@@ JST@@DROP_NOTE@@</span>
  </div>
  <div class="kpis" id="kpis"></div>

  <div class="card">
    <div class="filt">
      <span><span class="lb">S高からの日数</span><span class="seg" id="seg-stage"></span></span>
      <span><span class="lb">S高の種別</span><span class="seg" id="seg-kind"></span></span>
      <span><span class="lb">市場</span><span class="seg" id="seg-mkt"></span></span>
    </div>
    <div class="filt" style="margin-top:10px">
      <span class="tg" data-k="man" role="button" tabindex="0" aria-pressed="false"><i></i><span>材料入力済みだけ</span></span>
      <span class="tg" data-k="noTb" role="button" tabindex="0" aria-pressed="false"><i></i><span>タブー該当を隠す</span></span>
      <span class="tg" data-k="noEarn" role="button" tabindex="0" aria-pressed="false"><i></i><span>決算<span id="tg-earn-n">@@EARN_DAYS@@</span>営業日以内を隠す</span></span>
      <span class="tg" data-k="liq" role="button" tabindex="0" aria-pressed="false"><i></i><span>代金<span id="tg-liq-n">@@LIQ_OKU@@</span>億円以上</span></span>
      <span><span class="lb">材料</span><select id="f-mcl"></select></span>
      <input type="text" id="f-q" placeholder="コード・銘柄・業種で検索">
      <button type="button" class="ib" id="f-reset">リセット</button>
      <span class="sub" id="cnt"></span>
    </div>
    <details class="more"@@DETAILS_OPEN@@><summary>数値で絞る（高値からの下落率・枯れ比・代金・決算までの日数）</summary>
      <div class="filt" style="margin-top:8px">
        <span><span class="lb">高値から</span><input type="number" id="f-ddmin" step="1" placeholder="下限"@@V_DDMIN@@> 〜 <input type="number" id="f-ddmax" step="1" placeholder="上限"@@V_DDMAX@@> %</span>
        <span><span class="lb">枯れ比（当日）≤</span><input type="number" id="f-dry" step="5" placeholder="%"@@V_DRY@@> %</span>
        <span><span class="lb">代金(20日) ≥</span><input type="number" id="f-to" step="0.5" min="0" placeholder="@@LIQ_OKU@@"> 億円</span>
        <span><span class="lb">決算まで</span><input type="number" id="f-earnd" step="1" min="0" placeholder="@@EARN_DAYS@@"> 営業日以内を隠す</span>
      </div>
      <div class="ref">空欄なら絞らない。トグルは 代金@@LIQ_OKU@@億円・決算@@EARN_DAYS@@営業日 の決め打ちで、ここに数値を入れるとそちらを優先する（トグルも入る）。@@GATE_ON_BOX@@</div>
    </details>
    <div class="legend">
      <b>高値から</b>＝S高後の最高値からどれだけ下げたか（バーが長いほど深い）。
      <b>出来高の枯れ</b>＝S高日の出来高を100としたきょうの出来高（バーが短いほど枯れている。縞は100%超＝S高日より多い）。
      <b>値動き</b>の縦線がS高日。いずれも事実の表示で、良し悪しの判定ではない（検証では無選別を上回らなかった）。
    </div>
    <details class="notefull"><summary>読み方と注意（全文）</summary>
<div class="note">
<b>読み方</b>：この表は「買うべき銘柄」を選んだものではない。直近@@SH_WINDOW@@営業日にストップ高をつけた銘柄を全部並べ、
<b>S高からの日数・高値からの下落率・出来高枯れ比</b>で押し目の段階を本人が読み取るためのもの。合成スコア・総合判定は置かない。<br>
<b>S高からの日数</b> = S高日のバーから当日のバーまでの本数（当日S高=0。実際に取引があった日だけを数えるので、祝日・休場日は入らない）。S高日が日足に無ければ「@@NA@@」。
<b>S高後の値動き</b> = S高日の@@SPARK_BEFORE@@本前から当日までの調整後終値（縦線がS高日）。<br>
<b>出来高枯れ比</b> = 当日出来高 ÷ S高日出来高（%）。5日平均版は 直近5日平均 ÷ S高日。分母0は「@@NA@@」。
<b>高値からの日数</b> = S高日以降の最高値を最後に付けた日から当日までの営業日数（0=当日が最高値）。
<b>代金</b> = 20日平均売買代金(億円, 当日を含む直近20本の AdjC×AdjVo 平均)。<br>
<b>S高種別</b> = S高日の終値が当日高値と同値なら「@@SH_STICK@@」、下回れば「@@SH_TOUCH@@」（生値の H/C で判定）。
<code>UL</code> は上限に<b>触れた</b>フラグで、引けまで買われ続けたことを意味しない。
どちらが有利かは<b>未検証</b>なので、並び順・抽出条件には使っていない【推測】。<br>
<b>決算まで</b> = 手入力 <code>manual/&lt;code&gt;.yaml</code> の <code>earnings_date</code> が主。
<code>/equities/earnings-calendar</code> は<b>翌営業日発表分しか返さない限定フィード</b>（date/from/to/code を無視する・実測）なので、
<b>空欄は「発表予定なし」を意味しない</b>。営業日数は土日のみ考慮で祝日未対応（多めに出る）。<br>
<b>トグル</b>：「決算@@EARN_DAYS@@営業日以内を隠す」「代金@@LIQ_OKU@@億円以上」は決め打ちの値で、「数値で絞る」に数値を入れるとそちらを優先する。
決算日が分からない銘柄は隠さず、代金が出せない銘柄（20本未満）は代金で絞ると隠れる。
「タブー該当を隠す」は 自己資本比率≤@@TABOO_EQ@@% か 営業CF3期連続マイナス の銘柄を隠す（財務が取れない「@@NA@@」の銘柄は隠さない）。<br>
@@GATE_NOTE@@
本体 kabu-monitor では「直近で最も上げた順」に並べた指標がのちに逆相関と判明した例（M2≥95 で -2.21%）があり、
<b>枯れ比・下落率にも同じ罠がありうる【推測】</b>。検証を通すまでは表示のみで、抽出条件・並び順の根拠には使わない。<br>
<b>行をクリック</b>すると、右から銘柄カードが開く（← → で前後の銘柄・Esc で閉じる）。カードには
①材料・材料分類・継続性（手入力）②チャート（日足／週足・5/25/75本線・MACD・RCI9/26）
③S高日=100の出来高推移・下落日と反発日の平均出来高・信用買残3週と信用倍率・買残÷浮動株・同業種の当日上昇本数
④位置要約・財務・決算日 ⑤過去2年のS高エピソード ⑥判断の記録（判断ログ） を置いた。
<b>信用倍率＝買残÷売残で、日証金の貸借倍率とは別物</b>（日証金分はJ-Quants非配信）。<br>
「@@NA@@」はデータ取得不可・算出不能、「@@MATERIAL_UNSET@@」は手入力待ち。材料の中身はJ-Quants非配信のためTDnet/EDINETで確認すること。<br>
<b>判断ログ</b>は自分で書いた記録で、システムの推奨ではない。@@DECISION_HOLD@@営業日後の終値との差を機械的に出すだけで、
「当たり/外れ」の判定でも次の売買の根拠でもない。件数が貯まるまでは方向すら読めない【推測】。<br>
本表は手法に基づく機械的抽出であり投資助言ではない。最終判断は自己責任。
</div>
    </details>
  </div>

  <div class="card" style="padding:6px 8px 10px">
    <div class="twrap"><table class="t"><thead><tr id="thead"></tr></thead><tbody id="tbody"></tbody></table></div>
  </div>

  <div class="card">
    <h2 id="declog-h">判断ログ（買う／見送りの記録と @@DECISION_HOLD@@営業日後の実績）</h2>
    <div id="declog"></div>
  </div>

  <div class="foot">
    既定の並びは S高日が新しい順 → 枯れ比が低い順。見出しをクリックすると並べ替え（昇順 → 降順 → 既定の並び）。
    行をクリックすると右から銘柄カードが開く（← → で前後の銘柄・Esc で閉じる）。<br>
    本表は機械的な抽出であり投資助言ではない。最終判断は自己責任。
  </div>
</main>
<div id="ov"></div>
<aside id="dw" aria-hidden="true" aria-label="銘柄カード"></aside>
"""

_CHART_JS = r"""<script>
// ---- チャート（素の SVG・外部ライブラリなし） ------------------------------------
// 2026-12-02 に Chart.js（CDN）から置き換えた（本人承認で凍結を解除）。出す内容は従来どおり
// 日足／週足・ローソク足・5/25/75本線・MACD（MACD・シグナル・ヒストグラム）・RCI9/26。
// DATA[code].chart.d / .w は CHART_KEYS の順の配列（build_series の出力をそのまま詰めたもの）。
const K = {};
CHART_KEYS.forEach(function (k, i) { K[k] = i; });
const CHART_UP = '#0a8a5c', CHART_DN = '#d8442f';      // 上げ=緑・下げ=赤（このページの従来どおり）
const MA_COLS = [['ma5', '#e39a1c'], ['ma25', '#3d7fd6'], ['ma75', '#9b6ad6']];
function has(v) { return v !== null && v !== undefined && v !== ''; }
function yscale(mn, mx, T, B) {
  if (mx === mn) { mx += 1; mn -= 1; }
  return function (v) { return T + (mx - v) * (B - T) / (mx - mn); };
}
function pathOf(rows, i, X, Y) {
  let d = '', pen = false;
  rows.forEach(function (r, k) {
    const v = r[i];
    if (!has(v)) { pen = false; return; }
    d += (pen ? 'L' : 'M') + X(k).toFixed(1) + ' ' + Y(v).toFixed(1);
    pen = true;
  });
  return d;
}
function tick(v) {
  return Math.abs(v) >= 100 ? Math.round(v).toLocaleString('ja-JP')
                            : (Math.round(v * 10) / 10).toLocaleString('ja-JP');
}
function lab(s) { return String(s === null || s === undefined ? '' : s).replace(/[<>&"]/g, ''); }
function candle(rows, shi, peak, W) {
  // 5つ目の引数は監視ページ（平行線）だけが渡す: band＝[始まり, 終わり] の帯・bandLabel・marks＝印を付ける本・pl＝山の線の名前。
  // index.html は4つで呼ぶので、出す SVG は今までと同じ
  const ex = (arguments.length > 4 && arguments[4]) || null;
  const H = 250, L = 6, Rr = 54, T = 10, B = H - 20, n = rows.length;
  if (!n) return '';
  let mn = Infinity, mx = -Infinity;
  rows.forEach(function (r) {
    if (has(r[K.l])) mn = Math.min(mn, r[K.l]);
    if (has(r[K.h])) mx = Math.max(mx, r[K.h]);
  });
  if (mn === Infinity || mx === -Infinity) return '<div class="unset">' + NA + '（四本値が無い）</div>';
  if (has(peak)) mx = Math.max(mx, peak);
  const pad = (mx - mn) * 0.05; mn -= pad; mx += pad;
  const bw = (W - L - Rr) / n, X = function (k) { return L + bw * (k + 0.5); }, Y = yscale(mn, mx, T, B);
  let s = '';
  for (let g = 0; g <= 4; g++) {
    const v = mn + (mx - mn) * g / 4, y = Y(v);
    s += '<line x1="' + L + '" x2="' + (W - Rr) + '" y1="' + y.toFixed(1) + '" y2="' + y.toFixed(1) + '" stroke="#eef0f7"/>'
       + '<text x="' + (W - Rr + 5) + '" y="' + (y + 3).toFixed(1) + '">' + tick(v) + '</text>';
  }
  const stp = Math.max(1, Math.round(n / 6));
  rows.forEach(function (r, k) {
    if (k % stp === 0) s += '<text x="' + X(k).toFixed(1) + '" y="' + (H - 5) + '" text-anchor="' + (k === 0 ? 'start' : 'middle') + '">' + lab(r[K.d]) + '</text>';
  });
  if (ex && ex.band && has(ex.band[0]) && ex.band[0] >= 0 && ex.band[0] < n) {
    const b0 = ex.band[0], b1 = Math.min(n - 1, has(ex.band[1]) ? ex.band[1] : n - 1);
    s += '<rect x="' + (X(b0) - bw / 2).toFixed(1) + '" y="' + T + '" width="' + (X(b1) - X(b0) + bw).toFixed(1) + '" height="' + (B - T) + '" fill="#e8ebfb"/>'
       + (ex.bandLabel ? '<text x="' + (X(b0) + 2).toFixed(1) + '" y="' + (B - 4) + '" style="fill:#3d4aa8">' + lab(ex.bandLabel) + '</text>' : '');
  }
  if (has(shi) && shi >= 0 && shi < n) {
    s += '<rect x="' + (X(shi) - bw / 2 - 1).toFixed(1) + '" y="' + T + '" width="' + (bw + 2).toFixed(1) + '" height="' + (B - T) + '" fill="#fbf1dd"/>'
       + '<text x="' + X(shi).toFixed(1) + '" y="' + (T + 9) + '" text-anchor="middle" style="fill:#c27a00;font-weight:700">S高</text>';
  }
  if (has(peak)) {
    const y = Y(peak);
    s += '<line x1="' + L + '" x2="' + (W - Rr) + '" y1="' + y.toFixed(1) + '" y2="' + y.toFixed(1) + '" stroke="#c27a00" stroke-dasharray="4 3"/>'
       + '<text x="' + (L + 4) + '" y="' + (y - 4).toFixed(1) + '" style="fill:#c27a00">' + (ex && ex.pl ? lab(ex.pl) : 'S高後の高値') + ' ' + tick(peak) + '</text>';
  }
  rows.forEach(function (r, k) {
    const o = r[K.o], h = r[K.h], l = r[K.l], c = r[K.c];
    if (!has(o) || !has(c) || !has(h) || !has(l)) return;
    const col = c >= o ? CHART_UP : CHART_DN, x = X(k).toFixed(1);
    const y1 = Y(Math.max(o, c)), y2 = Y(Math.min(o, c));
    s += '<line x1="' + x + '" x2="' + x + '" y1="' + Y(h).toFixed(1) + '" y2="' + Y(l).toFixed(1) + '" stroke="' + col + '"/>'
       + '<rect x="' + (X(k) - bw * 0.32).toFixed(1) + '" y="' + y1.toFixed(1) + '" width="' + (bw * 0.64).toFixed(1)
       + '" height="' + Math.max(1, y2 - y1).toFixed(1) + '" fill="' + col + '"/>';
  });
  MA_COLS.forEach(function (m) {
    s += '<path d="' + pathOf(rows, K[m[0]], X, Y) + '" fill="none" stroke="' + m[1] + '" stroke-width="1.3"/>';
  });
  if (ex && ex.marks) ex.marks.forEach(function (k) {
    if (k < 0 || k >= n || !has(rows[k][K.h])) return;
    s += '<circle cx="' + X(k).toFixed(1) + '" cy="' + (Y(rows[k][K.h]) - 6).toFixed(1) + '" r="2.8" fill="#c27a00"/>';
  });
  return '<svg class="ch" viewBox="0 0 ' + W + ' ' + H + '" height="' + H + '" role="img" aria-label="ローソク足と移動平均線">' + s + '</svg>';
}
function sub(rows, W, lines, bar, rng, guides) {
  const H = 84, L = 6, Rr = 54, T = 6, B = H - 6, n = rows.length;
  if (!n) return '';
  const idx = lines.map(function (x) { return x[0]; }).concat(bar === null ? [] : [bar]);
  const any = rows.some(function (r) { return idx.some(function (i) { return has(r[i]); }); });
  if (!any) return '<div class="sub">' + NA + '（本数が足りず算出できない）</div>';
  let mn = Infinity, mx = -Infinity;
  if (rng) { mn = rng[0]; mx = rng[1]; }
  else {
    rows.forEach(function (r) { idx.forEach(function (i) { if (has(r[i])) { mn = Math.min(mn, r[i]); mx = Math.max(mx, r[i]); } }); });
    mn = Math.min(mn, 0); mx = Math.max(mx, 0);
  }
  const bw = (W - L - Rr) / n, X = function (k) { return L + bw * (k + 0.5); }, Y = yscale(mn, mx, T, B);
  let s = '';
  (guides || [0]).forEach(function (g) {
    if (g >= mn && g <= mx) {
      const y = Y(g).toFixed(1);
      s += '<line x1="' + L + '" x2="' + (W - Rr) + '" y1="' + y + '" y2="' + y + '" stroke="#e6e8f3"/>'
         + '<text x="' + (W - Rr + 5) + '" y="' + (+y + 3).toFixed(1) + '">' + g + '</text>';
    }
  });
  if (bar !== null) rows.forEach(function (r, k) {
    const v = r[bar];
    if (!has(v)) return;
    const y0 = Y(0), y = Y(v);
    s += '<rect x="' + (X(k) - bw * 0.3).toFixed(1) + '" y="' + Math.min(y, y0).toFixed(1) + '" width="' + (bw * 0.6).toFixed(1)
       + '" height="' + Math.max(0.5, Math.abs(y - y0)).toFixed(1) + '" fill="#c9cde6"/>';
  });
  lines.forEach(function (m) {
    s += '<path d="' + pathOf(rows, m[0], X, Y) + '" fill="none" stroke="' + m[1] + '" stroke-width="1.3"/>';
  });
  return '<svg class="ch" viewBox="0 0 ' + W + ' ' + H + '" height="' + H + '" role="img">' + s + '</svg>';
}
// tf = 'd'（日足）/ 'w'（週足）。S高日の帯と「S高後の高値」の線は日足だけに引く
function drawCharts(code, tf, peak) {
  const box = document.getElementById('chbox');
  if (!box) return;
  document.querySelectorAll('#dw .tfb button').forEach(function (b) {
    b.classList.toggle('on', b.getAttribute('data-tf') === tf);
  });
  const d = DATA[code] || {}, ch = d.chart || {}, rows = ch[tf] || [];
  if (!rows.length) { box.innerHTML = '<div class="unset">チャートデータ不足（新規上場等）</div>'; return; }
  const W = Math.max(320, Math.floor(box.clientWidth || 680));
  const u = (tf === 'w') ? '週' : '日', last = rows[rows.length - 1];
  box.innerHTML = '<div class="cl">ローソク足<i style="background:#e39a1c"></i>5' + u + '線<i style="background:#3d7fd6"></i>25' + u
      + '線<i style="background:#9b6ad6"></i>75' + u + '線<span class="rt">' + (tf === 'w' ? '週足' : '日足') + ' ' + rows.length
      + '本（' + lab(rows[0][K.d]) + '〜' + lab(last[K.d]) + '）終値 ' + (has(last[K.c]) ? tick(last[K.c]) : NA) + '</span></div>'
    + candle(rows, tf === 'd' ? d.shd : null, tf === 'd' ? peak : null, W)
    + '<div class="cl">MACD<i style="background:#e39a1c"></i>MACD<i style="background:#d8442f"></i>シグナル<i style="background:#c9cde6"></i>ヒストグラム</div>'
    + sub(rows, W, [[K.macd, '#e39a1c'], [K.sig, '#d8442f']], K.hist, null, [0])
    + '<div class="cl">RCI<i style="background:#e39a1c"></i>9<i style="background:#3d7fd6"></i>26</div>'
    + sub(rows, W, [[K.rci9, '#e39a1c'], [K.rci26, '#3d7fd6']], null, [-100, 100], [-80, 0, 80]);
}
</script>"""

_TABLE_JS = r"""<script>
// ---- 層A: 一覧 -------------------------------------------------------------
// 既定の並びは Python 側（render の sorted）で確定済みで、ROWS はその順で出力されている。
// 見出しをクリックするまで JS では並べ替えない（既定順の正しさをテストで固定できるようにするため）。
const st = {stage: 'all', kind: '', mkt: '', mcl: '', q: '', man: false, noTb: false,
            noEarn: false, liq: false, sortK: null, sortDir: 1, sel: null, tf: 'd'};
let cur = [];
const NAH = '<span class="na">' + NA + '</span>';
function esc(s) {
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function fx(v, nd, suf) { return has(v) ? Number(v).toFixed(nd) + (suf || '') : NAH; }
function pct(v) {   // 0.4% を「0%」と丸めない（「—」と紛らわしいため）。None は「—」
  return has(v) ? Number(v).toFixed(Math.abs(v) < 10 ? 1 : 0) + '%' : NAH;
}
function sg(v, nd, suf) {   // 値動きの向きだけ色を付ける（上げ=緑・下げ=赤）
  if (!has(v)) return NAH;
  return '<span class="' + (v > 0 ? 'up' : (v < 0 ? 'dn' : '')) + '">' + (v > 0 ? '+' : '')
       + Number(v).toFixed(nd) + (suf || '') + '</span>';
}
function sv(v, nd, suf) {   // 符号つき・色なし
  if (!has(v)) return NAH;
  return (v >= 0 ? '+' : '') + Number(v).toFixed(nd) + (suf || '');
}
function yen(v) { return has(v) ? '¥' + Number(v).toLocaleString('ja-JP', {maximumFractionDigits: 1}) : NAH; }
function md(s) { return has(s) ? String(s).slice(5).replace('-', '/') : ''; }
function nfkc(s) { s = String(s || ''); return s.normalize ? s.normalize('NFKC') : s; }
function ku(n) {   // 株数を千株単位で
  return has(n) ? Math.round(n / 1000).toLocaleString('ja-JP') + '千株' : NAH;
}
function dku(n) {  // 買い残の前週比。増減に良し悪しの色は付けない
  if (!has(n)) return NAH;
  return (n > 0 ? '+' : n < 0 ? '−' : '±') + Math.round(Math.abs(n) / 1000).toLocaleString('ja-JP') + '千株';
}
function ox(v) { return v === true ? '○' : v === false ? '×' : NA; }
function ref(s) { return '<div class="ref">' + s + '</div>'; }
function row(rc) {
  for (let i = 0; i < ROWS.length; i++) if (ROWS[i].rc === rc) return ROWS[i];
  return null;
}
function count(f) { return ROWS.filter(f).length; }

const STAGES = [
  ['all', 'すべて', function (r) { return true; }],
  ['d0', '当日', function (r) { return r.since === 0; }],
  ['d1', '1〜5日前', function (r) { return has(r.since) && r.since >= 1 && r.since <= 5; }],
  ['d6', '6日以上前', function (r) { return has(r.since) && r.since >= 6; }]];
function numv(id) {
  const e = document.getElementById(id), v = e ? e.value.trim() : '';
  if (v === '') return null;
  const n = parseFloat(v);
  return isNaN(n) ? null : n;
}
// トグルは決め打ち（代金 LIQ_OKU 億円・決算 EARN_DAYS 営業日）。「数値で絞る」に数値を入れたらそちらを優先する
function liqMin() { const v = numv('f-to'); return v !== null ? v : (st.liq ? LIQ_OKU : null); }
function earnMax() { const v = numv('f-earnd'); return v !== null ? v : (st.noEarn ? EARN_DAYS : null); }
function passes(r) {
  const sd = STAGES.filter(function (s) { return s[0] === st.stage; })[0] || STAGES[0];
  if (!sd[2](r)) return false;
  if (st.kind && r.sk !== st.kind) return false;          // 種別が「—」の行は「すべて」のときだけ出る
  if (st.mkt && r.mk !== st.mkt) return false;
  const m = r.mcl || MATERIAL_UNSET;
  if (st.mcl && m !== st.mcl) return false;
  if (st.man && m === MATERIAL_UNSET) return false;
  if (st.noTb && r.tbh === true) return false;            // 財務が取れない（—）行は隠さない
  const em = earnMax();
  if (em !== null && has(r.ed) && r.ed <= em) return false;   // 決算日が分からない行は隠さない
  const lm = liqMin();
  if (lm !== null && !(has(r.to) && r.to >= lm)) return false; // 代金が出せない行は隠す（従来の f-to と同じ）
  const a = numv('f-ddmin'), b = numv('f-ddmax'), y = numv('f-dry');
  if ((a !== null || b !== null) && !has(r.dd)) return false;
  if (a !== null && r.dd < a) return false;
  if (b !== null && r.dd > b) return false;
  if (y !== null && !(has(r.dry) && r.dry <= y)) return false;
  if (st.q) {
    // 検索は元の名前と表示名（NFKC）の両方に当てる。全角で打っても半角で打っても拾う
    const hay = (r.c + ' ' + r.n + ' ' + (r.dn || '') + ' ' + (r.sec || '')).toLowerCase();
    const q1 = st.q.toLowerCase(), q2 = nfkc(st.q).toLowerCase();
    if (hay.indexOf(q1) < 0 && hay.indexOf(q2) < 0) return false;
  }
  return true;
}

function stageText(r) { return r.since === 0 ? 'きょう' : (has(r.since) ? r.since + '日前' : NA); }
function kindBd(k) {
  // 同系色（青灰）の淡いバッジ。緑=良い/赤=悪い は付けない（どちらが有利かは未検証）
  if (!has(k)) return NAH;    // H/C が欠損して判定できない日は「—」（「一時」に倒さない）
  return '<span class="bd ' + (k === SH_STICK ? 'k-stick' : 'k-touch') + '">' + esc(k) + '</span>';
}
function matBd(m) {
  if (!m || m === MATERIAL_UNSET) return '<span class="bd m-none">未入力</span>';
  return '<span class="bd ' + (MAT_CLASS[m] || 'm-unk') + '">' + esc(m) + '</span>';
}
function earnHtml(r) {
  if (!has(r.edt)) return '';
  const d = esc(md(r.edt)), est = (r.es && r.es !== '確定') ? '・' + esc(r.es) : '';
  if (!has(r.ed)) return '<span class="sub">決算 ' + d + '（過去の日付' + est + '）</span>';
  if (r.ed <= EARN_DAYS) {
    return '<span class="bd w-earn">' + (r.ed === 0 ? '決算 きょう' : '決算まで ' + r.ed + '営業日')
         + '（' + d + est + '）</span>';
  }
  return '<span class="sub">決算 ' + d + (est ? '（' + esc(r.es) + '）' : '') + '</span>';
}
function tbChips(r) {
  const xs = r.tbs || [];
  if (!xs.length) return '<span class="bd w-tb" title="' + esc(r.tb) + '">' + esc(r.tb || 'タブー該当') + '</span>';
  return xs.map(function (x) {
    return '<span class="bd w-tb" title="' + esc(x[1]) + '">' + esc(x[0]) + '</span>';
  }).join(' ');
}
function tbCell(r) {
  // タブーは3値: 財務が取れていない=—／該当なし=空欄／該当=理由（—と空欄を取り違えない）
  if (r.tbh === null || r.tbh === undefined) return '<td class="c-wr na" title="財務データが取れていない">' + NA + '</td>';
  if (!r.tbh) return '<td class="c-wr"></td>';
  return '<td class="c-wr">' + tbChips(r) + '</td>';
}
function spark(r) {
  const a = r.sp;
  if (!a || a.length < 2) return NAH;
  const w = 96, h = 30, p = 3;
  const mn = Math.min.apply(null, a), mx = Math.max.apply(null, a);
  const X = function (i) { return p + i * (w - 2 * p) / (a.length - 1); };
  const Y = function (v) { return mx === mn ? h / 2 : p + (mx - v) * (h - 2 * p) / (mx - mn); };
  const pts = a.map(function (v, i) { return X(i).toFixed(1) + ',' + Y(v).toFixed(1); }).join(' ');
  let mk = '';
  if (has(r.si) && r.si >= 0 && r.si < a.length) {
    const x = X(r.si).toFixed(1);
    mk = '<line class="spm" x1="' + x + '" x2="' + x + '" y1="1" y2="' + (h - 1) + '"/>'
       + '<circle class="spd" r="2.6" cx="' + x + '" cy="' + Y(a[r.si]).toFixed(1) + '"/>';
  }
  // 監視ページ（平行線）だけ: sb＝平行線の帯の始まり・sd＝波の日の点・sl＝説明。index.html の行には無いので出力は今までと同じ
  let bg = '';
  if (has(r.sb) && r.sb >= 0 && r.sb < a.length) {
    const x0 = Math.max(p, X(r.sb) - (w - 2 * p) / (a.length - 1) / 2);
    bg = '<rect class="spb" x="' + x0.toFixed(1) + '" y="1" width="' + Math.max(1, w - p - x0).toFixed(1) + '" height="' + (h - 2) + '"/>';
  }
  (r.sd || []).forEach(function (i) {
    if (i >= 0 && i < a.length) mk += '<circle class="spd" r="2.2" cx="' + X(i).toFixed(1) + '" cy="' + Y(a[i]).toFixed(1) + '"/>';
  });
  return '<svg class="spark" width="' + w + '" height="' + h + '" role="img" aria-label="' + (r.sl ? esc(r.sl) : 'S高日から当日までの終値') + '">'
       + bg + '<polyline points="' + pts + '"/>' + mk + '<circle class="spe" r="2.2" cx="' + X(a.length - 1).toFixed(1)
       + '" cy="' + Y(a[a.length - 1]).toFixed(1) + '"/></svg>';
}
const COLS = [
  {k: null,    t: '銘柄',          cls: ''},
  {k: 'since', t: 'ストップ高',    cls: ''},
  {k: null,    t: 'S高後の値動き', cls: 'c-sp'},
  {k: 'dd',    t: '高値から',      cls: ''},
  {k: 'dry',   t: '出来高の枯れ',  cls: ''},
  {k: 'to',    t: '代金(20日)',    cls: 'c-to'},
  {k: 'ch',    t: '株価',          cls: ''},
  {k: 'mcl',   t: '材料・決算',    cls: ''},
  {k: null,    t: '注意',          cls: 'c-wr'}
];
function rowHtml(r) {
  const ddw = has(r.dd) ? Math.min(100, Math.abs(r.dd) / 60 * 100) : 0;   // None はバー幅0（0% とは出さない）
  const dw = has(r.dry) ? Math.min(100, r.dry) : 0;
  const eh = earnHtml(r);
  return '<tr data-rc="' + esc(r.rc) + '" class="' + (r.tbh === true ? 'tb ' : '') + (st.sel === r.rc ? 'sel' : '') + '">'
    + '<td class="nm"><b title="' + esc(r.n) + '">' + esc(r.dn || r.n) + '</b><span class="sub">' + esc(r.c) + ' ・ ' + esc(r.mk)
    + (r.sec ? ' ・ ' + esc(r.sec) : '') + '</span></td>'
    + '<td><span class="big">' + (has(r.sh) ? esc(md(r.sh)) : NAH) + '</span> <span class="sub">' + esc(stageText(r)) + '</span><br>' + kindBd(r.sk) + '</td>'
    + '<td class="c-sp">' + spark(r) + '</td>'
    + '<td><span class="big">' + fx(r.dd, 1, '%') + '</span><div class="bar dd"><span style="width:' + ddw.toFixed(1) + '%"></span></div>'
    + '<span class="sub">高値から ' + (has(r.dp) ? r.dp + '日' : NA) + '</span></td>'
    + '<td><span class="big">' + pct(r.dry) + '</span><div class="bar dry' + (has(r.dry) && r.dry > 100 ? ' over' : '') + '"><span style="width:'
    + dw.toFixed(1) + '%"></span></div><span class="sub">5日平均 ' + pct(r.dry5) + '</span></td>'
    + '<td class="c-to num">' + (has(r.to) ? '<span class="' + (r.to < LIQ_OKU ? 'na' : '') + '">' + Number(r.to).toFixed(1) + '億</span>' : NAH) + '</td>'
    + '<td class="num"><b>' + yen(r.p) + '</b><br>' + sg(r.ch, 2, '%') + '</td>'
    + '<td>' + matBd(r.mcl) + (eh ? '<br>' + eh : '') + '</td>'
    + tbCell(r) + '</tr>';
}
function cmp(a, b) {
  const k = st.sortK, va = a[k], vb = b[k];
  const na = !has(va), nb = !has(vb);
  if (na && nb) return 0;
  if (na) return 1;              // 値が無い行は向きによらず最後
  if (nb) return -1;
  if (typeof va === 'string') return va.localeCompare(vb, 'ja') * st.sortDir;
  return (va - vb) * st.sortDir;
}
function draw() {
  document.getElementById('thead').innerHTML = COLS.map(function (c) {
    const ar = (c.k && st.sortK === c.k) ? ' <span class="ar">' + (st.sortDir > 0 ? '▲' : '▼') + '</span>' : '';
    return '<th class="' + (c.k ? 's ' : '') + c.cls + '"' + (c.k ? ' data-k="' + c.k + '" title="クリックで並べ替え（昇順→降順→既定の並び）"' : '')
         + '>' + c.t + ar + '</th>';
  }).join('');
  cur = ROWS.filter(passes);
  if (st.sortK) cur = cur.slice().sort(cmp);   // 見出しを押すまでは Python 側の既定の並びのまま
  document.getElementById('tbody').innerHTML = cur.length ? cur.map(rowHtml).join('')
    : '<tr><td colspan="' + COLS.length + '" class="empty">' + (ROWS.length
        ? '該当なし。条件に合う銘柄がない（「リセット」で全 ' + ROWS.length + ' 件に戻せる）。'
        : '該当なし（直近' + SH_WINDOW + '営業日にストップ高をつけた銘柄が無い）。') + '</td></tr>';
  document.getElementById('cnt').textContent = '表示 ' + cur.length + ' / ' + ROWS.length + ' 件';
  segs();
}
function seg(id, items, key) {
  const el = document.getElementById(id);
  if (!el) return;
  el.innerHTML = items.map(function (it) {
    const on = st[key] === it[0];
    return '<button type="button" data-v="' + esc(it[0]) + '" class="' + (on ? 'on' : '') + '" aria-pressed="' + on + '">'
         + esc(it[1]) + '<b>' + it[2] + '</b></button>';
  }).join('');
}
function fmtN(v) { return String(Math.round(v * 100) / 100); }
function segs() {
  seg('seg-stage', STAGES.map(function (s) { return [s[0], s[1], count(s[2])]; }), 'stage');
  const ks = SH_KINDS.filter(function (k) {
    return ROWS.some(function (r) { return r.sk === k; });
  });
  seg('seg-kind', [['', 'すべて', ROWS.length]].concat(ks.map(function (k) {
    return [k, k, count(function (r) { return r.sk === k; })];
  })), 'kind');
  const mk = [];
  ROWS.forEach(function (r) { if (r.mk && mk.indexOf(r.mk) < 0) mk.push(r.mk); });
  mk.sort();
  seg('seg-mkt', [['', 'すべて', ROWS.length]].concat(mk.map(function (m) {
    return [m, m, count(function (r) { return r.mk === m; })];
  })), 'mkt');
  // トグルの見た目は「実際に効いている閾値」に合わせる（数値を入れたらトグルも入る）
  const lm = liqMin(), em = earnMax();
  const on = {man: st.man, noTb: st.noTb, noEarn: em !== null, liq: lm !== null};
  document.querySelectorAll('.tg').forEach(function (e) {
    const v = !!on[e.getAttribute('data-k')];
    e.classList.toggle('on', v);
    e.setAttribute('aria-pressed', String(v));
  });
  document.getElementById('tg-earn-n').textContent = em !== null ? fmtN(em) : EARN_DAYS;
  document.getElementById('tg-liq-n').textContent = lm !== null ? fmtN(lm) : LIQ_OKU;
}
function kpis() {
  const n = ROWS.length, d0 = count(STAGES[1][2]);
  const stick = count(function (r) { return r.sk === SH_STICK; });
  const touch = count(function (r) { return r.sk === SH_TOUCH; });
  const unk = n - stick - touch;
  const man = ROWS.filter(function (r) { return (r.mcl || MATERIAL_UNSET) !== MATERIAL_UNSET; });
  const by = {};
  man.forEach(function (r) { by[r.mcl] = (by[r.mcl] || 0) + 1; });
  const es = ROWS.filter(function (r) { return has(r.ed) && r.ed <= EARN_DAYS; });
  const tb = count(function (r) { return r.tbh === true; });
  const k = [
    ['直近' + SH_WINDOW + '営業日にS高', n, '件', 'うち きょうS高 ' + d0 + '件'],
    ['S高の種別', stick, SH_STICK, SH_TOUCH + '（引けで戻された） ' + touch + '件' + (unk ? '・判定できない ' + unk + '件' : '')],
    ['材料を入力済み', man.length, '件', Object.keys(by).map(function (x) { return x + ' ' + by[x]; }).join('・') || 'まだ無い'],
    ['注意', es.length, '件が決算' + EARN_DAYS + '営業日以内',
     (es.length ? es.map(function (r) { return r.dn || r.n; }).join('・') + ' ／ ' : '') + 'タブー該当 ' + tb + '件']];
  document.getElementById('kpis').innerHTML = k.map(function (x) {
    return '<div class="kpi"><div class="l">' + esc(x[0]) + '</div><div class="v">' + x[1] + '<small>' + esc(x[2])
         + '</small></div><div class="s">' + esc(x[3]) + '</div></div>';
  }).join('');
}

// ---- 層B: 銘柄カード（右から出るパネル。チャートで見えない情報を読む順に並べる） ----------
function secMat(r, c) {
  let h = '<div class="sec"><h3><span class="n">1</span>材料 <span class="hint">なぜストップ高になったか・続くか（手入力）</span></h3>';
  const m = r.mcl || MATERIAL_UNSET, eh = earnHtml(r);
  h += '<div>' + matBd(m) + (eh ? ' ' + eh : '') + '</div>';
  if (c.material) h += '<div class="mat">' + esc(c.material) + '</div>';
  else h += '<div class="unset">未入力。TDnet・株探などで材料を確認して <b>manual/' + esc(r.c)
          + '.yaml</b> の material に書くと、ここと一覧に出る。</div>';
  if (c.continuity || c.note) {
    h += '<div class="kv">';
    if (c.continuity) h += '<span>継続性</span><b>' + esc(c.continuity) + '</b>';
    if (c.note) h += '<span>メモ</span><b>' + esc(c.note) + '</b>';
    h += '</div>';
  }
  h += ref('材料の中身はJ-Quants非配信。TDnet/EDINET で確認して手入力する。「' + MATERIAL_UNSET + '」は手入力待ち。');
  return h + '</div>';
}
function secChart() {
  return '<div class="sec"><h3><span class="n">2</span>チャート <span class="hint">黄色の帯がS高日・点線がS高後の高値（日足）</span>'
       + '<span class="tfb"><button type="button" data-tf="d">日足</button><button type="button" data-tf="w">週足</button></span></h3>'
       + '<div id="chbox"></div></div>';
}
function hbar(label, n, v, mxs, col) {
  return '<div class="hb"><span>' + label + ' ' + (n || 0) + '日</span><div class="b"><span style="width:'
       + (has(v) ? (v / mxs * 100).toFixed(1) : 0) + '%;background:' + col + '"></span></div><span class="num">' + ku(v) + '</span></div>';
}
function secSupply(r, c) {
  const vp = c.vol_profile || [], vs = c.vol_split || {}, m = c.margin || {}, ws = m.weeks || [], s = c.sector || {};
  let h = '<div class="sec"><h3><span class="n">3</span>需給 <span class="hint">出来高は枯れたか・信用の買いは溜まっていないか</span></h3><div class="g2"><div>';
  h += '<b>出来高（S高日=100）</b>';
  if (vp.length) {
    const mx = Math.max(100, Math.max.apply(null, vp.map(function (p) { return has(p.pct) ? p.pct : 0; })));
    h += '<div class="vp">' + vp.map(function (p, i) {
      const cls = p.sh ? 'sh' : (i === vp.length - 1 ? 'now' : '');
      const ht = has(p.pct) ? Math.max(2, p.pct / mx * 100) : 0;
      return '<div class="' + cls + '" style="height:' + ht.toFixed(1) + '%" title="' + esc(p.d) + ' '
           + (has(p.pct) ? p.pct.toFixed(1) + '%' : NA) + '"></div>';
    }).join('') + '</div><div class="vpl">' + vp.map(function (p) {
      return '<span>' + esc(String(p.d).slice(3)) + '</span>';
    }).join('') + '</div><div class="sub">橙＝S高日・黒＝きょう（' + pct(r.dry) + '）</div>';
  } else {
    h += '<div class="unset">' + NA + '（S高日が日足に無い）</div>';
  }
  const mxs = Math.max(vs.down_avg || 0, vs.up_avg || 0, 1);
  h += '<div style="margin-top:10px"><b>下げた日と上げた日の平均出来高</b>'
     + hbar('下げた日', vs.down_n, vs.down_avg, mxs, 'var(--dn)') + hbar('上げた日', vs.up_n, vs.up_avg, mxs, 'var(--up)') + '</div>';
  h += ref('棒は直近10営業日。S高日が10営業日より前なら<b>基準の100%の棒は画面に出ない</b>（基準はS高日のまま）。'
         + '下げた日／上げた日は S高日の翌日以降を前日比の符号で分けただけの実測値で、前日比ちょうど0の日はどちらにも数えない。'
         + '「枯れている＝買い」ではない。B群の検証を通すまで判断材料の一つとして見る。');
  h += '</div><div><b>信用残（週末時点・直近3週）</b>';
  const lt = m.latest || null;   // 取得できたいちばん新しい行（表の最後と同じ日なら null）
  if (ws.length) {
    // 前週比にも値が入るので、この表だけセルの左右の余白を詰める（1400px で折り返さない）
    h += '<table class="m mg"><thead><tr><th>週末</th><th>買い残</th><th>前週比</th><th>売り残</th><th>倍率</th></tr></thead><tbody>'
       + ws.map(function (w) {
           return '<tr><td>' + esc(md(w.date)) + '</td><td>' + ku(w.long) + '</td><td>' + dku(w.d_long) + '</td><td>'
                + ku(w.short) + '</td><td>' + fx(w.ratio, 2, '倍') + '</td></tr>';
         }).join('') + '</tbody></table>';
  } else if (lt) {
    h += '<div class="unset">週末の行はまだ無い（取得できた行はすべて基準日の週の途中）</div>';
  }
  if (ws.length || lt) {
    if (lt) {   // 最新の行は1行の文（ラベルと値を続けて流す。語の途中では折り返さない）
      h += '<div class="kv" style="display:block;word-break:keep-all"><span>最新 ' + esc(md(lt.date))
         + (has(lt.pub) ? '（公表 ' + esc(md(lt.pub)) + '）' : '') + '</span> '
         + '<b>買い残 ' + ku(lt.long) + '（先週末比 ' + dku(lt.d_long) + '）・売り残 ' + ku(lt.short)
         + '・倍率 ' + fx(lt.ratio, 2, '倍') + '</b></div>';
    }
    let kv = '';
    if (ws.length) kv += '<span>信用倍率 前週比</span><b>' + sv(ws[ws.length - 1].d_ratio, 2, '倍') + '</b>';
    if (has(m.float_pct)) {
      kv += '<span>買い残÷浮動株</span><b class="' + (m.float_pct >= 10 ? 'warn' : '') + '">' + m.float_pct.toFixed(1) + '%'
          + (m.float_pct >= 25 ? ' ⚠強' : m.float_pct >= 10 ? ' ⚠' : '') + '</b>';
    }
    if (kv) h += '<div class="kv">' + kv + '</div>';
  } else {
    h += '<div class="unset">' + NA + '（' + esc(m.reason || '取得不可') + '）</div>';
  }
  h += ref('信用倍率＝買い残÷売り残。<b>日証金の貸借倍率とは別物</b>（日証金分はJ-Quants非配信）。'
         + '買い残÷浮動株は最新の行の買い残で計算し、浮動株を手入力した銘柄だけ出す（<b>10%以上で⚠・25%以上で⚠強</b>）。'
         + '2026-09-28 から日次の行が配信されている。表は週末どうしの比較、最新は取得できたいちばん新しい日。'
         + '日付は申込日で、公表はその翌営業日（J-Quants への反映は16時ごろ）。日次の実行の時点では基準日の当日分はまだ無いので、当日の需給ではない。'
         + '週末はその週の最後の行（金曜が休場ならその前の営業日）で、基準日の週は金曜の行があるときだけ表に入れる。'
         + '「前週比」は1週ちょうど前の週がある場合だけ出す（週が抜けていれば' + NA + '）。「先週末比」は最新の行と先週の週末の差（先週の週末が無ければ' + NA + '）。'
         + '株式分割・併合があっても株数は遡って調整されない（J-Quants の仕様）ので、その前後の前週比は跳ぶ。');
  h += '<div class="kv"><span>33業種</span><b>' + (s.name ? esc(s.name) : NAH) + '</b>'
     + '<span>同業種で当日 +' + (s.thr || 3) + '%以上</span><b>' + (has(s.hot) ? s.hot + ' / ' + s.total + '銘柄' : NAH) + '</b></div>';
  h += ref('同業種の本数は全市場の同じ33業種で、自分自身を除いた母数。');
  return h + '</div></div></div>';
}
function tile(l, v, cls) { return '<div><div class="l">' + l + '</div><div class="v ' + (cls || '') + '">' + v + '</div></div>'; }
function secFunda(r, c) {
  const f = c.funda || {}, e = c.earn || {};
  let h = '<div class="sec"><h3><span class="n">4</span>位置と財務</h3><div class="pos">'
        + String(c.pos || NA).split('・').filter(Boolean).map(function (x) { return '<span>' + esc(x) + '</span>'; }).join('') + '</div>';
  h += '<div class="fg">'
     + tile('自己資本比率', fx(f.eqar, 1, '%'), (has(f.eqar) && f.eqar <= TABOO_EQ_MAX) ? 'warn' : '')
     + tile('営業利益率', has(f.opm) ? (f.opm * 100).toFixed(1) + '%' : NAH)
     + tile('ROE', fx(f.roe, 1, '%'))
     + tile('時価総額', fx(f.cap, 1, '億'))
     + tile('増益', has(f.trend) ? esc(f.trend) : NAH)
     + tile('直近5日安値（終値）', yen(f.stop_loss))
     + tile('代金(20日平均)', fx(r.to, 1, '億'))
     + tile('出来高倍(20日平均比)', fx(f.volx, 1, '倍'))
     + '</div>';
  h += '<div class="kv"><span>決算日</span><b>'
     + (has(e.date) ? esc(e.date) + '（' + esc(e.src || NA) + '）' + (has(e.bdays) ? ' あと ' + e.bdays + '営業日' : '・過去の日付') : NAH) + '</b>'
     + '<span>P.O. / MACD</span><b>' + ox(f.po) + ' / ' + ox(f.macd) + '</b>'
     + (r.tbh === true ? '<span>タブー</span><b class="warn">' + esc(c.taboo || r.tb) + '</b>' : '')
     + '</div>';
  h += ref('P.O.＝株価＞5日線＞25日線＞75日線＞200日線の並び、MACD＝MACD がシグナルより上（○／×）。どちらも事実の表示で、判定ではない。'
         + '決算日は手入力（manual の earnings_date）が主。API は翌営業日発表分しか返さない。');
  return h + '</div>';
}
function beforeHtml(b) {
  // 今回のS高の前（2026-12-18 追加・表示のみ）。計算できない項目は「—」（0 と書かない）
  b = b || {};
  const pv = b.prev, items = [];
  items.push('前60営業日の値幅 ' + (has(b.quiet_pct) ? pct(b.quiet_pct) : NAH));
  items.push('直前の平行線 ' + (has(b.flat) ? b.flat + '営業日' + (b.flat_open ? '以上（取得した日足の最初から）' : '') : NAH));
  items.push('今回の波 ' + (has(b.nsh) ? b.nsh + '日（' + esc(md(b.t0)) + '〜）' : NAH));
  items.push('前回の波 ' + (!has(b.t0) ? NAH : pv ? esc(pv.te) + '（今回の波の' + pv.gap + '営業日前）'
                                      : 'なし（取得した日足 ' + b.bars + '本の中）'));
  if (pv) items.push(pv.half === true ? '前回の山から上げ幅の半分以上を戻した'
                   : pv.half === false ? '前回の山から上げ幅の半分は戻していない' : '前回の波からの形 ' + NAH);
  return '<div style="margin-bottom:10px"><b>今回のS高の前</b><div class="pos" style="margin-top:6px">'
       + items.map(function (x) { return '<span>' + x + '</span>'; }).join('') + '</div>'
       + ref((BEFORE_NOTE ? esc(BEFORE_NOTE) + '。' : '')
             + '波＝S高日どうしの間隔が5営業日以内のまとまり（下の表のエピソード〔20営業日の区切り〕とは別の数え方）。'
             + '値幅＝波の開始日の前60営業日の 最高値÷最安値−1。平行線＝波の開始日の前日から遡って、終値が15%の幅に収まり続けた営業日数。'
             + '前回の波の「何営業日前」は、その波の最後の S高日から今回の波の最初の S高日まで。') + '</div>';
}
function secEp(r, c) {
  const e = c.episodes || [];
  let h = '<div class="sec"><h3><span class="n">5</span>この銘柄の過去のS高 <span class="hint">参考のみ・予測に使わない</span></h3>';
  h += beforeHtml(c.before);
  h += '<b>過去2年のS高エピソード</b>';
  if (!e.length) h += '<div class="sub">過去2年に完了したS高エピソードなし</div>';
  else h += '<table class="m"><thead><tr><th>S高日</th><th>その後の最大の押し</th><th>最大の押しから5営業日後</th></tr></thead><tbody>'
          + e.map(function (x) { return '<tr><td>' + esc(x.d) + '</td><td>' + fx(x.dd, 1, '%') + '</td><td>' + sg(x.r5, 1, '%') + '</td></tr>'; }).join('')
          + '</tbody></table>';
  h += ref('<b>参考のみ・予測に使わない。</b>同一銘柄の過去2年のS高について、S高日から20営業日以内で'
         + '<b>その時点までの高値からの下押しが最も深かった値</b>と、<b>その日を起点にした</b>5営業日後の騰落を並べただけ。'
         + '件数が少なく、地合いも違う。');
  return h + '</div>';
}
// ---- P3: 判断ログ ----------------------------------------------------------
function pnlHtml(o, action) {
  if (!o) return '<span class="muted">' + NA + '</span>';
  if (o.status === 'pending') return '<span class="muted">経過待ち（あと' + o.left + '営業日）</span>';
  if (o.status !== 'done') return '<span class="muted">' + NA + '（' + esc(o.reason || '不明') + '）</span>';
  if (o.entry === null || o.entry === undefined || o.exit === null || o.exit === undefined) {
    return '<span class="muted">' + NA + '</span>';
  }
  // 見送りは「買っていたらこう動いた」なので、良し悪しの色は付けない
  const cls = (action === 'skip') ? 'muted' : (o.pnl_pct >= 0 ? 'good' : 'warn');
  return '<b class="' + cls + '">' + sv(o.pnl_pct, 2, '%') + '</b>'
       + (action === 'skip' ? '<span class="muted">(見送り後の値動き)</span>' : '')
       + ' <span class="muted">(' + esc(o.base_date) + ' ' + o.entry.toFixed(0)
       + ' → ' + esc(o.exit_date) + ' ' + o.exit.toFixed(0) + ')</span>';
}
function decRows(list) {
  return list.map(function (d) {
    return '<tr><td>' + esc(d.date) + '</td><td>' + esc(d.code) + '</td><td>'
         + (d.action === 'buy' ? '買う' : d.action === 'skip' ? '見送り' : esc(d.action))
         + '</td><td>' + esc(d.reason) + '</td><td>' + pnlHtml(d.outcome, d.action) + '</td></tr>';
  }).join('');
}
function decTable(list) {
  return '<table class="m dl"><thead><tr><th>判断日</th><th>コード</th><th>判断</th><th>理由</th><th>'
       + DECISION_HOLD + '営業日後</th></tr></thead><tbody>' + decRows(list) + '</tbody></table>';
}
function secDecision(code, disp) {
  const mine = DECISIONS.filter(function (d) { return d.code === disp; });
  let h = '<div class="sec log"><h3><span class="n">6</span>判断を記録する <span class="hint">買う／見送りを自分で記録し、'
        + DECISION_HOLD + '営業日後の終値と自動で突き合わせる（判断ログ）</span></h3>';
  h += '<div><label><input type="radio" name="dact" value="buy" checked> 買う</label> '
     + '<label><input type="radio" name="dact" value="skip"> 見送り</label></div>';
  h += '<input type="text" id="d-reason" placeholder="理由（例: 25MA到達＋枯れ比18%で反発）">';
  h += '<div class="filt"><label>判断日 <input type="date" id="d-date" value="' + esc(TARGET) + '"></label>'
     + '<label>建値 <input type="number" id="d-price" step="1" placeholder="空なら終値"></label>'
     + '<button type="button" class="ib" id="d-copy" data-code="' + esc(disp) + '">JSON行をコピー</button></div>'
     + '<code id="d-msg"></code>';
  h += mine.length ? decTable(mine) : '<div class="sub" style="margin-top:8px">この銘柄の記録はまだ無い</div>';
  h += ref('<b>貼り方</b>: GitHub 上で <code>docs/data/decisions.json</code> を開き、'
         + '<code>"decisions": [</code> の<b>直後</b>にコピーした1行を貼る（既に行があるなら、'
         + '貼った行の<b>末尾にカンマ</b>を足す）。Pages から直接は書き込めないのでこの手順になる。'
         + '次回の実行で' + DECISION_HOLD + '営業日後の終値と突き合わせて損益が入る。'
         + '判断日は既定でデータ基準日（' + esc(TARGET) + '）。建値を空にすると判断日の終値を建値とみなす。'
         + '<b>JSONが壊れていると判断ログは丸ごと空になる</b>ので、貼ったあと画面に出るか確認すること。');
  return h + '</div>';
}
function wireDecision() {
  const btn = document.getElementById('d-copy');
  if (!btn) return;
  btn.onclick = function () {
    const act = document.querySelector('input[name="dact"]:checked');
    const price = document.getElementById('d-price').value.trim();
    const dateEl = document.getElementById('d-date');
    const row = {date: (dateEl && dateEl.value) ? dateEl.value : TARGET,
                 code: btn.getAttribute('data-code'),
                 action: act ? act.value : 'buy',
                 reason: document.getElementById('d-reason').value.trim()};
    if (price !== '') row.price = parseFloat(price);
    // 末尾カンマは付けない。配列の末尾に貼られると JSON が壊れ、判断ログが丸ごと消えるため
    const text = JSON.stringify(row);
    const msg = document.getElementById('d-msg');
    const done = function (ok) { msg.textContent = ok ? 'コピーした: ' + text : text; };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { done(true); },
                                               function () { done(false); });
    } else { done(false); }
  };
}

function stepTile(l, v, s) { return '<div class="step"><div class="l">' + l + '</div><div class="v">' + v + '</div><div class="s">' + s + '</div></div>'; }
function renderCard(code) {
  const dw = document.getElementById('dw'), r = row(code);
  if (!r) { dw.innerHTML = ''; return; }
  const c = (DATA[code] && DATA[code].card) || {};
  dw.innerHTML = '<div class="dh"><div><h2 title="' + esc(r.n) + '">' + esc(r.dn || r.n) + '</h2><span class="sub">' + esc(r.c) + ' ・ ' + esc(r.mk)
    + (r.sec ? ' ・ ' + esc(r.sec) : '') + '</span></div><div class="sp"></div><div style="text-align:right"><div class="px">' + yen(r.p) + '</div>'
    + sg(r.ch, 2, '%') + '</div><div class="dbt"><button type="button" class="ib" id="d-prev" title="前の銘柄（←）">←</button>'
    + '<button type="button" class="ib" id="d-next" title="次の銘柄（→）">→</button>'
    + '<button type="button" class="ib" id="d-x" title="閉じる（Esc）">閉じる ✕</button></div></div>'
    + '<div class="steps">'
    + stepTile('ストップ高', has(r.sh) ? esc(md(r.sh)) : NAH, kindBd(r.sk) + ' ' + esc(stageText(r)))
    + stepTile('S高後の高値', yen(r.pk), has(r.pkd) ? esc(md(r.pkd)) : '')
    + stepTile('いま（高値から）', fx(r.dd, 1, '%'), yen(r.p) + (has(r.dp) ? ' ・ ' + r.dp + '日経過' : ''))
    + stepTile('出来高（S高日比）', fx(r.dry, 1, '%'), '5日平均 ' + fx(r.dry5, 1, '%'))
    + '</div>'
    + secMat(r, c) + secChart() + secSupply(r, c) + secFunda(r, c) + secEp(r, c) + secDecision(code, r.c);
  wireDecision();
  document.getElementById('d-x').onclick = closeRow;
  document.getElementById('d-prev').onclick = function () { stepRow(-1); };
  document.getElementById('d-next').onclick = function () { stepRow(1); };
  dw.querySelectorAll('.tfb button').forEach(function (b) {
    b.onclick = function () { st.tf = b.getAttribute('data-tf'); drawCharts(code, st.tf, r.pk); };
  });
}
function openRow(code) {
  if (!row(code)) return;
  st.sel = code; st.tf = 'd';
  renderCard(code);
  const dw = document.getElementById('dw');
  dw.classList.add('on'); dw.setAttribute('aria-hidden', 'false');
  document.getElementById('ov').classList.add('on');
  dw.scrollTop = 0;
  drawCharts(code, st.tf, row(code).pk);
  document.querySelectorAll('#tbody tr[data-rc]').forEach(function (tr) {
    tr.classList.toggle('sel', tr.getAttribute('data-rc') === code);
  });
}
function closeRow() {
  const dw = document.getElementById('dw');
  dw.classList.remove('on'); dw.setAttribute('aria-hidden', 'true');
  document.getElementById('ov').classList.remove('on');
}
function stepRow(dlt) {
  let i = -1;
  for (let k = 0; k < cur.length; k++) if (cur[k].rc === st.sel) { i = k; break; }
  if (i < 0) return;
  const j = i + dlt;
  if (j >= 0 && j < cur.length) openRow(cur[j].rc);
}

(function init() {
  const ms = [];
  ROWS.forEach(function (r) { const m = r.mcl || MATERIAL_UNSET; if (ms.indexOf(m) < 0) ms.push(m); });
  ms.sort();
  document.getElementById('f-mcl').innerHTML = '<option value="">すべて</option>' + ms.map(function (m) {
    return '<option value="' + esc(m) + '">' + esc(m === MATERIAL_UNSET ? '未入力' : m) + '</option>';
  }).join('');
  document.getElementById('tbody').addEventListener('click', function (e) {
    const tr = e.target.closest('tr[data-rc]');
    if (tr) openRow(tr.getAttribute('data-rc'));
  });
  document.getElementById('thead').addEventListener('click', function (e) {
    const th = e.target.closest('th.s');
    if (!th) return;
    const k = th.getAttribute('data-k');
    if (st.sortK === k) {
      if (st.sortDir === 1) st.sortDir = -1; else { st.sortK = null; st.sortDir = 1; }
    } else { st.sortK = k; st.sortDir = 1; }
    draw();
  });
  [['seg-stage', 'stage'], ['seg-kind', 'kind'], ['seg-mkt', 'mkt']].forEach(function (p) {
    document.getElementById(p[0]).addEventListener('click', function (e) {
      const b = e.target.closest('button');
      if (!b) return;
      st[p[1]] = b.getAttribute('data-v');
      draw();
    });
  });
  document.querySelectorAll('.tg').forEach(function (e) {
    const k = e.getAttribute('data-k');
    const flip = function () {
      if (k === 'liq' || k === 'noEarn') {
        const id = (k === 'liq') ? 'f-to' : 'f-earnd';
        const active = (k === 'liq') ? liqMin() !== null : earnMax() !== null;
        if (active) { st[k] = false; document.getElementById(id).value = ''; }   // 入っているなら外す（数値も消す）
        else st[k] = true;
      } else st[k] = !st[k];
      draw();
    };
    e.addEventListener('click', flip);
    e.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); flip(); }
    });
  });
  document.getElementById('f-q').addEventListener('input', function (e) { st.q = e.target.value.trim(); draw(); });
  document.getElementById('f-mcl').addEventListener('change', function (e) { st.mcl = e.target.value; draw(); });
  ['f-ddmin', 'f-ddmax', 'f-dry', 'f-to', 'f-earnd'].forEach(function (id) {
    const el = document.getElementById(id);
    el.addEventListener('input', draw); el.addEventListener('change', draw);
  });
  document.getElementById('f-reset').onclick = function () {
    Object.assign(st, {stage: 'all', kind: '', mkt: '', mcl: '', q: '', man: false, noTb: false,
                       noEarn: false, liq: false, sortK: null, sortDir: 1});
    ['f-q', 'f-ddmin', 'f-ddmax', 'f-dry', 'f-to', 'f-earnd', 'f-mcl'].forEach(function (id) {
      const el = document.getElementById(id); if (el) el.value = '';
    });
    draw();
  };
  document.getElementById('ov').onclick = closeRow;
  document.addEventListener('keydown', function (e) {
    if (!document.getElementById('dw').classList.contains('on')) return;
    const tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    if (e.key === 'Escape') closeRow();
    else if (e.key === 'ArrowLeft') stepRow(-1);
    else if (e.key === 'ArrowRight') stepRow(1);
  });
  let rz = null;
  window.addEventListener('resize', function () {
    if (!st.sel || !document.getElementById('dw').classList.contains('on')) return;
    clearTimeout(rz);
    rz = setTimeout(function () { const r = row(st.sel); drawCharts(st.sel, st.tf, r ? r.pk : null); }, 150);
  });
  const dl = document.getElementById('declog');
  if (dl) {
    const err = DECISION_ERROR
      ? '<div class="warn" style="margin-bottom:6px">⚠ ' + esc(DECISION_ERROR) + '</div>' : '';
    dl.innerHTML = err + (DECISIONS.length
      ? decTable(DECISIONS.slice().reverse())
      : '<div class="muted">まだ1件も記録が無い。'
        + '行をクリックしてカードの「判断ログ」から1行コピーし、'
        + 'GitHub 上で docs/data/decisions.json に貼る。</div>');
  }
  kpis();
  draw();
})();
</script>"""


def _json_script(obj: Any, compact: bool = False) -> str:
    """<script> の中に置くJSON。`</script>` でスクリプトが閉じないようエスケープする。

    社名はAPI由来だが、材料メモは手入力の自由記述なので実際に起こりうる。
    JSON としては \\u003c 等がそのまま元の文字に戻るので、意味は変わらない。
    compact=True は区切りの空白を詰める（チャート系列を持つ DATA だけ。値は同じ）。
    """
    seps = (",", ":") if compact else None
    return (json.dumps(obj, ensure_ascii=False, separators=seps)
            .replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _row_payload(r: Dict[str, Any]) -> Dict[str, Any]:
    """層Aの1行ぶん。キーは短縮名（HTMLの肥大を抑える）。

    先頭の20キーは 2026-09 からの既存キー（値も変えない）。
    後ろの8キーは白カード型（2026-12-02）で足した表示用の値で、latest.json には出さない。
    """
    v = r.get("_view") or {}
    return {"rc": r["raw_code"], "c": r["code"], "n": r.get("name", ""),
            "mk": r.get("market", ""), "sec": r.get("sector", ""),
            "sh": r.get("sh_date"), "sk": r.get("sh_kind"), "dp": r.get("days_from_peak"),
            "dd": r.get("dd_pct"), "dry": r.get("dry_pct"), "dry5": r.get("dry5_pct"),
            "to": r.get("turnover_oku"), "p": r.get("price"), "ch": r.get("change_pct"),
            "cap": r.get("market_cap_oku"), "ed": r.get("earn_bdays"),
            "es": r.get("earn_src"), "mcl": r.get("material_class", MATERIAL_UNSET),
            "tb": r.get("taboo_reason", ""), "tbh": r.get("taboo_hit"),
            # --- 表示用（2026-12-02） ---
            "dn": display_name(r.get("name", "")),            # NFKC の表示名（検索は n と dn の両方）
            "since": v.get("since"),                          # S高日から当日までの本数（当日=0）
            "sp": v.get("sp"), "si": v.get("si"),             # ミニチャートの終値と S高日の位置
            "edt": r.get("earn_date"),                        # 決算日（YYYY-MM-DD）
            "pk": r.get("peak"), "pkd": r.get("peak_date"),   # S高後の高値とその日
            "tbs": taboo_badges(r.get("taboo_reason", ""))}   # タブーの短い表示 [短い, 全文]


def render(target: str, records: List[Dict[str, Any]], crit: Optional[Dict[str, Any]] = None,
           docs: Optional[str] = None, dropped: int = 0,
           decisions: Optional[List[Dict[str, Any]]] = None,
           dec_error: str = ""):
    crit = crit or DEFAULT_CRITERIA
    docs = docs or DOCS_DIR
    os.makedirs(os.path.join(docs, "data"), exist_ok=True)
    # 既定並び: S高日が新しい順 → 出来高枯れ比が低い順（値が無い行は最後）
    records = sorted(records, key=lambda r: (r.get("sh_date") or "",
                                             -(r.get("dry_pct") if r.get("dry_pct")
                                               is not None else 1e9)), reverse=True)
    # latest.json はチャート系列を持たない（同じ内容が index.html に埋まっているため。
    # 入れると1銘柄あたり約78KB＝90銘柄で7MBになり、毎営業日そのままコミットされる）
    decisions = decisions or []
    slim = [{k: v for k, v in r.items() if k not in ("chart", "_series", "_view")}
            for r in records]
    payload = {"generated_at": dt.datetime.now(JST).isoformat(timespec="seconds"),
               "data_date": target, "dropped": dropped, "candidates": slim,
               "decisions": decisions}
    with open(os.path.join(docs, "data", "latest.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    rows_js = _json_script([_row_payload(r) for r in records])
    dec_js = _json_script(decisions)
    dec_err_js = _json_script(dec_error or "")
    # DATA はカード（不変）とチャート。チャートは build_series の出力を CHART_KEYS の順の配列に詰める
    # （キー名を1本ごとに繰り返さないぶん小さくなる。本数は日足 CHART_POINTS・週足は全期間のまま）
    chart_map = {}
    for r in records:
        ch = r.get("chart") or {}
        chart_map[r["raw_code"]] = {
            "name": r.get("name", ""), "code": r["code"],
            "chart": ({"d": pack_chart(ch.get("d")), "w": pack_chart(ch.get("w"))}
                      if isinstance(ch, dict) and ch else {}),
            "shd": (r.get("_view") or {}).get("shd"),      # 日足チャートの中の S高日の位置
            "card": r.get("card", {})}
    data_js = _json_script(chart_map, compact=True)
    gate = bool(crit.get("dip_default_filter"))
    band = list(crit.get("dip_dd_band") or DEFAULT_CRITERIA["dip_dd_band"])
    dry_max = crit.get("dip_dry_max", DEFAULT_CRITERIA["dip_dry_max"])
    earn_days = int(crit.get("earnings_skip_bdays", DEFAULT_CRITERIA["earnings_skip_bdays"]))
    taboo_eq = crit.get("taboo_equity_ratio_max", DEFAULT_CRITERIA["taboo_equity_ratio_max"])
    # ゲートONのときは実際に入力欄へ値を入れ、折りたたみも開いて出す（注記だけONにして絞らない、をやらない）
    v_ddmin = f' value="{band[0]:g}"' if gate else ""
    v_ddmax = f' value="{band[1]:g}"' if gate else ""
    v_dry = f' value="{dry_max:g}"' if gate else ""
    gate_note = (f"下落率・枯れ比の既定フィルタは <b>ON</b>"
                 f"（下落率 {band[0]:g}〜{band[1]:g}% ／ 枯れ比 ≤{dry_max:g}%。"
                 f"criteria.yaml: dip_default_filter）。「リセット」で全件に戻せる。"
                 if gate else
                 "下落率・枯れ比の既定フィルタは <b>OFF</b>。"
                 "<code>backtest_dip.py</code> が「+5%到達率・平均損益とも無選別ベンチ超え」を"
                 "満たすまで既定では絞らない（B群ゲート）。")
    drop_note = (f" ／ <b>解析失敗 {dropped}件</b>（APIエラー等で一覧から欠落）" if dropped else "")
    tokens = {
        "TARGET": target, "GENERATED": dt.datetime.now(JST).strftime("%Y-%m-%d %H:%M"),
        "DROP_NOTE": drop_note, "SH_WINDOW": str(crit.get("sh_window", 20)),
        "EARN_DAYS": str(earn_days), "LIQ_OKU": f"{LIQ_OKU_DEFAULT:g}", "TABOO_EQ": f"{taboo_eq:g}",
        "DETAILS_OPEN": " open" if gate else "",
        "V_DDMIN": v_ddmin, "V_DDMAX": v_ddmax, "V_DRY": v_dry,
        "GATE_NOTE": gate_note, "GATE_ON_BOX": ("<br>" + gate_note) if gate else "",
        "SPARK_BEFORE": str(SPARK_BEFORE), "DECISION_HOLD": str(DECISION_HOLD),
        "NA": NA, "MATERIAL_UNSET": MATERIAL_UNSET, "SH_STICK": SH_STICK, "SH_TOUCH": SH_TOUCH,
        "RAIL": rail_html("./"),
    }
    head = _PAGE_HEAD
    for k, v in tokens.items():
        head = head.replace(f"@@{k}@@", v)
    left = re.findall(r"@@[A-Z_]+@@", head)
    if left:
        raise ValueError(f"テンプレの置き換え漏れ: {sorted(set(left))}")
    mat_class = dict(zip(MATERIAL_CLASSES, ["m-up", "m-deal", "m-theme", "m-unk"]))
    consts = (
        f"const DATA = {data_js};\n"
        f"const ROWS = {rows_js};\n"
        f"const TARGET = {_json_script(target)};\n"
        f"const MATERIAL_UNSET = {_json_script(MATERIAL_UNSET)};\n"
        f"const SH_STICK = {_json_script(SH_STICK)};\n"
        f"const SH_TOUCH = {_json_script(SH_TOUCH)};\n"
        f"const SH_KINDS = {_json_script(SH_KINDS)};\n"
        f"const NA = {_json_script(NA)};\n"
        f"const DECISIONS = {dec_js};\n"
        f"const DECISION_HOLD = {DECISION_HOLD};\n"
        f"const DECISION_ERROR = {dec_err_js};\n"
        f"const CHART_KEYS = {_json_script(CHART_KEYS)};\n"
        f"const MAT_CLASS = {_json_script(mat_class)};\n"
        f"const SH_WINDOW = {int(crit.get('sh_window', 20))};\n"
        f"const EARN_DAYS = {earn_days};\n"
        f"const LIQ_OKU = {LIQ_OKU_DEFAULT:g};\n"
        f"const TABOO_EQ_MAX = {float(taboo_eq):g};\n"
        f"const BEFORE_NOTE = {_json_script(flat_evidence(docs).get('before_note', ''))};\n"
    )
    html = (head + "<script>\n" + consts + "</script>\n" + _CHART_JS + "\n" + _TABLE_JS
            + "\n</body></html>\n")
    with open(os.path.join(docs, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[ok] 出力完了: {os.path.join(docs, 'index.html')}, "
          f"{os.path.join(docs, 'data', 'latest.json')} ({len(records)}件)")


# ----------------------------------------------------------------------
# 監視ページ docs/flat.html（S高・急騰の後に急落し、いま横ばいの銘柄・表示のみ・2026-12-18）
# 依頼書 docs/handover/Code依頼_平行線の表示と監視ページ_20261218.md の A-2。計算は flat_monitor.py、判定は flat_pattern.py。
# 頭・CSS・左レール・チャート（_CHART_JS）と、表の部品（esc・matBd・earnHtml・spark・cmp・seg など）は index.html と同じもの
# （_TABLE_JS から名前で切り出して入れる＝同じ関数を2か所に書かない）。
# ----------------------------------------------------------------------
FLAT_SHARED_JS = ("NAH", "esc", "fx", "pct", "sv", "yen", "md", "nfkc", "ref", "row", "count",
                  "matBd", "earnHtml", "spark", "cmp", "seg")
_JS_TOP = re.compile(r"^(function |const |let |var |//|\(function|<script>|</script>)")


def _js_defs(src: str, names) -> str:
    """src（<script> の中身）の最上位の定義を名前で切り出し、書かれた順のままつなぐ。

    最上位の定義は列の先頭から書く（中身は字下げ）という書き方に頼る。次の最上位の行（function・const・let・
    コメント・即時関数）の手前までが1つの定義。見つからない名前は ValueError（黙って欠けたページを作らない）。
    """
    lines = src.split("\n")
    starts = [i for i, ln in enumerate(lines) if _JS_TOP.match(ln)]
    picked = []
    for name in names:
        hit = [i for i in starts if lines[i].startswith((f"function {name}(", f"const {name} ", f"let {name} "))]
        if len(hit) != 1:
            raise ValueError(f"共有する JS の定義 {name} が {len(hit)} 個見つかった（1個のはず）")
        i = hit[0]
        j = next((k for k in starts if k > i), len(lines))
        picked.append((i, "\n".join(lines[i:j]).rstrip()))
    return "\n".join(t for _, t in sorted(picked))


_FLAT_CSS = r""".lead{line-height:1.85}
.lead p{margin:0}
.lead a{color:var(--accent);font-weight:700}
.t-sh{background:#fbf1dd;color:#8a5600}.t-up{background:#e8ebfb;color:#3d4aa8}
table.t tbody tr.det{cursor:default}
table.t tbody tr.det td{background:var(--ctrl);padding:10px 12px 12px}
table.t tbody tr.det .pos span{white-space:normal}
.fch{margin-top:8px}
.err{border:1px solid #f3c6bd;background:#fff1ee;color:#b8321f;border-radius:12px;padding:12px 14px;font-weight:700}
"""

_FLAT_HEAD = r"""</style></head><body>
@@RAIL@@
<main>
  <div class="card head">
    <h1>S高後の平行線</h1><span class="chip">東証グロース＋スタンダード・表示のみ</span>
    <span class="meta">データ基準日 @@TARGET@@（終値） ／ 日足 @@WINDOW@@ ／ 生成 @@GENERATED@@ JST</span>
  </div>
  <div class="card lead">
@@LEAD@@
  </div>
"""

_FLAT_BODY = r"""  <div class="kpis" id="kpis"></div>

  <div class="card">
    <div class="filt">
      <span><span class="lb">きっかけ</span><span class="seg" id="seg-k"></span></span>
      <span><span class="lb">市場</span><span class="seg" id="seg-mkt"></span></span>
      <span><span class="lb">代金(20日)</span><span class="seg" id="seg-liq"></span></span>
    </div>
    <div class="filt" style="margin-top:10px">
      <span class="tg" data-k="man" role="button" tabindex="0" aria-pressed="false"><i></i><span>材料入力済みだけ</span></span>
      <input type="text" id="f-q" placeholder="コード・銘柄・業種で検索">
      <button type="button" class="ib" id="f-reset">リセット</button>
      <span class="sub" id="cnt"></span>
    </div>
    <div class="legend">
      <b>載せる銘柄</b>＝基準日に「急落後の平行線」の状態にある銘柄。第1波（前60営業日に同じ種類の日が無い波）の最後の日から10〜120営業日・
      山から上げ幅の半分以上を戻した・平行線が15営業日以上・その後まだ同じ種類の日が無い（定義は 2026-12-17 固定の DEFS.md・判定は flat_pattern.py）。
      <b>きっかけ</b>＝S高の波（高値が制限値段に届いた日＝J-Quants の UL）／急騰の波（終値の前日比 +10%以上 か S高）。波＝その日どうしの間隔が5営業日以内のまとまり。
      両方に当たる銘柄は1行で、数字の列は S高の波（急騰の波の数字は行を開くと出る）。
      <b>急騰幅</b>＝波の前日の終値 → 山（波の始まりから最後の日の10営業日後までの高値の最大）。<b>山から</b>＝基準日の終値 ÷ 山 − 1。
      <b>平行線</b>＝基準日から遡って終値が15%の幅（最大÷最小−1）に収まり続けた営業日数と、その幅。<b>波から</b>＝波の最後の日から基準日までの営業日数。
      <b>代金</b>＝直近20営業日の 終値×出来高 の平均（値のある日が10日以上・長期検証と同じ）。
      <b>値動き</b>＝波の@@SPARK_BEFORE@@本前から基準日までの終値（点＝波の日・帯＝平行線）。
      既定の並びは代金の高い順（成績に由来しない順）。見出しをクリックすると並べ替え（昇順 → 降順 → 既定の並び）。行をクリックすると下に日足のチャート。
      いずれも事実の表示で、良し悪しの判定ではない。株価は調整済み（AdjFactor）。
    </div>
  </div>

  <div class="card" style="padding:6px 8px 10px">
    <div class="twrap"><table class="t"><thead><tr id="thead"></tr></thead><tbody id="tbody"></tbody></table></div>
  </div>
"""

_FLAT_FOOT = r"""  <div class="foot">
    日足は日付指定の一括取得（@@WINDOW@@）だけで作る（銘柄ごとの取得はしない）。値の一覧は <code>docs/data/flat.json</code>。<br>
    本表は条件どおりの機械的な抽出であり投資助言ではない。最終判断は自己責任。
  </div>
</main>
"""

_FLAT_JS = r"""<script>
// ---- 監視ページ: S高（または急騰）の後に急落し、いま横ばいの銘柄（表示のみ・2026-12-18） ---------------
// 既定の並びは Python 側（flat_monitor.scan＝20日平均売買代金の高い順）で確定済み。見出しを押すまで並べ替えない。
// 絞り込みは既定ですべて OFF。下の共有の部品（esc・matBd・earnHtml・spark・cmp・seg など）は index.html と同じ関数
const st = {k: '', mkt: '', liq: '', man: false, q: '', sortK: null, sortDir: 1, open: null};
let cur = [];
@@SHARED@@
const KINDS = [['', 'すべて'], ['S高', 'S高'], ['急騰', '急騰']];
const LIQS = [['', 'すべて'], ['0.3', '0.3億円以上'], ['1', '1億円以上']];
const COLS = [
  {k: null, t: '銘柄',       cls: ''},
  {k: 'd0', t: 'きっかけ',   cls: ''},
  {k: 'su', t: '急騰幅',     cls: ''},
  {k: 'fp', t: '山から',     cls: ''},
  {k: 'L',  t: '平行線',     cls: ''},
  {k: 'ag', t: '波から',     cls: ''},
  {k: 'to', t: '代金(20日)', cls: 'c-to'},
  {k: null, t: '値動き',     cls: 'c-sp'}
];
function passes(r) {
  if (st.k && r.ks.indexOf(st.k) < 0) return false;
  if (st.mkt && r.mk !== st.mkt) return false;
  if (st.liq && !(has(r.to) && r.to >= parseFloat(st.liq))) return false;   // 代金が出せない行は代金で絞ると隠れる
  if (st.man && (r.mcl || MATERIAL_UNSET) === MATERIAL_UNSET) return false;
  if (st.q) {
    const hay = (r.c + ' ' + r.n + ' ' + (r.dn || '') + ' ' + (r.sec || '')).toLowerCase();
    const q1 = st.q.toLowerCase(), q2 = nfkc(st.q).toLowerCase();
    if (hay.indexOf(q1) < 0 && hay.indexOf(q2) < 0) return false;
  }
  return true;
}
function tBd(k) { return '<span class="bd ' + (k === 'S高' ? 't-sh' : 't-up') + '">' + esc(k) + '</span>'; }
function trigHtml(r) {
  return r.tr.map(function (t) { return tBd(t.k) + ' <span class="num">' + esc(md(t.d0)) + '・' + t.ns + '日</span>'; }).join('<br>');
}
function sparkOf(r) {
  const d = DATA[r.rc];
  if (!d || !d.rows) return NAH;
  const a = [];
  let last = null;
  d.rows.slice(d.s0).forEach(function (x) { if (has(x[K.c])) last = x[K.c]; a.push(last); });
  const first = a.filter(has)[0];
  if (!has(first)) return NAH;
  for (let i = 0; i < a.length && !has(a[i]); i++) a[i] = first;   // 先頭の欠損（取引の無い日）は最初の値で埋める
  return spark({sp: a, sd: d.sd.map(function (i) { return i - d.s0; }), sb: Math.max(0, d.fb - d.s0),
                sl: '波の' + SPARK_BEFORE + '本前から基準日までの終値（点＝波の日・帯＝平行線）'});
}
function detHtml(r) {
  const tr = r.tr.map(function (t) {
    return '<span>' + tBd(t.k) + ' 波 ' + esc(md(t.d0)) + '〜' + esc(md(t.de)) + '（' + t.ns + '日）・前日の終値 ' + yen(t.b)
         + ' → 山 ' + yen(t.p) + '（' + sv(t.su, 1, '%') + '・' + esc(md(t.pkd)) + '）・山から ' + sv(t.fp, 1, '%')
         + '・波の最後の日から ' + t.ag + '営業日</span>';
  }).join('');
  return '<tr class="det"><td colspan="' + COLS.length + '"><div class="pos">' + tr + '</div><div id="fchbox" class="fch"></div>'
       + ref('一括取得した ' + WINDOW_DAYS + '営業日の日足（調整済み）。橙の点＝波の日・点線＝山・青の帯＝平行線（基準日まで '
             + r.L + '営業日）。移動平均線は出していない。') + '</td></tr>';
}
function rowHtml(r) {
  const t0 = r.tr[0], fpw = has(r.fp) ? Math.min(100, Math.abs(r.fp) / 60 * 100) : 0;
  const eh = earnHtml(r), man = (r.mcl || MATERIAL_UNSET) !== MATERIAL_UNSET;
  return '<tr data-rc="' + esc(r.rc) + '" class="' + (st.open === r.rc ? 'sel' : '') + '">'
    + '<td class="nm"><b title="' + esc(r.n) + '">' + esc(r.dn || r.n) + '</b><span class="sub">' + esc(r.c) + ' ・ ' + esc(r.mk)
    + (r.sec ? ' ・ ' + esc(r.sec) : '') + '</span>' + (man ? matBd(r.mcl) + ' ' : '') + eh + '</td>'
    + '<td>' + trigHtml(r) + '</td>'
    + '<td><span class="big">' + sv(r.su, 1, '%') + '</span><br><span class="sub">' + yen(t0.b) + ' → ' + yen(t0.p) + '</span></td>'
    + '<td><span class="big">' + sv(r.fp, 1, '%') + '</span><div class="bar dd"><span style="width:' + fpw.toFixed(1)
    + '%"></span></div><span class="sub">山 ' + esc(md(t0.pkd)) + '</span></td>'
    + '<td><span class="big">' + r.L + '日' + (r.lo ? '以上' : '') + '</span><br><span class="sub">幅 ' + fx(r.lw, 1, '%') + '</span></td>'
    + '<td><span class="big">' + t0.ag + '日</span><br><span class="sub">最後 ' + esc(md(t0.de)) + '</span></td>'
    + '<td class="c-to num">' + (has(r.to) ? Number(r.to).toFixed(r.to < 1 ? 2 : 1) + '億' : NAH) + '</td>'
    + '<td class="c-sp">' + sparkOf(r) + '</td></tr>'
    + (st.open === r.rc ? detHtml(r) : '');
}
function drawDet() {
  const box = document.getElementById('fchbox');
  if (!box || !st.open) return;
  const d = DATA[st.open], r = row(st.open);
  if (!d || !d.rows || !d.rows.length || !r) { box.innerHTML = '<div class="unset">チャートデータ不足</div>'; return; }
  const W = Math.max(300, Math.floor(box.clientWidth || 680));
  box.innerHTML = candle(d.rows, null, d.pk, W, {band: [d.fb, d.rows.length - 1], bandLabel: '平行線 ' + r.L + '日',
                                                 marks: d.ev, pl: '山'});
}
function draw() {
  document.getElementById('thead').innerHTML = COLS.map(function (c) {
    const ar = (c.k && st.sortK === c.k) ? ' <span class="ar">' + (st.sortDir > 0 ? '▲' : '▼') + '</span>' : '';
    return '<th class="' + (c.k ? 's ' : '') + c.cls + '"' + (c.k ? ' data-k="' + c.k + '" title="クリックで並べ替え（昇順→降順→既定の並び）"' : '')
         + '>' + c.t + ar + '</th>';
  }).join('');
  cur = ROWS.filter(passes);
  if (st.sortK) cur = cur.slice().sort(cmp);   // 見出しを押すまでは Python 側の既定の並びのまま
  document.getElementById('tbody').innerHTML = cur.length ? cur.map(rowHtml).join('')
    : '<tr><td colspan="' + COLS.length + '" class="empty">' + (ROWS.length
        ? '該当なし。条件に合う銘柄がない（「リセット」で全 ' + ROWS.length + ' 件に戻せる）。'
        : '該当なし（基準日に「急落後の平行線」の状態にある銘柄が無い）。') + '</td></tr>';
  document.getElementById('cnt').textContent = '表示 ' + cur.length + ' / ' + ROWS.length + ' 件';
  seg('seg-k', KINDS.map(function (k) {
    return [k[0], k[1], k[0] ? count(function (r) { return r.ks.indexOf(k[0]) >= 0; }) : ROWS.length];
  }), 'k');
  const mk = [];
  ROWS.forEach(function (r) { if (r.mk && mk.indexOf(r.mk) < 0) mk.push(r.mk); });
  mk.sort();
  seg('seg-mkt', [['', 'すべて', ROWS.length]].concat(mk.map(function (m) {
    return [m, m, count(function (r) { return r.mk === m; })];
  })), 'mkt');
  seg('seg-liq', LIQS.map(function (x) {
    return [x[0], x[1], x[0] ? count(function (r) { return has(r.to) && r.to >= parseFloat(x[0]); }) : ROWS.length];
  }), 'liq');
  document.querySelectorAll('.tg').forEach(function (e) {
    const v = !!st[e.getAttribute('data-k')];
    e.classList.toggle('on', v);
    e.setAttribute('aria-pressed', String(v));
  });
  drawDet();
}
function kpis() {
  const c = META.counts, u = META.unjudged;
  const k = [
    ['S高きっかけ', c.sh, '件', 'うち急騰にも当たる ' + c.both + '件'],
    ['急騰きっかけ', c.up, '件', '一覧は全 ' + c.rows + '件（両方に当たる銘柄は1行）'],
    ['窓に収まらない波', u.sh + u.up, '件', 'S高 ' + u.sh + '件・急騰 ' + u.up + '件。日足 ' + WINDOW_DAYS
       + '営業日の窓では第1波か判定できない（波が長い）ので載せていない'],
    ['日足の窓', WINDOW_DAYS, '営業日', META.from + '〜' + META.to + '（日付指定の一括取得）']];
  document.getElementById('kpis').innerHTML = k.map(function (x) {
    return '<div class="kpi"><div class="l">' + esc(x[0]) + '</div><div class="v">' + x[1] + '<small>' + esc(x[2])
         + '</small></div><div class="s">' + esc(x[3]) + '</div></div>';
  }).join('');
}
(function init() {
  document.getElementById('tbody').addEventListener('click', function (e) {
    const tr = e.target.closest('tr[data-rc]');
    if (!tr) return;
    const rc = tr.getAttribute('data-rc');
    st.open = (st.open === rc) ? null : rc;
    draw();
  });
  document.getElementById('thead').addEventListener('click', function (e) {
    const th = e.target.closest('th.s');
    if (!th) return;
    const k = th.getAttribute('data-k');
    if (st.sortK === k) {
      if (st.sortDir === 1) st.sortDir = -1; else { st.sortK = null; st.sortDir = 1; }
    } else { st.sortK = k; st.sortDir = 1; }
    draw();
  });
  [['seg-k', 'k'], ['seg-mkt', 'mkt'], ['seg-liq', 'liq']].forEach(function (p) {
    document.getElementById(p[0]).addEventListener('click', function (e) {
      const b = e.target.closest('button');
      if (!b) return;
      st[p[1]] = b.getAttribute('data-v');
      draw();
    });
  });
  document.querySelectorAll('.tg').forEach(function (e) {
    const k = e.getAttribute('data-k');
    const flip = function () { st[k] = !st[k]; draw(); };
    e.addEventListener('click', flip);
    e.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); flip(); }
    });
  });
  document.getElementById('f-q').addEventListener('input', function (e) { st.q = e.target.value.trim(); draw(); });
  document.getElementById('f-reset').onclick = function () {
    Object.assign(st, {k: '', mkt: '', liq: '', man: false, q: '', sortK: null, sortDir: 1, open: null});
    document.getElementById('f-q').value = '';
    draw();
  };
  let rz = null;
  window.addEventListener('resize', function () { clearTimeout(rz); rz = setTimeout(drawDet, 150); });
  kpis();
  draw();
})();
</script>"""

# flat.json の rows のキー（ROWS と同じ短い名前。チャートの系列は入れない）
FLAT_KEYS = {
    "rc": "コード（J-Quants の5桁）", "c": "コード（表示）", "n": "銘柄名", "dn": "表示名（NFKC）",
    "mk": "市場", "sec": "33業種", "ks": "きっかけ（S高・急騰）",
    "tr": "きっかけごとの波: k 種類・d0 最初の日・de 最後の日・ns 日数・b 波の前日の終値・p 山・pkd 山の日・"
          "su 急騰幅%・fp 山から%・ag 波の最後の日から基準日までの営業日数",
    "su": "急騰幅%（先頭のきっかけ）", "fp": "山から%（先頭のきっかけ）", "ag": "波から（営業日・先頭のきっかけ）",
    "d0": "波の最初の日（先頭のきっかけ）", "L": "平行線の長さ（営業日）", "lw": "平行線の幅%（最大÷最小−1）",
    "lo": "平行線が窓の最初の日まで届いた（実際はもっと長い）", "to": "20日平均売買代金（億円）",
    "px": "基準日の終値（調整済み）", "mcl": "材料分類（手入力・未＝未入力）",
    "edt": "決算発表日", "es": "決算日の出所", "ed": "決算までの営業日数（土日のみ考慮）",
}


def flat_evidence(docs: Optional[str] = None) -> Dict[str, Any]:
    """長期検証の集計（docs/data/backtest_flat.json）から画面の文と数字（flat_monitor.evidence）。"""
    return flat_monitor.evidence(os.path.join(docs or DOCS_DIR, "data", "backtest_flat.json"))


def _flat_lead(ev: Dict[str, Any]) -> str:
    """監視ページの上部に必ず出す文（折りたたまない）と、長期検証のページへのリンク。"""
    lines = "\n".join(f"    <p>{html_escape(x)}</p>" for x in flat_monitor.evidence_lines(ev))
    return (lines + '\n    <p><a href="./backtest_flat.html">長期検証のページ（S高後の平行線パターン・2016-12〜）を見る →</a></p>')


def _flat_page(target: str, window: str, lead: str, body: str, consts: str, generated: str) -> str:
    head = _HTML_OPEN.replace("@@TITLE@@", "S高後の平行線 (wbagger-screener)") + _STYLE + _FLAT_CSS + _FLAT_HEAD
    for k, v in {"RAIL": rail_html("./flat.html"), "TARGET": target, "WINDOW": window,
                 "GENERATED": generated, "LEAD": lead}.items():
        head = head.replace(f"@@{k}@@", v)
    foot = _FLAT_FOOT.replace("@@WINDOW@@", window)
    html = head + body.replace("@@SPARK_BEFORE@@", str(flat_monitor.SPARK_BEFORE)) + foot
    if consts:
        html += ("<script>\n" + consts + "</script>\n" + _CHART_JS + "\n"
                 + _FLAT_JS.replace("@@SHARED@@", _js_defs(_TABLE_JS, FLAT_SHARED_JS)))
    html += "\n</body></html>\n"
    left = re.findall(r"@@[A-Z_]+@@", html)
    if left:
        raise ValueError(f"テンプレの置き換え漏れ: {sorted(set(left))}")
    return html


def render_flat(target: str, res: Dict[str, Any], crit: Optional[Dict[str, Any]] = None,
                docs: Optional[str] = None) -> Dict[str, Any]:
    """docs/data/flat.json（一覧の値）と docs/flat.html を書く。res は flat_monitor.scan() の戻り値（行に手入力を足したもの）。"""
    crit = crit or DEFAULT_CRITERIA
    docs = docs or DOCS_DIR
    os.makedirs(os.path.join(docs, "data"), exist_ok=True)
    ev = flat_evidence(docs)
    now = dt.datetime.now(JST)
    rows = res["rows"]
    for r in rows:
        r["dn"] = display_name(r.get("n", ""))
    disp = lambda xs: [disp_code(c) for c in xs]   # noqa: E731
    unj = {flat_monitor.KIND_SH: disp(res["unjudged"][flat_monitor.KIND_SH]),
           flat_monitor.KIND_UP: disp(res["unjudged"][flat_monitor.KIND_UP])}
    young = {k: disp(v) for k, v in res["young"].items()}
    payload = {"generated_at": now.isoformat(timespec="seconds"), "data_date": target, "error": None,
               "window": {"days": res["days"], "from": res["from"], "to": res["to"]},
               "universe": res["codes"], "counts": res["counts"],
               "unjudged": unj, "young": young,
               "evidence": {k: ev.get(k) for k in ("ok", "period", "diff", "t", "liq_diff", "liq_t", "cut_oku",
                                                   "s20_first", "s20_last")},
               "rows": rows, "keys": FLAT_KEYS}
    with open(os.path.join(docs, "data", "flat.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    earn_days = int(crit.get("earnings_skip_bdays", DEFAULT_CRITERIA["earnings_skip_bdays"]))
    meta = {"counts": res["counts"], "from": res["from"], "to": res["to"],
            "unjudged": {"sh": len(unj[flat_monitor.KIND_SH]), "up": len(unj[flat_monitor.KIND_UP])}}
    mat_class = dict(zip(MATERIAL_CLASSES, ["m-up", "m-deal", "m-theme", "m-unk"]))
    consts = (
        f"const DATA = {_json_script(res['charts'], compact=True)};\n"
        f"const ROWS = {_json_script(rows)};\n"
        f"const TARGET = {_json_script(target)};\n"
        f"const META = {_json_script(meta)};\n"
        f"const MATERIAL_UNSET = {_json_script(MATERIAL_UNSET)};\n"
        f"const NA = {_json_script(NA)};\n"
        f"const CHART_KEYS = {_json_script(CHART_KEYS)};\n"
        f"const MAT_CLASS = {_json_script(mat_class)};\n"
        f"const EARN_DAYS = {earn_days};\n"
        f"const SPARK_BEFORE = {flat_monitor.SPARK_BEFORE};\n"
        f"const WINDOW_DAYS = {int(res['days'])};\n"
    )
    window = f"{res['days']}営業日（{res['from']}〜{res['to']}）"
    html = _flat_page(target, window, _flat_lead(ev), _FLAT_BODY, consts, now.strftime("%Y-%m-%d %H:%M"))
    with open(os.path.join(docs, "flat.html"), "w", encoding="utf-8") as f:
        f.write(html)
    print(f"[ok] 出力完了: {os.path.join(docs, 'flat.html')}, {os.path.join(docs, 'data', 'flat.json')} "
          f"({len(rows)}件・{len(html.encode('utf-8')) / 1e6:.2f}MB)")
    if not ev.get("ok"):
        print(f"[warn] 長期検証の集計を読めなかった（{ev.get('reason')}）。検証の数字は出していない")
    return payload


def render_flat_error(target: str, reason: str, docs: Optional[str] = None) -> None:
    """監視ページを作れなかったとき: flat.json に error、flat.html に「生成に失敗した（理由）」（黙って古いページを残さない）。"""
    docs = docs or DOCS_DIR
    os.makedirs(os.path.join(docs, "data"), exist_ok=True)
    now = dt.datetime.now(JST)
    with open(os.path.join(docs, "data", "flat.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": now.isoformat(timespec="seconds"), "data_date": target,
                   "error": reason, "rows": []}, f, ensure_ascii=False, indent=1)
    body = ('  <div class="card"><div class="err">生成に失敗した（' + html_escape(reason)
            + '）</div><div class="ref">一覧は出していない。次の実行で作り直す。既存のページ（S高押し目）は先に書き出してある。</div></div>\n')
    html = _flat_page(target, "—", _flat_lead(flat_evidence(docs)), body, "", now.strftime("%Y-%m-%d %H:%M"))
    with open(os.path.join(docs, "flat.html"), "w", encoding="utf-8") as f:
        f.write(html)


def flat_days(jq: JQuants, target: str, n: int = flat_monitor.WINDOW) -> List[str]:
    """基準日までの n 営業日（古い順）。営業日カレンダー 1リクエスト（祝日を問い合わせないため）。"""
    lo = (dt.datetime.strptime(target, "%Y-%m-%d").date()
          - dt.timedelta(days=flat_monitor.CAL_SPAN_DAYS)).isoformat()
    cal = api(jq, "/markets/calendar", {"from": lo, "to": target})
    days = flat_monitor.business_days(cal, target, n)
    if not days or days[-1] != target:
        raise RuntimeError(f"営業日カレンダーに基準日 {target} が無い（受信 {len(cal or [])}行）")
    if len(days) < n:
        raise RuntimeError(f"営業日カレンダーの営業日が {len(days)}/{n} 日しか無い")
    return days


def flat_store_from_cache(cache: Dict[str, List[Dict[str, Any]]], uni_codes: set,
                          prodcat: Optional[Dict[str, str]] = None):
    """index の走査で取った日付一括の日足を、監視ページ用に縮めて写す（cache を空にする前に呼ぶ）。
    母集団は対象市場の普通株（内国株・コードの5桁目が 0＝長期検証と同じ）。失敗したら例外を返す（止めない）。"""
    try:
        prodcat = prodcat or {}
        store = flat_monitor.DayStore(c for c in uni_codes if flat_monitor.common_stock(c, prodcat.get(c)))
        for ds, rows in cache.items():
            if rows:
                store.add(ds, rows)
        return store
    except Exception as e:
        print(f"[warn] 平行線の監視ページ用に日足を写せなかった: {e}")
        return e


def build_flat_page(jq: JQuants, target: str, store: Any, names: Dict[str, str], mkt: Dict[str, str],
                    sec: Dict[str, str], ecal: Optional[Dict[str, str]] = None,
                    crit: Optional[Dict[str, Any]] = None, docs: Optional[str] = None,
                    manual_dir: Optional[str] = None) -> bool:
    """監視ページ（docs/flat.html・docs/data/flat.json）。index.html・latest.json を書いた後に呼ぶ。
    足りない日だけ日付指定で取る（毎日 約+191リクエスト＝カレンダー1＋190日）。失敗しても例外を外に出さない
    （flat.html に「生成に失敗した（理由）」・flat.json に error・ログに [warn]）。"""
    docs = docs or DOCS_DIR
    try:
        if not isinstance(store, flat_monitor.DayStore):
            raise RuntimeError(f"日足を写せなかった（{store}）")
        days = flat_days(jq, target)
        fetched = 0
        for d in days:
            if d in store.days:
                continue
            rows = api(jq, "/equities/bars/daily", {"date": d})
            if not rows:
                raise RuntimeError(f"{d} の日足が空だった（営業日カレンダーでは営業日）")
            store.add(d, rows)
            fetched += 1
        res = flat_monitor.scan(store, days, names, mkt, sec)
        today = dt.datetime.strptime(target, "%Y-%m-%d").date()
        for r in res["rows"]:
            man = load_manual(r["rc"], manual_dir)
            mc = str(man.get("material_class") or "").strip()
            r["mcl"] = mc if mc else MATERIAL_UNSET
            r["edt"], r["es"], r["ed"] = earn_info(man, r["rc"], ecal, today)
        render_flat(target, res, crit, docs)
        c, u = res["counts"], res["unjudged"]
        print(f"[ok] 平行線の監視ページ: {c['rows']}件（S高 {c['sh']}・急騰 {c['up']}・両方 {c['both']}）"
              f" / 窓 {len(days)}営業日（{days[0]}〜{days[-1]}・追加で取った日 {fetched}）"
              f" / 窓に収まらない波 S高 {len(u[flat_monitor.KIND_SH])}・急騰 {len(u[flat_monitor.KIND_UP])}")
        return True
    except Exception as e:
        print(f"[warn] 平行線の監視ページを作れなかった: {type(e).__name__}: {e}")
        try:
            render_flat_error(target, f"{type(e).__name__}: {e}"[:300], docs)
        except Exception as e2:
            print(f"[warn] 失敗の表示も書けなかった: {e2}")
        return False


def main() -> int:
    api_key = os.environ.get("JQUANTS_API_KEY")
    if not api_key:
        print("[error] 環境変数 JQUANTS_API_KEY が未設定（v2はAPIキー方式）")
        return 1
    crit = load_criteria()
    jq = JQuants(api_key)
    t0 = time.time()
    cache: Dict[str, List[Dict[str, Any]]] = {}   # 日付一括バーの重複取得を防ぐ

    target = latest_trading_date(jq, cache=cache)
    if not target:
        print("[error] 取引日データが見つかりません(配信状況/APIキーを確認)")
        return 1
    prev = prev_trading_date(jq, target, cache=cache)
    if not prev:
        print("[error] 前営業日が特定できません")
        return 1
    print(f"[ok] 対象日={target} / 前日={prev}")

    prodcat: Dict[str, str] = {}
    uni_codes, names, mkt, sec = market_universe(jq, target, crit["markets"], prodcat=prodcat)
    if not uni_codes:
        # ここで止めないと「市場で絞らない」フォールバックが効いて全市場が母集団になり、
        # 見出しと中身が食い違ったまま何時間も走る
        print(f"[error] 対象市場に一致する銘柄が0件です（criteria.yaml の markets={crit['markets']} を確認）")
        return 1
    sh_map = recent_stop_high(jq, uni_codes, target, int(crit["sh_window"]), cache)
    shortlist, chg_all = build_shortlist(jq, target, prev, uni_codes, sh_map, crit, cache)
    ecal = earnings_map(jq, dt.datetime.strptime(target, "%Y-%m-%d").date())
    req_before_codes = REQ["n"]
    # 走査で取った日付一括バーは、監視ページ（平行線）用に対象の銘柄だけ数値の配列へ縮めて写す（同じ日を2回取らない）。
    # 元の行（1日 約4,447行の辞書）は以後使わないので解放（銘柄別ループのメモリを空ける）
    flat_store = flat_store_from_cache(cache, uni_codes, prodcat)
    cache.clear()
    for it in shortlist:
        it["date_target"] = target

    records, failed = [], []
    for i, item in enumerate(shortlist, 1):
        try:
            rec = analyze_candidate(jq, item, names, mkt, crit, sec, ecal, chg_all)
            records.append(rec)
            dd = f"{rec['dd_pct']:+.1f}%" if rec["dd_pct"] is not None else NA
            dry = f"{rec['dry_pct']:.0f}%" if rec["dry_pct"] is not None else NA
            print(f"  [{i}/{len(shortlist)}] {rec['code']} {rec['name']} ({rec['market']}) "
                  f"S高{rec['sh_date']} 高値から{dd} 枯れ比{dry}")
        except Exception as e:
            failed.append(item["code"])
            print(f"  [warn] {item['code']} 解析失敗: {e}")

    # 取りこぼしが多いまま公開すると「候補が少ない日」と区別がつかない。
    # 半分以上落ちたら前回のページを残す（Actions は非0終了でコミット段に進まない）
    if shortlist and len(records) * 2 < len(shortlist):
        print(f"[error] {len(failed)}/{len(shortlist)} 件が解析失敗。"
              f"部分的な結果は公開せず中断します（前回のページを残す）")
        return 1

    series_by_code = {r["code"]: r.pop("_series") for r in records if "_series" in r}
    decisions = settle_decisions(jq, load_decisions(), series_by_code, target)

    render(target, records, crit, dropped=len(failed), decisions=decisions,
           dec_error=DEC_ERR["msg"])
    n_codes = REQ["n"] - req_before_codes
    t_list = time.time() - t0
    # 監視ページ（平行線）は index.html・latest.json を書いた後。失敗しても既存ページの生成・コミットは止めない
    build_flat_page(jq, target, flat_store, names, mkt, sec, ecal, crit)
    n_flat = REQ["n"] - req_before_codes - n_codes
    print(f"[ok] APIリクエスト(論理) 合計 {REQ['n']} 回"
          f"（抽出まで {req_before_codes} / 銘柄別 {n_codes} / 平行線 {n_flat}）"
          f" / 所要 {time.time() - t0:.0f}秒（一覧まで {t_list:.0f}秒）")
    if failed:
        print(f"[warn] 解析失敗 {len(failed)}件: {', '.join(failed[:20])}"
              f"{' ほか' if len(failed) > 20 else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
