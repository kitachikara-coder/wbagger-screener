# -*- coding: utf-8 -*-
"""
flat_pattern.py : 「S高 → 急騰 → 急落 → 平行線 → 再S高」の判定の唯一の定義（純粋な関数だけ）

定義の正は design/flat_pattern_20261217/DEFS.md（2026-12-17 に結果を見る前に固定）。
閾値（15%・15営業日・半分戻し・前60営業日・間隔5営業日・10〜120営業日・+10%）はここの定数だけ。
API も HTML も知らない。配列（1銘柄の日足を古い順に並べたもの・調整済み）を受けて配列を返す。
検証（backtest_flat.py）と表示（対の依頼書の監視ページ・カード）が同じ関数を使う＝定義を2か所に書かない。

用語（DEFS.md）
  事象の日      S高日（高値が制限値段に届いた日＝J-Quants の UL）または急騰日（終値の前日比 +10% 以上 か S高日）
  波            事象の日どうしの間隔が GAP（5）営業日以内なら同じ波
  第1波         波の始まり t0 の前 QUIET（60）営業日に事象の日が無い（60営業日ぶんの日足がある）
  基準 B        t0 の前日の終値
  山 P          t0 〜（波の最後の事象の日 te ＋10営業日）の高値の最大。次の波が先に来たらその前日で切る
  急落          山の日より後に、終値が B＋RETR×(P−B) 以下（上げ幅の半分以上を戻した）。一度成立したら戻らない
  平行線の長さ  L(t)＝t から遡って、終値の 最大÷最小−1 ≤ FLAT_W（15%）に収まり続けた営業日数（t を含む）
  第2波         第1波の後の次の波（間隔＝その始まり − 第1波の te）
  状態          te から 10〜120営業日・急落済み・L(t) ≥ FLAT_N（15）・次の波はまだ
  成績          翌営業日の始値で買い。+20%／-8% の先着（20営業日・同日は損切り・2日目以降に寄付で超えたら寄値・往復0.25%）

参考実装（design/flat_pattern_20261217/ana2.py）と同じ規則。違うのは書き方だけ
（平行線の長さは左端を動かす O(n)、先着の出口は配列でまとめて）。テストで素朴な書き方と一致を確かめる。
"""

from collections import deque
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

# ---- 定義（DEFS.md）。変えない。感度は SENS の ±1段だけ
GAP = 5            # 波: 事象の日どうしの間隔が5営業日以内なら同じ波
QUIET = 60         # 第1波: 前60営業日に事象の日が無い
PEAK_EXT = 10      # 山の探索: 波の最後の事象の日 +10営業日まで
RETR = 0.5         # 急落: 上げ幅の半分以上を戻した
FLAT_W = 0.15      # 平行線: 最大÷最小−1 ≤ 15%
FLAT_N = 15        # 状態: L(t) ≥ 15営業日
AGE_LO, AGE_HI = 10, 120   # 状態: 波の最後の事象の日から 10〜120営業日
SURGE_UP = 0.10    # 急騰日: 終値の前日比 +10% 以上
L_CAP = 260        # 平行線の長さを数える上限（参考実装と同じ・約1年）

# ---- 成績（backtest.py と同じ出口）
TP, SL, HOLD, COST = 0.20, -0.08, 20, 0.0025

# ---- 感度（DEFS.md の ±1段だけ・最後に1回）
SENS = (("flat_w", 0.10), ("flat_w", 0.20), ("flat_n", 10), ("flat_n", 20),
        ("retr", 1.0 / 3.0), ("retr", 2.0 / 3.0))


