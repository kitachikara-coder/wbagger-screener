# -*- coding: utf-8 -*-
"""
flat_monitor.py : S高の前後の「平行線」を画面に出すための計算（表示のみ・2026-12-18）

依頼書 docs/handover/Code依頼_平行線の表示と監視ページ_20261218.md の A-1（カードの「今回のS高の前」）と
A-2（監視ページ docs/flat.html の一覧）。判定そのものは flat_pattern.py の関数だけを使う（定義を2か所に書かない）。
ここは配列を受けて辞書を返すだけ。API も HTML も知らない（取得と画面は screener.py）。

- 平行線・波・山・急落の定義は design/flat_pattern_20261217/DEFS.md（2026-12-17 固定）のまま。閾値はここに書かない
- 抽出条件・既定の並び・配点には使わない（表示のみ）。既定の並びは 20日平均売買代金の高い順（成績に由来しない順）
- 監視ページの日足は「日付指定の一括取得」の WINDOW 営業日ぶん。銘柄ごとの追加取得はしない
- 調整は AdjFactor（権利落ち日より前のバーに、その日より後の係数の積を掛ける＝backtest_flat.prepare と同じ向き）
"""

import json
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

import flat_pattern as fp

# 監視ページの窓（営業日）。状態は「波の最後の日から 120営業日まで」で、第1波かの判定に前 60営業日が要る。
# 120＋60＋波の長さ 29 まで＋基準日 1 = 210（波の長さ 30 以上は窓に収まらず判定できない＝上部のカードに件数）。
# 本人承認 2026-12-18（毎日 約+191リクエスト）
WINDOW = 210
CAL_SPAN_DAYS = 340          # 営業日カレンダーを問い合わせる暦日（210営業日 ≈ 300暦日＋祝日の余裕）
FIELDS = ("O", "H", "L", "C", "UL", "Vo", "AdjFactor")
SPARK_BEFORE = 5             # 一覧のミニチャートの始点＝波の始まりの何本前から（index の SPARK_BEFORE と同じ）
KIND_SH, KIND_UP = "S高", "急騰"
COMMON_PRODCAT = "011"       # 内国株（backtest_flat の STOCK_PRODCAT と同じ）。普通株はさらにコードの5桁目が 0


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


def common_stock(code: str, prodcat: Optional[str] = None) -> bool:
    """普通株（5桁で5桁目が 0）・内国株（ProdCat が分かるときは 011）。母集団の決まりは長期検証と同じ。"""
    code = str(code or "")
    if len(code) != 5 or not code.endswith("0"):
        return False
    return prodcat in (None, "", COMMON_PRODCAT)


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
# A-2. 監視ページ: 日付一括の日足を縮めて持つ
# ----------------------------------------------------------------------
class DayStore:
    """日付指定の一括取得（1日 約4,447行の辞書）を、対象の銘柄だけの数値の配列に縮めて持つ。

    days[date] = (vals, present)。vals は (銘柄数, 7) で FIELDS の順（生値の四本値・UL・出来高・AdjFactor）、
    present はその日の行があったか。index の走査で取った日はここに写してから cache を空にする＝同じ日を2回取らない。
    """

    def __init__(self, codes):
        self.codes: List[str] = sorted(codes)
        self.index = {c: i for i, c in enumerate(self.codes)}
        self.days: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}

    def add(self, date: str, rows: Sequence[Dict[str, Any]]) -> None:
        n = len(self.codes)
        vals = np.full((n, len(FIELDS)), np.nan)
        pres = np.zeros(n, dtype=bool)
        for r in rows or []:
            i = self.index.get(r.get("Code"))
            if i is None:
                continue
            pres[i] = True
            vals[i] = [_num(r.get(f)) for f in FIELDS]
        self.days[date] = (vals, pres)


def business_days(cal: Sequence[Dict[str, Any]], hi: str, n: int = WINDOW) -> List[str]:
    """営業日カレンダー（/markets/calendar）から hi 以前の営業日を古い順に最大 n 日。
    HolDiv: 1＝営業日・2＝半日立会・0／3＝非営業日（backtest_flat.business_days と同じ読み方）。"""
    days = sorted({str(r.get("Date")) for r in cal or []
                   if str(r.get("HolDiv")) in ("1", "2") and str(r.get("Date") or "") <= hi})
    return days[-n:]


