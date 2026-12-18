#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""flat_pattern.py（S高後の平行線パターンの判定・唯一の定義）のテスト。ネット不要。

依頼書 Code依頼_S高後の平行線パターンの長期検証_20261218.md の検証条件2・3 の境界と、
速く書いた部分（平行線の長さ・先着の出口の配列版）が素朴な書き方と一致することを確かめる。
`python3 -m pytest tests/ -q` でも `python3 tests/test_flat_pattern.py` でも実行可。
"""

import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import flat_pattern as fp  # noqa: E402


# ---------------------------------------------------------------- 素朴な書き方（参考実装 ana2.py と同じ形）

def naive_flat_span(c, width=fp.FLAT_W, cap=fp.L_CAP):
    n = len(c)
    out = np.zeros(n, int)
    for t in range(n):
        if not c[t] == c[t]:
            continue
        mx = mn = c[t]
        L = 1
        for k in range(t - 1, max(-1, t - cap), -1):
            x = c[k]
            if x != x:
                break
            mx = max(mx, x)
            mn = min(mn, x)
            if mx / mn - 1 > width:
                break
            L += 1
        out[t] = L
    return out


def flat_series(n=300, base=100.0):
    c = np.full(n, base)
    return c.copy(), c.copy(), c.copy()   # h, l, c


def one_wave(n=300, t0=100, top=130.0, after=100.0):
    """t0 に S高（終値・高値 top）、その後は after で横ばい。"""
    h, l, c = flat_series(n)
    c[t0] = h[t0] = l[t0] = top
    c[t0 + 1:] = h[t0 + 1:] = l[t0 + 1:] = after
    ev = np.zeros(n, bool)
    ev[t0] = True
    return h, l, c, ev


# ---------------------------------------------------------------- 波の切り出し

def test_clusters_gap_5_is_same_wave_and_6_is_next():
    ev = np.zeros(40, bool)
    ev[[3, 8, 14]] = True          # 3→8 は5（同じ波）・8→14 は6（次の波）
    assert fp.clusters(ev) == [[3, 8], [14]]


def test_first_wave_needs_60_bars_before_and_no_event_within_60():
    n = 400
    h, l, c = flat_series(n)
    ev = np.zeros(n, bool)
    ev[59] = True                  # 前に59本しかない → 第1波にならない
    assert fp.first_waves(h, l, c, ev) == []
    ev[:] = False
    ev[60] = True                  # ちょうど60本 → 第1波
    assert [w["t0"] for w in fp.first_waves(h, l, c, ev)] == [60]
    ev[:] = False
    ev[[100, 160]] = True          # 160 の前60営業日（100〜159）に 100 がある → 第1波でない
    assert [w["t0"] for w in fp.first_waves(h, l, c, ev)] == [100]
    ev[:] = False
    ev[[100, 161]] = True          # 161 の前60営業日は 101〜160 → 第1波
    ws = fp.first_waves(h, l, c, ev)
    assert [w["t0"] for w in ws] == [100, 161]
    assert ws[0]["t2"] == 161 and ws[0]["end"] == 160


def test_peak_window_ends_at_te_plus_10_or_before_next_wave():
    n = 300
    h, l, c = flat_series(n)
    ev = np.zeros(n, bool)
    ev[[100, 103]] = True          # te=103 → 山の窓は 100〜113
    h[113] = 150.0
    h[114] = 160.0                 # 窓の外
    w = fp.first_waves(h, l, c, ev)[0]
    assert (w["te"], w["tpk"], w["P"]) == (103, 113, 150.0)
    ev[110] = True                 # 103→110 は7＝次の波。窓は 109 で切れる
    h[105] = 120.0
    w = fp.first_waves(h, l, c, ev)[0]
    assert (w["t2"], w["tpk"], w["P"]) == (110, 105, 120.0)


def test_crash_at_exactly_half_and_not_above():
    n = 300
    h, l, c, ev = one_wave(n, t0=100, top=200.0, after=180.0)   # B=100・P=200・半分戻し=150
    c[130] = 150.0
    w = fp.first_waves(h, l, c, ev)[0]
    assert (w["B"], w["P"], w["tcr"]) == (100.0, 200.0, 130)
    c[130] = 150.01
    assert fp.first_waves(h, l, c, ev)[0]["tcr"] is None


def test_crash_stays_once_reached_even_if_price_recovers():
    h, l, c, ev = one_wave(300, t0=100, top=200.0, after=140.0)
    c[120:] = 199.0                # 戻しても急落済みのまま（参考実装の癖3・定義どおり）
    a = fp.analyze(h, l, c, ev, flat_n=1)
    assert a["waves"][0]["tcr"] == 101
    assert a["crashed"][150] and a["state"][150]


# ---------------------------------------------------------------- 平行線の長さ

def test_flat_span_15pct_boundary():
    assert list(fp.flat_span([100.0, 115.0])) == [1, 2]       # 115/100−1 ≤ 15%
    assert list(fp.flat_span([100.0, 115.01])) == [1, 1]


def test_flat_span_missing_day_is_filled_by_previous_close():
    c = np.array([100, 101, np.nan, 102, 103], float)
    assert list(fp.flat_span(fp.ffill(c))) == [1, 2, 3, 4, 5]
    assert list(fp.flat_span(c)) == [1, 2, 0, 1, 2]            # ffill しないと欠損で切れる
    assert list(fp.flat_span([np.nan, np.nan, 100.0])) == [0, 0, 1]


def test_flat_span_cap():
    assert fp.flat_span(np.full(300, 100.0))[-1] == fp.L_CAP


def test_flat_span_equals_naive_on_random_series():
    rng = np.random.default_rng(57)
    for _ in range(40):
        n = int(rng.integers(1, 400))
        c = 100 * np.exp(np.cumsum(rng.normal(0, rng.choice([0.01, 0.03, 0.08]), n)))
        c[: int(rng.integers(0, 5))] = np.nan          # 先頭の欠損
        cf = fp.ffill(c)
        for w in (0.10, 0.15, 0.20):
            for cap in (260, 30):
                assert np.array_equal(fp.flat_span(cf, w, cap), naive_flat_span(cf, w, cap))


# ---------------------------------------------------------------- 状態

def test_state_age_10_and_120_boundaries():
    h, l, c, ev = one_wave(400, t0=100)                       # te=100
    a = fp.analyze(h, l, c, ev, flat_n=1)
    post = a["post"]
    assert not post[109] and post[110] and post[220] and not post[221]
    assert a["state"][110] and a["state"][220] and not a["state"][221]


def test_state_needs_L_at_least_15():
    h, l, c, ev = one_wave(400, t0=100)                       # 101 から横ばい → L(t)=t−100
    a = fp.analyze(h, l, c, ev)
    assert a["L"][114] == 14 and not a["state"][114]
    assert a["L"][115] == 15 and a["state"][115]


def test_state_ends_at_the_next_wave():
    h, l, c, ev = one_wave(400, t0=100)
    ev[150] = True                                            # 再S高（100→150 は50＝次の波）
    a = fp.analyze(h, l, c, ev)
    w = a["waves"][0]
    assert (w["t2"], w["end"]) == (150, 149)
    assert a["state"][149] and not a["state"][150] and not a["post"][150]
    assert a["wave"][149] == 0 and a["wave"][150] == -1


def test_state_needs_crash_by_that_day():
    h, l, c, ev = one_wave(400, t0=100, top=200.0, after=160.0)   # 半分（150）まで戻していない
    c[200:] = 140.0                                                # 200 に急落
    a = fp.analyze(h, l, c, ev, flat_n=1)
    assert a["waves"][0]["tcr"] == 200
    assert a["post"][199] and not a["crashed"][199] and not a["state"][199]
    assert a["crashed"][200] and a["state"][200]


def test_no_lookahead_state_is_the_same_when_later_bars_are_removed():
    rng = np.random.default_rng(7)
    checked = 0
    for _ in range(30):
        n = 500
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
        h = c * (1 + rng.uniform(0, 0.05, n))
        l = c * (1 - rng.uniform(0, 0.05, n))
        ev = rng.uniform(size=n) < 0.02
        full = fp.analyze(h, l, c, ev)
        for t in rng.integers(60, n, 20):
            cut = fp.analyze(h[:t + 1], l[:t + 1], c[:t + 1], ev[:t + 1])
            for k in ("state", "post", "crashed", "L"):
                assert full[k][t] == cut[k][t], (k, t)
            checked += 1
    assert checked == 600


# ---------------------------------------------------------------- 急騰日

def test_surge_day_10pct_boundary_and_stop_high():
    sh = np.array([False, False, False, True])
    s = fp.surge_days([100.0, 110.0, 120.99, 121.0], sh)       # +10%ちょうど・+9.99%・S高
    assert list(s) == [False, True, False, True]
    assert list(fp.surge_days([np.nan, 100.0, np.nan, 200.0], np.zeros(4, bool))) == [False] * 4


def test_surge_uses_adjusted_close_so_a_split_day_is_not_a_surge():
    raw = np.array([1000.0, 1010.0, 505.0, 560.0])   # 2日目に 1:2 分割（生値は半分）
    adj = np.array([500.0, 505.0, 505.0, 560.0])     # 調整済み
    assert list(fp.surge_days(adj, np.zeros(4, bool))) == [False, False, False, True]
    assert fp.surge_days(raw, np.zeros(4, bool))[3]  # 生値どうしでも 505→560 は +10.9%


# ---------------------------------------------------------------- 先着の出口

def _bars(n=30, p=100.0):
    return [np.full(n, p) for _ in range(4)]   # o, h, l, c


def test_bracket_same_day_both_is_stop_loss():
    o, h, l, c = _bars()
    h[1], l[1] = 125.0, 90.0
    assert fp.bracket(o, h, l, c, 0) == ("SL", fp.SL - fp.COST)


def test_bracket_gap_at_open_from_day_2_uses_the_open():
    o, h, l, c = _bars()
    o[3] = h[3] = l[3] = c[3] = 85.0                 # 3日目の寄付で -8% を下に飛び越え
    k, v = fp.bracket(o, h, l, c, 0)
    assert k == "SL" and abs(v - (0.85 - 1 - fp.COST)) < 1e-12
    o, h, l, c = _bars()
    o[2] = h[2] = l[2] = c[2] = 130.0                # 上に飛び越え
    k, v = fp.bracket(o, h, l, c, 0)
    assert k == "TP" and abs(v - (0.30 - fp.COST)) < 1e-12


def test_bracket_entry_day_gap_does_not_count_as_a_gap():
    o, h, l, c = _bars()
    h[1] = 125.0                                     # 買った日（始値 100）に +20% に届く
    assert fp.bracket(o, h, l, c, 0) == ("TP", fp.TP - fp.COST)


def test_bracket_time_out_and_incomplete_window():
    o, h, l, c = _bars(30)
    c[20] = 103.0                                    # 買う日 1 から20営業日目＝20
    k, v = fp.bracket(o, h, l, c, 0)
    assert k == "TO" and abs(v - (0.03 - fp.COST)) < 1e-12
    assert fp.bracket(o, h, l, c, 9) is not None     # 10〜29 の20本
    assert fp.bracket(o, h, l, c, 10) is None        # 20本に足りない
    o[1] = np.nan
    assert fp.bracket(o, h, l, c, 0) is None         # 始値が無い


def test_bracket_all_equals_bracket():
    rng = np.random.default_rng(20)
    for _ in range(25):
        n = int(rng.integers(1, 120))
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.05, n)))
        o = c * np.exp(rng.normal(0, 0.03, n))
        h = np.maximum(o, c) * (1 + rng.uniform(0, 0.08, n))
        l = np.minimum(o, c) * (1 - rng.uniform(0, 0.08, n))
        miss = rng.uniform(size=n) < 0.05
        for a in (o, h, l, c):
            a[miss] = np.nan
        kind, pnl = fp.bracket_all(o, h, l, c)
        names = {fp.KIND_TP: "TP", fp.KIND_SL: "SL", fp.KIND_TO: "TO"}
        for i in range(n):
            r = fp.bracket(o, h, l, c, i)
            if r is None:
                assert kind[i] == fp.KIND_NONE and np.isnan(pnl[i])
            else:
                assert names[int(kind[i])] == r[0], (i, kind[i], r)
                assert (np.isnan(pnl[i]) and np.isnan(r[1])) or abs(pnl[i] - r[1]) < 1e-12


# ---------------------------------------------------------------- 前後の事象・空の入力

def test_next_and_prev_event_distance():
    ev = np.array([False, True, False, False, True, False])
    assert list(fp.next_event_in(ev)) == [1, 3, 2, 1, 10 ** 6, 10 ** 6]
    assert list(fp.prev_event_ago(ev)) == [10 ** 6, 10 ** 6, 1, 2, 3, 1]


def test_empty_input():
    e = np.array([], float)
    assert fp.ffill(e).size == 0
    assert fp.surge_days(e, np.array([], bool)).size == 0
    assert fp.clusters(np.array([], bool)) == []
    assert fp.flat_span(e).size == 0
    a = fp.analyze(e, e, e, np.array([], bool))
    assert a["waves"] == [] and a["state"].size == 0
    k, v = fp.bracket_all(e, e, e, e)
    assert k.size == 0 and v.size == 0
    assert fp.next_event_in(np.array([], bool)).size == 0


def test_definitions_are_the_frozen_values():
    assert (fp.GAP, fp.QUIET, fp.PEAK_EXT, fp.RETR, fp.FLAT_W, fp.FLAT_N, fp.AGE_LO, fp.AGE_HI,
            fp.SURGE_UP) == (5, 60, 10, 0.5, 0.15, 15, 10, 120, 0.10)
    assert (fp.TP, fp.SL, fp.HOLD, fp.COST) == (0.20, -0.08, 20, 0.0025)
    assert [s for s in fp.SENS] == [("flat_w", 0.10), ("flat_w", 0.20), ("flat_n", 10), ("flat_n", 20),
                                    ("retr", 1 / 3), ("retr", 2 / 3)]


def test_flat_modules_do_not_import_screener():
    for name in ("flat_pattern.py", "backtest_flat.py"):
        path = os.path.join(ROOT, name)
        with open(path, encoding="utf-8") as f:
            src = f.read()
        assert "import screener" not in src and "from screener" not in src, name


def _run_all():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} passed")


if __name__ == "__main__":
    _run_all()
