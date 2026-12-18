# -*- coding: utf-8 -*-
"""
flat_monitor.py : S高の前後の「平行線」を画面に出すための計算（表示のみ・2026-12-18）

依頼書 docs/handover/Code依頼_平行線の表示と監視ページ_20261218.md の A-1（カードの「今回のS高の前」）。
判定そのものは flat_pattern.py の関数だけを使う（定義を2か所に書かない）。
ここは配列を受けて辞書を返すだけ。API も HTML も知らない（取得と画面は screener.py）。

- 平行線・波・山・急落の定義は design/flat_pattern_20261217/DEFS.md（2026-12-17 固定）のまま。閾値はここに書かない
- 抽出条件・既定の並び・配点には使わない（表示のみ）
"""

import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import flat_pattern as fp

def _num(v) -> float:
    if v is None or v == "":
        return float("nan")
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return float("nan")


def _f(x) -> np.ndarray:
    return np.array([_num(v) for v in x], dtype=float)


def _r(x: Any, nd: int = 1) -> Optional[float]:
    """JSON に出す数。nan・inf は None（画面は「—」）。"""
    if x is None:
        return None
    x = float(x)
    if not math.isfinite(x):
        return None
    return round(x, nd)


# ----------------------------------------------------------------------
# A-1. カードの ⑤「今回のS高の前」（銘柄ごとの約2年の日足から・追加API 0）
# ----------------------------------------------------------------------
def before_wave(dates: Sequence[str], highs, lows, closes, uls, sh_date: Optional[str]) -> Dict[str, Any]:
    """今回の S高の波の前を事実だけで返す。日足は古い順・調整済み・**取引の無い日も含めた営業日の並び**。

    今回の波 = 一覧の S高日（窓の中で最も新しい S高日）を含む S高の波（S高日どうしの間隔が5営業日以内）。
    - t0 / nsh   今回の波の最初の S高日・波の中の S高日の数（基準日まで）
    - quiet_pct  波の開始日の前60営業日の 最高値÷最安値−1（%）。60営業日ぶんが無ければ None
    - flat       波の開始日の前日から遡った平行線の長さ L（営業日）。flat_open は取得した日足の最初（か上限）まで届いた
    - prev       今回より前で最も新しい S高の波: te（最後の S高日）・gap（te から今回の波の始まりまでの営業日数＝DEFS の「間隔」）・
                 half（その波の山から、今回の波の前日までに上げ幅の半分以上を戻したか。分からなければ None）。無ければ None
    計算できない項目は None（画面は「—」・0 と書かない）。
    """
    n = len(dates)
    out: Dict[str, Any] = {"t0": None, "nsh": None, "quiet_pct": None, "flat": None, "flat_open": False,
                           "prev": None, "bars": n}
    if not sh_date or n == 0 or sh_date not in dates:
        return out
    s = len(dates) - 1 - list(dates)[::-1].index(sh_date)
    ev = np.array([str(u) in ("1", "True") or u is True for u in uls], dtype=bool)
    if len(ev) != n or not ev[s]:
        return out
    h, lo, c = _f(highs), _f(lows), _f(closes)
    cf = fp.ffill(c)
    cl = fp.clusters(ev)
    j = next(k for k, cc in enumerate(cl) if cc[0] <= s <= cc[-1])
    cc = cl[j]
    t0 = cc[0]
    out["t0"] = dates[t0]
    out["nsh"] = int(sum(1 for i in cc if i <= s))
    if t0 >= fp.QUIET:
        qh, ql = h[t0 - fp.QUIET:t0], lo[t0 - fp.QUIET:t0]
        if np.isfinite(qh).any() and np.isfinite(ql).any():
            out["quiet_pct"] = _r((np.nanmax(qh) / np.nanmin(ql) - 1) * 100, 1)
    if t0 >= 1 and math.isfinite(cf[t0 - 1]):
        L = int(fp.flat_span(cf[:t0])[-1])
        out["flat"] = L
        out["flat_open"] = bool(L >= t0 or L >= fp.L_CAP)
    if j > 0:
        pc = cl[j - 1]
        w = fp.wave_shape(h, lo, cf, pc, t0)
        half = None
        if w is not None and math.isfinite(w["B"]):
            half = w["tcr"] is not None
        out["prev"] = {"te": dates[pc[-1]], "gap": int(t0 - pc[-1]), "half": half}
    return out


# ----------------------------------------------------------------------
# 長期検証の数字（docs/data/backtest_flat.json）から、画面に出す文を作る（固定で書かない）
# ----------------------------------------------------------------------
T_SIG = 2.0      # |t| < 2 は「差が無かった（誤差の範囲）」と書く（backtest_flat.html の先頭と同じ決まり）