def _adjust(x: np.ndarray) -> Dict[str, np.ndarray]:
    """1銘柄ぶんの行（古い順・FIELDS の順）を調整済みに。その日より後の AdjFactor の積を掛ける。"""
    f = x[:, 6].copy()
    f[np.isnan(f)] = 1.0
    cum = np.cumprod(f[::-1])[::-1] / f
    return dict(O=x[:, 0] * cum, H=x[:, 1] * cum, L=x[:, 2] * cum, C=x[:, 3] * cum,
                sh=x[:, 4] == 1, to=x[:, 3] * x[:, 5] / 1e8)


def turnover20(to: np.ndarray) -> Optional[float]:
    """20日平均売買代金（億円）。直近20本（取引の無い日を含む）の 終値×出来高 の平均で、値のある日が10本以上のとき
    （長期検証 backtest_flat の to20 と同じ＝rolling(20, min_periods=10).mean() の最後の値）。"""
    w = to[-20:]
    ok = ~np.isnan(w)
    if ok.sum() < 10:
        return None
    return float(w[ok].mean())


def _md(d: str) -> str:
    return d[5:].replace("-", "/") if d else ""


def stock_state(dates: Sequence[str], x: np.ndarray, from_window_start: bool) -> Dict[str, Any]:
    """1銘柄。dates と x（行のあった日だけ・古い順・最後が基準日）から、基準日の状態と表示の値。

    戻り値: trig（状態にあるきっかけの一覧・S高が先）・unjudged（窓に収まらず第1波か判定できない波の種類）・
    young（上場から60営業日に足りず、定義どおり第1波に数えない波の種類）・a（調整済みの配列）・cf・L。
    """
    n = len(dates)
    a = _adjust(x)
    cf = fp.ffill(a["C"])
    L = fp.flat_span(cf)
    out: Dict[str, Any] = {"trig": [], "unjudged": [], "young": [], "a": a, "cf": cf, "L": L, "n": n}
    if n == 0:
        return out
    evs = {KIND_SH: a["sh"], KIND_UP: fp.surge_days(a["C"], a["sh"])}
    for kind, ev in evs.items():
        waves = fp.first_waves(a["H"], a["L"], cf, ev)
        st = fp.state_arrays(n, waves, L)
        cl = fp.clusters(ev)
        if st["state"][-1]:
            w = waves[int(st["wave"][-1])]
            cc = next(c for c in cl if c[0] == w["t0"])
            out["trig"].append(dict(kind=kind, w=w, ev=list(cc)))
            continue
        # 状態の条件のうち「第1波か」だけが窓（か上場からの日数）のせいで決まらない波を数える
        if len(cl) != 1 or cl[0][0] >= fp.QUIET:
            continue
        cc = cl[0]
        age = n - 1 - cc[-1]
        if not (fp.AGE_LO <= age <= fp.AGE_HI) or L[-1] < fp.FLAT_N:
            continue
        w = fp.wave_shape(a["H"], a["L"], cf, cc, None)
        if w is not None and math.isfinite(w["B"]) and w["tcr"] is None:
            continue                       # 急落していない＝第1波でも状態ではない
        (out["unjudged"] if from_window_start else out["young"]).append(kind)
    return out


def _trig_view(t: Dict[str, Any], dates: Sequence[str], cf: np.ndarray, n: int) -> Dict[str, Any]:
    w = t["w"]
    return {"k": t["kind"], "d0": dates[w["t0"]], "de": dates[w["te"]], "ns": int(w["nsh"]),
            "b": _r(w["B"], 1), "p": _r(w["P"], 1), "pkd": dates[w["tpk"]],
            "su": _r((w["P"] / w["B"] - 1) * 100, 1) if w["B"] else None,
            "fp": _r((cf[-1] / w["P"] - 1) * 100, 1) if w["P"] else None,
            "ag": int(n - 1 - w["te"])}


def chart_rows(dates: Sequence[str], a: Dict[str, np.ndarray]) -> List[List[Any]]:
    """行のチャート（一括取得した範囲）。CHART_KEYS の先頭5つ（d・o・h・l・c）の順の配列。移動平均は持たない。"""
    return [[_md(d), _r(a["O"][i]), _r(a["H"][i]), _r(a["L"][i]), _r(a["C"][i])]
            for i, d in enumerate(dates)]


