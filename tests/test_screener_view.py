#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""白カード型の画面（2026-12-02）で足した表示用の値と、画面の約束。ネット不要。

`python3 -m pytest tests/ -q` でも `python3 tests/test_screener_view.py` でも実行可。
依頼書 `docs/handover/Code依頼_ダッシュボードの白カード型への作り直し_20261202.md` の V2。

- 表示用の値（since / sp・si / shd / dn / tbs）は ROWS・DATA にだけ足し、latest.json には出さない
- JS の passes()（絞り込み）はこの環境では実行できない（node が無い）ので、
  test_stop_high_kind.py と同じく **JS と同じ規則を Python で書き、JS の該当行が同じ式であること**を確かめる
"""

import os
import re
import sys
import json
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import screener as sc                                              # noqa: E402
from test_screener_render import (build_records, render_to_tmp,    # noqa: E402
                                  parse_rows, row_js, TARGET)


def parse_data(html):
    return json.loads(html[html.index("const DATA = ") + len("const DATA = "):
                           html.index(";\nconst ROWS")])


# ----------------------------------------------------------------------
# S高からの日数（since）
# ----------------------------------------------------------------------
def test_since_today_is_zero_and_counts_bars():
    dates = ["2026-09-07", "2026-09-08", "2026-09-09", "2026-09-10", "2026-09-11"]
    assert sc.since_bars(dates, "2026-09-11") == 0, "当日S高は 0"
    assert sc.since_bars(dates, "2026-09-10") == 1
    assert sc.since_bars(dates, "2026-09-07") == 4


def test_since_missing_is_none():
    dates = ["2026-09-10", "2026-09-11"]
    assert sc.since_bars(dates, "2026-09-09") is None, "日足に無ければ None（画面は「—」）"
    assert sc.since_bars(dates, None) is None and sc.since_bars(dates, "") is None
    assert sc.since_bars([], "2026-09-11") is None
    assert sc.since_bars(dates, "09/11") is None, "MM/DD のラベルでは引かない（日付で引く）"


def test_since_across_holidays_counts_trading_days_only():
    """祝日をまたいでも、実際に取引があった日（日足の本数）だけを数える。"""
    # 2026-09-21(月)・22(火)・23(水) は休場（敬老の日・国民の休日・秋分の日）
    dates = ["2026-09-17", "2026-09-18", "2026-09-24", "2026-09-25"]
    assert sc.since_bars(dates, "2026-09-18") == 2, "休場の3日は数えない"
    # 土日だけを除く営業日数（bdays_between）では 5 になる＝こちらとはずれる
    import datetime as dt
    assert sc.bdays_between(dt.date(2026, 9, 18), dt.date(2026, 9, 25)) == 5


def test_since_duplicate_date_takes_last_like_dip_metrics():
    dates = ["2026-09-09", "2026-09-10", "2026-09-10", "2026-09-11"]
    assert sc._last_index(dates, "2026-09-10") == 2, "同じ日付が重なれば最後を採る（dip_metrics と同じ）"
    assert sc.since_bars(dates, "2026-09-10") == 1


# ----------------------------------------------------------------------
# 一覧のミニチャート（sp / si）
# ----------------------------------------------------------------------
def test_spark_starts_five_bars_before_stop_high():
    dates = [f"2026-08-{d:02d}" for d in range(1, 21)]
    closes = [100.0 + i for i in range(20)]
    sp, si = sc.spark_points(dates, closes, "2026-08-12")        # 添字11
    assert si == sc.SPARK_BEFORE == 5, "S高日は先頭から5本目（0始まり）"
    assert sp == [round(c, 1) for c in closes[6:]] and len(sp) == 14, "S高日の5本前〜当日"


def test_spark_boundaries():
    dates = [f"2026-08-{d:02d}" for d in range(1, 11)]
    closes = [100.04 + i for i in range(10)]
    # S高日が先頭から3本目 → 5本前が無いので先頭から。位置は2
    sp, si = sc.spark_points(dates, closes, "2026-08-03")
    assert si == 2 and len(sp) == 10
    # 当日S高 → 5本前〜当日の6点、S高日は最後
    sp, si = sc.spark_points(dates, closes, "2026-08-10")
    assert si == 5 and len(sp) == 6 and si == len(sp) - 1
    assert sp[0] == 104.0, "小数1桁に丸める（添字4＝9−5 の 104.04 → 104.0）"
    assert sp[-1] == 109.0 and sp == [104.0, 105.0, 106.0, 107.0, 108.0, 109.0]
    # 点が1本しかない（上場初日のS高）→ 線にならないので None
    assert sc.spark_points(["2026-08-01"], [100.0], "2026-08-01") == (None, None)
    # 2本ならよい
    sp, si = sc.spark_points(dates[:2], closes[:2], "2026-08-01")
    assert si == 0 and len(sp) == 2
    # 欠損を含む・S高日が無い → None（「—」）
    assert sc.spark_points(dates, closes[:5] + [None] + closes[6:], "2026-08-05") == (None, None)
    assert sc.spark_points(dates, closes, "2026-07-31") == (None, None)


def test_spark_in_rows_matches_series():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    by = {r["c"]: r for r in parse_rows(html)}
    # 1301: S高は8本前 / 338A: 当日S高 / 9997: 12本しかない銘柄の3本前
    assert by["1301"]["since"] == 8 and by["1301"]["si"] == 5 and len(by["1301"]["sp"]) == 14
    assert by["338A"]["since"] == 0 and by["338A"]["si"] == 5 and len(by["338A"]["sp"]) == 6
    assert by["9997"]["since"] == 3 and by["9997"]["si"] == 5 and len(by["9997"]["sp"]) == 9
    # 最後の点は一覧の株価（どちらも調整後終値）
    for r in by.values():
        assert r["sp"][-1] == r["p"], r["c"]
    js = html[html.index("function spark(r)"):html.index("const COLS = ")]
    assert "if (!a || a.length < 2) return NAH;" in js, "点が無ければ「—」"
    assert "if (has(r.si) && r.si >= 0 && r.si < a.length) {" in js


# ----------------------------------------------------------------------
# 日足チャートの中の S高日（DATA[*].shd）
# ----------------------------------------------------------------------
def test_chart_sh_index_boundaries():
    n = sc.CHART_POINTS
    assert sc.chart_sh_index(260, 259) == n - 1, "当日S高は最後の本"
    assert sc.chart_sh_index(260, 260 - n) == 0, "ちょうど窓の左端"
    assert sc.chart_sh_index(260, 260 - n - 1) is None, "窓の外"
    assert sc.chart_sh_index(12, 8) == 8, "120本に満たない銘柄はそのまま"
    assert sc.chart_sh_index(12, 12) is None and sc.chart_sh_index(12, -1) is None
    assert sc.chart_sh_index(260, None) is None and sc.chart_sh_index(0, 0) is None


def test_shd_points_at_stop_high_bar_in_chart():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    data = parse_data(html)
    rows = {r["rc"]: r for r in parse_rows(html)}
    for raw, v in data.items():
        lab = v["chart"]["d"][v["shd"]][0]
        assert lab == rows[raw]["sh"][5:].replace("-", "/"), (raw, lab)


# ----------------------------------------------------------------------
# 表示名（NFKC）・タブーの短い表示
# ----------------------------------------------------------------------
def test_display_name_nfkc():
    assert sc.display_name("ＪＤＳＣ") == "JDSC"
    assert sc.display_name("ＡＩＡＩグループ") == "AIAIグループ"
    assert sc.display_name("ｱｲｴｽ") == "アイエス", "半角カナは全角に"
    assert sc.display_name("日本一ソフトウェア") == "日本一ソフトウェア"
    assert sc.display_name(None) == "" and sc.display_name("") == ""


def test_display_name_is_view_only_and_search_hits_both():
    recs, _ = build_records()
    recs[0]["name"] = "ＺｅｎｍｕＴｅｃｈ"
    html, latest = render_to_tmp(recs)
    r = [x for x in parse_rows(html) if x["rc"] == recs[0]["raw_code"]][0]
    assert r["n"] == "ＺｅｎｍｕＴｅｃｈ" and r["dn"] == "ZenmuTech"
    c = [x for x in latest["candidates"] if x["raw_code"] == recs[0]["raw_code"]][0]
    assert c["name"] == "ＺｅｎｍｕＴｅｃｈ", "latest.json の name は元のまま"
    assert "dn" not in c
    # 画面は表示名、title は元の名前。検索は元の名前と表示名の両方に当てる
    assert "'<td class=\"nm\"><b title=\"' + esc(r.n) + '\">' + esc(r.dn || r.n) + '</b>" in row_js(html)
    assert "const hay = (r.c + ' ' + r.n + ' ' + (r.dn || '') + ' ' + (r.sec || '')).toLowerCase();" in html
    assert "const q1 = st.q.toLowerCase(), q2 = nfkc(st.q).toLowerCase();" in html


def test_nfkc_cannot_smuggle_markup():
    """全角の＜＞は NFKC で < > になる。それでもページを壊さない（JSON 側で \\u003c にする）。"""
    recs, _ = build_records()
    recs[0]["name"] = "＜/script＞＜img src=x onerror=alert(1)＞"
    html, _ = render_to_tmp(recs)
    assert html.count("</script>") == 3
    assert "<img src=x onerror=alert(1)>" not in html
    assert [x for x in parse_rows(html) if x["rc"] == recs[0]["raw_code"]][0]["dn"] == \
        "</script><img src=x onerror=alert(1)>", "値そのものは NFKC のまま（エスケープは描画で）"


def test_taboo_badges():
    assert sc.taboo_badges("自己資本比率28.4%≤30.0% / 営業CF3期連続マイナス") == [
        ["自己資本 28.4%", "自己資本比率28.4%≤30.0%"], ["営業CF 3期赤字", "営業CF3期連続マイナス"]]
    assert sc.taboo_badges("自己資本比率-3.5%≤30.0%") == [["自己資本 -3.5%", "自己資本比率-3.5%≤30.0%"]]
    assert sc.taboo_badges("何かほかの理由") == [["何かほかの理由", "何かほかの理由"]], "形が分からなければ全文"
    assert sc.taboo_badges("") == [] and sc.taboo_badges(None) == []


def test_pack_chart():
    pts = [dict(zip(sc.CHART_KEYS, range(13))), {"d": "09/11", "c": 1.0}]
    packed = sc.pack_chart(pts)
    assert packed[0] == list(range(13))
    assert packed[1][0] == "09/11" and packed[1][4] == 1.0 and packed[1][1] is None, "無いキーは None"
    assert sc.pack_chart([]) == [] and sc.pack_chart(None) == []


# ----------------------------------------------------------------------
# latest.json は変えない／ROWS は既存20キーの後ろに足す
# ----------------------------------------------------------------------
OLD_ROW_KEYS = ["rc", "c", "n", "mk", "sec", "sh", "sk", "dp", "dd", "dry", "dry5", "to", "p",
                "ch", "cap", "ed", "es", "mcl", "tb", "tbh"]
NEW_ROW_KEYS = ["dn", "since", "sp", "si", "edt", "pk", "pkd", "tbs"]


def test_rows_keep_existing_keys_and_append_view_keys():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    for r in parse_rows(html):
        assert list(r) == OLD_ROW_KEYS + NEW_ROW_KEYS


def test_latest_json_has_no_view_values():
    recs, _ = build_records()
    _, latest = render_to_tmp(recs)
    for c, r in zip(sorted(latest["candidates"], key=lambda x: x["raw_code"]),
                    sorted(recs, key=lambda x: x["raw_code"])):
        assert set(c) == set(r) - {"chart", "_series", "_view"}
        for k in NEW_ROW_KEYS + ["_view"]:
            assert k not in c, k


# ----------------------------------------------------------------------
# 判断ログ: コピーした1行は単体で JSON として読める（末尾カンマ無し）
# ----------------------------------------------------------------------
def test_copy_row_is_standalone_json():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    j = html.index("function wireDecision()")
    js = html[j:html.index("\n}\n", j)]
    assert "const text = JSON.stringify(row);" in js
    assert not re.search(r"JSON\.stringify\(row\)\s*\+", js), "後ろに何も足さない（末尾カンマを付けない）"
    # JS と同じ形の行（price は空でなければ数値）を作り、そのまま・配列の中で読めること
    row = {"date": TARGET, "code": "338A", "action": "buy", "reason": "25MA到達＋枯れ比18%で反発"}
    row["price"] = float("3255")
    text = json.dumps(row, ensure_ascii=False)
    assert json.loads(text) == row
    assert json.loads('{"decisions": [' + text + "]}")["decisions"] == [row]
    assert json.loads('{"decisions": [' + text + ", " + text + "]}")["decisions"] == [row, row]
    # 貼り方の説明は現行の文のまま
    assert ("'<code>\"decisions\": [</code> の<b>直後</b>にコピーした1行を貼る（既に行があるなら、'"
            in html)
    assert "'貼った行の<b>末尾にカンマ</b>を足す）。Pages から直接は書き込めないのでこの手順になる。'" in html


# ----------------------------------------------------------------------
# 外部の読み込みは0（CDN を無くした）・左レール・識別色
# ----------------------------------------------------------------------
def test_no_external_script_or_style():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    assert not re.findall(r"<script\b[^>]*\bsrc\s*=", html), "外部 script src は0"
    assert "<link" not in html and "@import" not in html and "url(http" not in html
    assert html.count("<script>") == 3 and html.count("</script>") == 3
    urls = set(re.findall(r"https?://[^\s\"'<>)]+", html))
    assert urls == {"https://kitachikara-coder.github.io/kabu-charts/"}, urls


def test_rail_links_and_accent():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    i = html.index('<nav class="rail" aria-label="ページ">')
    nav = html[i:html.index("</nav>", i)]
    hrefs = re.findall(r'href="([^"]+)"', nav)
    # 2026-12-18 に「平行線」（監視ページ）を2本目に、2026-12-26 に「平行線 検証」を足して6本
    # （依頼書「平行線の表示と監視ページ」「検証ページの左レールと白カード型」）
    assert hrefs == ["./", "./flat.html", "./backtest_dip.html", "./backtest.html", "./backtest_flat.html",
                     "https://kitachikara-coder.github.io/kabu-charts/"]
    assert '<a class="on" href="./" aria-current="page">S高<br>押し目</a>' in nav
    assert "--accent:#c27a00;--soft:#fbf1dd;" in html, "識別色"
    assert "--up:#0a8a5c;--dn:#d8442f;" in html, "上げ=緑・下げ=赤"
    assert "@media(max-width:860px){" in html and ".c-sp,.c-to,.c-wr{display:none}" in html


# ----------------------------------------------------------------------
# 絞り込み（JS の passes と同じ規則を Python で書いて境界を確かめる）
# ----------------------------------------------------------------------
def _stage(r, key):
    """STAGES の判定（JS: since === 0 / 1〜5 / 6以上）。"""
    s = r.get("since")
    return {"all": True, "d0": s == 0, "d1": s is not None and 1 <= s <= 5,
            "d6": s is not None and s >= 6}[key]


def _passes(r, *, earn_max=None, liq_min=None, no_tb=False, man=False):
    """passes() の 決算・代金・タブー・材料 の部分と同じ規則。"""
    if man and (r.get("mcl") or sc.MATERIAL_UNSET) == sc.MATERIAL_UNSET:
        return False
    if no_tb and r.get("tbh") is True:
        return False
    if earn_max is not None and r.get("ed") is not None and r["ed"] <= earn_max:
        return False
    if liq_min is not None and not (r.get("to") is not None and r["to"] >= liq_min):
        return False
    return True


def test_stage_boundaries():
    assert [_stage({"since": s}, "d0") for s in (0, 1)] == [True, False]
    assert [_stage({"since": s}, "d1") for s in (0, 1, 5, 6)] == [False, True, True, False]
    assert [_stage({"since": s}, "d6") for s in (5, 6, 40)] == [False, True, True]
    assert not any(_stage({"since": None}, k) for k in ("d0", "d1", "d6")), "「—」は『すべて』だけ"
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    for frag in ("['d0', '当日', function (r) { return r.since === 0; }],",
                 "['d1', '1〜5日前', function (r) { return has(r.since) && r.since >= 1 && r.since <= 5; }],",
                 "['d6', '6日以上前', function (r) { return has(r.since) && r.since >= 6; }]];"):
        assert frag in html, frag
    rows = parse_rows(html)
    n = {k: sum(_stage(r, k) for r in rows) for k in ("d0", "d1", "d6")}
    assert n == {"d0": 1, "d1": 1, "d6": 1}, n          # 338A=0 / 9997=3 / 1301=8


def test_toggle_boundaries_and_unknowns():
    E, L = 5, 1.0
    assert _passes({"ed": E}, earn_max=E) is False, "ちょうど5営業日は隠す（≤）"
    assert _passes({"ed": E + 1}, earn_max=E) is True
    assert _passes({"ed": 0}, earn_max=E) is False, "決算当日も隠す"
    assert _passes({"ed": None}, earn_max=E) is True, "決算日が分からない銘柄は隠さない"
    assert _passes({"to": 1.0}, liq_min=L) is True, "ちょうど1億円は残す（≥）"
    assert _passes({"to": 0.99}, liq_min=L) is False
    assert _passes({"to": None}, liq_min=L) is False, "代金が出せない銘柄は代金で絞ると隠れる（従来の f-to と同じ）"
    assert _passes({"tbh": None}, no_tb=True) is True, "財務が取れない（—）銘柄は隠さない"
    assert _passes({"tbh": True}, no_tb=True) is False and _passes({"tbh": False}, no_tb=True) is True
    assert _passes({"mcl": sc.MATERIAL_UNSET}, man=True) is False and _passes({"mcl": "上方修正"}, man=True)
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    for frag in ("if (st.man && m === MATERIAL_UNSET) return false;",
                 "if (st.noTb && r.tbh === true) return false;",
                 "if (em !== null && has(r.ed) && r.ed <= em) return false;",
                 "if (lm !== null && !(has(r.to) && r.to >= lm)) return false;",
                 # トグルは決め打ちの値。「数値で絞る」に数値を入れたらそちらを優先する
                 "function liqMin() { const v = numv('f-to'); return v !== null ? v : (st.liq ? LIQ_OKU : null); }",
                 "function earnMax() { const v = numv('f-earnd'); return v !== null ? v : (st.noEarn ? EARN_DAYS : null); }"):
        assert frag in html, frag


def test_toggle_values_come_from_criteria():
    recs, _ = build_records()
    crit = dict(sc.DEFAULT_CRITERIA)
    crit["earnings_skip_bdays"] = 7
    html, _ = render_to_tmp(recs, crit)
    assert "const EARN_DAYS = 7;" in html and "const LIQ_OKU = 1;" in html
    assert '決算<span id="tg-earn-n">7</span>営業日以内を隠す' in html
    assert 'id="f-earnd" step="1" min="0" placeholder="7">' in html
    assert '代金<span id="tg-liq-n">1</span>億円以上' in html
    assert "const SH_WINDOW = 20;" in html and "直近20営業日にストップ高をつけた銘柄を全部並べ" in html


def test_sort_cycles_and_puts_missing_last():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    # 見出しは 昇順 → 降順 → 既定の並び（解除）の巡回
    assert ("if (st.sortK === k) {\n"
            "      if (st.sortDir === 1) st.sortDir = -1; else { st.sortK = null; st.sortDir = 1; }\n"
            "    } else { st.sortK = k; st.sortDir = 1; }") in html
    j = html.index("function cmp(a, b) {")
    js = html[j:html.index("\n}\n", j)]
    assert "if (na) return 1;" in js and "if (nb) return -1;" in js, "値が無い行は向きによらず最後"


def test_close_button_stays_on_screen_on_narrow_width():
    """390px でもカードの「閉じる」が画面の中に残る（スマホは Esc も背景のクリックも使えない）。

    試作は見出しを折り返さず、390px で「→」「閉じる ✕」が右にはみ出していた（実測 406px）。
    本番は ← → ✕ を1つの塊にして、860px 以下では2行目の右に回す。
    """
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    assert ('<div class="dbt"><button type="button" class="ib" id="d-prev" title="前の銘柄（←）">←</button>'
            in html)
    assert ("'<button type=\"button\" class=\"ib\" id=\"d-x\" title=\"閉じる（Esc）\">閉じる ✕</button></div></div>'"
            in html), "3つのボタンが同じ塊の中"
    assert ".dh .dbt{display:flex;gap:6px;flex:none}" in html
    i = html.index("@media(max-width:860px){")
    media = html[i:html.index("\n}", i)]
    assert ".dh{flex-wrap:wrap}.dh .dbt{flex-basis:100%;justify-content:flex-end}" in media


def test_esc_closes_panel_and_arrows_step_rows():
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    j = html.index("document.addEventListener('keydown', function (e) {")
    js = html[j:html.index("\n  });", j)]
    for frag in ("if (!document.getElementById('dw').classList.contains('on')) return;",
                 "if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;",
                 "if (e.key === 'Escape') closeRow();",
                 "else if (e.key === 'ArrowLeft') stepRow(-1);",
                 "else if (e.key === 'ArrowRight') stepRow(1);"):
        assert frag in js, frag
    # 前後の銘柄は「いま表示している並び（絞り込み・並べ替えの後）」で動く
    assert "for (let k = 0; k < cur.length; k++) if (cur[k].rc === st.sel) { i = k; break; }" in html


def test_empty_list_messages():
    html, _ = render_to_tmp([])
    assert "該当なし（直近' + SH_WINDOW + '営業日にストップ高をつけた銘柄が無い）。" in html
    recs, _ = build_records()
    html, _ = render_to_tmp(recs)
    assert "該当なし。条件に合う銘柄がない（「リセット」で全 ' + ROWS.length + ' 件に戻せる）。" in html


def _run_all():
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} passed")


if __name__ == "__main__":
    _run_all()