def _pt(x: float) -> str:
    return f"{x * 100:+.2f}"


def _per(period: Sequence[str]) -> str:
    return f"{period[0][:7]}〜{period[1][:7]}"


def _yen(oku: float) -> str:
    """億円の値を読みやすく（0.1 → 1,000万円・1 → 1億円）。"""
    return f"{oku * 10000:,.0f}万円" if oku < 1 else f"{oku:g}億円"


def _upper(label: str) -> Optional[float]:
    """層のラベル（「0.1億未満」「0.1〜0.3億」「1億以上」）の上の端（億円）。上が無ければ None。"""
    if "以上" in label:
        return None
    xs = re.findall(r"[\d.]+", label)
    return float(xs[-1]) if xs else None


def _diff_text(diff: float, t: float, other: str = "") -> str:
    """差の述語。|t| < 2 は「差が無かった（+0.09・誤差の範囲）」、それ以外は「+0.30ポイント良かった」の形。
    other を渡すと「全銘柄より／全銘柄と」のように比べる相手を前に付ける。"""
    if abs(t) < T_SIG:
        return f"{other}と差が無かった（{_pt(diff)}・誤差の範囲）" if other else f"差が無かった（{_pt(diff)}・誤差の範囲）"
    word = "良かった" if diff > 0 else "悪かった"
    return f"{other}より {_pt(diff)}ポイント{word}" if other else f"{_pt(diff)}ポイント{word}"


def evidence(path: str) -> Dict[str, Any]:
    """長期検証の集計を読み、画面の文と数字にする。読めなければ ok=False（文は「読めなかった」に倒す）。"""
    try:
        with open(path, encoding="utf-8") as f:
            j = json.load(f)
        v = j["sh"]["valid"]
        per = _per(v["period"])
        b = v["diffs"]["B0"]["brr"]
        liq = v["liq"]
        layers = v["layers"]
        Ls = v["L"]
        quiet = {x["label"]: x for x in layers["静かさ"]}
        qs, qr = quiet["静か"]["re60"], quiet["荒い"]["re60"]
    except Exception as e:                                # 読めない・形が違う
        return {"ok": False, "reason": f"{type(e).__name__}: {e}"}
    main = _diff_text(b["diff"], b["t"], "全銘柄")
    # 差が出た層: 売買代金の小さい側から続けて「差 > 0 かつ t ≥ 2」の層
    hit = []
    for x in layers.get("代金", []):
        if x.get("diff", 0) > 0 and x.get("diff_t", 0) >= T_SIG:
            hit.append(x)
        else:
            break
    cut = _upper(hit[-1]["label"]) if hit else None
    liq_txt = _diff_text(liq["diff"], liq["t"])
    if cut is not None:
        s2 = (f"長期の検証（{per}）では、この状態で買った損益は{main}。"
              f"ただし差が出たのは1日の売買代金が{_yen(cut)}未満の銘柄で、1億円以上では{liq_txt}。")
    else:
        s2 = (f"長期の検証（{per}）では、この状態で買った損益は{main}。"
              f"1日の売買代金が1億円以上の銘柄では{liq_txt}。")
    first, last = Ls[0], Ls[-1]
    s20 = [x["s20"] for x in Ls]
    lab_last = f"{last['lo']}日以上" if last["hi"] >= 400 else f"{last['lo']}〜{last['hi']}日目"
    rng = f"{first['lo']}〜{first['hi']}日目 {first['s20'] * 100:.1f}% → {lab_last} {last['s20'] * 100:.1f}%"
    if all(x > y for x, y in zip(s20, s20[1:])):
        s3 = f"平行線が長いほど、その後20営業日に再S高する率は下がる（{rng}）。"
    else:
        s3 = f"平行線の長さごとの、その後20営業日に再S高した率（{rng}）。"
    note = (f"再S高の率は、前60営業日が静かな銘柄の方が{'低かった' if qs < qr else '高かった'}"
            f"（{per}・60営業日以内 静か {qs * 100:.1f}% 対 荒い {qr * 100:.1f}%）。表示のみ")
    return {"ok": True, "period": per, "diff": b["diff"], "t": b["t"], "liq_diff": liq["diff"], "liq_t": liq["t"],
            "cut_oku": cut, "s20_first": first["s20"], "s20_last": last["s20"], "quiet_re60": qs, "rough_re60": qr,
            "s2": s2, "s3": s3, "before_note": note}