def scan(store: DayStore, days: Sequence[str], names: Optional[Dict[str, str]] = None,
         mkt: Optional[Dict[str, str]] = None, sec: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """days（古い順・最後が基準日）の窓で、基準日に「急落後の平行線」の状態にある銘柄の行を作る。

    行は 20日平均売買代金の高い順（値の無い行は最後・同じならコード順）。S高と急騰の両方に当たる銘柄は1行で、
    数字の列（急騰幅・山から・波から）は S高の波の値（急騰の波の値は trig に並べる）。
    rows はページ用（ROWS）、charts は行のチャート（DATA・flat.json には入れない）。
    """
    names, mkt, sec = names or {}, mkt or {}, sec or {}
    days = list(days)
    missing = [d for d in days if d not in store.days]
    if missing:
        raise ValueError(f"日足が無い日がある: {missing[:3]}{' ほか' if len(missing) > 3 else ''}")
    V = np.stack([store.days[d][0] for d in days])      # (日, 銘柄, 7)
    Pm = np.stack([store.days[d][1] for d in days])     # (日, 銘柄)
    darr = np.array(days)
    rows: List[Dict[str, Any]] = []
    charts: Dict[str, Dict[str, Any]] = {}
    unjudged: Dict[str, List[str]] = {KIND_SH: [], KIND_UP: []}
    young: Dict[str, List[str]] = {KIND_SH: [], KIND_UP: []}
    for j, code in enumerate(store.codes):
        pres = Pm[:, j]
        if not pres[-1]:
            continue                                   # 基準日に行が無い（上場廃止・まだ上場していない）
        idx = np.flatnonzero(pres)
        ds = [str(d) for d in darr[idx]]
        res = stock_state(ds, V[idx, j, :], bool(idx[0] == 0))
        for k in res["unjudged"]:
            unjudged[k].append(code)
        for k in res["young"]:
            young[k].append(code)
        if not res["trig"]:
            continue
        n, cf, L, a = res["n"], res["cf"], int(res["L"][-1]), res["a"]
        tv = [_trig_view(t, ds, cf, n) for t in res["trig"]]
        p0 = res["trig"][0]
        lw = cf[n - L:]
        disp = code[:4] if len(code) == 5 and code.endswith("0") else code
        row = {"rc": code, "c": disp, "n": names.get(code, ""), "mk": mkt.get(code, ""), "sec": sec.get(code, ""),
               "ks": [t["k"] for t in tv], "tr": tv,
               "su": tv[0]["su"], "fp": tv[0]["fp"], "ag": tv[0]["ag"], "d0": tv[0]["d0"],
               "L": L, "lw": _r((np.nanmax(lw) / np.nanmin(lw) - 1) * 100, 1), "lo": bool(L >= n),
               "to": _r(turnover20(a["to"]), 2), "px": _r(cf[-1], 1)}
        evs = sorted({i for t in res["trig"] for i in t["ev"]})
        charts[code] = {"rows": chart_rows(ds, a),
                        "ev": evs,                                     # 波の日（行のチャートの印）
                        "s0": max(0, p0["w"]["t0"] - SPARK_BEFORE),    # ミニチャートの始点
                        "sd": list(p0["ev"]),                          # ミニチャートの点（数字の列の波の日）
                        "fb": n - L,                                   # 平行線の帯の始まり（終わりは基準日）
                        "pk": _r(p0["w"]["P"], 1)}
        rows.append(row)
    rows.sort(key=lambda r: (r["to"] is None, -(r["to"] or 0.0), r["rc"]))
    return {"base": days[-1], "days": len(days), "from": days[0], "to": days[-1],
            "codes": len(store.codes), "rows": rows, "charts": charts,
            "unjudged": unjudged, "young": young,
            "counts": {"rows": len(rows),
                       "sh": sum(1 for r in rows if KIND_SH in r["ks"]),
                       "up": sum(1 for r in rows if KIND_UP in r["ks"]),
                       "both": sum(1 for r in rows if len(r["ks"]) == 2)}}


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


LEAD = "この一覧は「S高（または急騰）の後に急落し、いま横ばいの銘柄」を条件どおりに並べたもので、買う銘柄を選んだものではない。"
NO_ADVICE = "投資助言ではない。"
EVIDENCE_MISSING = "（長期検証の集計 docs/data/backtest_flat.json を読めなかったので、検証の数字は出していない）"


def evidence_lines(ev: Dict[str, Any]) -> List[str]:
    """監視ページの上部に必ず出す文（4行）。集計が読めなければ2・3行目を「読めなかった」に置き換える。"""
    if ev.get("ok"):
        return [LEAD, ev["s2"], ev["s3"], NO_ADVICE]
    return [LEAD, EVIDENCE_MISSING, NO_ADVICE]
