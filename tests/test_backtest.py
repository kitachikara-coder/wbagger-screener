#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S高検証（backtest.py）の集計（2026-12-26・依頼書「S高検証のベース期待値の修正と回し直し」）。

確かめること:
  - ベース(全日)の期待値が測った値になっている（直す前は足し忘れで 0.0 のまま）
  - S高の5条件の 件数・到達率・期待値は、直す前のコードの出力と同じ
  - 参考の表（翌営業日の始値で買った場合）は、買う値段だけが違う（判定の決まり・見る日・当てはまる行は今の表と同じ）
  - 境界: 最終日がシグナル・翌営業日の始値が無い・k 営業日先が無い・終値だけで判定

ネット不要（作り物の日足と財務を返す JQuants の代わりを使う）。
`python3 -m pytest tests/ -q` でも `python3 tests/test_backtest.py` でも実行可。
"""

import contextlib
import copy
import io
import json
import os
import random
import sys
import tempfile
from unittest import mock

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import backtest as bt            # noqa: E402

ROWS = ["base", "A", "A_po", "A_notaboo", "A_fund", "A_full"]
WINS = ["5", "10", "20"]


# ----------------------------------------------------------------------
# 作り物の日足と財務
# ----------------------------------------------------------------------
def _fy(disc, op, eqar, cfo):
    return {"CurPerType": "FY", "DiscDate": disc, "Sales": 1000, "OP": op, "NP": 100, "Eq": 1000, "EqAR": eqar, "CFO": cfo}


def _world():
    """グロース5銘柄（1つは日足が足りない）とスタンダード1銘柄。S高の後は値動きが大きい。
    始値だけ無い日・売買の無い日（四本値が無い）も混ぜる。高値・安値は毎日 +50%／-50% に触れている（終値だけで判定する）。"""
    rnd = random.Random(20261226)
    good = [_fy("D010", 150, 0.55, 50), _fy("D230", 200, 0.60, 60)]          # 2期目の開示（D230）から増益＝ファンダの条件を満たす
    spec = {"10010": ("グロース", 460, -0.003, good),                                                   # 上げ基調
            "10020": ("グロース", 460, -0.010, good),                                                   # 下げ基調（PO になりにくい）
            "10030": ("グロース", 460, -0.007, [_fy("D010", 90, 0.25, -5), _fy("D250", 80, 0.22, -9)]),   # タブーに当たる
            "10040": ("グロース", 460, -0.007, []),                                                     # 財務が無い
            "10050": ("グロース", 221, -0.007, good),                                                   # 日足が足りない＝数えない
            "20010": ("スタンダード", 460, -0.007, good)}                                               # 対象の市場ではない
    bars = {}
    for code, (_, days, drift, _) in spec.items():
        px, last_up, rows = 500.0, -99, []
        for i in range(days):
            up = i > 60 and rnd.random() < 0.05
            vol = 0.07 if i - last_up <= 12 else 0.02
            o = round(px * (1 + (0.12 if i - last_up == 1 else 0.02) * (2 * rnd.random() - 0.8)), 1)
            c = round(px * (1.17 if up else 1 + drift + vol * (2 * rnd.random() - 1)), 1)
            last_up, px = (i if up else last_up), c
            r = {"Code": code, "Date": f"D{i:03d}", "UL": "1" if up else "0", "AdjO": o, "AdjC": c, "AdjH": max(o, c) * 1.5, "AdjL": min(o, c) * 0.5}
            if i % 41 == 40:
                r.update(AdjO=None)                                            # 始値だけ無い
            if i % 97 == 96:
                r.update(UL="0", AdjO=None, AdjC=None, AdjH=None, AdjL=None)   # 売買の無い日
            rows.append(r)
        bars[code] = rows
    return {"master": [{"Code": c, "MktNm": m} for c, (m, _, _, _) in spec.items()],
            "bars": bars, "fins": {c: f for c, (_, _, _, f) in spec.items()}}


WORLD = _world()


def _run(world, mod=bt):
    """main() を一時フォルダで走らせて JSON を返す（docs/ には書かない・通信しようとしたら落ちる）。"""
    class Stub:
        def __init__(self, key):
            assert key == "dummy"

        def get(self, path, params=None):
            if path == "/equities/master":
                return copy.deepcopy(world["master"])
            return copy.deepcopy(world[{"/equities/bars/daily": "bars", "/fins/summary": "fins"}[path]][params["code"]])
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        try:
            os.chdir(d)
            with mock.patch.object(requests.Session, "request", side_effect=AssertionError("API を呼んだ")), \
                    mock.patch.dict(os.environ, {"JQUANTS_API_KEY": "dummy"}), \
                    mock.patch.object(mod, "JQuants", Stub), contextlib.redirect_stdout(io.StringIO()):
                assert mod.main() == 0
            with open("docs/data/backtest.json", encoding="utf-8") as f:
                return json.load(f)
        finally:
            os.chdir(cwd)


def _values(buckets, rows):
    return {b: [[d["n"], d["reach20_pct"], d["expectancy_pct"]] for d in (buckets[b]["w"][w] for w in WINS)] for b in rows}


def _count(world, buy_open):
    """backtest.py の関数を使わない数え直し（ベースと S高の2行）。"""
    got = {(b, k): [] for b in ("base", "A") for k in (5, 10, 20)}
    for m in world["master"]:
        days = [r for r in world["bars"][m["Code"]] if r["AdjC"] is not None]
        if m["MktNm"] != "グロース" or len(days) < 222:
            continue
        for i in range(200, len(days) - 1):
            for k in (5, 10, 20):
                buy = days[i + 1]["AdjO"] if buy_open else days[i]["AdjC"]
                after = [r["AdjC"] for r in days[i + 1:i + k + 1]]
                if len(after) < k or buy is None:
                    continue
                hit = [x for x in (c / buy - 1 for c in after) if x >= 0.20 or x <= -0.08][:1]
                pnl = (0.20 if hit[0] > 0 else -0.08) if hit else after[-1] / buy - 1
                for b in ["base"] + (["A"] if days[i]["UL"] == "1" else []):
                    got[b, k].append((bool(hit and hit[0] > 0), pnl))
    return {b: [[len(x), round(sum(a for a, _ in x) / len(x) * 100, 1), round(sum(p for _, p in x) / len(x) * 100, 2)]
                for x in (got[b, k] for k in (5, 10, 20))] for b in ("base", "A")}


# ----------------------------------------------------------------------
# 今の表（シグナル日の終値で買う）
# ----------------------------------------------------------------------
# 直す前のコード（ベースの損益を足していなかった版）を、上の作り物で走らせた出力。[件数, +20%到達率, 期待値] × 5・10・20日
BEFORE_SH = {
    "A": [[42, 2.4, -1.19], [41, 12.2, -1.36], [39, 20.5, -0.65]],
    "A_po": [[10, 10.0, 3.52], [10, 30.0, 2.76], [10, 30.0, 2.04]],
    "A_notaboo": [[21, 4.8, 0.36], [20, 20.0, 0.3], [20, 20.0, -0.24]],
    "A_fund": [[19, 5.3, -0.91], [18, 16.7, -1.11], [18, 16.7, -1.82]],
    "A_full": [[4, 25.0, 6.16], [4, 25.0, 0.02], [4, 25.0, -1.0]]}
BEFORE_BASE = [[1004, 5.5, 0.0], [984, 13.4, 0.0], [944, 23.6, 0.0]]


def test_base_expectancy_is_measured():
    """直す前は 0.0 のまま。直した後は、関数を使わずに数え直した値と同じ。件数と到達率は変わらない。"""
    got = _values(_run(WORLD)["buckets"], ["base"])["base"]
    assert [e for _, _, e in BEFORE_BASE] == [0.0, 0.0, 0.0] and all(e != 0 for _, _, e in got)
    assert [g[:2] for g in got] == [b[:2] for b in BEFORE_BASE]
    assert got == _count(WORLD, buy_open=False)["base"]


def test_stop_high_rows_are_the_same_as_before_the_fix():
    got = _values(_run(WORLD)["buckets"], ROWS[1:])
    assert got == BEFORE_SH
    assert got["A"] == _count(WORLD, buy_open=False)["A"]
    assert len({str(v) for v in got.values()}) == 5 and all(n > 0 for v in got.values() for n, _, _ in v), "5条件とも別の値になる作り物で確かめる"


def test_json_keeps_the_existing_keys_and_adds_one():
    j = _run(WORLD)
    assert list(j) == ["generated_at", "period", "codes", "params", "buckets", "buckets_open"]
    assert j["codes"] == 5 and j["params"] == {"target_up": 0.2, "stop_dn": -0.08}
    for key in ("buckets", "buckets_open"):
        assert [(b, x["label"], list(x), list(x["w"])) for b, x in j[key].items()] == [(b, bt.BUCKET_LABEL[b], ["label", "w"], WINS) for b in ROWS]
        assert all(list(d) == ["n", "reach20_pct", "expectancy_pct"] for x in j[key].values() for d in x["w"].values())


# ----------------------------------------------------------------------
# 参考の表（翌営業日の始値で買う）
# ----------------------------------------------------------------------
def test_reference_table_buys_at_the_next_open():
    j = _run(WORLD)
    got, want = _values(j["buckets_open"], ["base", "A"]), _count(WORLD, buy_open=True)
    assert got == want
    assert got["base"] != _values(j["buckets"], ["base"])["base"] and got["A"] != _values(j["buckets"], ["A"])["A"]
    assert got["base"][0][0] < j["buckets"]["base"]["w"]["5"]["n"], "始値が無い日は数えない"


def test_only_the_price_paid_differs_from_the_main_table():
    """翌営業日の始値を「シグナル日の終値」と同じ値にすると、6行とも今の表と1つも違わない
    ＝判定の決まり・見る日・当てはまる行（フィルタ）は同じで、違うのは買う値段だけ。"""
    w = copy.deepcopy(WORLD)
    for rows in w["bars"].values():
        last = None
        for r in rows:
            if r["AdjC"] is not None:
                r["AdjO"], last = last, r["AdjC"]
    j = _run(w)
    assert j["buckets_open"] == j["buckets"] and j["buckets"]["A_full"]["w"]["20"]["n"] > 0


def test_only_closing_prices_decide():
    """高値・安値は使わない（同じ日に +20% と -8% の両方に触れていても、終値で決まる）。"""
    w = copy.deepcopy(WORLD)
    for rows in w["bars"].values():
        for r in rows:
            r["AdjH"] = r["AdjL"] = r["AdjC"]
    a, b = _run(WORLD), _run(w)
    assert a["buckets"] == b["buckets"] and a["buckets_open"] == b["buckets_open"]


def test_forward_outcome_open_boundaries():
    f, n = bt.forward_outcome_open, 12
    flat = [100.0] * n
    opens = [100.0] * n

    def closes(**kw):
        c = list(flat)
        for k, v in kw.items():
            c[int(k[1:])] = v
        return c
    # 買うのは i+1 の始値。シグナル日の始値・終値は結果に関係しない
    assert f([1.0, 1.0, 1.0, 50.0] + opens[4:], closes(d2=999.0, d3=50.0, d4=50.0, d5=55.0), 2, 3) == (False, 55.0 / 50.0 - 1)
    # 買った日（i+1）の終値が1日目・i+k が最後の日（その次の日は見ない）
    assert f(opens, closes(d3=121.0), 2, 1) == (True, bt.TARGET_UP)
    assert f(opens, closes(d7=121.0), 2, 5) == (True, bt.TARGET_UP)
    assert f(opens, closes(d8=121.0), 2, 5) == (False, 0.0)
    # 1日の終値は1つなので +20% と -8% は同じ日に起きない。別の日なら先の日が勝つ
    assert f(opens, closes(d4=91.0, d5=130.0), 2, 5) == (False, bt.STOP_DN)
    assert f(opens, closes(d4=130.0, d5=91.0), 2, 5) == (True, bt.TARGET_UP)
    assert f(opens, closes(d4=119.0, d5=93.0), 2, 3) == (False, 93.0 / 100.0 - 1), "届いていない終値では決めない"
    # 最終日がシグナル・k 営業日先が無い → 数えない。ちょうど最終日までなら数える
    assert f(opens, flat, n - 1, 1) is None and f(opens, flat, n - 1, 5) is None
    assert f(opens, flat, n - 5, 5) is None and f(opens, flat, n - 6, 5) == (False, 0.0)
    # 翌営業日の始値が無い・0 以下 → 数えない
    for bad in (None, 0.0, -1.0):
        assert f(opens[:3] + [bad] + opens[4:], flat, 2, 5) is None
    # シグナル日の始値が無くても、翌営業日の始値があれば数える
    assert f([None] * 3 + opens[3:], flat, 2, 5) == (False, 0.0)


def test_add_open_counts_only_the_given_rows_and_skips_missing_opens():
    stats = {b: {w: {"n": 0, "reach": 0, "exp": 0.0} for w in bt.FWD_WINDOWS} for b in bt.BUCKETS}
    closes = [100.0] * 3 + [130.0] * 9                     # i=2 の翌日に +20% へ
    bt.add_open(stats, ["A", "A_po"], [100.0] * 12, closes, 2)
    bt.add_open(stats, ["A", "A_po"], [100.0] * 3 + [None] * 9, closes, 2)
    hit = {"n": 1, "reach": 1, "exp": bt.TARGET_UP}
    zero = {"n": 0, "reach": 0, "exp": 0.0}
    assert stats["A"] == stats["A_po"] == {5: hit, 10: zero, 20: zero}, "10日・20日先は無い＝5日だけ数える"
    assert all(stats[b] == {5: zero, 10: zero, 20: zero} for b in ("base", "A_notaboo", "A_fund", "A_full"))


def _run_all():
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} passed")


if __name__ == "__main__":
    _run_all()
