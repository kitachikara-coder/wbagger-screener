#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""backtest_flat.py（平行線パターンの長期検証）の集計側のテスト。ネット不要（API もキャッシュも使わない）。

判定そのもの（波・急落・平行線・状態・出口）は flat_pattern.py の1か所で、tests/test_flat_pattern.py が見る。
ここは、その周り＝当時の市場区分の付け方・値幅の表・調整の向き・同じ日の差の月平均・(a)〜(f) の判定を見る。
`python3 -m pytest tests/ -q` でも `python3 tests/test_backtest_flat.py` でも実行可。
"""

import os
import sys
import tempfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import backtest_flat as bf  # noqa: E402
import flat_pattern as fp  # noqa: E402


def test_market_mapping_before_and_after_reorg():
    # 依頼書「最初に確かめること」2 の読み替え（本人了承 2026-12-18）
    assert bf.norm_mkt("マザーズ") == "グロース"
    assert bf.norm_mkt("JASDAQ スタンダード") == "スタンダード"
    assert bf.norm_mkt("JASDAQ グロース") == "スタンダード"
    assert bf.norm_mkt("東証二部") == "スタンダード"
    assert bf.norm_mkt("ＪＡＳＤＡＱ　スタンダード") == "スタンダード"     # 全角でも同じ
    assert bf.norm_mkt("グロース") == "グロース" and bf.norm_mkt("スタンダード") == "スタンダード"
    for other in ("東証一部", "プライム", "TOKYO PRO MARKET", "その他", "", None):
        assert bf.norm_mkt(other) is None


def test_limit_width_table_boundaries():
    # 参考実装 prep.py の width(): 最初に p < 上限 となる段の値幅。100万円以上は表の外（NaN）
    w = bf.limit_width([99.9, 100, 199.9, 200, 999, 1000, 2999, 3000, 999999, 1000000, np.nan])
    assert list(w[:9]) == [30, 50, 50, 80, 150, 300, 500, 700, 150000]
    assert np.isnan(w[9]) and np.isnan(w[10])


def _df(rows):
    """(ci, d, O, H, L, C, UL, AdjFactor) の行から load_bars と同じ形の表を作る。"""
    df = pd.DataFrame(rows, columns=["ci", "d", "O", "H", "L", "C", "UL", "AdjFactor"])
    df["Vo"] = 1000.0
    df["MktCap"] = np.float32(500.0)
    df["UL"] = df["UL"].astype(np.int8)
    return df


def test_prepare_adjusts_bars_before_the_split_day_and_marks_stop_high():
    # 1:2 の分割（AdjFactor 0.5）が 3本目の日。調整済みは「その日より後の係数の積」を掛ける＝分割より前が半分
    df = _df([(0, 0, 1000, 1000, 1000, 1000, 0, 1.0),
              (0, 1, 1000, 1300, 1000, 1300, 1, 1.0),     # +300＝表でも S高（1,000円台の値幅 300）・張り付き
              (0, 2, 650, 700, 640, 660, 0, 0.5),
              (0, 3, 660, 760, 660, 700, 0, 1.0)])         # 基準 660＋100＝760 に届いた＝表で S高（UL は立てていない）
    P = bf.prepare(df, stop_high="UL")
    assert np.allclose(P["aC"], [500, 650, 660, 700])
    assert list(P["sh"]) == [False, True, False, False]
    assert list(P["stick"]) == [False, True, False, False]
    assert np.allclose(P["to"], np.array([1000, 1300, 660, 700]) * 1000 / 1e8)
    T = bf.prepare(df, stop_high="table")
    # 権利落ち日（2本目→3本目）の基準は 1,300×0.5＝650・値幅 100（500〜700未満）＝上限 750。3本目の高値 700 は届かない
    assert list(T["sh"]) == [False, True, False, True]


def test_prepare_table_uses_the_last_close_when_a_day_has_no_trade():
    df = _df([(0, 0, 500, 500, 500, 500, 0, 1.0),
              (0, 1, np.nan, np.nan, np.nan, np.nan, 0, 1.0),   # 取引なし
              (0, 2, 500, 600, 500, 600, 1, 1.0)])               # 基準は直前の終値 500・値幅 100（500〜700未満）→ 600 で S高
    T = bf.prepare(df, stop_high="table")
    assert list(T["sh"]) == [False, False, True]


def test_exdiv_days_are_the_day_before_month_end_settlement():
    # T+3 の頃（〜2019-07-15）は月の最後から3番目の営業日、T+2 の後は2番目。最後の月（途中）は数えない
    days = ["2019-06-25", "2019-06-26", "2019-06-27", "2019-06-28",
            "2019-09-25", "2019-09-26", "2019-09-27", "2019-09-30", "2019-10-01"]
    assert bf.exdiv_days(days) == {"2019-06-26", "2019-09-27"}


def test_classify_sh_diff_names_the_reason_of_every_row():
    days = ["2026-03-25", "2026-03-26", "2026-03-27", "2026-03-30", "2026-03-31", "2026-04-01"]
    df = _df([(0, 0, 1000, 1000, 1000, 1000, 1, 1.0),    # 最初の日: UL だけ（前日終値が無い）
              (0, 1, 1000, 1300, 1000, 1300, 1, 1.0),    # 両方 S高（差ではない）
              (0, 2, 1300, 1700, 1300, 1500, 0, 1.0),    # 上限 1,600 を超えた高値で UL なし＝値幅の拡大
              (0, 3, 1500, 1780, 1500, 1780, 1, 1.0),    # 3/30＝月末の権利落ち日・上限 1,900 より下で UL
              (0, 4, 1780, 2180, 1780, 2000, 0, 1.0),    # 高値＝上限 2,180（1,500〜2,000円の値幅 400）なのに UL なし
              (0, 5, 1000, 1300, 1000, 1300, 0, 0.5),    # 分割の日: 表は 2,000×0.5＋300＝1,300 で S高
              (1, 0, 500, 500, 500, 500, 0, 1.0),
              (1, 1, 500, 590, 500, 590, 1, 1.0)])       # 3/26（権利落ち日でない）に上限 600 より下で UL
    T = bf.prepare(df, stop_high="table")
    U = bf.prepare(df, stop_high="UL")
    k = bf.classify_sh_diff(df, T["starts"], T["sh"], U["sh"], days)
    assert k["first"] == dict(table_only=0, ul_only=1)
    assert k["over"] == dict(table_only=1, ul_only=0)
    assert k["exdiv"] == dict(table_only=0, ul_only=1)
    assert k["eq"] == dict(table_only=1, ul_only=0)
    assert k["adj"] == dict(table_only=1, ul_only=0)
    assert k["below"] == dict(table_only=0, ul_only=1)
    assert k["other"] == dict(table_only=0, ul_only=0)
    assert sum(v["table_only"] + v["ul_only"] for v in k.values()) == int((T["sh"] != U["sh"]).sum())


def test_compare_cowork_counts_every_item_and_names_the_mismatch():
    rep = {f"table_{ev}": {k: (dict(v) if isinstance(v, dict) else v) for k, v in bf.COWORK_17M[ev].items()}
           for ev in ("sh", "up10")}
    ok = bf.compare_cowork(rep)
    assert ok["items"] == 36 and ok["mismatches"] == []
    rep["table_sh"]["waves"] = 966
    rep["table_up10"]["recurrence"]["60"] = 0.3854      # Cowork の桁（3桁）で 0.385 ≠ 0.386
    bad = bf.compare_cowork(rep)["mismatches"]
    assert [(b["ev"], b["item"]) for b in bad] == [("sh", "waves"), ("up10", "recurrence60")]


def _write_master(dirname, day, rows):
    m = pd.DataFrame(rows, columns=["Code", "CoName", "MktNm", "ProdCat", "S33Nm"])
    m.insert(0, "Date", day)
    m.to_parquet(os.path.join(dirname, f"{day}.parquet"), index=False)


def test_attach_population_uses_the_market_of_that_time_and_the_first_list_for_ipos():
    with tempfile.TemporaryDirectory() as tmp:
        saved = bf.MASTER_DIR
        bf.MASTER_DIR = tmp
        try:
            _write_master(tmp, "2022-03-01", [("11110", "A", "東証二部", "011", "機械"),
                                              ("22220", "B", "東証一部", "011", "化学"),
                                              ("33335", "C優先", "JASDAQ スタンダード", "011", "銀行業"),
                                              ("44440", "D", "マザーズ", "014", "その他")])
            _write_master(tmp, "2022-04-04", [("11110", "A", "スタンダード", "011", "機械"),
                                              ("22220", "B", "スタンダード", "011", "化学"),
                                              ("55550", "E", "グロース", "011", "情報･通信業")])
            days = ["2022-03-01", "2022-03-15", "2022-04-04", "2022-04-20"]
            codes = np.array(["11110", "22220", "33335", "44440", "55550"])
            rows = []
            for ci in range(4):
                for d in range(4):
                    rows.append((ci, d, 1, 1, 1, 1, 0, 1.0))
            rows.append((4, 1, 1, 1, 1, 1, 0, 1.0))      # E は 3/15 に上場（月の途中）＝最初に載った 4/4 の一覧の区分
            rows.append((4, 3, 1, 1, 1, 1, 0, 1.0))
            df = _df(rows)
            info = bf.attach_population(df, codes, days)
        finally:
            bf.MASTER_DIR = saved
    pop = {(int(c), int(d)): (bool(p), int(m)) for c, d, p, m in zip(df["ci"], df["d"], df["pop"], df["mkt"])}
    assert pop[(0, 0)] == (True, 2) and pop[(0, 3)] == (True, 2)            # 東証二部 → スタンダード → スタンダード
    assert pop[(1, 1)] == (False, 0) and pop[(1, 2)] == (True, 2)           # 東証一部の間は外・再編の日から入る
    assert not any(pop[(2, d)][0] for d in range(4))                         # 5桁目が 0 でない（優先株など）は外
    assert not any(pop[(3, d)][0] for d in range(4))                         # ProdCat 014（ETF）は外・4月の一覧に無い
    assert pop[(4, 1)] == (True, 1) and pop[(4, 3)] == (True, 1)            # 月の途中の上場は最初に載った一覧の区分
    assert info["n_forward"] >= 1
    assert info["sectors"] == sorted({"機械", "化学", "銀行業", "その他", "情報・通信業"})   # 業種は NFKC（半角中黒→全角）


def _R(rows):
    return pd.DataFrame(rows, columns=["d", "state", "brr"])


def test_sameday_is_the_mean_of_monthly_means_of_same_day_differences():
    # 日0・日1 が 2020-01、日2 が 2020-02。各日の差: 日0 (0.10−0.00)=0.10・日1 (0.00−(−0.02))=0.02・日2 (−0.04−0.00)=−0.04
    days = ["2020-01-06", "2020-01-07", "2020-02-03"]
    month = np.array([d[:7] for d in days])
    R = _R([(0, True, 0.10), (0, False, -0.10), (1, True, 0.00), (1, False, -0.04), (2, True, -0.04), (2, False, 0.04),
            (2, False, 0.00)])
    # 全銘柄の平均: 日0 0.00・日1 −0.02・日2 0.0
    out = bf.sameday(R, R["state"], R["d"] >= 0, "brr", month)
    assert out["days"] == 3 and out["months"] == 2
    # 値は小数5桁に丸めて返す
    assert abs(out["diff"] - ((0.10 + 0.02) / 2 + (-0.04)) / 2) < 1e-5       # 月の平均を平均（月を1つの標本）
    assert abs(out["day_diff"] - (0.10 + 0.02 - 0.04) / 3) < 1e-5
    # 状態の無い日は差を作らない（全銘柄だけの日は数えない）
    R2 = pd.concat([R, _R([(3, False, 0.5)])], ignore_index=True)
    out2 = bf.sameday(R2, R2["state"], R2["d"] >= 0, "brr", np.append(month, "2020-03"))
    assert out2["days"] == 3 and out2["diff"] == out["diff"]


def test_sameday_split_into_halves_by_month():
    month = np.array(["2021-02", "2021-03", "2021-04", "2021-05"])
    R = _R([(0, True, 0.02), (0, False, 0.0), (1, True, 0.04), (1, False, 0.0),
            (2, True, -0.01), (2, False, 0.0), (3, True, -0.03), (3, False, 0.0)])
    out = bf.sameday(R, R["state"], R["d"] >= 0, "brr", month, split="2021-04")
    # 全銘柄の平均は状態の行を含む: 日0 0.01 → 差 0.01・日1 0.02・日2 −0.005・日3 −0.015
    assert out["first_months"] == 2 and out["second_months"] == 2
    assert abs(out["first"] - 0.015) < 1e-5 and abs(out["second"] + 0.01) < 1e-5


def _judge_inputs(a=0.01, t=2.5, first=0.01, second=0.01, c=0.01, sens=0.01, e=0.01, f=0.01):
    def per(diff, t_=None, **kw):
        d = dict(diff=diff, t=t_, months=100)
        d.update(kw)
        return d
    v = dict(diffs={"B0": {"brr": per(a, t, first=first, second=second, first_t=1.0, second_t=1.0,
                                      first_months=50, second_months=50)}},
             first_day=dict(diff=c, n=10, t_months=1.0),
             sens={k: per(sens, 1.0) for k, *_ in bf.VARIANTS},
             liq=per(e, 1.0), groups={"state_liq": {"n": 5}})
    u = dict(diffs={"B0": {"brr": per(f, 1.0)}})
    return {"valid": v}, {"valid": u}


def test_judge_needs_every_condition():
    J = bf.judge(*_judge_inputs())
    assert J["all_ok"] and J["verdict"] == "有利さがある"
    for kw, key in ((dict(t=1.99), "a"), (dict(a=-0.001), "a"), (dict(second=-0.001), "b"), (dict(c=0.0), "c"),
                    (dict(sens=-0.0001), "d"), (dict(e=-0.01), "e"), (dict(f=-0.01), "f")):
        J = bf.judge(*_judge_inputs(**kw))
        assert not J[key]["ok"] and J["verdict"] == "確認できない", kw
    J = bf.judge(*_judge_inputs(a=None, t=None))
    assert not J["a"]["ok"] and not J["f"]["ok"]


def test_first_day_takes_one_day_per_wave():
    days = ["2020-01-06", "2020-01-07", "2020-01-08"]
    month = np.array([d[:7] for d in days])
    R = pd.DataFrame({"ci": [0, 0, 0, 1, 1, 1], "ep": [0, 0, 0, -1, -1, -1], "d": [0, 1, 2, 0, 1, 2],
                      "state": [False, True, True, False, False, False],
                      "brr": [0.0, 0.05, 0.50, 0.0, 0.01, 0.0],
                      "tp": 0.0, "sl": 0.0, "s20": 0.0, "s60": 0.0})
    out = bf.first_day(R, R["d"] >= 0, month)
    assert out["n"] == 1 and abs(out["brr"] - 0.05) < 1e-5
    assert abs(out["diff"] - (0.05 - 0.03)) < 1e-5           # 日1 の全銘柄の平均 (0.05+0.01)/2


def test_variants_are_the_six_sensitivities_of_defs():
    assert [(n, w, k, round(r, 4)) for n, w, k, r in bf.VARIANTS] == [
        ("w0.10", 0.10, 15, 0.5), ("w0.20", 0.20, 15, 0.5), ("n10", 0.15, 10, 0.5), ("n20", 0.15, 20, 0.5),
        ("r1/3", 0.15, 15, 0.3333), ("r2/3", 0.15, 15, 0.6667)]
    assert {(k, round(v, 4)) for k, v in fp.SENS} == {("flat_w", 0.1), ("flat_w", 0.2), ("flat_n", 10), ("flat_n", 20),
                                                       ("retr", 0.3333), ("retr", 0.6667)}
    assert bf.VALID_TO == "2025-06-30" and bf.REF_FROM == "2025-07-01" and bf.HALF_SPLIT == "2021-04"
    assert bf.LIQ_OKU == 1.0 and bf.MIN_ROWS == 90


def test_raw_bars_are_cached_in_an_ignored_folder():
    with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as f:
        assert "/data/flat_cache/" in f.read()
    assert bf.CACHE == os.path.join(ROOT, "data", "flat_cache")


def _concl_out(fail=(), e_t=0.48, e=0.00094, ref=(-0.00031, -0.11), share=0.52112, layer_t=(9.0, 1.92, -0.76, -3.66)):
    """先頭の「結論」に要る値だけの集計（実際の値に近い形）。"""
    ok = {k: k not in fail for k in "abcdef"}
    J = dict(a=dict(ok=ok["a"], diff=0.00297, t=3.63, months=99),
             b=dict(ok=ok["b"], first=0.00417, first_t=3.25, second=0.00185, second_t=1.8),
             c=dict(ok=ok["c"], diff=0.00199, n=5276, t=1.27),
             d=dict(ok=ok["d"], cells={k: dict(diff=0.003, t=3.1) for k in ("w0.10", "w0.20", "n10", "n20", "r1/3", "r2/3")}),
             e=dict(ok=ok["e"], diff=e, t=e_t, n=38978),
             f=dict(ok=ok["f"], sh=0.00297, up=0.00207, up_t=2.95))
    J["all_ok"] = all(ok.values())
    rec = lambda r, b: [dict(N=60, rate=r, base=b, waves=1)]
    labels = ["0.1億未満", "0.1〜0.3億", "0.3〜1億", "1億以上"]
    diffs = [0.008, 0.0025, -0.0033, -0.0095]
    sh = dict(valid=dict(period=["2016-12-19", "2025-06-30"], recurrence=rec(0.28813, 0.15062), second=dict(share=share),
                         layers={"代金": [dict(label=l, diff=d, diff_t=t) for l, d, t in zip(labels, diffs, layer_t)]}),
              ref=dict(period=["2025-07-01", "2026-12-11"], diffs={"B0": {"brr": dict(diff=ref[0], t=ref[1])}}))
    return dict(judge=J, sh=sh, up10=dict(valid=dict(recurrence=rec(0.41248, 0.2801))))


def test_conclusion_text_comes_from_the_aggregates():
    c = bf.conclusion(_concl_out())
    (n1, h1, l1), (n2, h2, l2), (n3, h3, l3) = c["items"]
    assert h1 == "ストップ高後の急騰再発は多い"
    assert l1[0] == "S高した銘柄の 28.8% が、60営業日以内にもう一度S高する（全銘柄では 15.1%）。"
    assert "急騰した銘柄の 41.2% がもう一度急騰する（全銘柄では 28.0%）" in l1[1]
    assert l1[2] == "再S高の約半分（52.1%）は「急落→平行線」を経ている。"
    assert h2 == "平行線の間に買うと、計算上は全銘柄よりわずかに良い"
    assert l2 == ["1回の売買あたり +0.30ポイント（50万円なら約1,500円の差）。事前に決めた6つの条件はすべて満たした。"]
    assert h3 == "ただし、売買しやすい銘柄では差が無い"
    assert l3 == ["差が出たのは1日の売買代金（20日平均）が1,000万円未満の銘柄。1億円以上では +0.09ポイント（誤差の範囲）。",
                  "直近17か月も -0.03ポイントで差が無い。"]
    assert [t["v"] for t in c["tiles"]] == ["6/6", "+0.30pt", "+0.09pt"]
    # t が2以上＝その条件の値（(b) は前半・後半、(d) は6通り、(f) は両方の定義）がすべて t ≥ 2
    assert c["n_sig"] == 3 and c["below"] == ["(b) 後半", "(c)", "(e)"]
    assert c["tiles"][0]["label"] == "事前の6条件（うち t が2以上は3つ・2に届かないのは (b) 後半・(c)・(e)）"
    assert c["tiles"][2]["label"] == "代金1億円以上（差があるとは言えない）"


def test_conclusion_text_when_conditions_fail_or_t_is_large():
    c = bf.conclusion(_concl_out(fail=("b", "e")))
    _, h2, l2 = c["items"][1]
    assert h2 == "平行線の間に買っても、有利さは確認できない"
    assert l2[0].endswith("事前に決めた6つの条件のうち 2個を満たさなかった＝有利さは確認できない。")
    assert c["tiles"][0]["v"] == "4/6"
    c = bf.conclusion(_concl_out(e=0.004, e_t=2.4, ref=(0.006, 2.5)))
    _, h3, l3 = c["items"][2]
    assert h3 == "売買しやすい銘柄でも差がある"
    assert l3[0].endswith("1億円以上でも +0.40ポイント（t +2.40）。") and l3[1] == "直近17か月は +0.60ポイント（t +2.50）。"
    assert c["tiles"][2]["label"] == "代金1億円以上（t +2.40）"
    c = bf.conclusion(_concl_out(e=-0.004, e_t=-2.4, ref=(-0.006, -2.5)))
    _, h3, l3 = c["items"][2]
    assert h3 == "ただし、売買しやすい銘柄では全銘柄より悪い" and l3[1] == "直近17か月は -0.60ポイント（t -2.50）。"
    # 売買代金の層: 下から2つが t ≥ 2 なら 3,000万円未満・1つも無ければそう書く・約半分から外れたら割合だけ
    c = bf.conclusion(_concl_out(layer_t=(9.0, 2.1, -0.76, -3.66), share=0.3))
    assert c["items"][2][2][0].startswith("差が出たのは1日の売買代金（20日平均）が3,000万円未満の銘柄。")
    assert c["items"][0][2][2] == "再S高の30.0%は「急落→平行線」を経ている。"
    c = bf.conclusion(_concl_out(layer_t=(1.0, 1.0, -0.76, -3.66)))
    assert c["items"][2][2][0].startswith("差がはっきり出た売買代金の層は無い。")


def test_conclusion_html_escapes_and_keeps_three_items_and_three_tiles():
    h = bf._conclusion_html(bf.conclusion(_concl_out()))
    assert h.count("<li>") == 3 and h.count('class="k k3"') == 1 and "<h2>結論</h2>" in h
    assert "有利さがある" not in h


def test_naive_check_rounds_ratios_to_the_same_digits_and_needs_equal_counts():
    naive = dict(waves=8195, waves_valid=6905, re60=0.2836, state_days=354698, state_days_valid=298213)
    pipe = dict(waves=8195, waves_valid=6905, re60=0.28358, state_days=354698, state_days_valid=298213)
    assert bf.naive_matches(naive, pipe)                     # 小数4桁と5桁＝4桁に丸めて同じ
    assert bf.naive_matches(dict(naive, re60=0.28358), dict(pipe, re60=0.2836))
    assert not bf.naive_matches(naive, dict(pipe, re60=0.28349))   # 4桁に丸めると 0.2835
    assert not bf.naive_matches(naive, dict(pipe, waves=8196))     # 件数が違えば不一致
    assert not bf.naive_matches(naive, dict(pipe, state_days_valid=298212))
    assert not bf.naive_matches(naive, dict(pipe, re60=None))
    assert bf.naive_matches(dict(naive, re60=None), dict(pipe, re60=None))


def _run_all():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} passed")


if __name__ == "__main__":
    _run_all()
