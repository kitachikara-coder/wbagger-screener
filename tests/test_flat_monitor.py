#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""平行線の表示と監視ページ（flat_monitor.py・screener.py の flat 部分）。ネット不要。

依頼書 docs/handover/Code依頼_平行線の表示と監視ページ_20261218.md の V3。
`python3 -m pytest tests/ -q` でも `python3 tests/test_flat_monitor.py` でも実行可。
"""

import os
import re
import sys
import json
import shutil
import tempfile
import datetime as dt

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import flat_pattern as fp       # noqa: E402
import flat_monitor as fm       # noqa: E402
import screener as sc           # noqa: E402

BT_JSON = os.path.join(ROOT, "docs", "data", "backtest_flat.json")


# ----------------------------------------------------------------------
# 合成の日足
# ----------------------------------------------------------------------
def bdays(n, end="2026-12-11"):
    d, out = dt.date.fromisoformat(end), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= dt.timedelta(days=1)
    return out[::-1]


def rows_of(code, days, closes, highs=None, lows=None, uls=None, adj=None, vo=100000.0, present=None):
    """1銘柄の日付一括の行（生値）。present[i] が False の日は行を出さない（上場前など）。"""
    out = {}
    for i, d in enumerate(days):
        if present is not None and not present[i]:
            continue
        c = closes[i]
        h = highs[i] if highs is not None else c
        lo = lows[i] if lows is not None else c
        out[d] = {"Code": code, "Date": d, "O": c, "H": h, "L": lo, "C": c,
                  "UL": "1" if (uls is not None and uls[i]) else "0",
                  "Vo": vo if c == c else None, "AdjFactor": (adj[i] if adj is not None else 1.0)}
    return out


def store_of(days, stocks):
    """stocks: {code: rows_of(...) の戻り値}"""
    st = fm.DayStore(stocks.keys())
    for d in days:
        st.add(d, [r[d] for r in stocks.values() if d in r])
    return st


def jump_wave(n=210, t0=100, k=None, level=1200.0, peak=1400.0, B=1000.0):
    """前は B で横ばい → t0 に終値 +40%（S高・急騰の両方）→ k の前日まで peak → k から level で横ばい。
    山 P=peak・急落の線 B+0.5(P−B)=1200。level=1200 はちょうど半分。平行線は n−k 日（peak/level > 1.15）。"""
    k = n - 30 if k is None else k
    c = [B] * t0 + [peak] * (k - t0) + [level] * (n - k)
    ul = [False] * n
    ul[t0] = True
    return c, ul


def touch_wave(n=210, events=(100,), B=1000.0, touch=1300.0, close=1050.0):
    """S高に「触れた」だけの波（高値 touch・終値 close）。急騰の日は「終値 +10% か S高」なので、この波は急騰の波でもある。
    山 1300・急落の線 1150 → 翌日から急落済み。終値は 1000〜1050 なので平行線は窓の最初まで届く。"""
    c = [B] * n
    h = [B] * n
    ul = [False] * n
    for e in events:
        ul[e] = True
        h[e] = touch
    for i in range(min(events), n):
        c[i] = close
        h[i] = max(h[i], close)
    return c, h, ul


def scan1(days, c, h=None, ul=None, adj=None, present=None, code="12340"):
    st = store_of(days, {code: rows_of(code, days, c, highs=h, uls=ul, adj=adj, present=present)})
    return fm.scan(st, days)


# ----------------------------------------------------------------------
# A-1. カード ⑤「今回のS高の前」
# ----------------------------------------------------------------------
def _bw(c, ul, h=None, lo=None, sh_i=None, days=None):
    n = len(c)
    days = days or bdays(n)
    h = h or c
    lo = lo or c
    sh_i = n - 1 if sh_i is None else sh_i
    return fm.before_wave(days, h, lo, c, ul, days[sh_i]), days


def test_before_no_previous_wave():
    n = 120
    c = [1000.0 + (i % 5) for i in range(n)]
    ul = [False] * n
    c[110], ul[110] = 1300.0, True
    b, days = _bw(c, ul, sh_i=110)
    assert b["t0"] == days[110] and b["nsh"] == 1
    assert b["prev"] is None, "前回の波が無ければ prev は None（画面は「なし」）"
    # 前60営業日: 最高 1004・最安 1000
    assert b["quiet_pct"] == round((1004 / 1000 - 1) * 100, 1)
    assert b["flat"] == 110 and b["flat_open"] is True, "取得した日足の最初まで平行線（以上）"


def test_before_insufficient_bars():
    """上場から60営業日に足りない: 値幅は計算しない（None）。平行線は取れた分だけで「以上」。"""
    n = 40
    c = [500.0] * n
    ul = [False] * n
    c[30], ul[30] = 600.0, True
    b, days = _bw(c, ul, sh_i=30)
    assert b["quiet_pct"] is None
    assert b["flat"] == 30 and b["flat_open"] is True
    assert b["prev"] is None


def test_before_second_day_of_wave():
    """一覧の S高日が波の2日目: t0 は波の最初の日・nsh は一覧の S高日までの数。"""
    n = 100
    c = [1000.0] * n
    ul = [False] * n
    for i, v in ((90, 1150.0), (92, 1320.0), (95, 1500.0)):
        c[i], ul[i] = v, True
    b, days = _bw(c, ul, sh_i=92)
    assert b["t0"] == days[90]
    assert b["nsh"] == 2, "一覧の S高日（2日目）までの数。後の 95 は数えない"
    assert b["flat"] == 90


def test_before_previous_wave_half_and_not_half():
    n = 200
    days = bdays(n)
    base = [1000.0] * n
    # 前回の波（40）→ 山 1400 → 1150（半分以上戻した＝線 1200 以下）→ 今回の波 150
    c = list(base)
    ul = [False] * n
    c[40], ul[40] = 1400.0, True
    for i in range(41, 150):
        c[i] = 1150.0
    c[150], ul[150] = 1450.0, True
    b = fm.before_wave(days, c, c, c, ul, days[150])
    assert b["prev"] == {"te": days[40], "gap": 110, "half": True}
    # 戻していない（1300 のまま）
    c2 = list(c)
    for i in range(41, 150):
        c2[i] = 1300.0
    b2 = fm.before_wave(days, c2, c2, c2, ul, days[150])
    assert b2["prev"]["half"] is False and b2["prev"]["gap"] == 110


def test_before_unknown_and_missing():
    days = bdays(10)
    c = [100.0] * 10
    ul = [False] * 10
    assert fm.before_wave(days, c, c, c, ul, None)["t0"] is None
    assert fm.before_wave(days, c, c, c, ul, "2099-01-01")["t0"] is None, "S高日が日足に無い"
    assert fm.before_wave(days, c, c, c, ul, days[5])["t0"] is None, "その日が S高でない"
    b = fm.before_wave([], [], [], [], [], "2026-12-11")
    assert b["bars"] == 0 and b["t0"] is None


def test_before_counts_non_traded_days_as_business_days():
    """取引の無い日（四本値が空）も営業日として数える（DEFS の営業日）。"""
    n = 100
    c = [1000.0] * n
    ul = [False] * n
    for i in range(50, 60):
        c[i] = None
    c[90], ul[90] = 1300.0, True
    b, days = _bw(c, ul, sh_i=90)
    assert b["flat"] == 90 and b["t0"] == days[90]


def test_card_before_in_latest_json_and_index():
    """analyze_candidate が card.before を足し、latest.json に出る（既存キーは変えない）。"""
    from test_screener_render import build_records, render_to_tmp
    recs, _ = build_records()
    for r in recs:
        assert "before" in r["card"]
        assert set(r["card"]["before"]) >= {"t0", "nsh", "quiet_pct", "flat", "flat_open", "prev", "bars"}
    html, j = render_to_tmp(recs)
    assert all("before" in c["card"] for c in j["candidates"])
    assert "function beforeHtml(b)" in html and "h += beforeHtml(c.before);" in html
    assert 'const BEFORE_NOTE = "";' in html, "長期検証の集計が無いときは注記を出さない（定義の説明だけ）"
    d = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(d, "data"))
        shutil.copy(BT_JSON, os.path.join(d, "data", "backtest_flat.json"))
        sc.render("2026-09-11", recs, dict(sc.DEFAULT_CRITERIA), docs=d)
        html = open(os.path.join(d, "index.html"), encoding="utf-8").read()
    finally:
        shutil.rmtree(d)
    assert ('const BEFORE_NOTE = "再S高の率は、前60営業日が静かな銘柄の方が低かった'
            '（2016-12〜2025-06・60営業日以内 静か 23.2% 対 荒い 35.4%）。表示のみ";') in html


def test_card_before_failure_does_not_drop_the_stock():
    b = sc.card_before([{"Date": "2026-12-11", "AdjH": "x", "AdjL": 1, "AdjC": 1, "UL": "1"}], "2026-12-11")
    assert set(b) >= {"t0", "prev", "bars"}


# ----------------------------------------------------------------------
# A-2. 監視ページの一覧（scan）
# ----------------------------------------------------------------------
def test_state_row_values_and_both_triggers_one_row():
    days = bdays(210)
    c, ul = jump_wave(t0=100, k=180)
    res = scan1(days, c, ul=ul)
    assert res["counts"] == {"rows": 1, "sh": 1, "up": 1, "both": 1}
    r = res["rows"][0]
    assert r["ks"] == ["S高", "急騰"], "両方に当たる銘柄は1行で、S高が先"
    assert r["c"] == "1234" and r["rc"] == "12340"
    assert r["L"] == 30 and r["lo"] is False and r["lw"] == 0.0
    t = r["tr"][0]
    assert (t["d0"], t["de"], t["ns"], t["b"], t["p"], t["ag"]) == (days[100], days[100], 1, 1000.0, 1400.0, 109)
    assert t["su"] == 40.0 and r["su"] == 40.0
    assert r["fp"] == round((1200 / 1400 - 1) * 100, 1)
    assert r["to"] == round(1200 * 100000 / 1e8, 2) and r["px"] == 1200.0
    ch = res["charts"]["12340"]
    assert ch["fb"] == 180 and ch["s0"] == 100 - fm.SPARK_BEFORE and ch["sd"] == [100] and ch["pk"] == 1400.0
    assert len(ch["rows"]) == 210 and ch["rows"][-1][0] == days[-1][5:].replace("-", "/")


def test_age_boundaries_10_and_120():
    days = bdays(210)
    for te, ok in ((199, True), (200, False), (89, True), (88, False)):
        c, h, ul = touch_wave(events=(te,))
        res = scan1(days, c, h, ul)
        got = [r["tr"][0]["ag"] for r in res["rows"]]
        assert (got == [209 - te]) if ok else (got == []), (te, got)


def test_flat_length_exactly_15():
    days = bdays(210)
    for k, ok in ((195, True), (196, False)):
        c, ul = jump_wave(k=k)
        res = scan1(days, c, ul=ul)
        assert bool(res["rows"]) is ok, (k, res["counts"])
        if ok:
            assert res["rows"][0]["L"] == 15


def test_exact_half_retrace():
    days = bdays(210)
    c, ul = jump_wave(level=1200.0)
    assert scan1(days, c, ul=ul)["rows"], "ちょうど半分（1200）は急落に数える"
    c, ul = jump_wave(level=1200.5)
    assert not scan1(days, c, ul=ul)["rows"], "半分に届かない（1200.5）は数えない"


def test_later_wave_and_not_first_wave():
    days = bdays(210)
    c, ul = jump_wave(k=130)
    ul2 = list(ul)
    ul2[150] = True        # その後の S高（第1波の50営業日後＝それ自体は第1波でない）。第1波の状態はその前日まで
    res = scan1(days, c, ul=ul2)
    assert "S高" not in [k for r in res["rows"] for k in r["ks"]], "その後に同じ種類の日があれば状態でない"
    c, ul = jump_wave(t0=100, k=180)
    ul3 = list(ul)
    ul3[60] = True                              # 前60営業日の中に S高 → 第1波ではない
    res = scan1(days, c, ul=ul3)
    assert "S高" not in [k for r in res["rows"] for k in r["ks"]]


def test_split_crossing_same_values_in_base_units():
    """分割（1:2）をまたいでも、調整後の値は分割の無い場合と同じ（価格は基準日の単位）。"""
    days = bdays(210)
    c, ul = jump_wave(t0=100, k=180)
    plain = scan1(days, c, ul=ul)["rows"][0]
    raw = [v if i < 150 else v / 2 for i, v in enumerate(c)]
    adj = [1.0] * 210
    adj[150] = 0.5
    split = scan1(days, raw, ul=ul, adj=adj)["rows"][0]
    for k in ("L", "su", "fp", "ag", "lw", "ks"):
        assert split[k] == plain[k], k
    assert split["tr"][0]["b"] == 500.0 and split["tr"][0]["p"] == 700.0 and split["px"] == 600.0


def test_young_listing_and_window_short_wave_counts():
    """上場から60営業日に足りない波は young（定義どおり第1波に数えない）。
    窓の最初からある銘柄で、窓に収まらず第1波か判定できない波は unjudged（上部のカードに件数）。"""
    days = bdays(210)
    ev = tuple(range(50, 96, 5))                # 50〜95（10日・間隔5）＝波の長さ 45
    c, h, ul = touch_wave(events=ev)
    res = scan1(days, c, h, ul)
    assert res["rows"] == []
    assert res["unjudged"] == {"S高": ["12340"], "急騰": ["12340"]}, "S高の日は急騰の日でもある"
    assert res["young"] == {"S高": [], "急騰": []}
    pres = [i >= 10 for i in range(210)]
    res2 = scan1(days, c, h, ul, present=pres)
    assert res2["unjudged"] == {"S高": [], "急騰": []}
    assert res2["young"] == {"S高": ["12340"], "急騰": ["12340"]}
    # 上場が窓の途中でも、上場から60営業日あれば普通に判定する
    c, ul = jump_wave(t0=100, k=180)
    pres = [i >= 30 for i in range(210)]
    assert scan1(days, c, ul=ul, present=pres)["counts"]["rows"] == 1


def test_unjudged_requires_crash_and_flat():
    """判定できない波でも、急落していない・平行線が短いものは数えない（第1波でも状態にならない）。"""
    days = bdays(210)
    ev = tuple(range(50, 96, 5))
    c, h, ul = touch_wave(events=ev, close=1300.0)   # 終値も 1300 のまま＝急落していない
    res = scan1(days, c, h, ul)
    assert res["unjudged"]["S高"] == []


def test_no_lookahead():
    """基準日の答えは、その後の日足があっても・その後の日足が何であっても同じ。"""
    days = bdays(230)
    c, ul = jump_wave(n=230, t0=100, k=180)
    rows = rows_of("12340", days, c, uls=ul)
    win = days[:210]
    a = fm.scan(store_of(win, {"12340": rows}), win)
    rows2 = dict(rows)
    for d in days[210:]:
        rows2[d] = dict(rows2[d], C=99999.0, H=99999.0, UL="1", AdjFactor=0.1)
    b = fm.scan(store_of(days, {"12340": rows2}), win)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_order_by_turnover_desc_none_last():
    days = bdays(210)
    c, ul = jump_wave(t0=100, k=180)
    stocks = {"11110": rows_of("11110", days, c, uls=ul, vo=1000.0),
              "22220": rows_of("22220", days, c, uls=ul, vo=500000.0),
              "33330": rows_of("33330", days, c, uls=ul, vo=1000.0),
              "44440": rows_of("44440", days, c, uls=ul, vo=0.0)}
    for d in days[-15:]:                         # 直近20本のうち値のある日が 5本 → 代金は出さない
        stocks["44440"][d]["Vo"] = None
    res = fm.scan(store_of(days, stocks), days)
    assert [r["rc"] for r in res["rows"]] == ["22220", "11110", "33330", "44440"]
    assert res["rows"][-1]["to"] is None


def test_empty_and_missing_days():
    days = bdays(210)
    st = fm.DayStore(["12340"])
    for d in days:
        st.add(d, [])
    res = fm.scan(st, days)
    assert res["rows"] == [] and res["counts"] == {"rows": 0, "sh": 0, "up": 0, "both": 0}
    try:
        fm.scan(st, days + ["2026-12-14"])
        raise AssertionError("日足の無い日で黙って進んではいけない")
    except ValueError as e:
        assert "日足が無い日" in str(e)


def test_turnover20_needs_10_values():
    to = np.array([np.nan] * 11 + [1.0] * 9)
    assert fm.turnover20(to) is None
    to = np.array([np.nan] * 10 + [1.0] * 5 + [2.0] * 5)
    assert fm.turnover20(to) == 1.5


def test_business_days_and_common_stock():
    cal = [{"Date": "2026-12-10", "HolDiv": "1"}, {"Date": "2026-12-11", "HolDiv": "1"},
           {"Date": "2026-12-12", "HolDiv": "0"}, {"Date": "2026-12-31", "HolDiv": "0"},
           {"Date": "2026-12-09", "HolDiv": "2"}, {"Date": "2026-12-14", "HolDiv": "1"}]
    assert fm.business_days(cal, "2026-12-11", 2) == ["2026-12-10", "2026-12-11"]
    assert fm.business_days(cal, "2026-12-11") == ["2026-12-09", "2026-12-10", "2026-12-11"]
    assert fm.common_stock("13010", "011") and fm.common_stock("338A0", None)
    assert not fm.common_stock("25935", "011") and not fm.common_stock("13010", "012") and not fm.common_stock("1301")


def test_same_definition_as_flat_pattern_on_random_series():
    """窓の一覧の状態は flat_pattern（長期検証と同じ関数）の state と同じ（乱数の系列で）。"""
    rng = np.random.default_rng(1218)
    days = bdays(210)
    stocks = {}
    for j in range(60):
        r = np.exp(np.cumsum(rng.normal(0, 0.03, 210)))
        c = 500 * r
        ul = rng.random(210) < 0.02
        c = np.where(ul, c * 1.2, c)
        stocks[f"{1000 + j}0"] = rows_of(f"{1000 + j}0", days, list(c), uls=list(ul))
    res = fm.scan(store_of(days, stocks), days)
    got = {(r["rc"], k) for r in res["rows"] for k in r["ks"]}
    want = set()
    for code, rows in stocks.items():
        c = np.array([rows[d]["C"] for d in days])
        sh = np.array([rows[d]["UL"] == "1" for d in days])
        cf = fp.ffill(c)
        L = fp.flat_span(cf)
        for kind, ev in (("S高", sh), ("急騰", fp.surge_days(c, sh))):
            st = fp.state_arrays(210, fp.first_waves(c, c, cf, ev), L)
            if st["state"][-1]:
                want.add((code, kind))
    assert got == want and len(got) > 0


# ----------------------------------------------------------------------
# 長期検証の数字から作る文（必須の文）
# ----------------------------------------------------------------------
def test_evidence_texts_from_backtest_json():
    ev = fm.evidence(BT_JSON)
    assert ev["ok"]
    lines = fm.evidence_lines(ev)
    assert lines == [
        "この一覧は「S高（または急騰）の後に急落し、いま横ばいの銘柄」を条件どおりに並べたもので、買う銘柄を選んだものではない。",
        "長期の検証（2016-12〜2025-06）では、この状態で買った損益は全銘柄より +0.30ポイント良かった。"
        "ただし差が出たのは1日の売買代金が1,000万円未満の銘柄で、1億円以上では差が無かった（+0.09・誤差の範囲）。",
        "平行線が長いほど、その後20営業日に再S高する率は下がる（15〜20日目 9.9% → 91日以上 4.5%）。",
        "投資助言ではない。"]
    assert ev["before_note"] == ("再S高の率は、前60営業日が静かな銘柄の方が低かった"
                                 "（2016-12〜2025-06・60営業日以内 静か 23.2% 対 荒い 35.4%）。表示のみ")


def test_evidence_missing_file_and_wording():
    ev = fm.evidence("/nonexistent/backtest_flat.json")
    assert ev["ok"] is False
    assert fm.evidence_lines(ev) == [fm.LEAD, fm.EVIDENCE_MISSING, fm.NO_ADVICE]
    assert fm._diff_text(0.0009, 0.48) == "差が無かった（+0.09・誤差の範囲）"
    assert fm._diff_text(-0.003, -3.0, "全銘柄") == "全銘柄より -0.30ポイント悪かった"
    assert fm._yen(0.1) == "1,000万円" and fm._yen(1.0) == "1億円"


# ----------------------------------------------------------------------
# 監視ページ（screener.py）
# ----------------------------------------------------------------------
def _flat_res():
    days = bdays(210)
    c, ul = jump_wave(t0=100, k=180)
    c2, h2, ul2 = touch_wave(events=(150,))
    c2[120] = 1110.0                  # 終値 +11%（S高でない急騰の日）→ 急騰の波は第1波でない＝この銘柄は S高だけ
    stocks = {"12340": rows_of("12340", days, c, uls=ul),
              "56780": rows_of("56780", days, c2, highs=h2, uls=ul2, vo=900000.0)}
    res = fm.scan(store_of(days, stocks), days, {"12340": "テスト工業", "56780": "見本商事"},
                  {"12340": "グロース", "56780": "スタンダード"}, {"12340": "電気機器", "56780": "卸売業"})
    for r in res["rows"]:
        r["mcl"], r["edt"], r["es"], r["ed"] = sc.MATERIAL_UNSET, None, None, None
    return days, res


def _render_flat(res=None, target="2026-12-11", with_bt=True):
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "data"))
    if with_bt:
        shutil.copy(BT_JSON, os.path.join(d, "data", "backtest_flat.json"))
    res = res if res is not None else _flat_res()[1]
    payload = sc.render_flat(target, res, docs=d)
    html = open(os.path.join(d, "flat.html"), encoding="utf-8").read()
    j = json.load(open(os.path.join(d, "data", "flat.json"), encoding="utf-8"))
    shutil.rmtree(d)
    return html, j, payload


def _rows_const(html):
    i = html.index("const ROWS = ") + len("const ROWS = ")
    return json.loads(html[i:html.index(";\nconst TARGET", i)])


def test_flat_page_mandatory_text_on_top_not_collapsed():
    html, j, _ = _render_flat()
    lead = html.index('<div class="card lead">')
    for line in fm.evidence_lines(fm.evidence(BT_JSON)):
        i = html.index(line)
        assert i > lead and i < html.index('<div class="kpis"'), line
    assert "<details" not in html[:html.index('<div class="kpis"')], "必須の文は折りたたまない"
    body = html[html.index("</nav>"):]          # 左レールにも同じリンクがある（2026-12-26〜）ので、レールの後ろだけを見る
    assert body.count('<a href="./backtest_flat.html">') == 1
    assert body.index('<a href="./backtest_flat.html">') > body.index("投資助言ではない。")
    for w in ("買い", "狙い目", "そろそろ", "◎", "○", "△"):
        assert w not in re.sub(r"<script>.*?</script>", "", html, flags=re.S), w


def test_flat_page_rows_order_and_no_default_filter():
    _, res = _flat_res()
    html, j, _ = _render_flat(res)
    rows = _rows_const(html)
    assert [r["rc"] for r in rows] == ["56780", "12340"], "既定の並び＝代金の高い順（Python 側で確定）"
    assert [r["rc"] for r in j["rows"]] == ["56780", "12340"]
    assert "const st = {k: '', mkt: '', liq: '', man: false, q: '', sortK: null, sortDir: 1, open: null};" in html
    assert "if (st.sortK) cur = cur.slice().sort(cmp);" in html, "見出しを押すまで並べ替えない"
    assert "'表示 ' + cur.length + ' / ' + ROWS.length + ' 件'" in html
    assert "charts" not in j and "rows" in j and j["error"] is None
    assert all("sp" not in r for r in j["rows"])
    assert j["counts"] == {"rows": 2, "sh": 2, "up": 1, "both": 1}
    assert j["window"] == {"days": 210, "from": bdays(210)[0], "to": "2026-12-11"}


def test_flat_page_table_has_8_columns_and_card_shows_unjudged():
    html, _, _ = _render_flat()
    i = html.index("const COLS = [")
    cols = re.findall(r"t: '([^']+)'", html[i:html.index("];", i)])
    assert cols == ["銘柄", "きっかけ", "急騰幅", "山から", "平行線", "波から", "代金(20日)", "値動き"]
    assert "['窓に収まらない波', u.sh + u.up, '件'" in html
    assert '"unjudged": {"sh": 0, "up": 0}' in html


def test_flat_page_no_external_loads_and_rail_of_6():
    html, _, _ = _render_flat()
    assert not re.search(r"<script[^>]+src=", html)
    assert not re.search(r"<link[^>]+href=", html)
    urls = set(re.findall(r'https?://[^"\'\s<>)]+', html))
    assert urls == {"https://kitachikara-coder.github.io/kabu-charts/"}, urls
    i = html.index('<nav class="rail" aria-label="ページ">')
    nav = html[i:html.index("</nav>", i)]
    # 2026-12-26 に「平行線 検証」を足して6本（依頼書「検証ページの左レールと白カード型」）
    assert re.findall(r'href="([^"]+)"', nav) == ["./", "./flat.html", "./backtest_dip.html", "./backtest.html",
                                                   "./backtest_flat.html", "https://kitachikara-coder.github.io/kabu-charts/"]
    assert '<a class="on" href="./flat.html" aria-current="page">平行線</a>' in nav
    assert html.count("<script>") == 3


def test_flat_page_shares_js_with_index():
    """表の部品は index.html と同じ関数（_TABLE_JS から切り出した文字列そのもの）。"""
    html, _, _ = _render_flat()
    shared = sc._js_defs(sc._TABLE_JS, sc.FLAT_SHARED_JS)
    assert shared in html
    for name in ("function esc(s)", "function matBd(m)", "function earnHtml(r)", "function spark(r)",
                 "function cmp(a, b)", "function seg(id, items, key)"):
        assert name in shared, name
    assert "function candle(rows, shi, peak, W)" in html
    try:
        sc._js_defs(sc._TABLE_JS, ["no_such_function"])
        raise AssertionError("見つからない名前は止める")
    except ValueError:
        pass


def test_flat_page_uses_the_same_material_classes():
    """材料分類→色の対応は index.html と同じ1か所（MATERIAL_CSS）。6つとも入る。"""
    html, _, _ = _render_flat()
    i = html.index("const MAT_CLASS = ") + len("const MAT_CLASS = ")
    assert json.loads(html[i:html.index(";\n", i)]) == sc.MATERIAL_CSS and len(sc.MATERIAL_CSS) == 6
    for k in sc.MATERIAL_CSS.values():
        assert html.count("." + k + "{background:") == 1, k


def test_flat_page_empty():
    days = bdays(210)
    st = fm.DayStore([])
    for d in days:
        st.add(d, [])
    html, j, _ = _render_flat(fm.scan(st, days))
    assert j["rows"] == [] and j["counts"]["rows"] == 0
    assert "該当なし（基準日に「急落後の平行線」の状態にある銘柄が無い）。" in html


def test_flat_page_without_backtest_json():
    html, _, _ = _render_flat(with_bt=False)
    assert fm.EVIDENCE_MISSING in html and fm.LEAD in html and fm.NO_ADVICE in html


def test_flat_error_page():
    d = tempfile.mkdtemp()
    try:
        sc.render_flat_error("2026-12-11", "RuntimeError: 営業日カレンダーに基準日 2026-12-11 が無い", docs=d)
        html = open(os.path.join(d, "flat.html"), encoding="utf-8").read()
        j = json.load(open(os.path.join(d, "data", "flat.json"), encoding="utf-8"))
        assert "生成に失敗した（RuntimeError: 営業日カレンダーに基準日 2026-12-11 が無い）" in html
        assert j["error"].startswith("RuntimeError") and j["rows"] == []
        assert fm.LEAD in html and fm.NO_ADVICE in html
        assert '<a class="on" href="./flat.html" aria-current="page">平行線</a>' in html
        assert "<script>" not in html
    finally:
        shutil.rmtree(d)


class CalJQ:
    """営業日カレンダーと日付一括だけを返すモック。"""

    def __init__(self, days, stocks, cal_days=None, empty=()):
        self.days, self.stocks, self.empty = days, stocks, set(empty)
        self.cal = [{"Date": d, "HolDiv": "1"} for d in (cal_days if cal_days is not None else days)]
        self.calls = []

    def get(self, path, params=None):
        p = dict(params or {})
        self.calls.append((path, p))
        if path == "/markets/calendar":
            return [r for r in self.cal if p.get("from", "") <= r["Date"] <= p.get("to", "9999")]
        if path == "/equities/bars/daily" and "date" in p:
            if p["date"] in self.empty:
                return []
            return [r[p["date"]] for r in self.stocks.values() if p["date"] in r]
        return []


def _build(jq, store, docs):
    sc.REQ["n"] = 0
    ok = sc.build_flat_page(jq, "2026-12-11", store, {"12340": "テスト工業"}, {"12340": "グロース"},
                            {"12340": "電気機器"}, {}, docs=docs)
    return ok


def test_build_flat_page_fetches_only_missing_days():
    days = bdays(210)
    c, ul = jump_wave(t0=100, k=180)
    stocks = {"12340": rows_of("12340", days, c, uls=ul)}
    store = fm.DayStore(["12340"])
    for d in days[-20:]:                         # index の走査で取った20日
        store.add(d, [stocks["12340"][d]])
    jq = CalJQ(days, stocks)
    d = tempfile.mkdtemp()
    try:
        assert _build(jq, store, d) is True
        paths = [c[0] for c in jq.calls]
        assert paths.count("/markets/calendar") == 1
        assert paths.count("/equities/bars/daily") == 190, "足りない日だけ（210−20）"
        assert sc.REQ["n"] == 191
        j = json.load(open(os.path.join(d, "data", "flat.json"), encoding="utf-8"))
        assert j["error"] is None and [r["rc"] for r in j["rows"]] == ["12340"]
        assert j["rows"][0]["mcl"] == sc.MATERIAL_UNSET
    finally:
        shutil.rmtree(d)


def test_build_flat_page_failures_write_error_and_never_raise():
    days = bdays(210)
    c, ul = jump_wave()
    stocks = {"12340": rows_of("12340", days, c, uls=ul)}
    cases = [(CalJQ(days, stocks, cal_days=[]), fm.DayStore(["12340"]), "営業日カレンダーに基準日"),
             (CalJQ(days, stocks, cal_days=days[-100:]), fm.DayStore(["12340"]), "営業日が 100/210"),
             (CalJQ(days, stocks, empty={days[50]}), fm.DayStore(["12340"]), "の日足が空だった"),
             (CalJQ(days, stocks), RuntimeError("写せなかった"), "日足を写せなかった")]
    for jq, store, why in cases:
        d = tempfile.mkdtemp()
        try:
            assert _build(jq, store, d) is False
            html = open(os.path.join(d, "flat.html"), encoding="utf-8").read()
            j = json.load(open(os.path.join(d, "data", "flat.json"), encoding="utf-8"))
            assert "生成に失敗した（" in html and why in html, why
            assert why in j["error"]
        finally:
            shutil.rmtree(d)


def test_flat_store_from_cache_population():
    cache = {"2026-12-11": [{"Code": "13010", "C": 1}, {"Code": "25935", "C": 1}, {"Code": "99990", "C": 1}]}
    st = sc.flat_store_from_cache(cache, {"13010", "25935", "99990"}, {"13010": "011", "25935": "011", "99990": "012"})
    assert st.codes == ["13010"], "普通株（5桁目が 0）・内国株（ProdCat 011）だけ"
    assert "2026-12-11" in st.days


def test_main_writes_index_first_and_flat_failure_does_not_stop():
    """main(): index.html・latest.json を書いてから監視ページ。カレンダーが空でも rc=0・flat.html は失敗の表示。"""
    from test_screener_main import ScriptedJQ, run_main, _master, _bars
    d = tempfile.mkdtemp()
    try:
        rc = run_main(ScriptedJQ(_master(), _bars()), docs=d)
        assert rc == 0
        assert os.path.exists(os.path.join(d, "index.html"))
        html = open(os.path.join(d, "flat.html"), encoding="utf-8").read()
        assert "生成に失敗した（" in html
        j = json.load(open(os.path.join(d, "data", "flat.json"), encoding="utf-8"))
        assert j["error"]
        assert os.path.getmtime(os.path.join(d, "index.html")) <= os.path.getmtime(os.path.join(d, "flat.html"))
    finally:
        shutil.rmtree(d)


def test_index_rail_is_shared_and_only_link_added():
    from test_screener_render import build_records, render_to_tmp
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    i = html.index('<nav class="rail" aria-label="ページ">')
    nav = html[i:html.index("</nav>", i) + len("</nav>")]
    assert nav == sc.rail_html("./")
    assert nav == ('<nav class="rail" aria-label="ページ">\n'
                   '  <a class="on" href="./" aria-current="page">S高<br>押し目</a>\n'
                   '  <a href="./flat.html">平行線</a>\n'
                   '  <span class="sep" aria-hidden="true"></span>\n'
                   '  <a href="./backtest_dip.html">押し目<br>検証</a>\n'
                   '  <a href="./backtest.html">S高<br>検証</a>\n'
                   '  <a href="./backtest_flat.html">平行線<br>検証</a>\n'
                   '  <a href="https://kitachikara-coder.github.io/kabu-charts/">kabu<br>charts</a>\n'
                   '</nav>')


if __name__ == "__main__":
    import inspect
    fns = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and inspect.isfunction(f)]
    for n, f in fns:
        f()
        print("ok", n)
    print(f"{len(fns)} passed")
