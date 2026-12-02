#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""層B（銘柄カード）の単体＋E2E。ネット不要（API はモック）。

`python3 -m pytest tests/ -q` でも `python3 tests/test_screener_card.py` でも実行可。
依頼書 V2 の 4（fetch_margin）を含む。信用残の日次行（2026-12-02 の依頼書 V2）は
「信用残の日次行」の節。
"""

import os
import sys
import json
import shutil
import datetime as dt
import tempfile

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import screener as sc                                   # noqa: E402
from test_screener_render import (build_records, render_to_tmp, synth_bars,   # noqa: E402
                                  FakeJQ, TARGET)

MARGIN_ROWS = [
    {"Date": "2026-08-21", "Code": "13010", "LongVol": 1000000.0, "ShrtVol": 200000.0,
     "LongStdVol": 600000.0, "ShrtStdVol": 150000.0, "LongNegVol": 400000.0,
     "ShrtNegVol": 50000.0, "IssType": "2"},
    {"Date": "2026-08-28", "Code": "13010", "LongVol": 1400000.0, "ShrtVol": 200000.0,
     "LongStdVol": 800000.0, "ShrtStdVol": 150000.0, "LongNegVol": 600000.0,
     "ShrtNegVol": 50000.0, "IssType": "2"},
    {"Date": "2026-09-04", "Code": "13010", "LongVol": 1800000.0, "ShrtVol": 150000.0,
     "LongStdVol": 900000.0, "ShrtStdVol": 100000.0, "LongNegVol": 900000.0,
     "ShrtNegVol": 50000.0, "IssType": "2"},
]


class MarginJQ:
    def __init__(self, rows=None, exc=None):
        self.rows = MARGIN_ROWS if rows is None else rows
        self.exc = exc
        self.calls = []

    def get(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        if self.exc:
            raise self.exc
        return list(self.rows)


def http_error(status):
    resp = requests.Response()
    resp.status_code = status
    return requests.HTTPError(f"{status}", response=resp)


# ----------------------------------------------------------------------
# V2-4. fetch_margin / parse_margin
# ----------------------------------------------------------------------
def test_parse_margin_normal():
    ws = sc.parse_margin(MARGIN_ROWS, weeks=3)
    assert [w["date"] for w in ws] == ["2026-08-21", "2026-08-28", "2026-09-04"]
    assert ws[-1]["long"] == 1800000.0 and ws[-1]["short"] == 150000.0
    assert abs(ws[-1]["ratio"] - 12.0) < 1e-9          # 1,800,000 / 150,000
    assert abs(ws[1]["ratio"] - 7.0) < 1e-9
    assert ws[-1]["d_long"] == 400000.0
    assert abs(ws[-1]["d_ratio"] - 5.0) < 1e-9
    assert ws[0]["d_long"] is None, "最初の週に前週比は無い"
    assert abs(ws[-1]["neg_pct"] - 50.0) < 1e-9        # 一般 900,000 / 買残 1,800,000
    assert abs(ws[-1]["std_ratio"] - 9.0) < 1e-9


def test_parse_margin_zero_short_keeps_week_but_ratio_none():
    rows = [dict(MARGIN_ROWS[-1], ShrtVol=0.0, ShrtStdVol=0.0)]
    ws = sc.parse_margin(rows)
    assert len(ws) == 1, "売残0の週も消さない"
    assert ws[0]["ratio"] is None and ws[0]["std_ratio"] is None, "ゼロ除算は None"
    assert ws[0]["long"] == 1800000.0
    assert sc.parse_margin([dict(MARGIN_ROWS[-1], ShrtVol=None)])[0]["ratio"] is None
    assert sc.parse_margin([dict(MARGIN_ROWS[-1], LongVol="")])[0]["ratio"] is None


def test_parse_margin_dedups_same_date():
    rows = MARGIN_ROWS + [dict(MARGIN_ROWS[-1], IssType="1", LongVol=1.0)]
    ws = sc.parse_margin(rows)
    assert len(ws) == 3 and ws[-1]["long"] == 1.0, "同一日は最後の行を採る"


def test_parse_margin_empty():
    assert sc.parse_margin([]) == [] and sc.parse_margin(None) == []


def test_fetch_margin_success_and_window():
    jq = MarginJQ()
    ws, reason, latest = sc.fetch_margin(jq, "13010", TARGET, weeks=3)
    assert reason == "" and len(ws) == 3
    assert latest is None, "いちばん新しい行（9/4 金）が表の最後と同じ日なら最新の行は出さない"
    # 照会は変えない（2026-12-02 の依頼書の凍結事項: パス・code/from/to・1銘柄1回）
    assert jq.calls == [("/markets/margin-interest",
                         {"code": "13010", "from": "2026-04-14", "to": TARGET})]


def test_fetch_margin_plan_gated_403_gives_reason():
    ws, reason, latest = sc.fetch_margin(MarginJQ(exc=http_error(403)), "13010", TARGET)
    assert ws == [] and "プラン外" in reason and latest is None
    ws, reason, latest = sc.fetch_margin(MarginJQ(exc=http_error(401)), "13010", TARGET)
    assert ws == [] and "プラン外" in reason and latest is None


def test_fetch_margin_other_errors_are_distinguished():
    ws, reason, latest = sc.fetch_margin(MarginJQ(exc=http_error(500)), "13010", TARGET)
    assert ws == [] and "取得失敗" in reason and "500" in reason and latest is None
    ws, reason, latest = sc.fetch_margin(MarginJQ(exc=requests.ConnectionError("boom")), "13010", TARGET)
    assert ws == [] and "取得失敗" in reason and latest is None
    ws, reason, latest = sc.fetch_margin(MarginJQ(rows=[]), "13010", TARGET)
    assert ws == [] and reason == "データ無し" and latest is None, "空データはプラン外と区別する"


# ----------------------------------------------------------------------
# 出来高プロファイル / 下落日 vs 反発日
# ----------------------------------------------------------------------
def test_volume_profile_bases_on_stop_high_day():
    dates = [f"2026-09-{d:02d}" for d in range(1, 7)]
    vols = [100.0, 1000.0, 500.0, 250.0, 100.0, 50.0]
    vp = sc.volume_profile(dates, vols, sh_idx=1, n=4)
    assert [p["pct"] for p in vp] == [50.0, 25.0, 10.0, 5.0]
    assert [p["sh"] for p in vp] == [False] * 4, "S高日が窓の外でも基準はS高日"
    vp2 = sc.volume_profile(dates, vols, sh_idx=1, n=6)
    assert vp2[1]["sh"] is True and vp2[1]["pct"] == 100.0


def test_volume_profile_zero_base_and_missing():
    dates = ["2026-09-01", "2026-09-02"]
    assert sc.volume_profile(dates, [0.0, 5.0], 0)[0]["pct"] is None
    assert sc.volume_profile(dates, [None, 5.0], 0)[0]["pct"] is None
    assert sc.volume_profile(dates, [1.0, 2.0], None) == []
    assert sc.volume_profile([], [], 0) == []


def test_dip_volume_split():
    closes = [100.0, 130.0, 120.0, 110.0, 115.0, 105.0]
    vols = [10.0, 900.0, 300.0, 200.0, 60.0, 100.0]
    r = sc.dip_volume_split(closes, vols, sh_idx=1)
    assert r["down_n"] == 3 and r["up_n"] == 1            # idx2,3,5 が下落 / idx4 が反発
    assert abs(r["down_avg"] - 200.0) < 1e-9
    assert r["up_avg"] == 60.0
    empty = sc.dip_volume_split(closes, vols, sh_idx=len(closes) - 1)
    assert empty["down_n"] == 0 and empty["down_avg"] is None
    assert sc.dip_volume_split(closes, vols, None)["down_avg"] is None


# ----------------------------------------------------------------------
# 位置要約 / セクター連動 / 過去エピソード
# ----------------------------------------------------------------------
def test_position_summary():
    closes = [100.0] * 80 + [90.0]         # 5/25/75MA すべて上にある＝株価は下
    s = sc.position_summary(closes, -14.2)
    assert s == "5MA下・25MA下・75MA下・高値-14.2%"
    s2 = sc.position_summary([100.0] * 3, None)
    assert "5MA" + sc.NA in s2 and "高値" + sc.NA in s2
    assert sc.position_summary([], None) == sc.NA


def test_sector_comove():
    sec = {"A": "情報・通信業", "B": "情報・通信業", "C": "情報・通信業", "D": "電気機器"}
    chg = {"A": 5.0, "B": 1.0, "C": 3.0, "D": 9.0}
    r = sc.sector_comove("A", sec, chg)
    # 自分(A)は分子にも母数にも入れない → 残るのは B(1.0%) と C(3.0%)
    assert r["name"] == "情報・通信業" and r["hot"] == 1 and r["total"] == 2
    assert sc.sector_comove("B", sec, chg)["hot"] == 2, "A と C が +3%以上"
    solo = sc.sector_comove("D", sec, chg)
    assert solo["hot"] is None and solo["total"] is None, "同業種が自分だけなら—"
    assert sc.sector_comove("Z", sec, chg)["hot"] is None, "業種不明は—"
    assert sc.sector_comove("A", sec, {})["hot"] is None, "当日の騰落が無ければ—"


def test_past_sh_episodes():
    """完了したエピソードだけ / 最大押しは「その時点までの高値からの下押し」/ 5日後は押し目起点。"""
    n = 120
    dates = [f"d{i:03d}" for i in range(n)]
    highs = [100.0] * n
    closes = [100.0] * n
    uls = [False] * n
    uls[10] = True                 # 完了したエピソード
    uls[11] = True                 # 直後の連続S高は同一エピソードにまとめる
    uls[n - 5] = True              # 進行中（結果が出ていない）
    highs[10] = 150.0
    closes[10] = 140.0
    closes[15] = 90.0              # 最大押し（d015）
    closes[20] = 117.0             # その5営業日後 → +30%
    eps = sc.past_sh_episodes(dates, highs, closes, uls)
    assert [e["d"] for e in eps] == ["d010"], "進行中のエピソードは出さない"
    assert abs(eps[0]["dd"] - (90.0 / 150.0 - 1) * 100) < 1e-9
    assert eps[0]["dd_date"] == "d015", "最大押しをつけた日も返す"
    assert abs(eps[0]["r5"] - (117.0 / 90.0 - 1) * 100) < 1e-9, "5営業日後は最大押し起点"
    assert sc.past_sh_episodes(dates, highs, closes, [False] * n) == []


def test_past_sh_episodes_drawdown_needs_peak_before_trough():
    """安値が高値より前にある場合、起きていない下落を作らない。"""
    n = 60
    dates = [f"d{i:03d}" for i in range(n)]
    highs = [100.0] * n
    closes = [100.0] * n
    uls = [False] * n
    uls[5] = True
    closes[6] = 50.0               # S高直後に安値
    highs[15] = 500.0              # そのあとで高値
    closes[15] = 500.0
    for i in range(16, n):
        closes[i] = 500.0          # 高値のあとは下げない
    eps = sc.past_sh_episodes(dates, highs, closes, uls)
    assert len(eps) == 1
    # 素朴な min(closes)/max(highs)-1 なら -90%。実際に起きた最大の下押しは -50%（d006）
    assert abs(eps[0]["dd"] - (50.0 / 100.0 - 1) * 100) < 1e-9, eps[0]
    assert eps[0]["dd_date"] == "d006"


def test_past_sh_episodes_chain_does_not_swallow_independent_episodes():
    """gap 未満の間隔が続いても、エピソード開始から gap を超えたら別エピソードにする。"""
    n = 120
    dates = [f"d{i:03d}" for i in range(n)]
    highs = [100.0] * n
    closes = [100.0] * n
    uls = [False] * n
    for i in (10, 25, 40, 55):     # 直前からは常に15本（gap=20未満）
        uls[i] = True
    eps = sc.past_sh_episodes(dates, highs, closes, uls)
    assert [e["d"] for e in eps] == ["d010", "d040"], \
        "開始から20本を超えた d040 は別エピソード（直前比で数えると1件に潰れる）"


def test_past_sh_episodes_ragged_input_does_not_raise():
    dates = [f"d{i:03d}" for i in range(50)]
    assert sc.past_sh_episodes(dates, [100.0] * 50, [100.0] * 50, [False] * 3) == []


def test_parse_margin_skips_gap_week_for_delta():
    """週が抜けていたら「前週比」を出さない（黙って2週分にしない）。"""
    rows = [dict(MARGIN_ROWS[0], Date="2026-08-14"),
            dict(MARGIN_ROWS[1], Date="2026-08-28")]      # 2週空き
    ws = sc.parse_margin(rows)
    assert ws[-1]["d_long"] is None and ws[-1]["d_ratio"] is None
    ws2 = sc.parse_margin([dict(MARGIN_ROWS[0], Date="2026-08-21"),
                           dict(MARGIN_ROWS[1], Date="2026-08-28")])
    assert ws2[-1]["d_long"] == 400000.0, "ちょうど1週なら出す"


def test_dip_volume_split_ignores_unchanged_days():
    closes = [100.0, 130.0, 130.0, 120.0, 120.0, 125.0]
    vols = [10.0, 900.0, 111.0, 300.0, 222.0, 60.0]
    r = sc.dip_volume_split(closes, vols, sh_idx=1)
    assert r["down_n"] == 1 and r["down_avg"] == 300.0
    assert r["up_n"] == 1 and r["up_avg"] == 60.0, "前日比0の日はどちらにも数えない"


def test_fetch_margin_bad_target_is_a_reason_not_an_exception():
    ws, reason, latest = sc.fetch_margin(MarginJQ(), "13010", "2026/09/11")
    assert ws == [] and "書式" in reason and latest is None


# ----------------------------------------------------------------------
# E2E: カードがHTMLに出る
# ----------------------------------------------------------------------
def _records_with_margin(manual_dir=None):
    bars = {"13010": synth_bars("13010", sh_offset=8)}
    jq = FakeJQ(bars, margin=MARGIN_ROWS)
    rows = bars["13010"]
    item = {"code": "13010", "close": rows[-1]["C"], "change_pct": 1.0,
            "stop_high": False, "volume": rows[-1]["Vo"],
            "sh_date": [r["Date"] for r in rows if r["UL"] == "1"][-1],
            "sh_vol": None, "sh_close": None, "date_target": TARGET}
    rec = sc.analyze_candidate(jq, item, {"13010": "アルファ"}, {"13010": "グロース"},
                               dict(sc.DEFAULT_CRITERIA),
                               sec={"13010": "情報・通信業", "99970": "情報・通信業"},
                               ecal={}, chg_all={"13010": 1.0, "99970": 7.0},
                               manual_dir=manual_dir)
    return rec, jq


def test_card_payload_is_populated():
    rec, jq = _records_with_margin()
    c = rec["card"]
    assert c["margin"]["weeks"] and c["margin"]["reason"] == ""
    assert abs(c["margin"]["weeks"][-1]["ratio"] - 12.0) < 1e-3
    assert rec["margin_long_k"] == 1800.0, "G2修正: LongVol が読めている"
    assert c["vol_profile"] and any(p["sh"] for p in c["vol_profile"])
    assert c["vol_split"]["down_n"] > 0
    assert "MA" in c["pos"] and "高値" in c["pos"]
    assert c["sector"]["name"] == "情報・通信業"
    assert c["sector"]["hot"] == 1 and c["sector"]["total"] == 1, "自分(13010)を除いた 99970 だけが母数"
    assert c["funda"]["eqar"] is not None and c["funda"]["stop_loss"] is not None
    assert c["margin"]["float_pct"] is None, "浮動株が未入力なら出さない"


def test_card_html_sections_and_notes():
    """カードは右から出るパネル（白カード型・2026-12-02）。4コマ → ①材料 ②チャート ③需給
    ④位置と財務 ⑤過去のS高 ⑥判断の記録 の順。旧カードの節の中身はどれかの節に全部ある。"""
    rec, _ = _records_with_margin()
    html, _ = render_to_tmp([rec])
    for must in ('<aside id="dw" aria-hidden="true" aria-label="銘柄カード"></aside>',
                 "function renderCard(code)", "function openRow(code)",
                 "stepTile('ストップ高'", "stepTile('S高後の高値'", "stepTile('いま（高値から）'",
                 "stepTile('出来高（S高日比）'",
                 '<span class="n">1</span>材料 ', '<span class="n">2</span>チャート ',
                 '<span class="n">3</span>需給 ', '<span class="n">4</span>位置と財務',
                 '<span class="n">5</span>この銘柄の過去のS高 ', '<span class="n">6</span>判断を記録する ',
                 # 旧カードの節（材料（手入力）／信用残／出来高／セクター連動・過去の類似局面／位置とファンダ）の中身
                 "（手入力）", "信用残（週末時点・直近3週）", "出来高（S高日=100）",
                 "下げた日と上げた日の平均出来高", "33業種", "同業種で当日 +", "過去2年に完了したS高エピソードなし"):
        assert must in html, must
    order = [html.index(f'<span class="n">{n}</span>') for n in range(1, 7)]
    assert order == sorted(order), "節は読む順に並べる"
    j = html.index("function renderCard(code)")
    body = html[j:html.index("\nfunction openRow", j)]
    assert ("secMat(r, c) + secChart() + secSupply(r, c) + secFunda(r, c) + secEp(r, c)"
            " + secDecision(code, r.c)") in body
    # 仕様で要求された注記（旧カードの文をそのまま残す）
    assert "日証金の貸借倍率とは別物" in html
    assert "参考のみ・予測に使わない" in html
    assert "「枯れている＝買い」ではない" in html
    for must in ("前日比ちょうど0の日はどちらにも数えない",
                 "2026-09-28 から日次の行が配信されている。表は週末どうしの比較、最新は取得できたいちばん新しい日。",
                 "日付は申込日で、公表はその翌営業日（J-Quants への反映は16時ごろ）。日次の実行の時点では基準日の当日分はまだ無いので、当日の需給ではない。",
                 "<b>10%以上で⚠・25%以上で⚠強</b>", "1週ちょうど前の週がある場合だけ出す",
                 "同業種の本数は全市場の同じ33業種で、自分自身を除いた母数", "件数が少なく、地合いも違う",
                 "材料の中身はJ-Quants非配信。TDnet/EDINET で確認して手入力する。"):
        assert must in html, must
    # 一覧から層Bへ移した項目がカード側にある（時価総額も一覧からカードへ移した）
    for k in ("自己資本比率", "営業利益率", "ROE", "増益", "出来高倍(20日平均比)",
              "P.O. / MACD", "直近5日安値（終値）", "時価総額"):
        assert k in html, k
    data = json.loads(html[html.index("const DATA = ") + len("const DATA = "):
                           html.index(";\nconst ROWS")])
    assert data["13010"]["card"]["margin"]["weeks"]


def test_card_shows_reason_when_margin_unavailable():
    bars = {"13010": synth_bars("13010", sh_offset=8)}

    class Gated(FakeJQ):
        def get(self, path, params=None):
            if path == "/markets/margin-interest":
                raise http_error(403)
            return FakeJQ.get(self, path, params)

    jq = Gated(bars)
    rows = bars["13010"]
    item = {"code": "13010", "close": rows[-1]["C"], "change_pct": 1.0, "stop_high": False,
            "volume": rows[-1]["Vo"],
            "sh_date": [r["Date"] for r in rows if r["UL"] == "1"][-1],
            "sh_vol": None, "sh_close": None, "date_target": TARGET}
    rec = sc.analyze_candidate(jq, item, {"13010": "あ"}, {"13010": "グロース"},
                               dict(sc.DEFAULT_CRITERIA))
    assert rec["card"]["margin"]["weeks"] == []
    assert "プラン外" in rec["card"]["margin"]["reason"]
    assert rec["margin_long_k"] is None
    html, _ = render_to_tmp([rec])
    assert "プラン外" in html


def test_float_shares_gives_ratio_and_warning_threshold():
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "1301.yaml"), "w", encoding="utf-8") as f:
            f.write("float_shares: 10000000\n")          # 買残1,800,000 / 浮動株1,000万 = 18%
        rec, _ = _records_with_margin(manual_dir=d)
        assert abs(rec["card"]["margin"]["float_pct"] - 18.0) < 1e-6
        with open(os.path.join(d, "1301.yaml"), "w", encoding="utf-8") as f:
            f.write('float_shares: "【要検証】"\n')       # 数値でない値で落ちない
        rec2, _ = _records_with_margin(manual_dir=d)
        assert rec2["card"]["margin"]["float_pct"] is None
    finally:
        shutil.rmtree(d)


def test_card_with_manual_material():
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "1301.yaml"), "w", encoding="utf-8") as f:
            f.write('material: |\n  上期経常を上方修正。\n'
                    'material_class: "上方修正"\n'
                    'continuity: "受注残に裏付けあり"\n')
        rec, _ = _records_with_margin(manual_dir=d)
    finally:
        shutil.rmtree(d)
    assert rec["card"]["material"].startswith("上期経常")
    assert rec["card"]["continuity"] == "受注残に裏付けあり"
    html, _ = render_to_tmp([rec])
    assert "上期経常を上方修正。" in html and "受注残に裏付けあり" in html


def test_card_survives_empty_manual_and_missing_data():
    recs, _ = build_records()
    for r in recs:
        c = r["card"]
        assert c["material"] == "" and c["material_class"] == sc.MATERIAL_UNSET
        assert c["margin"]["weeks"] == [] and c["margin"]["reason"] == "データ無し"
    html, _ = render_to_tmp(recs)
    # 材料が無ければ未入力の枠（どのファイルに何を書けば出るか）を出す
    assert "未入力。TDnet・株探などで材料を確認して <b>manual/' + esc(r.c)" in html
    assert "'.yaml</b> の material に書くと、ここと一覧に出る。</div>';" in html
    # 信用残が無ければ「—（理由）」
    assert "h += '<div class=\"unset\">' + NA + '（' + esc(m.reason || '取得不可') + '）</div>';" in html


def test_card_html_is_escaped():
    """社名・手入力がHTMLに素通りしない（</script> や引用符でページを壊さない）。"""
    rec, _ = _records_with_margin()
    rec["name"] = "</script><img src=x onerror=alert(1)>"
    rec["card"]["material"] = 'a"b\'c<script>'
    html, _ = render_to_tmp([rec])
    assert "function esc(s)" in html
    assert html.count("</script>") == 3, "埋め込みJSONが途中でスクリプトを閉じない（script要素は3つだけ）"
    assert "\\u003c/script\\u003e" in html, "JSON側で < が \\u003c にエスケープされている"
    assert "<img src=x onerror=alert(1)>" not in html


# ----------------------------------------------------------------------
# 信用残の日次行（2026-12-02 の依頼書 V2）
# J-Quants は 2026-09-28 から日次の行（Date＝申込日・PubDate＝翌営業日）を返す。
# 表は「週末の行」の直近3週、いちばん新しい行は latest に別に出す。
# ----------------------------------------------------------------------
def _next_bday(d):
    d += dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def daily_margin(start, end, skip=(), pub=True):
    """start〜end の平日の日次の行（skip の日付は休場として作らない）。

    値は1行ごとに変える（「直近3行」を採るような書き方では週末の値にならないように）。
    i 番目の行の買い残 = 1,000,000 + 7,000×i・売り残 = 100,000 + 1,000×i。
    """
    rows, d, i = [], dt.date.fromisoformat(start), 0
    while d <= dt.date.fromisoformat(end):
        if d.weekday() < 5 and d.isoformat() not in skip:
            r = {"Date": d.isoformat(), "Code": "13010", "IssType": "2",
                 "LongVol": 1_000_000.0 + 7_000.0 * i, "ShrtVol": 100_000.0 + 1_000.0 * i,
                 "LongStdVol": 600_000.0, "ShrtStdVol": 80_000.0,
                 "LongNegVol": 400_000.0 + 7_000.0 * i, "ShrtNegVol": 20_000.0 + 1_000.0 * i}
            if pub:
                r["PubDate"] = _next_bday(d).isoformat()
            rows.append(r)
            i += 1
        d += dt.timedelta(days=1)
    return rows


def _by(rows):
    return {r["Date"]: r for r in rows}


def test_margin_daily_rows_give_week_end_rows_and_week_deltas():
    """V2-1: 日次の行（3週ぶん・月〜金）→ 週末の行が3つ・前週比が出る・最新の行が表と同じ日なら None。"""
    rows = daily_margin("2026-11-09", "2026-11-27")
    by = _by(rows)
    ws, reason, latest = sc.fetch_margin(MarginJQ(rows=rows), "13010", "2026-12-01")
    assert [w["date"] for w in ws] == ["2026-11-13", "2026-11-20", "2026-11-27"], "直近3営業日ではなく週末の行"
    assert reason == "" and latest is None, "いちばん新しい行（11/27 金）は表の最後と同じ日"
    for w in ws:
        assert w["long"] == by[w["date"]]["LongVol"] and w["short"] == by[w["date"]]["ShrtVol"]
    assert ws[0]["d_long"] is None, "11/13 の前の週は取得していない"
    assert ws[1]["d_long"] == by["2026-11-20"]["LongVol"] - by["2026-11-13"]["LongVol"] == 35_000.0
    assert ws[2]["d_long"] == 35_000.0
    ratio = lambda d: by[d]["LongVol"] / by[d]["ShrtVol"]
    assert abs(ws[2]["d_ratio"] - (ratio("2026-11-27") - ratio("2026-11-20"))) < 1e-12


def test_margin_first_table_row_compares_with_the_week_before_the_table():
    """表（直近3週）の先頭の行も、取得できた1つ前の週があれば前週比を出す（隣り合う週はすべて埋まる）。"""
    rows = daily_margin("2026-11-02", "2026-11-27")
    by = _by(rows)
    ws = sc.parse_margin(rows, 3, "2026-12-01")
    assert [w["date"] for w in ws] == ["2026-11-13", "2026-11-20", "2026-11-27"]
    assert ws[0]["d_long"] == by["2026-11-13"]["LongVol"] - by["2026-11-06"]["LongVol"]
    assert len(sc.parse_margin(rows, 10, "2026-12-01")) == 4


def test_margin_target_wednesday_keeps_current_week_out_of_table():
    """V2-2: 基準日が水曜 → 今週の行（月・火）は表に入らず latest に出る・先週末比が出る。"""
    rows = daily_margin("2026-11-09", "2026-12-01")        # 基準日 12/2 の当日分はまだ無い
    by = _by(rows)
    ws, reason, latest = sc.fetch_margin(MarginJQ(rows=rows), "13010", "2026-12-02")
    assert [w["date"] for w in ws] == ["2026-11-13", "2026-11-20", "2026-11-27"]
    assert reason == ""
    assert list(latest) == ["date", "pub", "long", "short", "ratio", "d_long"]
    assert latest["date"] == "2026-12-01" and latest["pub"] == "2026-12-02"
    assert latest["long"] == by["2026-12-01"]["LongVol"] and latest["short"] == by["2026-12-01"]["ShrtVol"]
    assert abs(latest["ratio"] - by["2026-12-01"]["LongVol"] / by["2026-12-01"]["ShrtVol"]) < 1e-12
    assert latest["d_long"] == by["2026-12-01"]["LongVol"] - by["2026-11-27"]["LongVol"] == 14_000.0, \
        "先週末比＝最新の行 − 表の最後の週末"


def test_margin_target_week_counts_only_friday():
    """基準日の週の行は、金曜のときだけ週末の行（週の途中の値を「週末」と呼ばない）。"""
    rows = daily_margin("2026-11-09", "2026-12-03")        # 基準日 12/4（金）・当日分はまだ無い
    ws = sc.parse_margin(rows, 3, "2026-12-04")
    assert ws[-1]["date"] == "2026-11-27", "12/3（木）は基準日の週の途中"
    assert sc.margin_latest(rows, ws)["date"] == "2026-12-03"
    rows_f = daily_margin("2026-11-09", "2026-12-04")      # 金曜の行がある（翌日以降の再実行など）
    ws_f = sc.parse_margin(rows_f, 3, "2026-12-04")
    assert [w["date"] for w in ws_f] == ["2026-11-20", "2026-11-27", "2026-12-04"]
    assert sc.margin_latest(rows_f, ws_f) is None


def test_margin_friday_holiday_week_ends_on_thursday():
    """V2-3: 金曜が休場の週（木曜が最後）→ 木曜が週末の行・前後の週との前週比が出る（行の差が6日・8日でも）。
    休場日の表は使わない（行が来た日だけで決める）。ここでは仮に 11/20（金）を休場とする。"""
    rows = daily_margin("2026-11-09", "2026-11-27", skip={"2026-11-20"})
    by = _by(rows)
    ws = sc.parse_margin(rows, 3, "2026-12-01")
    assert [w["date"] for w in ws] == ["2026-11-13", "2026-11-19", "2026-11-27"]
    assert ws[1]["d_long"] == by["2026-11-19"]["LongVol"] - by["2026-11-13"]["LongVol"]    # 6日差
    assert ws[2]["d_long"] == by["2026-11-27"]["LongVol"] - by["2026-11-19"]["LongVol"]    # 8日差
    assert ws[1]["d_long"] is not None and ws[2]["d_long"] is not None
    # 休場の週の翌週に走ったとき（基準日 11/24）: 木曜はもう週末の行（基準日の週ではない）
    rows2 = daily_margin("2026-11-02", "2026-11-19")
    ws2 = sc.parse_margin(rows2, 3, "2026-11-24")
    assert ws2[-1]["date"] == "2026-11-19" and sc.margin_latest(rows2, ws2) is None


def test_margin_year_end_week_ends_on_wednesday():
    """年末（12/31・1/1 は休場）: 12/28 の週は 12/30（水）が週末の行。1/4（月）の実行で表に入る。"""
    rows = daily_margin("2026-12-07", "2026-12-30")
    by = _by(rows)
    ws, reason, latest = sc.fetch_margin(MarginJQ(rows=rows), "13010", "2027-01-04")
    assert [w["date"] for w in ws] == ["2026-12-18", "2026-12-25", "2026-12-30"]
    assert reason == "" and latest is None
    assert ws[-1]["d_long"] == by["2026-12-30"]["LongVol"] - by["2026-12-25"]["LongVol"]
    # 12/30 が基準日の週の中なら（同じ週の基準日で走った場合）表には入れず、最新の行に出す
    ws2 = sc.parse_margin(rows, 3, "2026-12-30")
    assert ws2[-1]["date"] == "2026-12-25" and sc.margin_latest(rows, ws2)["date"] == "2026-12-30"


def test_margin_missing_week_gives_none_delta():
    """V2-4: 週が1つ抜けている → その次の週の前週比は None（黙って2週分を前週比にしない）。"""
    skip = {f"2026-11-{d:02d}" for d in range(16, 21)}      # 11/16〜11/20 の週が丸ごと無い
    rows = daily_margin("2026-11-02", "2026-11-27", skip=skip)
    ws = sc.parse_margin(rows, 3, "2026-12-01")
    assert [w["date"] for w in ws] == ["2026-11-06", "2026-11-13", "2026-11-27"]
    assert ws[1]["d_long"] is not None
    assert ws[2]["d_long"] is None and ws[2]["d_ratio"] is None
    # 最新の行の1つ前の週が丸ごと無い → 先週末比も None（2週前の週末との差を「先週末比」と呼ばない）
    skip2 = {f"2026-11-{d:02d}" for d in range(23, 28)}     # 11/23〜11/27 の週が丸ごと無い
    rows2 = daily_margin("2026-11-02", "2026-12-01", skip=skip2)
    ws2, reason, lt = sc.fetch_margin(MarginJQ(rows=rows2), "13010", "2026-12-02")
    assert ws2[-1]["date"] == "2026-11-20" and lt["date"] == "2026-12-01"
    assert lt["d_long"] is None and lt["long"] is not None and reason == ""


def test_margin_weekly_rows_unchanged_with_or_without_target():
    """V2-5: 週1行（金曜）の旧データは、基準日を渡しても渡さなくても今までの期待値のまま。"""
    a = sc.parse_margin(MARGIN_ROWS)
    b = sc.parse_margin(MARGIN_ROWS, 3, TARGET)
    assert a == b and [w["date"] for w in a] == ["2026-08-21", "2026-08-28", "2026-09-04"]
    assert a[-1]["d_long"] == 400000.0 and a[0]["d_long"] is None
    assert sc.margin_latest(MARGIN_ROWS, a) is None


def test_margin_weekly_then_daily_boundary_gives_delta():
    """V2-6: 9/18（金）までは週1行（PubDate なし）・9/25（金）の行から PubDate つき・9/28 から毎営業日の行
    （実データの形）→ 境目の前週比が出る。"""
    weekly = [dict(MARGIN_ROWS[i], Date=d) for i, d in enumerate(("2026-09-04", "2026-09-11", "2026-09-18"))]
    daily = daily_margin("2026-09-25", "2026-10-09")
    rows = weekly + daily
    by = _by(rows)
    ws = sc.parse_margin(rows, 3, "2026-10-13")
    assert [w["date"] for w in ws] == ["2026-09-25", "2026-10-02", "2026-10-09"]
    assert ws[0]["d_long"] == by["2026-09-25"]["LongVol"] - by["2026-09-18"]["LongVol"], "週次の金曜と日次の金曜"
    assert ws[1]["d_long"] == by["2026-10-02"]["LongVol"] - by["2026-09-25"]["LongVol"]
    assert all(w["d_long"] is not None for w in ws)


def test_margin_edge_cases():
    """V2-7: 空・None・売り残0・PubDate 無し・欠損・日付が読めない行・週末の行がまだ無い銘柄。"""
    assert sc.parse_margin([], 3, TARGET) == [] and sc.parse_margin(None, 3, TARGET) == []
    assert sc.margin_latest([], []) is None and sc.margin_latest(None, []) is None
    rows = daily_margin("2026-11-09", "2026-12-01", pub=False)
    rows[-1]["ShrtVol"] = 0.0
    ws = sc.parse_margin(rows, 3, "2026-12-02")
    lt = sc.margin_latest(rows, ws)
    assert lt["pub"] is None, "PubDate が無い（2026-09-25 の申込分より前の形）なら None"
    assert lt["ratio"] is None and lt["long"] is not None and lt["short"] == 0.0, "売り残0は倍率だけ None"
    rows[-1]["PubDate"] = ""
    assert sc.margin_latest(rows, ws)["pub"] is None
    rows[-1]["LongVol"] = None
    assert sc.margin_latest(rows, ws)["d_long"] is None, "買い残が欠損なら先週末比は None（0 にしない）"
    rows[-1]["LongVol"] = 1.0
    assert sc.margin_latest(rows, [dict(ws[-1], long=None)])["d_long"] is None
    # 日付として読めない行は捨てる（例外にしない）
    bad = rows + [dict(rows[0], Date="2026/12/01"), dict(rows[0], Date=""), dict(rows[0], Date=None)]
    assert sc.parse_margin(bad, 3, "2026-12-02") == sc.parse_margin(rows, 3, "2026-12-02")
    # 基準日が読めなくても落ちない（取得できたいちばん新しい行の日付を基準日の代わりに使う）
    assert sc.parse_margin(rows, 3, "2026/12/02") == sc.parse_margin(rows, 3, "2026-12-01")
    # 信用残の行が基準日の週から始まった銘柄: 表は空・最新の行だけ・理由は空（「データ無し」にしない）
    only = daily_margin("2026-11-30", "2026-12-01")
    ws2, reason, lt2 = sc.fetch_margin(MarginJQ(rows=only), "13010", "2026-12-02")
    assert ws2 == [] and reason == "" and lt2["date"] == "2026-12-01" and lt2["d_long"] is None


def _record_with_daily_margin(rows, manual_dir=None):
    bars = {"13010": synth_bars("13010", sh_offset=8)}
    jq = FakeJQ(bars, margin=rows)
    brs = bars["13010"]
    item = {"code": "13010", "close": brs[-1]["C"], "change_pct": 1.0, "stop_high": False,
            "volume": brs[-1]["Vo"], "sh_date": [r["Date"] for r in brs if r["UL"] == "1"][-1],
            "sh_vol": None, "sh_close": None, "date_target": TARGET}
    return sc.analyze_candidate(jq, item, {"13010": "アルファ"}, {"13010": "グロース"},
                                dict(sc.DEFAULT_CRITERIA), manual_dir=manual_dir)


def test_margin_long_k_and_float_pct_use_the_latest_row():
    """V2-8: margin_long_k（latest.json）と買い残÷浮動株は「取得できた最新の行」の買い残（週末の行ではない）。"""
    rows = daily_margin("2026-08-17", "2026-09-10")        # 基準日 9/11（金）・当日分はまだ無い
    by = _by(rows)
    d = tempfile.mkdtemp()
    try:
        with open(os.path.join(d, "1301.yaml"), "w", encoding="utf-8") as f:
            f.write("float_shares: 10000000\n")
        rec = _record_with_daily_margin(rows, manual_dir=d)
    finally:
        shutil.rmtree(d)
    m = rec["card"]["margin"]
    assert list(m) == ["weeks", "reason", "float_pct", "latest"]
    assert [w["date"] for w in m["weeks"]] == ["2026-08-21", "2026-08-28", "2026-09-04"]
    assert all(list(w) == ["date", "long", "short", "ratio", "d_long", "d_ratio"] for w in m["weeks"]), \
        "weeks の各行のキーは変えない"
    lt = m["latest"]
    assert lt["date"] == "2026-09-10" and lt["pub"] == "2026-09-11"
    newest, last_week_end = by["2026-09-10"]["LongVol"], by["2026-09-04"]["LongVol"]
    assert rec["margin_long_k"] == round(newest / 1000, 1) != round(last_week_end / 1000, 1)
    assert m["float_pct"] == round(newest / 10_000_000 * 100, 1) == 11.3, "小数1桁に丸めて持つ（今までどおり）"
    assert lt["d_long"] == newest - last_week_end
    html, latest_json = render_to_tmp([rec])
    c = latest_json["candidates"][0]
    assert c["margin_long_k"] == rec["margin_long_k"] and c["card"]["margin"]["latest"]["date"] == "2026-09-10"
    data = json.loads(html[html.index("const DATA = ") + len("const DATA = "):html.index(";\nconst ROWS")])
    assert data["13010"]["card"]["margin"]["latest"] == lt
    # 週1行の旧データ（最新の行＝表の最後）でも今までどおり表の最後の買い残
    rec_w, _ = _records_with_margin()
    assert rec_w["card"]["margin"]["latest"] is None and rec_w["margin_long_k"] == 1800.0


def test_margin_card_js_heading_latest_line_and_notes():
    """③需給の信用残（JS の文字列。CI では JS を実行しないので、決めた式のままかを見る）。"""
    rec = _record_with_daily_margin(daily_margin("2026-08-17", "2026-09-10"))
    html, _ = render_to_tmp([rec])
    j = html.index("function secSupply(")
    fn = html[j:html.index("\nfunction tile(", j)]
    blk = fn[fn.index("<b>信用残（週末時点・直近3週）</b>"):fn.index("<span>33業種</span>")]
    for must in ('<table class="m mg"><thead><tr><th>週末</th><th>買い残</th><th>前週比</th><th>売り残</th><th>倍率</th>',
                 "const lt = m.latest || null;",
                 "'<div class=\"kv\" style=\"display:block;word-break:keep-all\"><span>最新 ' + esc(md(lt.date))",
                 "(has(lt.pub) ? '（公表 ' + esc(md(lt.pub)) + '）' : '') + '</span> '",
                 "'<b>買い残 ' + ku(lt.long) + '（先週末比 ' + dku(lt.d_long) + '）・売り残 ' + ku(lt.short)",
                 "'・倍率 ' + fx(lt.ratio, 2, '倍') + '</b></div>'",
                 "週末の行はまだ無い（取得できた行はすべて基準日の週の途中）",
                 "sv(ws[ws.length - 1].d_ratio, 2, '倍')",
                 "日証金の貸借倍率とは別物", "<b>10%以上で⚠・25%以上で⚠強</b>",
                 "買い残÷浮動株は最新の行の買い残で計算し",
                 "2026-09-28 から日次の行が配信されている。表は週末どうしの比較、最新は取得できたいちばん新しい日。",
                 "日付は申込日で、公表はその翌営業日（J-Quants への反映は16時ごろ）。",
                 "基準日の週は金曜の行があるときだけ表に入れる",
                 "1週ちょうど前の週がある場合だけ出す", "「先週末比」は最新の行と先週の週末の差（先週の週末が無ければ",
                 "株式分割・併合があっても株数は遡って調整されない"):
        assert must in blk, must
    assert "週次・金曜時点" not in html and "週次データは基準日の翌週に公表" not in html
    # 増減に良し悪しの色を付けない（色つきの sg() や up/dn のクラスを使わない。⚠ の warn は浮動株比だけ）
    for bad in ("sg(", "'up'", "'dn'", 'class="up', 'class="dn', "good"):
        assert bad not in blk, bad
    assert blk.count("warn") == 1
    # 信用残の表だけ余白を詰める（ほかの表 table.m は変えない）
    assert "table.m.mg th,table.m.mg td{padding-left:4px;padding-right:4px}" in html
    assert "table.m th,table.m td{padding:5px 8px;" in html and html.count('class="m mg"') == 1


def _run_all():
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} passed")


if __name__ == "__main__":
    _run_all()
