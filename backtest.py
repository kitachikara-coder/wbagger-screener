#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backtest.py : S高シグナル × フィルタ別 「+20%到達」的中率バックテスト（J-Quants v2）

検証内容:
  S高（UL=1）翌日エントリーを基準に、各シグナル日時点のフィルタを重ねて
  +20%到達率・期待値がどう変わるかを比較する。
  フィルタ（その日までに開示済みの決算＝先読み防止）:
    PO     : パーフェクトオーダー（株価>MA5>MA25>MA75>MA200）
    NoTaboo: タブー非該当（自己資本比率>30% かつ 営業CF3期連続マイナスでない）
    Fund   : 営業利益率≥13% & 自己資本比率≥40% & ROE≥8% & 増益(直近FY>前FY)
    Full   : PO かつ NoTaboo かつ Fund
対象: 東証グロース / 期間: 直近約2年（Light）
前向き評価(日足終値近似): +20%到達→+0.20 / 先に-8%→-0.08 / 期間末手仕舞い→実リターン
参考の表（2026-12-26〜・buckets_open）: 同じ評価を、シグナル日の終値ではなく翌営業日の始値で買った形で数える。
出力: docs/backtest.html, docs/data/backtest.json
HTML だけの作り直し（docs/data/backtest.json から・API を呼ばない）: python3 backtest.py --render-only

