#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S高押し目ダッシュボードの試作（白カード型）を、手元の実データから1枚のHTMLにする。

入力（どれも読むだけ・API 0）:
  docs/index.html         … 生成済みページの const DATA（チャート・カード）
  docs/data/latest.json   … 一覧の値
  manual/*.yaml           … 手入力（材料・分類・継続性・決算日）
出力:
  design/S高押し目ダッシュボード_試作_20261130.html
  --open CODE を付けると、その銘柄のカードを開いた状態で出す（見本の確認用）

試作なので、S高種別は 2026-09-13 の公開ページの値を書き写した表を使う（本番は sh_kind をそのまま使う）。
"""
import sys, os, json, glob, unicodedata, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
try:
    import yaml
except ImportError:
    yaml = None

TOUCH = set("""4440 6081 9082 520A 265A 6898 485A 4667 2330 6147 336A 3653 598A 603A 6904 4056 4394 3907
7946 3851 7376 7078 7810 4170 4422 7709 7719 264A 3856 335A 6822 4416 7035 4424 6635 3970 4418 247A""".split())
KEYS = ["d", "o", "h", "l", "c", "ma5", "ma25", "ma75", "macd", "sig", "hist", "rci9", "rci26"]


def bdays(a, b):
    """a の翌日から b までの平日の数（祝日は見ない＝本番と同じ）。b が過去なら None。"""
    if b < a:
        return None
    n, d = 0, a
    while d < b:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def main():
    open_code = sys.argv[sys.argv.index("--open") + 1] if "--open" in sys.argv else None
    h = open(os.path.join(ROOT, "docs", "index.html"), encoding="utf-8").read()
    i = h.index("const DATA = ") + len("const DATA = ")
    DATA, _ = json.JSONDecoder().raw_decode(h, i)
    lat = json.load(open(os.path.join(ROOT, "docs", "data", "latest.json"), encoding="utf-8"))
    target = dt.date.fromisoformat(lat["data_date"])

    manual = {}
    if yaml:
        for p in glob.glob(os.path.join(ROOT, "manual", "*.yaml")):
            code = os.path.basename(p)[:-5]
            if code.startswith("_"):
                continue
            manual[code] = yaml.safe_load(open(p, encoding="utf-8")) or {}

    rows = []
    for r in lat["candidates"]:
        ch = (DATA.get(r["raw_code"]) or {}).get("chart") or {}
        dd_, ww = ch.get("d") or [], ch.get("w") or []
        lab = r["sh_date"][5:].replace("-", "/")
        idx = max((k for k, x in enumerate(dd_) if x.get("d") == lab), default=None)
        since = (len(dd_) - 1 - idx) if idx is not None else None
        off = max(0, len(dd_) - 70)
        start = max(0, idx - 5) if idx is not None else max(0, len(dd_) - 15)
        sp = [x.get("c") for x in dd_[start:] if x.get("c") is not None]
        pack = lambda x: [x.get(k) for k in KEYS]
        card = dict(r.get("card") or {})
        m = manual.get(r["code"]) or {}
        mcl, edate, econf, ed = "未", r.get("earn_date"), False, r.get("earn_bdays")
        if m:
            card["material"] = m.get("material") or ""
            card["continuity"] = m.get("continuity") or ""
            card["note"] = m.get("note") or ""
            mcl = m.get("material_class") or "未"
            if m.get("earnings_date"):
                edate = str(m["earnings_date"])
                econf = bool(m.get("earnings_date_confirmed"))
                ed = bdays(target, dt.date.fromisoformat(edate))
        rows.append(dict(
            c=r["code"], n=unicodedata.normalize("NFKC", r["name"]), mk=r["market"], sec=r.get("sector"),
            px=r.get("price"), chg=r.get("change_pct"), sh=lab,
            shk=("一時" if r["code"] in TOUCH else "張り付き"), since=since,
            dp=r.get("days_from_peak"), dd=r.get("dd_pct"), dry=r.get("dry_pct"), dry5=r.get("dry5_pct"),
            to=r.get("turnover_oku"), cap=r.get("market_cap_oku"), mcl=mcl, ed=ed, edate=edate, econf=econf,
            tb=r.get("taboo_reason") or "", sp=sp, si=(idx - start if idx is not None else None),
            card=card, ch=dict(d=[pack(x) for x in dd_[off:]], w=[pack(x) for x in ww[-52:]]),
            shd=(idx - off if idx is not None and idx >= off else None),
            peak=r.get("peak"), pkd=(r.get("peak_date") or "")[5:].replace("-", "/"),
            eq=r.get("equity_ratio"), opm=(r["op_margin"] * 100 if r.get("op_margin") is not None else None),
            roe=r.get("roe"), trend=r.get("profit_trend"), sl=r.get("stop_loss"), vx=r.get("volume_x")))

    data = dict(date=lat["data_date"], rows=rows, open=open_code)
    tpl = open(os.path.join(HERE, "mock_template_20261130.html"), encoding="utf-8").read()
    out = tpl.replace("__DATA__", json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    name = "S高押し目ダッシュボード_試作_20261130" + ("_カード" if open_code else "") + ".html"
    path = os.path.join(HERE, name)
    open(path, "w", encoding="utf-8").write(out)
    n_man = sum(1 for x in rows if x["mcl"] != "未")
    print(f"[ok] {name} {os.path.getsize(path)//1024}KB rows={len(rows)} 手入力={n_man} "
          f"一時={sum(1 for x in rows if x['shk']=='一時')} since=None:{sum(1 for x in rows if x['since'] is None)}")


if __name__ == "__main__":
    main()