def _f(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def ffill(x) -> np.ndarray:
    """前の値で埋める（先頭の欠損は欠損のまま）。取引の無い日の終値に使う。"""
    a = _f(x).copy()
    if a.size == 0:
        return a
    ok = ~np.isnan(a)
    idx = np.where(ok, np.arange(a.size), 0)
    np.maximum.accumulate(idx, out=idx)
    out = a[idx]
    out[np.cumsum(ok) == 0] = np.nan
    return out


def surge_days(adj_close, stop_high, up: float = SURGE_UP) -> np.ndarray:
    """急騰日: 終値（調整済み）の前日比 +10% 以上、または S高日。前日の終値が無い日は比を作らない。"""
    c = _f(adj_close)
    sh = np.asarray(stop_high, dtype=bool)
    if c.size == 0:
        return np.zeros(0, dtype=bool)
    prev = np.r_[np.nan, c[:-1]]
    with np.errstate(invalid="ignore", divide="ignore"):
        r = c / prev - 1
        big = r >= up
    return sh | (big & ~np.isnan(r))


def clusters(events, gap: int = GAP) -> List[List[int]]:
    """事象の日を波に分ける。直前の事象の日から gap 営業日以内なら同じ波。"""
    out: List[List[int]] = []
    for i in np.flatnonzero(np.asarray(events, dtype=bool)):
        i = int(i)
        if out and i - out[-1][-1] <= gap:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def flat_span(close, width: float = FLAT_W, cap: int = L_CAP) -> np.ndarray:
    """L(t): t から遡って、終値の 最大÷最小−1 ≤ width に収まり続けた営業日数（t を含む・上限 cap）。
    欠損の日で数えるのをやめる（終値は ffill してから渡す＝欠損は先頭だけ）。t が欠損なら 0。"""
    c = _f(close)
    n = c.size
    out = np.zeros(n, dtype=int)
    mx: deque = deque()
    mn: deque = deque()
    s = 0
    for t in range(n):
        x = c[t]
        if x != x:
            mx.clear()
            mn.clear()
            s = t + 1
            continue
        while mx and c[mx[-1]] <= x:
            mx.pop()
        mx.append(t)
        while mn and c[mn[-1]] >= x:
            mn.pop()
        mn.append(t)
        s = max(s, t - cap + 1)
        while True:
            while mx[0] < s:
                mx.popleft()
            while mn[0] < s:
                mn.popleft()
            if c[mx[0]] / c[mn[0]] - 1 > width:
                s += 1
            else:
                break
        out[t] = t - s + 1
    return out


def wave_shape(high, low, close_ff, cc: Sequence[int], t2: Optional[int], retr: float = RETR,
               quiet: int = QUIET, ext: int = PEAK_EXT) -> Optional[Dict[str, Any]]:
    """1つの波の形（第1波かどうかは問わない）。cc はその波の事象の日の添字（古い順）・t2 は次の波の始まり（無ければ None）。
    first_waves() の1件と同じ辞書（t0・te・nsh・t2・end・tpk・P・B・tcr・quiet・surge）。
    基準 B（t0 の前日の終値）が無い（t0 が 0）か、山を探す範囲に高値が1つも無ければ None。
    quiet は前 quiet 本ぶんの日足があるときだけ（足りなければ nan）。
    第1波の判定（first_waves）と、カードの「前回の波からの形」（表示）が同じ関数を使う。"""
    h, l, cf = _f(high), _f(low), _f(close_ff)
    n = cf.size
    t0, te = int(cc[0]), int(cc[-1])
    if t0 < 1 or te >= n:
        return None
    pe = min(n - 1, te + ext)
    if t2 is not None:
        pe = min(pe, t2 - 1)
    seg = h[t0:pe + 1]
    B = cf[t0 - 1]
    if not np.isfinite(seg).any():      # 事象の日には高値があるので起きない（念のため）
        return None
    tpk = t0 + int(np.nanargmax(seg))
    P = float(h[tpk])
    end = (t2 - 1) if t2 is not None else n - 1
    thr = B + retr * (P - B)
    with np.errstate(invalid="ignore"):
        after = np.flatnonzero(cf[tpk + 1:end + 1] <= thr)
    tcr: Optional[int] = (tpk + 1 + int(after[0])) if after.size else None
    quiet_v = float("nan")
    if t0 >= quiet:
        qh, ql = h[t0 - quiet:t0], l[t0 - quiet:t0]
        if np.isfinite(qh).any() and np.isfinite(ql).any():
            quiet_v = float(np.nanmax(qh) / np.nanmin(ql) - 1)
    return dict(t0=t0, te=te, nsh=len(cc), t2=t2, end=end, tpk=tpk, P=P, B=float(B),
                tcr=tcr, quiet=quiet_v, surge=P / float(B) - 1)


def first_waves(high, low, close_ff, events, retr: float = RETR, quiet: int = QUIET,
                gap: int = GAP, ext: int = PEAK_EXT) -> List[Dict[str, Any]]:
    """第1波の一覧。各要素は添字（その銘柄の日足の何本目か）で返す（中身は wave_shape()）。
    t0 始まり・te 最後の事象の日・nsh 事象の日数・t2 次の波の始まり（無ければ None）・end 次の波の前日（無ければ最後の日）
    tpk 山の日・P 山・B 基準・tcr 急落した日（無ければ None）・quiet 前60営業日の 最高値÷最安値−1・surge P÷B−1"""
    cl = clusters(events, gap)
    out: List[Dict[str, Any]] = []
    for j, cc in enumerate(cl):
        t0 = cc[0]
        if t0 < quiet:
            continue
        if j > 0 and t0 - cl[j - 1][-1] <= quiet:
            continue
        t2: Optional[int] = cl[j + 1][0] if j + 1 < len(cl) else None
        w = wave_shape(high, low, close_ff, cc, t2, retr=retr, quiet=quiet, ext=ext)
        if w is not None:
            out.append(w)
    return out


def state_arrays(n: int, waves: Sequence[Dict[str, Any]], L, flat_n: int = FLAT_N,
                 age_lo: int = AGE_LO, age_hi: int = AGE_HI) -> Dict[str, np.ndarray]:
    """日ごとの印。post＝第1波の te から age_lo〜age_hi 営業日（次の波の前まで）・crashed＝その日までに急落済み・
    state＝post かつ crashed かつ L(t) ≥ flat_n・wave＝どの第1波の後か（-1 は無し）。
    crashed は「その日までに」で決める（その波が最後まで急落しなかったか、という先の情報で分けない）。"""
    L = np.asarray(L)
    post = np.zeros(n, dtype=bool)
    crashed = np.zeros(n, dtype=bool)
    state = np.zeros(n, dtype=bool)
    wave = np.full(n, -1, dtype=int)
    for k, w in enumerate(waves):
        te, end, tcr = w["te"], w["end"], w["tcr"]
        for t in range(te + age_lo, min(end, te + age_hi) + 1):
            post[t] = True
            wave[t] = k
            if tcr is not None and t >= tcr:
                crashed[t] = True
                if L[t] >= flat_n:
                    state[t] = True
    return dict(post=post, crashed=crashed, state=state, wave=wave)


def analyze(high, low, close, events, flat_w: float = FLAT_W, flat_n: int = FLAT_N,
            retr: float = RETR) -> Dict[str, Any]:
    """1銘柄ぶん。close は調整済みの終値（欠損あり可・中で ffill）。events は事象の日の真偽。"""
    cf = ffill(close)
    L = flat_span(cf, flat_w)
    waves = first_waves(high, low, cf, events, retr=retr)
    st = state_arrays(cf.size, waves, L, flat_n=flat_n)
    return dict(close_ff=cf, L=L, waves=waves, **st)


def next_event_in(events) -> np.ndarray:
    """その日より後の最初の事象の日までの営業日数（無ければ 10**6）。「その後 N営業日に事象があるか」は ≤ N。"""
    ev = np.asarray(events, dtype=bool)
    n = ev.size
    idx = np.flatnonzero(ev)
    t = np.arange(n)
    j = np.searchsorted(idx, t, side="right")          # t より後の最初の事象
    out = np.full(n, 10 ** 6, dtype=np.int64)
    has = j < idx.size
    out[has] = idx[j[has]] - t[has]
    return out


def prev_event_ago(events) -> np.ndarray:
    """その日より前の最後の事象の日から何営業日たったか（無ければ 10**6）。"""
    ev = np.asarray(events, dtype=bool)
    n = ev.size
    idx = np.flatnonzero(ev)
    t = np.arange(n)
    j = np.searchsorted(idx, t, side="left") - 1       # t より前の最後の事象
    out = np.full(n, 10 ** 6, dtype=np.int64)
    has = j >= 0
    out[has] = t[has] - idx[j[has]]
    return out


def bracket(o, h, l, c, i: int, tp: float = TP, sl: float = SL, hold: int = HOLD, cost: float = COST):
    """i をシグナル日として翌営業日の始値で買う。(種類, 損益) か None（始値が無い・20営業日ぶんの日足が無い）。
    同じ日に両方なら損切り。2日目以降に寄付で超えたら寄値。高値の無い日（取引なし）は飛ばす。
    時間切れは20営業日目の終値（無ければ損益は欠損）。往復 cost を引く。"""
    e = i + 1
    if e >= len(o) or not o[e] == o[e]:
        return None
    if e + hold - 1 >= len(o):
        return None
    p = o[e]
    up, dn = p * (1 + tp), p * (1 + sl)
    for k in range(e, e + hold):
        if not h[k] == h[k]:
            continue
        if k > e and o[k] <= dn:
            return ("SL", o[k] / p - 1 - cost)
        if k > e and o[k] >= up:
            return ("TP", o[k] / p - 1 - cost)
        if l[k] <= dn:
            return ("SL", sl - cost)
        if h[k] >= up:
            return ("TP", tp - cost)
    k = e + hold - 1
    cc = c[k] if c[k] == c[k] else np.nan
    return ("TO", cc / p - 1 - cost)


KIND_NONE, KIND_TP, KIND_SL, KIND_TO = 0, 1, 2, 3


def bracket_all(o, h, l, c, tp: float = TP, sl: float = SL, hold: int = HOLD, cost: float = COST):
    """bracket() を全部の日について配列でまとめて（同じ規則）。(種類の配列 0無し/1TP/2SL/3TO, 損益の配列)。"""
    o, h, l, c = _f(o), _f(h), _f(l), _f(c)
    n = o.size
    kind = np.zeros(n, dtype=np.int8)
    pnl = np.full(n, np.nan)
    m = n - hold          # シグナル日 i は 0..m-1（e+hold-1 ≤ n-1 ⇔ i ≤ n-hold-1）
    if m <= 0:
        return kind, pnl
    idx = np.arange(m)[:, None] + 1 + np.arange(hold)[None, :]     # (m, hold) の日の添字
    p = o[1:m + 1]
    with np.errstate(invalid="ignore"):
        up = (p * (1 + tp))[:, None]
        dn = (p * (1 + sl))[:, None]
        O, H, Lw = o[idx], h[idx], l[idx]
        live = ~np.isnan(H)
        later = np.zeros((m, hold), dtype=bool)
        later[:, 1:] = True
        g_sl = live & later & (O <= dn)
        g_tp = live & later & (O >= up)
        l_sl = live & (Lw <= dn)
        h_tp = live & (H >= up)
    hit = g_sl | g_tp | l_sl | h_tp
    anyhit = hit.any(axis=1)
    first = np.argmax(hit, axis=1)
    rows = np.arange(m)
    with np.errstate(invalid="ignore", divide="ignore"):
        fo = O[rows, first]
        v = np.where(g_sl[rows, first], fo / p - 1 - cost,
            np.where(g_tp[rows, first], fo / p - 1 - cost,
            np.where(l_sl[rows, first], sl - cost, tp - cost)))
        k_ = np.where(g_sl[rows, first] | (~g_tp[rows, first] & l_sl[rows, first]), KIND_SL, KIND_TP)
        to = c[idx[:, -1]] / p - 1 - cost
    ok = ~np.isnan(p)
    res_k = np.where(anyhit, k_, KIND_TO).astype(np.int8)
    res_v = np.where(anyhit, v, to)
    kind[:m] = np.where(ok, res_k, KIND_NONE)
    pnl[:m] = np.where(ok, res_v, np.nan)
    return kind, pnl