限界: 上場廃止除外の生存バイアス／日足近似でザラ場順序無視／スリッページ等未考慮。
投資助言ではない。最終判断は自己責任。
"""

import os
import sys
import json
import time
import datetime as dt
from typing import Any, Dict, List, Optional

import requests

import backtest_page          # HTML の書き出しだけ（検証の3ページに共通の描画・計算には使わない）

API_BASE = "https://api.jquants.com/v2"
JST = dt.timezone(dt.timedelta(hours=9))

LOOKBACK_DAYS = 760
FWD_WINDOWS = [5, 10, 20]
TARGET_UP = 0.20
STOP_DN = -0.08
MARKET_NAME = "グロース"
MAX_CODES = int(os.environ.get("BT_MAX_CODES", "0"))

BUCKETS = ["base", "A", "A_po", "A_notaboo", "A_fund", "A_full"]
BUCKET_LABEL = {
    "base": "ベース(全日)", "A": "S高", "A_po": "S高+PO",
    "A_notaboo": "S高+タブー除外", "A_fund": "S高+ファンダ", "A_full": "S高+全フィルタ",
}


class JQuants:
    def __init__(self, api_key: str, min_interval: float = 1.05):
        self.s = requests.Session()
        self.key = api_key
        self.min_interval = min_interval
        self._last = 0.0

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
                r = self.s.get(f"{API_BASE}{path}", params=params, headers=headers, timeout=60)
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


def fnum(x):
    if x is None or x == "":
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def sma_at(values: List[float], i: int, n: int):
    if i + 1 < n:
        return None
    seg = values[i - n + 1:i + 1]
    if any(v is None for v in seg):
        return None
    return sum(seg) / n


def growth_codes(jq: JQuants) -> List[str]:
    info = jq.get("/equities/master")
    return [r["Code"] for r in info if MARKET_NAME in str(r.get("MktNm", ""))]


def forward_outcome(adjc: List[float], i: int, k: int):
    entry = adjc[i]
    if entry is None or entry <= 0:
        return None
    reach20 = False
    outcome = None
    for j in range(1, k + 1):
        if i + j >= len(adjc):
            break
        c = adjc[i + j]
        if c is None:
            continue
        r = c / entry - 1
        if r >= TARGET_UP:
            reach20 = True
            if outcome is None:
                outcome = TARGET_UP
            break
        if r <= STOP_DN and outcome is None:
            outcome = STOP_DN
            break
    if outcome is None:
        last = None
        for j in range(min(k, len(adjc) - 1 - i), 0, -1):
            if adjc[i + j] is not None:
                last = adjc[i + j]
                break
        outcome = (last / entry - 1) if last else 0.0
    return reach20, outcome


def forward_outcome_open(adjo: List[float], adjc: List[float], i: int, k: int):
    """参考の表の数え方: シグナル日 i の翌営業日（i+1）の始値で買う。判定は forward_outcome() をそのまま使う
    ＝買った日を1日目として k 営業日（i+1〜i+k・今の表と同じ日）の終値で、+20%／-8% のどちらが先か。
    翌営業日の始値が無い日・k 営業日先が無い日は数えない（None）。コストは今の表と同じく引かない。"""
    if i + k >= len(adjc) or adjo[i + 1] is None:
        return None
    return forward_outcome([adjo[i + 1]] + adjc[i + 1:i + k + 1], 0, k)


def add_open(stats_open, names: List[str], adjo: List[float], adjc: List[float], i: int) -> None:
    """参考の表に、シグナル日 i の分を足す（names は i が当てはまる行）。"""
    for w in FWD_WINDOWS:
        res = forward_outcome_open(adjo, adjc, i, w)
        if res:
            for b in names:
                stats_open[b][w]["n"] += 1
                stats_open[b][w]["reach"] += 1 if res[0] else 0
                stats_open[b][w]["exp"] += res[1]


def fy_summary(stmts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    fy = [s for s in stmts if str(s.get("CurPerType", "")).upper() == "FY"]
    fy.sort(key=lambda s: s.get("DiscDate", ""))
    return fy


def eval_filters(fys_asof: List[Dict[str, Any]], adjc, ma_arrays, i):
    ma5, ma25, ma75, ma200 = ma_arrays
    price = adjc[i]
    po = (None not in (ma5[i], ma25[i], ma75[i], ma200[i]) and price is not None
          and price > ma5[i] > ma25[i] > ma75[i] > ma200[i])
    fund_ok = False
    notaboo_ok = False
    if fys_asof:
        st = fys_asof[-1]
        sales, op, np_ = fnum(st.get("Sales")), fnum(st.get("OP")), fnum(st.get("NP"))
        eq, eqar = fnum(st.get("Eq")), fnum(st.get("EqAR"))
        eqar = eqar * 100 if eqar is not None else None
        opm = (op / sales) if (sales and op is not None) else None
        roe = (np_ / eq * 100) if (eq and np_ is not None and eq != 0) else None
        ops = [fnum(r.get("OP")) for r in fys_asof if fnum(r.get("OP")) is not None]
        up = len(ops) >= 2 and ops[-1] > ops[-2]
        if None not in (opm, eqar, roe):
            fund_ok = (opm >= 0.13 and eqar >= 40 and roe >= 8 and up)
        cfs = [fnum(r.get("CFO")) for r in fys_asof if fnum(r.get("CFO")) is not None][-3:]
        taboo = (eqar is not None and eqar <= 30) or (len(cfs) == 3 and all(c < 0 for c in cfs))
        notaboo_ok = (eqar is not None) and (not taboo)
    return po, fund_ok, notaboo_ok


def main() -> int:
    api_key = os.environ.get("JQUANTS_API_KEY")
    if not api_key:
        print("[error] JQUANTS_API_KEY 未設定")
        return 1
    jq = JQuants(api_key)

    today = dt.datetime.now(JST).date()
    frm = (today - dt.timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    to = today.strftime("%Y-%m-%d")

    codes = growth_codes(jq)
    if MAX_CODES:
        codes = codes[:MAX_CODES]
    print(f"[ok] 対象 東証グロース {len(codes)} 銘柄 / 期間 {frm}〜{to}")

    stats = {b: {w: {"n": 0, "reach": 0, "exp": 0.0} for w in FWD_WINDOWS} for b in BUCKETS}
    stats_open = {b: {w: {"n": 0, "reach": 0, "exp": 0.0} for w in FWD_WINDOWS} for b in BUCKETS}   # 参考の表

    for idx, code in enumerate(codes, 1):
        try:
            rows = jq.get("/equities/bars/daily", {"code": code, "from": frm, "to": to})
        except Exception as e:
            print(f"  [warn] {code} bars失敗: {e}")
            continue
        rows = [r for r in rows if fnum(r.get("AdjC")) is not None]
        rows.sort(key=lambda r: r.get("Date", ""))
        if len(rows) < 200 + max(FWD_WINDOWS) + 2:
            continue
        dates = [r.get("Date", "") for r in rows]
        adjc = [fnum(r.get("AdjC")) for r in rows]
        adjo = [fnum(r.get("AdjO")) for r in rows]          # 参考の表だけで使う
        ul = [str(r.get("UL")) for r in rows]
        ma5 = [sma_at(adjc, i, 5) for i in range(len(adjc))]
        ma25 = [sma_at(adjc, i, 25) for i in range(len(adjc))]
        ma75 = [sma_at(adjc, i, 75) for i in range(len(adjc))]
        ma200 = [sma_at(adjc, i, 200) for i in range(len(adjc))]
        ma_arrays = (ma5, ma25, ma75, ma200)

        try:
            stmts = jq.get("/fins/summary", {"code": code})
        except Exception:
            stmts = []
        fys = fy_summary(stmts)

        for i in range(200, len(rows) - 1):
            # ベース
            for w in FWD_WINDOWS:
                if i + w < len(rows):
                    res = forward_outcome(adjc, i, w)
                    if res:
                        stats["base"][w]["n"] += 1
                        stats["base"][w]["reach"] += 1 if res[0] else 0
                        stats["base"][w]["exp"] += res[1]
            add_open(stats_open, ["base"], adjo, adjc, i)
            if ul[i] != "1":
                continue
            # シグナル日までに開示済みの FY のみ（先読み防止）
            asof = [s for s in fys if s.get("DiscDate", "") <= dates[i]]
            po, fund_ok, notaboo_ok = eval_filters(asof, adjc, ma_arrays, i)
            fired = {"A": True, "A_po": po, "A_notaboo": notaboo_ok,
                     "A_fund": fund_ok, "A_full": (po and fund_ok and notaboo_ok)}
            add_open(stats_open, [b for b, ok in fired.items() if ok], adjo, adjc, i)
            for w in FWD_WINDOWS:
                if i + w >= len(rows):
                    continue
                res = forward_outcome(adjc, i, w)
                if not res:
                    continue
                for b, ok in fired.items():
                    if ok:
                        stats[b][w]["n"] += 1
                        stats[b][w]["reach"] += 1 if res[0] else 0
                        stats[b][w]["exp"] += res[1]
        if idx % 50 == 0:
            print(f"  ...{idx}/{len(codes)} 処理")

    def rate(d):
        return round(d["reach"] / d["n"] * 100, 1) if d["n"] else None

    def expv(d):
        return round(d["exp"] / d["n"] * 100, 2) if d["n"] else None

    result = {"generated_at": dt.datetime.now(JST).isoformat(timespec="seconds"),
              "period": f"{frm}〜{to}", "codes": len(codes),
              "params": {"target_up": TARGET_UP, "stop_dn": STOP_DN},
              "buckets": {}}
    for b in BUCKETS:
        result["buckets"][b] = {"label": BUCKET_LABEL[b],
                                "w": {w: {"n": stats[b][w]["n"], "reach20_pct": rate(stats[b][w]),
                                          "expectancy_pct": expv(stats[b][w])} for w in FWD_WINDOWS}}
    result["buckets_open"] = {b: {"label": BUCKET_LABEL[b],
                                  "w": {w: {"n": stats_open[b][w]["n"], "reach20_pct": rate(stats_open[b][w]),
                                            "expectancy_pct": expv(stats_open[b][w])} for w in FWD_WINDOWS}} for b in BUCKETS}

    os.makedirs("docs/data", exist_ok=True)
    with open("docs/data/backtest.json", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    render_page()          # HTML は、いま書いた JSON から作る（--render-only と同じ関数）
    print("[ok] 出力: docs/backtest.html, docs/data/backtest.json")
    print(json.dumps({b: result["buckets"][b]["w"] for b in BUCKETS}, ensure_ascii=False, indent=2))
    return 0


def render_page(src: str = "docs/data/backtest.json", dst: str = "docs/backtest.html") -> None:
    """検証の結果（src の JSON）から HTML を作る。計算はしない・API は呼ばない。"""
    result = backtest_page.load(src)
    buckets = result["buckets"]
    ref = result.get("buckets_open")             # 参考の表。2026-12-26 より前に作った JSON には無い（ベースの期待値も測っていない＝出さない）
    wins = list(buckets["base"]["w"])            # JSON のキーは文字列（"5"・"10"・"20"）

    pct = backtest_page.pct

    def cell(d):
        return f'{pct(d["reach20_pct"])}<br><span class="sub">{pct(d["expectancy_pct"])} / n={d["n"]:,}</span>'

    def table(rows):
        return backtest_page.table(
            ["条件"] + [f"{w}日<br>到達/期待値" for w in wins],
            [[b["label"]] + [cell(b["w"][w]) for w in wins] for b in rows.values()])

    base, sh = buckets["base"]["w"]["20"], buckets["A"]["w"]["20"]
    nums = [(pct(base["reach20_pct"]), f'{buckets["base"]["label"]} 20日 +20%到達率'),
            (pct(sh["reach20_pct"]), f'{buckets["A"]["label"]} 20日 +20%到達率'),
            (backtest_page.signed_pct(sh["expectancy_pct"]), f'{buckets["A"]["label"]} 20日 期待値')]
    if ref:
        nums.insert(2, (backtest_page.signed_pct(base["expectancy_pct"]), f'{buckets["base"]["label"]} 20日 期待値'))
    cards = [
        backtest_page.head_card(
            "S高シグナル × フィルタ別　+20%到達 的中率", result["generated_at"],
            f"期間: {result['period']} ／ 東証グロース {result['codes']}銘柄 ／ 生成: {backtest_page.made_at(result['generated_at'])} JST<br>\n"
            "目標+20% / 損切り-8% ／ 各セル＝[+20%到達率] ／ [期待値 / 母数n]",
            extra="東証グロースだけ（スタンダードは入っていない）"),
        # 判定の文は元のページに無いので足さない（数字だけ）
        '<div class="card"><h2>主の数字</h2>' + backtest_page.tiles(nums) + "</div>",
        '<div class="card">' + table(buckets) + "</div>",
        """<div class="card nt"><p><b>読み方</b>：到達率も期待値も、ベースとの差で読む。期待値が今の表と参考の表の両方でベースを上回るときだけ、その条件に優位があるとみなす。期待値は、-8%損切り込みの1トレード平均。フィルタを重ねた行は、いくつもの条件を並べて見た数字なので、上回っていても優位とはみなさない。母数nが小さいフィルタは統計的にブレる点に注意。<br>
フィルタはシグナル日までに開示済みの決算のみで判定（先読み防止）。</p>
<p><b>限界</b>：上場廃止除外の生存バイアス／日足終値近似／スリッページ・流動性・寄り価格未考慮／グロースのみ・直近約2年。</p>
<p>本結果は機械的検証であり投資助言ではない。最終判断は自己責任。</p></div>""",
    ]
    if ref:                                      # 今の表の下・読み方の上に、別の表として出す
        cards.insert(3, '<div class="card"><h2>参考: 翌営業日の始値で買った場合</h2>\n'
                     '<p class="sub" style="margin:0 0 8px">S高に張り付いた日は終値で買えないことが多いので、買える値段で数え直したもの</p>\n'
                     + table(ref) + "</div>")
    backtest_page.write(dst, "S高×フィルタ別 +20%到達 バックテスト", "./backtest.html", cards)


if __name__ == "__main__":
    if "--render-only" in sys.argv[1:]:          # JSON から HTML だけを作り直す（API を呼ばない）
        render_page()
        print("[ok] 作り直し: docs/backtest.html（docs/data/backtest.json から・API 0）")
        sys.exit(0)
    sys.exit(main())
