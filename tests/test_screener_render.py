#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""層A（一覧のレンダリング）のエンドツーエンド検証。ネット不要（API はモック）。

`python3 -m pytest tests/ -q` でも `python3 tests/test_screener_render.py` でも実行可。
"""

import os
import re
import sys
import json
import shutil
import datetime as dt
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import screener as sc   # noqa: E402

TARGET = "2026-09-11"


def weekdays(end, n):
    d, out = dt.date.fromisoformat(end), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= dt.timedelta(days=1)
    return out[::-1]          # 昇順


def synth_bars(code, n=260, sh_offset=None):
    """決定的な日足。sh_offset を渡すとその位置(末尾からの本数)を S高日にする。"""
    dates = weekdays(TARGET, n)
    rows = []
    for i, d in enumerate(dates):
        c = 1000.0 + (i % 17) * 5.0 + i * 0.5
        vo = 50000.0 + (i % 11) * 1000.0
        ul = False
        if sh_offset is not None and i == n - 1 - sh_offset:
            c, vo, ul = c * 1.25, vo * 12, True
        rows.append({"Code": code, "Date": d, "UL": "1" if ul else "0",
                     "O": c * 0.99, "H": c * 1.01, "L": c * 0.98, "C": c, "Vo": vo,
                     "AdjO": c * 0.99, "AdjH": c * 1.01, "AdjL": c * 0.98,
                     "AdjC": c, "AdjVo": vo})
    return rows


FINS = [{"CurPerType": "FY", "DiscDate": "2025-05-10", "Sales": 10000.0, "OP": 1500.0,
         "NP": 1000.0, "Eq": 8000.0, "EqAR": 0.55, "CFO": 1200.0, "ShOutFY": 20000000.0,
         "TrShFY": 0.0},
        {"CurPerType": "FY", "DiscDate": "2026-05-10", "Sales": 12000.0, "OP": 1900.0,
         "NP": 1300.0, "Eq": 9000.0, "EqAR": 0.58, "CFO": 1500.0, "ShOutFY": 20000000.0,
         "TrShFY": 0.0}]


class FakeJQ:
    def __init__(self, bars_by_code, fins=None, margin=None):
        self.bars_by_code = bars_by_code
        self.fins = FINS if fins is None else fins
        self.margin = margin or []
        self.calls = []

    def get(self, path, params=None):
        p = dict(params or {})
        self.calls.append((path, p))
        if path == "/equities/bars/daily":
            if "code" in p:
                return list(self.bars_by_code.get(p["code"], []))
            return [b for rows in self.bars_by_code.values()
                    for b in rows if b["Date"] == p.get("date")]
        if path == "/fins/summary":
            return list(self.fins)
        if path == "/markets/margin-interest":
            return list(self.margin)
        return []


def build_records(manual_dir=None, sectors=None, ecal=None, chg_all=None):
    # 手入力は既定で「無し」。下の 338A は実在の銘柄なので、何も渡さないと本物の manual/338A.yaml を
    # 読んでしまう（2027-01-02 に YAML が入って、手入力が空の前提のテストが落ちた）
    manual_dir = manual_dir or os.path.join(tempfile.gettempdir(), "no_such_dir_xyz")
    # コードは実データと同じ5桁（表示は disp_code で4桁になる）。
    # 13010→"1301" / 338A0→"338A" / 99970→"9997"
    bars = {"13010": synth_bars("13010", sh_offset=8),     # 押し目進行中
            "338A0": synth_bars("338A0", sh_offset=0),     # 当日S高・新形式コード
            "99970": synth_bars("99970", n=12, sh_offset=3)}   # 履歴が20本に満たない銘柄
    jq = FakeJQ(bars)
    names = {"13010": "アルファ", "338A0": "ベータ", "99970": "ガンマ"}
    mkt = {"13010": "グロース", "338A0": "スタンダード", "99970": "グロース"}
    sec = sectors or {"13010": "情報・通信業", "338A0": "電気機器", "99970": "情報・通信業"}
    recs = []
    for code in ("13010", "338A0", "99970"):
        rows = bars[code]
        sh_date = [r["Date"] for r in rows if r["UL"] == "1"][-1]
        item = {"code": code, "close": rows[-1]["C"], "change_pct": 1.5,
                "stop_high": rows[-1]["UL"] == "1", "volume": rows[-1]["Vo"],
                "sh_date": sh_date, "sh_vol": None, "sh_close": None,
                "date_target": TARGET}
        recs.append(sc.analyze_candidate(jq, item, names, mkt, dict(sc.DEFAULT_CRITERIA),
                                         sec=sec, ecal=ecal or {}, chg_all=chg_all or {},
                                         manual_dir=manual_dir))
    return recs, jq


def render_to_tmp(recs, crit=None):
    d = tempfile.mkdtemp()
    sc.render(TARGET, recs, crit or dict(sc.DEFAULT_CRITERIA), docs=d)
    with open(os.path.join(d, "index.html"), encoding="utf-8") as f:
        html = f.read()
    with open(os.path.join(d, "data", "latest.json"), encoding="utf-8") as f:
        latest = json.load(f)
    shutil.rmtree(d)
    return html, latest


def parse_rows(html):
    i = html.index("const ROWS = ") + len("const ROWS = ")
    j = html.index(";\nconst TARGET", i)
    return json.loads(html[i:j])


# ----------------------------------------------------------------------
# G3: 自動判定の撤去
# ----------------------------------------------------------------------
def test_auto_judgement_is_gone():
    assert not hasattr(sc, "label"), "label() は撤去する（G3）"
    recs, _ = build_records()
    html, latest = render_to_tmp(recs)
    for banned in ("初動入口", "押し目待ち", "監視△", "<th>判定</th>", '"label"'):
        assert banned not in html, banned
    for r in latest["candidates"]:
        assert "label" not in r


# ----------------------------------------------------------------------
# 列の入れ替え（層A に残す / 層Bへ移す）
# ----------------------------------------------------------------------
def row_js(html):
    """一覧の1行を組み立てる JS（rowHtml）の本体。"""
    j = html.index("function rowHtml(r)")
    return html[j:html.index("\nfunction cmp(", j)]


def test_layer_a_columns():
    """一覧は9列（白カード型・2026-12-02）。旧16列の値は、まとめた列のセルの中に全部残す。"""
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    i = html.index("const COLS = ")
    cols = html[i:html.index("];", i)]
    titles = re.findall(r"t: '([^']+)'", cols)
    assert titles == ["銘柄", "ストップ高", "S高後の値動き", "高値から", "出来高の枯れ",
                      "代金(20日)", "株価", "材料・決算", "注意"], titles
    for moved in ("P.O.", "MACD", "出来高倍", "自己資本", "増益", "逆指値目安", "時価総額"):
        assert moved not in cols, f"{moved} は層Bへ移す（一覧には出さない）"
    # 旧16列（コード/銘柄/市場/ストップ高日/S高種別/高値から(日)/高値から(%)/枯れ比 当日/
    # 枯れ比 5日平均/代金/株価/前日比/決算まで/材料分類/タブー）の値がセルの中にある。
    # 時価総額だけはカードの「位置と財務」へ移した（下の test_card_html_sections_and_notes）
    js = row_js(html)
    for ref in ("esc(r.dn || r.n)", "esc(r.c) + ' ・ ' + esc(r.mk)", "esc(r.sec)",
                "esc(md(r.sh))", "esc(stageText(r))", "kindBd(r.sk)", "spark(r)",
                "fx(r.dd, 1, '%')", "(has(r.dp) ? r.dp + '日' : NA)", "pct(r.dry)",
                "5日平均 ' + pct(r.dry5)", "Number(r.to).toFixed(1) + '億", "yen(r.p)",
                "sg(r.ch, 2, '%')", "matBd(r.mcl)", "earnHtml(r)", "tbCell(r)"):
        assert ref in js, ref


def test_rows_payload_shape_and_values():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    rows = parse_rows(html)
    assert len(rows) == 3
    by = {r["c"]: r for r in rows}
    a = by["1301"]
    assert a["sh"] and a["dp"] is not None and a["dd"] is not None
    assert a["dry"] is not None and a["dry5"] is not None
    assert a["to"] is not None, "20日平均売買代金"
    assert a["mcl"] == sc.MATERIAL_UNSET, "手入力が無ければ「未」"
    b = by["338A"]
    assert b["sh"] == TARGET and b["dp"] == 0, "当日S高は 高値からの日数 0"
    assert b["dry"] == 100.0, "当日S高は枯れ比100%"
    assert b["dry5"] != b["dry"], "5日平均は当日値の複製ではない"
    assert abs(b["dry5"] - 26.37) < 0.01, "5日平均の配線（dry5_pct が dry5 列に乗る）"
    c = by["9997"]
    assert c["to"] is None, "20本未満の履歴では売買代金は算出不能"
    # 表示コード(4桁) と 生コード(5桁) の取り違え検知
    assert {r["rc"] for r in rows} == {"13010", "338A0", "99970"}
    assert {r["c"] for r in rows} == {"1301", "338A", "9997"}


def test_row_codes_match_chart_keys():
    """行クリックの引数(rc)が DATA のキー集合と一致すること（食い違うと全行チャートが開かない）。"""
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    rows = parse_rows(html)
    data = json.loads(html[html.index("const DATA = ") + len("const DATA = "):
                           html.index(";\nconst ROWS")])
    assert {r["rc"] for r in rows} == set(data)
    # 行は data-rc（生コード）で識別し、tbody へのクリックの委任で openRow に渡す
    assert "'<tr data-rc=\"' + esc(r.rc) + '\"" in row_js(html)
    assert "const tr = e.target.closest('tr[data-rc]');\n    if (tr) openRow(tr.getAttribute('data-rc'));" in html
    j = html.index("function openRow(code) {")
    body = html[j:html.index("\n}", j)]
    assert "renderCard(code);" in body and "drawCharts(code, st.tf, row(code).pk);" in body
    # カードもチャートも DATA[code]（code=生コード）を引く
    assert "const c = (DATA[code] && DATA[code].card) || {};" in html
    assert "const d = DATA[code] || {}, ch = d.chart || {}, rows = ch[tf] || [];" in html


def test_default_sort_is_shdate_desc_then_dry_asc():
    recs, _ = build_records()
    html, latest = render_to_tmp(recs)
    order = [r["code"] for r in latest["candidates"]]
    assert order[0] == "338A", "当日S高が先頭（S高日が新しい順）"
    shs = [r["sh_date"] for r in latest["candidates"]]
    assert shs == sorted(shs, reverse=True)
    # 画面の初期表示順は Python 側の並びそのまま（ヘッダを押すまで JS は並べ替えない）
    assert [r["c"] for r in parse_rows(html)] == order
    assert "sortK: null, sortDir: 1, sel: null, tf: 'd'};" in html, "初期状態は並べ替えなし"
    assert ("cur = ROWS.filter(passes);\n"
            "  if (st.sortK) cur = cur.slice().sort(cmp);") in html
    # 同じS高日なら枯れ比が低い方が先
    same = [dict(recs[0]), dict(recs[0])]
    same[0]["code"], same[0]["raw_code"], same[0]["dry_pct"] = "X1", "X10", 80.0
    same[1]["code"], same[1]["raw_code"], same[1]["dry_pct"] = "X2", "X20", 15.0
    _, lt = render_to_tmp(same)
    assert [r["code"] for r in lt["candidates"]] == ["X2", "X1"]


def test_sort_puts_missing_values_last():
    recs, _ = build_records()
    r = dict(recs[0])
    r["code"], r["raw_code"], r["dry_pct"] = "Z9", "Z90", None
    r["sh_date"] = recs[0]["sh_date"]
    mix = [r, recs[0]]
    _, lt = render_to_tmp(mix)
    assert lt["candidates"][-1]["code"] == "Z9", "値が無い行は最後"


# ----------------------------------------------------------------------
# V2-8. 表示の桁（None を 0% と誤表示しない）
# ----------------------------------------------------------------------
def test_none_renders_as_em_dash_not_zero():
    recs, _ = build_records()
    r = dict(recs[0])
    r["dd_pct"] = r["dry_pct"] = r["dry5_pct"] = r["turnover_oku"] = None
    r["earn_bdays"] = r["days_from_peak"] = None
    html, _ = render_to_tmp([r])
    rows = parse_rows(html)
    assert rows[0]["dd"] is None and rows[0]["dry"] is None and rows[0]["to"] is None
    # 描画側: null/undefined/空文字 は NA、0 は 0 として出す（has() の分岐）
    assert "const NA = \"—\";" in html
    assert "function has(v) { return v !== null && v !== undefined && v !== ''; }" in html
    assert "function fx(v, nd, suf) { return has(v) ? Number(v).toFixed(nd) + (suf || '') : NAH; }" in html
    assert "return has(v) ? Number(v).toFixed(Math.abs(v) < 10 ? 1 : 0) + '%' : NAH;" in html
    assert "const NAH = '<span class=\"na\">' + NA + '</span>';" in html
    # バーは値が無ければ幅0（0% の長さで描かない）
    js = row_js(html)
    assert "const ddw = has(r.dd) ? Math.min(100, Math.abs(r.dd) / 60 * 100) : 0;" in js
    assert "const dw = has(r.dry) ? Math.min(100, r.dry) : 0;" in js
    # 材料分類が未入力なら「未入力」（手入力待ち）で、「—」とは出し分ける
    assert "if (!m || m === MATERIAL_UNSET) return '<span class=\"bd m-none\">未入力</span>';" in html
    assert "「—」はデータ取得不可・算出不能" in html


def test_taboo_has_three_states():
    """タブーは「財務が取れていない=—」「該当なし=空欄」「該当=理由」の3値。"""
    recs, _ = build_records()
    a, b, c = [dict(r) for r in recs]
    a["taboo_hit"], a["taboo_reason"] = None, ""
    b["taboo_hit"], b["taboo_reason"] = False, ""
    c["taboo_hit"], c["taboo_reason"] = True, "自己資本比率20.0%≤30.0%"
    html, _ = render_to_tmp([a, b, c])
    rows = parse_rows(html)
    by = {r["c"]: r for r in rows}
    assert by[a["code"]]["tbh"] is None
    assert by[b["code"]]["tbh"] is False
    assert by[c["code"]]["tbh"] is True and "自己資本比率" in by[c["code"]]["tb"]
    assert ("if (r.tbh === null || r.tbh === undefined) return '<td class=\"c-wr na\" "
            "title=\"財務データが取れていない\">' + NA + '</td>';") in html
    assert "if (!r.tbh) return '<td class=\"c-wr\"></td>';" in html
    assert "return '<td class=\"c-wr\">' + tbChips(r) + '</td>';" in html
    # 該当は短い表示（全文は title）。理由の文そのもの（tb）は変えない
    assert by[c["code"]]["tbs"] == [["自己資本 20.0%", "自己資本比率20.0%≤30.0%"]]
    assert by[a["code"]]["tbs"] == [] and by[b["code"]]["tbs"] == []


def test_zero_is_not_treated_as_missing():
    recs, _ = build_records()
    b = [r for r in recs if r["code"] == "338A"][0]
    assert b["dd_pct"] == 0.0 or abs(b["dd_pct"]) < 2.0
    assert b["days_from_peak"] == 0
    html, _ = render_to_tmp(recs)
    rows = parse_rows(html)
    z = [r for r in rows if r["c"] == "338A"][0]
    assert z["dp"] == 0, "0 は None ではない"


# ----------------------------------------------------------------------
# フィルタは既定で絞らない（B群ゲート）
# ----------------------------------------------------------------------
def test_filters_exist_and_default_to_no_narrowing():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    for fid in ("seg-stage", "seg-kind", "seg-mkt", "f-ddmin", "f-ddmax", "f-dry", "f-to",
                "f-earnd", "f-mcl", "f-q", "f-reset"):
        assert f'id="{fid}"' in html, fid
    for k in ("man", "noTb", "noEarn", "liq"):           # トグル4つ。既定はどれも切
        assert f'<span class="tg" data-k="{k}" role="button" tabindex="0" aria-pressed="false">' in html, k
    # 既定値が空＝絞らない。placeholder はあってよいが value は持たせない
    assert 'id="f-ddmin" step="1" placeholder="下限">' in html
    assert 'id="f-ddmax" step="1" placeholder="上限">' in html
    assert 'id="f-dry" step="5" placeholder="%">' in html
    assert 'id="f-to" step="0.5" min="0" placeholder="1">' in html
    assert 'id="f-earnd" step="1" min="0" placeholder="5">' in html
    assert "const st = {stage: 'all', kind: '', mkt: '', mcl: '', q: '', man: false, noTb: false,\n" \
           "            noEarn: false, liq: false," in html, "JS の初期状態も絞らない"
    assert '<details class="more"><summary>' in html, "ゲート OFF なら「数値で絞る」は閉じたまま"
    assert "既定フィルタは <b>OFF</b>" in html
    assert "backtest_dip.py" in html and "B群ゲート" in html


def test_default_filter_actually_narrows_when_gate_enabled():
    """ゲートONのときは注記だけでなく入力欄に値が入る（注記がONで実際は絞らない、をやらない）。"""
    recs, _ = build_records()
    crit = dict(sc.DEFAULT_CRITERIA)
    crit["dip_default_filter"] = True
    crit["dip_dd_band"] = [-20.0, -10.0]
    crit["dip_dry_max"] = 30.0
    html, _ = render_to_tmp(recs, crit)
    assert "既定フィルタは <b>ON</b>" in html
    assert 'id="f-ddmin" step="1" placeholder="下限" value="-20"' in html
    assert 'id="f-ddmax" step="1" placeholder="上限" value="-10"' in html
    assert 'id="f-dry" step="5" placeholder="%" value="30"' in html
    # 値を入れた折りたたみは開いて出す（閉じたまま絞って「件数が少ない」と思わせない）
    i = html.index('<details class="more" open>')
    box = html[i:html.index("</details>", i)]
    assert 'value="-20"' in box and "既定フィルタは <b>ON</b>" in box
    # OFF のときは value を持たない＝絞らない
    off, _ = render_to_tmp(recs, dict(sc.DEFAULT_CRITERIA))
    assert 'id="f-ddmin" step="1" placeholder="下限">' in off
    assert 'id="f-dry" step="5" placeholder="%">' in off


def test_dropped_count_is_shown_and_recorded():
    """解析失敗があった日は件数を画面と latest.json に出す（黙って短い一覧にしない）。"""
    recs, _ = build_records()
    d = tempfile.mkdtemp()
    try:
        sc.render(TARGET, recs, dict(sc.DEFAULT_CRITERIA), docs=d, dropped=7)
        with open(os.path.join(d, "index.html"), encoding="utf-8") as f:
            html = f.read()
        with open(os.path.join(d, "data", "latest.json"), encoding="utf-8") as f:
            latest = json.load(f)
    finally:
        shutil.rmtree(d)
    assert "解析失敗 7件" in html
    i = html.index('<div class="card head">')
    assert "解析失敗 7件</b>（APIエラー等で一覧から欠落）" in html[i:html.index("</div>", i)], "見出しのカードに出す"
    assert latest["dropped"] == 7
    html0, latest0 = render_to_tmp(recs)
    assert "解析失敗" not in html0 and latest0["dropped"] == 0


def test_latest_json_has_no_chart_series():
    """latest.json にチャート系列を入れない（1銘柄78KB→毎営業日コミットされて肥大するため）。"""
    recs, _ = build_records()
    html, latest = render_to_tmp(recs)
    for r in latest["candidates"]:
        assert "chart" not in r
        assert r["dd_pct"] is not None or r["dd_pct"] is None    # 他の列は残っている
        assert "sh_date" in r and "dry_pct" in r and "turnover_oku" in r
    assert '"chart"' in html, "チャート系列は index.html 側にだけ埋める"


# ----------------------------------------------------------------------
# V1-2. チャート: 2026-12-02 に Chart.js（CDN）から素の SVG に置き換えた（本人承認で凍結を解除）。
# 出す内容（日足/週足・ローソク足・5/25/75本線・MACD・RCI9/26）は減らしていないことを確かめる
# ----------------------------------------------------------------------
def test_chart_block_is_intact():
    """名前は凍結していた頃のまま（依頼書が名前で指している）。中身は「SVG で、出す内容が減っていない」の確認。"""
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    for must in ("function drawCharts(code, tf, peak)", "function candle(rows, shi, peak, W)",
                 "function sub(rows, W, lines, bar, rng, guides)",
                 # 日足／週足の切替
                 '<button type="button" data-tf="d">日足</button><button type="button" data-tf="w">週足</button>',
                 # ローソク足（上げ=緑・下げ=赤）と 5/25/75本線
                 "const col = c >= o ? CHART_UP : CHART_DN",
                 "const MA_COLS = [['ma5', '#e39a1c'], ['ma25', '#3d7fd6'], ['ma75', '#9b6ad6']];",
                 # MACD（MACD・シグナル・ヒストグラム）
                 "sub(rows, W, [[K.macd, '#e39a1c'], [K.sig, '#d8442f']], K.hist, null, [0])",
                 # RCI9/26（-100〜100・目安線 -80/0/80）
                 "sub(rows, W, [[K.rci9, '#e39a1c'], [K.rci26, '#3d7fd6']], null, [-100, 100], [-80, 0, 80])",
                 # S高日の帯と「S高後の高値」の線は日足だけ
                 "candle(rows, tf === 'd' ? d.shd : null, tf === 'd' ? peak : null, W)",
                 "チャートデータ不足（新規上場等）"):
        assert must in html, must
    for banned in ("cdn.jsdelivr", "chart.js", "new Chart(", "<canvas", "showChart("):
        assert banned not in html, banned
    assert f"const CHART_KEYS = {json.dumps(sc.CHART_KEYS)};" in html
    data = json.loads(html[html.index("const DATA = ") + len("const DATA = "):
                           html.index(";\nconst ROWS")])
    assert set(data) == {"13010", "338A0", "99970"}, "DATA のキーは生コード(raw_code)"
    assert data["13010"]["chart"]["d"] and data["13010"]["chart"]["w"]
    # 1本は CHART_KEYS の順の配列。build_series の出力（dict）を詰めただけで値は同じ
    by = {r["raw_code"]: r for r in recs}
    for raw, v in data.items():
        for tf in ("d", "w"):
            pts = by[raw]["chart"][tf]
            assert all(set(p) == set(sc.CHART_KEYS) for p in pts), "build_series のキーが CHART_KEYS と同じ"
            assert [dict(zip(sc.CHART_KEYS, row)) for row in v["chart"][tf]] == pts, (raw, tf)
    assert len(data["13010"]["chart"]["d"]) == sc.CHART_POINTS, "日足の本数は従来どおり CHART_POINTS"


def test_empty_chart_for_short_history():
    """新規上場等（5本未満）で chart が空でも落ちず、画面は「データ不足」に倒れる。"""
    jq = FakeJQ({"12340": synth_bars("12340", n=3, sh_offset=0)})
    rows = jq.bars_by_code["12340"]
    item = {"code": "12340", "close": rows[-1]["C"], "change_pct": 0.0, "stop_high": True,
            "volume": rows[-1]["Vo"], "sh_date": rows[-1]["Date"], "sh_vol": None,
            "sh_close": None, "date_target": TARGET}
    rec = sc.analyze_candidate(jq, item, {"12340": "デルタ"}, {"12340": "グロース"},
                               dict(sc.DEFAULT_CRITERIA))
    assert rec["code"] == "1234" and rec["raw_code"] == "12340"
    assert rec["chart"] == []
    html, _ = render_to_tmp([rec])
    assert "チャートデータ不足（新規上場等）" in html
    data = json.loads(html[html.index("const DATA = ") + len("const DATA = "):
                           html.index(";\nconst ROWS")])
    assert data["12340"]["chart"] == {} and data["12340"]["shd"] is None


# ----------------------------------------------------------------------
# 手入力（材料分類・決算日）が層Aに出る
# ----------------------------------------------------------------------
def test_manual_material_class_and_earnings():
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "1301.yaml"), "w", encoding="utf-8") as f:
            f.write('material_class: "上方修正"\n'
                    'earnings_date: "2026-09-18"\n'
                    'earnings_date_confirmed: true\n')
        with open(os.path.join(d, "338A.yaml"), "w", encoding="utf-8") as f:
            f.write('earnings_date: "2026-09-16"\n')       # confirmed 無し → 推定
        recs, _ = build_records(manual_dir=d)
    finally:
        shutil.rmtree(d)
    by = {r["code"]: r for r in recs}
    assert by["1301"]["material_class"] == "上方修正"
    assert by["1301"]["earn_date"] == "2026-09-18" and by["1301"]["earn_src"] == "確定"
    assert by["1301"]["earn_bdays"] == 5
    assert by["338A"]["earn_src"] == "推定", "手入力で confirmed が無ければ推定"
    assert by["9997"]["material_class"] == sc.MATERIAL_UNSET
    assert by["9997"]["earn_date"] is None and by["9997"]["earn_bdays"] is None


# ----------------------------------------------------------------------
# 材料分類は6つ（2027-01-02 に「好決算」「承認・治験」を追加。表示だけ）
# ----------------------------------------------------------------------
def mat_class_const(html):
    """ページに埋め込んだ 分類→CSS クラス の対応（const MAT_CLASS）。"""
    i = html.index("const MAT_CLASS = ") + len("const MAT_CLASS = ")
    return json.loads(html[i:html.index(";\n", i)])


def _contrast(a, b):
    def lum(h):
        v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_material_classes_are_six_and_each_has_its_color():
    assert sc.MATERIAL_CLASSES == ["上方修正", "好決算", "大型契約・提携", "承認・治験", "テーマ連想", "仕手・材料不明"]
    css = [sc.MATERIAL_CSS[c] for c in sc.MATERIAL_CLASSES]
    assert len(sc.MATERIAL_CSS) == 6 and len(set(css)) == 6, "対応は6つとも別のクラス"
    # 元からの4つは、名前・色・並び（相対順）とも変えない
    old = {"上方修正": ("m-up", "#e3f0ff", "#1c5fb8"), "大型契約・提携": ("m-deal", "#e2f5f1", "#0f7a68"),
           "テーマ連想": ("m-theme", "#f1eafd", "#6a3fc0"), "仕手・材料不明": ("m-unk", "#eeeef2", "#5c6080")}
    assert [c for c in sc.MATERIAL_CLASSES if c in old] == list(old)
    # 6つとも色の定義が1つずつある（クラス名だけ足して色を忘れると、地の色の無いバッジになる）
    rules = {k: re.findall(r"\." + k + r"\{background:(#[0-9a-f]{6});color:(#[0-9a-f]{6})\}", sc._STYLE) for k in css}
    assert all(len(v) == 1 for v in rules.values()), rules
    for name, (k, bg, fg) in old.items():
        assert sc.MATERIAL_CSS[name] == k and rules[k] == [(bg, fg)], name
    assert len({v[0][0] for v in rules.values()}) == 6 and len({v[0][1] for v in rules.values()}) == 6, "色の組が重ならない"
    for name in ("好決算", "承認・治験"):
        bg, fg = rules[sc.MATERIAL_CSS[name]][0]
        assert _contrast(fg, bg) >= 4.5 and _contrast(fg, "#ffffff") >= 4.5, name


def test_material_class_badges_and_unknown_string_stays_gray():
    """6つとも対応がページに入る（zip で後ろが落ちない）。一覧に無い文字列は、その文字のまま灰色（m-unk）で出る。"""
    d = tempfile.mkdtemp()
    try:
        for code, cls in (("1301", "好決算"), ("338A", "承認・治験"), ("9997", "増資")):
            with open(os.path.join(d, code + ".yaml"), "w", encoding="utf-8") as f:
                f.write('material_class: "%s"\n' % cls)
        recs, _ = build_records(manual_dir=d)
    finally:
        shutil.rmtree(d)
    html, latest = render_to_tmp(recs)
    m = mat_class_const(html)
    assert m == sc.MATERIAL_CSS and list(m) == sc.MATERIAL_CLASSES
    got = {r["c"]: r["mcl"] for r in parse_rows(html)}
    assert (got["1301"], got["338A"], got["9997"]) == ("好決算", "承認・治験", "増資")
    assert {r["code"]: r["material_class"] for r in latest["candidates"]}["1301"] == "好決算"
    assert "増資" not in m and "'<span class=\"bd ' + (MAT_CLASS[m] || 'm-unk') + '\">' + esc(m)" in html
    # 分類は表示だけ: 手入力の有無で、候補・並び・ほかの値は変わらない
    bare, _ = build_records()
    a, b = parse_rows(render_to_tmp(bare)[0]), parse_rows(html)
    strip = lambda rows: [{k: v for k, v in r.items() if k != "mcl"} for r in rows]    # noqa: E731
    assert strip(a) == strip(b)


def test_repo_manual_material_class_is_known():
    """manual/ の手入力の分類は、6つのどれか（か空欄）。表記ゆれは灰色になって気づきにくいので、ここで見つける。"""
    n = 0
    for fn in sorted(os.listdir(sc.MANUAL_DIR)):
        if fn.endswith(".yaml") and not fn.startswith("_"):
            cls = sc.load_manual(fn[:-5]).get("material_class")
            assert cls in sc.MATERIAL_CLASSES + ["", None], f"{fn}: {cls}"
            n += 1
    assert n > 0


def test_earnings_calendar_is_fallback_only():
    recs, _ = build_records(ecal={"13010": "2026-09-14", "99970": "2026-09-15"})
    by = {r["code"]: r for r in recs}
    assert by["1301"]["earn_src"] == "推定(API)" and by["1301"]["earn_date"] == "2026-09-14"
    assert by["9997"]["earn_bdays"] == 2
    assert by["338A"]["earn_date"] is None


def test_manual_wins_over_earnings_calendar():
    """両方ある場合は手入力YAMLが勝つ（依頼書P2「YAML優先 → なければ earnings-calendar」）。"""
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "1301.yaml"), "w", encoding="utf-8") as f:
            f.write('earnings_date: "2026-10-15"\nearnings_date_confirmed: true\n')
        recs, _ = build_records(manual_dir=d,
                                ecal={"13010": "2026-09-14", "338A0": "2026-09-14"})
    finally:
        shutil.rmtree(d)
    by = {r["code"]: r for r in recs}
    assert by["1301"]["earn_date"] == "2026-10-15" and by["1301"]["earn_src"] == "確定"
    assert by["338A"]["earn_date"] == "2026-09-14" and by["338A"]["earn_src"] == "推定(API)"


def test_price_comes_from_adjusted_series():
    """画面の株価も調整済み終値。判断ログの決済が AdjC なので食い違わせない。"""
    bars = synth_bars("13010", sh_offset=8)
    for r in bars:                      # 生値だけ 2倍にして、どちらを拾っているか判る形にする
        r["C"] = r["AdjC"] * 2
    jq = FakeJQ({"13010": bars})
    item = {"code": "13010", "close": bars[-1]["C"], "change_pct": 0.0, "stop_high": False,
            "volume": bars[-1]["Vo"],
            "sh_date": [r["Date"] for r in bars if r["UL"] == "1"][-1],
            "sh_vol": None, "sh_close": None, "date_target": TARGET}
    rec = sc.analyze_candidate(jq, item, {"13010": "あ"}, {"13010": "グロース"},
                               dict(sc.DEFAULT_CRITERIA))
    assert abs(rec["price"] - round(bars[-1]["AdjC"], 1)) < 0.05, \
        f"生値 {bars[-1]['C']} ではなく調整済み {bars[-1]['AdjC']} を出す: {rec['price']}"


def test_change_pct_uses_adjusted_series_not_raw_bulk_close():
    """権利落ち日に「動いていないのに-50%」を出さない（調整済み系列から出し直す）。"""
    bars = synth_bars("13010", sh_offset=8)
    jq = FakeJQ({"13010": bars})
    item = {"code": "13010", "close": bars[-1]["C"], "change_pct": -50.0,   # 生値由来の嘘の値
            "stop_high": False, "volume": bars[-1]["Vo"],
            "sh_date": [r["Date"] for r in bars if r["UL"] == "1"][-1],
            "sh_vol": None, "sh_close": None, "date_target": TARGET}
    rec = sc.analyze_candidate(jq, item, {"13010": "あ"}, {"13010": "グロース"},
                               dict(sc.DEFAULT_CRITERIA))
    expect = round((bars[-1]["AdjC"] / bars[-2]["AdjC"] - 1) * 100, 2)
    assert rec["change_pct"] == expect != -50.0


def test_missing_manual_dir_does_not_break():
    recs, _ = build_records(manual_dir=os.path.join(tempfile.gettempdir(), "no_such_dir_xyz"))
    assert all(r["material_class"] == sc.MATERIAL_UNSET for r in recs)


# ----------------------------------------------------------------------
# 注記の約束
# ----------------------------------------------------------------------
def test_note_contains_required_disclosures():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    for must in ("投資助言ではない", "最終判断は自己責任",
                 "翌営業日発表分しか返さない限定フィード",
                 "空欄は「発表予定なし」を意味しない",
                 "祝日未対応", "【推測】"):
        assert must in html, must
    assert "合成スコア・総合判定は置かない" in html
    # 全文は折りたたみ「読み方と注意（全文）」の中。画面の上には要約2行（.legend）だけ
    i = html.index('<details class="notefull"><summary>読み方と注意（全文）</summary>')
    full = html[i:html.index("</details>", i)]
    for must in ("投資助言ではない", "翌営業日発表分しか返さない限定フィード", "【推測】",
                 "合成スコア・総合判定は置かない"):
        assert must in full, must
    j = html.index('<div class="legend">')
    assert j < i and "良し悪しの判定ではない" in html[j:i]


def test_empty_records_render():
    html, latest = render_to_tmp([])
    assert latest["candidates"] == []
    assert "該当なし" in html and "const ROWS = []" in html


# ----------------------------------------------------------------------
def _run_all():
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} passed")


if __name__ == "__main__":
    _run_all()
