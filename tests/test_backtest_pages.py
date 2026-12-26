#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""検証の3ページの描画と、公開5ページに共通の左レール（2026-12-26・依頼書「検証ページの左レールと白カード型」）。

確かめること:
  - 左レールは site_nav.py の1か所だけで定義し、6本・区切り1本・開いているページだけ強調
  - 検証の3ページは、レール・判定の文・「読み方」「限界」の文が残っていて、外部の読み込みが0
  - 表の数字は docs/data/*.json の値のまま（作り直す前の公開ページとセルの文字列・順番が同じ）
  - S高検証: ベースの期待値と、参考の表「翌営業日の始値で買った場合」が出る（測っていない JSON では出さない）
  - `--render-only` は API を呼ばない・JSON を書き換えない・コミットしたページと同じものを作る
  - 計算の部分（定数・関数・main() の JSON を書くまで）は、本人の指示で足した行のほかは1文字も変わっていない

ネット不要（API は呼ばれたら落ちる形に差し替える）。
`python3 -m pytest tests/ -q` でも `python3 tests/test_backtest_pages.py` でも実行可。
"""

import ast
import contextlib
import hashlib
import io
import json
import math
import os
import re
import runpy
import shutil
import sys
import tempfile
from html.parser import HTMLParser
from unittest import mock

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import backtest as bt            # noqa: E402
import backtest_dip as bd        # noqa: E402
import backtest_flat as bf       # noqa: E402
import backtest_page as bp       # noqa: E402
import screener as sc            # noqa: E402
import site_nav                  # noqa: E402

KABU = "https://kitachikara-coder.github.io/kabu-charts/"
HREFS = ["./", "./flat.html", "./backtest_dip.html", "./backtest.html", "./backtest_flat.html", KABU]
NAMES = ["backtest_dip", "backtest", "backtest_flat"]        # 検証の3ページ（docs/{name}.html・docs/data/{name}.json）


def _json(name):
    return os.path.join(ROOT, "docs", "data", name + ".json")


def _read(path, mode="r"):
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
        return f.read()


def _render(name, src=None):
    """docs/data の JSON（src があればその dict）から1ページを作って HTML を返す。docs/ には書かない。"""
    with tempfile.TemporaryDirectory() as d:
        dst, path = os.path.join(d, "x.html"), _json(name)
        if src is not None:
            path = os.path.join(d, "x.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(src, f, ensure_ascii=False)
        if name == "backtest_flat":
            bf.write_html(bp.load(path), dst)
        else:
            {"backtest": bt, "backtest_dip": bd}[name].render_page(path, dst)
        return _read(dst)


class _Tables(HTMLParser):
    """表のセルの文字列（<br> は改行）と、<tr> の class。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.cls, self._cell = [], [], None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.tables.append([])
            self.cls.append([])
        elif tag == "tr":
            self.tables[-1].append([])
            self.cls[-1].append(dict(attrs).get("class", ""))
        elif tag in ("td", "th"):
            self._cell = ""
        elif tag == "br" and self._cell is not None:
            self._cell += "\n"

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.tables[-1][-1].append(self._cell)
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell += data


def _tables(html):
    p = _Tables()
    p.feed(html)
    p.close()
    return p.tables, p.cls


def _nav(html):
    i = html.index('<nav class="rail" aria-label="ページ">')
    return html[i:html.index("</nav>", i) + len("</nav>")]


# ----------------------------------------------------------------------
# 左レール（site_nav.py）
# ----------------------------------------------------------------------
def test_rail_has_6_links_and_one_separator_in_order():
    assert [p and p[0] for p in site_nav.RAIL_PAGES] == ["./", "./flat.html", None] + HREFS[2:]
    assert [p and p[1] for p in site_nav.RAIL_PAGES] == [
        "S高<br>押し目", "平行線", None, "押し目<br>検証", "S高<br>検証", "平行線<br>検証", "kabu<br>charts"]
    assert site_nav.rail_html("./backtest_flat.html") == (
        '<nav class="rail" aria-label="ページ">\n'
        '  <a href="./">S高<br>押し目</a>\n'
        '  <a href="./flat.html">平行線</a>\n'
        '  <span class="sep" aria-hidden="true"></span>\n'
        '  <a href="./backtest_dip.html">押し目<br>検証</a>\n'
        '  <a href="./backtest.html">S高<br>検証</a>\n'
        '  <a class="on" href="./backtest_flat.html" aria-current="page">平行線<br>検証</a>\n'
        f'  <a href="{KABU}">kabu<br>charts</a>\n'
        '</nav>')


def test_rail_marks_only_the_open_page():
    for href in HREFS[:5]:
        nav = site_nav.rail_html(href)
        assert re.findall(r'href="([^"]+)"', nav) == HREFS
        assert re.findall(r'<a class="on" href="([^"]+)" aria-current="page">', nav) == [href]
        assert nav.count('class="on"') == nav.count("aria-current") == nav.count('class="sep"') == 1


def test_rail_stops_on_unknown_page():
    for bad in ("", "./nothing.html", "backtest.html", None):
        try:
            site_nav.rail_html(bad)
        except ValueError:
            continue
        raise AssertionError(f"一覧に無いページで止まらない: {bad!r}")


def test_rail_links_point_to_published_pages():
    """リンク切れ0: レールのリンク先（kabu charts を除く）が docs/ にある。"""
    for href in HREFS[:5]:
        name = "index.html" if href == "./" else href[2:]
        assert os.path.exists(os.path.join(ROOT, "docs", name)), name


def test_rail_never_wraps_and_scrolls_inside():
    css = site_nav.rail_css()
    base, narrow = css.split("@media(max-width:860px){")
    rule = {k: v for k, v in re.findall(r"^\s*(\.rail[^{]*)\{([^}]*)\}", base, flags=re.M)}
    assert "flex:0 0 auto;" in rule[".rail a"] and "white-space:nowrap;" in rule[".rail a"], "項目は縮めない・折り返さない"
    assert "overflow:auto" in rule[".rail"] and "flex-wrap" not in css, "入りきらないときはレールの中だけスクロール"
    assert "position:static" in narrow and "flex-direction:row" in narrow, "860px 以下は横並び"
    assert "@import" not in css and "url(" not in css


def test_rail_is_defined_only_in_site_nav():
    for name in sorted(os.listdir(ROOT)):
        if name.endswith(".py") and name != "site_nav.py":
            src = _read(os.path.join(ROOT, name))
            for s in ('<nav class="rail"', ".rail{", ".rail a", "RAIL_PAGES ="):
                assert s not in src, f"{name} に左レールの定義がある: {s}"
    assert sc.rail_html is site_nav.rail_html and site_nav.rail_css() in sc._STYLE


def _imports(name):
    out = set()
    for n in ast.walk(ast.parse(_read(os.path.join(ROOT, name)))):
        if isinstance(n, ast.Import):
            out |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            out.add((n.module or "").split(".")[0])
    return out


def test_backtests_stay_independent_of_screener():
    """検証は screener.py と独立（共通の部品を通しても import しない）。共通の部品は計算も通信もしない。"""
    for name in ("backtest.py", "backtest_dip.py", "backtest_flat.py"):
        assert "screener" not in _imports(name) and "backtest_page" in _imports(name), name
    assert _imports("site_nav.py") == set()
    assert _imports("backtest_page.py") == {"json", "typing", "site_nav"}


# ----------------------------------------------------------------------
# 3ページに共通
# ----------------------------------------------------------------------
def test_three_pages_have_the_rail_and_no_external_loads():
    for name in NAMES:
        html = _render(name)
        assert html.count('<nav class="rail"') == 1
        assert _nav(html) == site_nav.rail_html(f"./{name}.html"), name
        assert "<script" not in html and "<link" not in html and "<img" not in html and "@import" not in html, name
        assert set(re.findall(r"https?://[^\s\"'<>)]+", html)) == {KABU}, name
        assert "<a " not in html[html.index("</nav>"):], "移動は左レールだけ（文末の文字リンクは無い）"
        assert html.count("<table") == html.count('class="scroll'), "表は表だけ横にスクロールする"
        assert "body{margin:0;padding-left:64px;" in html and "@media(max-width:860px){body{padding-left:0}}" in html


def test_committed_pages_are_made_from_the_committed_json():
    """docs/ は生成物。描画や左レールを変えたら --render-only で3ページを作り直してコミットする。"""
    for name in NAMES:
        assert _read(os.path.join(ROOT, "docs", name + ".html")) == _render(name), \
            f"docs/{name}.html が古い（python3 {name}.py --render-only で作り直す）"


# 作り直す前（白カード型にする前・2026-12-26）の公開ページの、表の全セルのハッシュ。
# JSON を新しいデータで作り直したら数字は変わってよいので、そのときは比べない（作った日で見分ける）
BEFORE = {"backtest": ("2026-06-29T09:29:13+09:00", "ce4ed56d82c5e0d8"),
          "backtest_dip": ("2026-09-12T21:39:11+09:00", "1cbd65ba4f32ecee"),
          "backtest_flat": ("2026-12-18", "109feb6f08e64463")}


def test_table_cells_are_the_same_as_before_the_redesign():
    for name, (made, want) in BEFORE.items():
        j = bp.load(_json(name))
        if (j["meta"]["generated"] if name == "backtest_flat" else j["generated_at"]) != made:
            continue
        t, _ = _tables(_render(name))
        cells = "\n".join("\t".join(r) for tb in t for r in tb)
        assert hashlib.sha256(cells.encode("utf-8")).hexdigest()[:16] == want, name


def test_colors_are_the_same_as_index_and_not_good_or_bad():
    def variables(css):
        return dict(re.findall(r"(--[\w-]+):([^;}]+)", css[css.index(":root{"):css.index("}", css.index(":root{"))]))
    page, index = variables(bp.CSS), variables(sc._STYLE)
    assert page and all(index.get(k) == v for k, v in page.items()), {k: (v, index.get(k)) for k, v in page.items() if index.get(k) != v}
    for name in ("backtest", "backtest_dip"):
        html = _render(name)
        for w in ("--up", "--dn", index["--up"], index["--dn"], "green", "red", "#0d1117", "#13301f"):
            assert w not in html, f"{name}: 良し悪しの色・前の黒い配色 {w}"


# ----------------------------------------------------------------------
# 押し目検証（backtest_dip.html）
# ----------------------------------------------------------------------
DIP_NOTES = [
    "<b>読み方</b>：★がベンチ①（無選別）と②（S高後の全日）を<b>両方</b>上回って初めて、押し目条件（下落率・枯れ比）に選別力があると言える。"
    "②だけ上回るなら「S高後であること」自体の効果。",
    "感度表で主条件だけ良く前後のセルが悪ければ偶然の疑い（ナイフエッジ）。中庸の値を採る。",
    "<b>限界</b>：上場廃止除外（生存者バイアス・楽観方向）／日足近似で両触れは損切り優先（保守）／スリッページ未考慮／連続シグナル日は相関（初回のみ行を併記）。",
    "本結果は機械的検証であり投資助言ではない。最終判断は自己責任。",
]
VERDICT_OK = "判定：<b>合格</b>：+5%到達率・平均損益とも無選別を上回る → 層Aの抽出条件として採用可"
VERDICT_NG = "判定：<b>不合格</b>：いずれかが無選別以下 → 層Aの抽出条件を見直してから実装（感度表を参照）"


def test_dip_page_starts_with_the_verdict_and_keeps_the_notes():
    j, html = bp.load(_json("backtest_dip")), _render("backtest_dip")
    b, s = j["buckets"]["bench_all"], j["buckets"]["signal_all"]
    ok = s["tp_rate"] > b["tp_rate"] and s["avg_pnl"] > b["avg_pnl"]
    assert f'<div class="card"><h2>結論</h2><p class="verdict">{VERDICT_OK if ok else VERDICT_NG}</p>' in html
    assert (f'<div class="k k2 big"><div><b>{b["avg_pnl"]:+.2f}%</b><span>無選別 平均損益</span></div>'
            f'<div><b>{s["avg_pnl"]:+.2f}%</b><span>主条件 平均損益</span></div></div>') in html
    assert html.index("<h1>") < html.index("<h2>結論") < html.index("<h2>主結果") < html.index("<h2>感度（主条件を±1段）") < html.index("<b>読み方")
    for line in DIP_NOTES:
        assert line in html, line
    made = j["generated_at"]
    assert "<h1>ストップ高後の押し目 — 先着ブラケット検証（+5%／-7%・5営業日）</h1>" in html
    assert f"この検証は {made[:10]} に作ったもので、毎日は更新されない" in html
    assert (f"期間: {j['period']} ／ 東証グロース＋スタンダード {j['fetched']}銘柄 ／ 生成: {made[:10]} {made[11:16]} JST<br>\n"
            "シグナル: 直近20営業日内にS高 → 最高値から下落率 -20〜-10% かつ 出来高枯れ比 ≤30% ／ 翌営業日始値エントリー ／ 往復コスト0.25%") in html


def test_dip_verdict_is_the_same_rule_as_before():
    """+5%到達率と平均損益の両方が無選別を上回れば合格。どちらかが同じか下なら不合格。件数0なら「—」。"""
    base = bp.load(_json("backtest_dip"))

    def verdict(tp, pnl, n=100):
        j = json.loads(json.dumps(base))
        j["buckets"]["bench_all"].update(tp_rate=20.0, avg_pnl=-0.10, n=100)
        j["buckets"]["signal_all"].update(tp_rate=tp, avg_pnl=pnl, n=n)
        return re.search(r'<p class="verdict">(.*?)</p>', _render("backtest_dip", j)).group(1)
    assert verdict(20.1, -0.09) == VERDICT_OK
    assert verdict(20.0, -0.09) == verdict(20.1, -0.10) == verdict(35.7, -0.28) == VERDICT_NG
    assert verdict(None, None, n=0) == "判定：—"


def test_dip_tables_come_from_the_json_and_only_star_rows_are_marked():
    j = bp.load(_json("backtest_dip"))
    (main, grid), (main_cls, grid_cls) = _tables(_render("backtest_dip"))

    def row(name, d):
        return [name, f'{d["tp_rate"]}%', f'{d["avg_pnl"]}%', f'{d["win_rate"]}%', f'{d["sl_rate"]}%', format(d["n"], ",")]
    head = ["条件", "+5%到達率", "平均損益", "勝率", "-7%到達率", "n"]
    b = j["buckets"]
    assert main == [head, row("① 無選別（全銘柄全日）", b["bench_all"]), row("② S高後1〜20日の全日（条件なし）", b["post_sh_all"]),
                    row("★ 主条件（DD-20〜-10・枯れ≤30%）全日", b["signal_all"]), row("★ 主条件・エピソード初回のみ", b["signal_first"])]
    assert grid == [head] + [row(k, v) for k, v in j["grid"].items()]
    assert main_cls == ["", "", "", "hl", "hl"] and set(grid_cls) == {""}, "背景を付けるのは主条件の★の行だけ"


# ----------------------------------------------------------------------
# S高検証（backtest.html）
# ----------------------------------------------------------------------
SH_NOTES = [
    # 最初の4文は 2026-12-26 に本人の指示で「ベースとの差で読む」に直した（前は「期待値がプラスなら逆指値運用で優位」）
    "<b>読み方</b>：到達率も期待値も、ベースとの差で読む。期待値が今の表と参考の表の両方でベースを上回るときだけ、その条件に優位があるとみなす。"
    "期待値は、-8%損切り込みの1トレード平均。フィルタを重ねた行は、いくつもの条件を並べて見た数字なので、上回っていても優位とはみなさない。"
    "母数nが小さいフィルタは統計的にブレる点に注意。",
    "フィルタはシグナル日までに開示済みの決算のみで判定（先読み防止）。",
    "<b>限界</b>：上場廃止除外の生存バイアス／日足終値近似／スリッページ・流動性・寄り価格未考慮／グロースのみ・直近約2年。",
    "本結果は機械的検証であり投資助言ではない。最終判断は自己責任。",
]


REF_HEAD = "<h2>参考: 翌営業日の始値で買った場合</h2>"
REF_WHY = "S高に張り付いた日は終値で買えないことが多いので、買える値段で数え直したもの"


def _sh_json(measured=True):
    """S高検証の JSON。measured＝ベースの期待値と参考の表がある形（2026-12-26 の直しの後に作ったもの）。
    コミットした JSON がどちらの形でも、両方の形を確かめられるようにする。"""
    j = bp.load(_json("backtest"))
    if not measured:
        j.pop("buckets_open", None)
    elif "buckets_open" not in j:
        for k, w in enumerate(("5", "10", "20")):
            j["buckets"]["base"]["w"][w]["expectancy_pct"] = [-0.12, 0.34, -0.56][k]
        j["buckets_open"] = json.loads(json.dumps(j["buckets"]))
        for i, b in enumerate(j["buckets_open"].values()):                      # 今の表と違う値にする（取り違えを見つける）
            for k, d in enumerate(b["w"].values()):
                d.update(n=d["n"] - i - 1, reach20_pct=round(d["reach20_pct"] - 1.1 - k, 1), expectancy_pct=round(d["expectancy_pct"] - 2.22 - i, 2))
    return j


def _tile(v, label):
    return f"<div><b>{v}</b><span>{label}</span></div>"


def test_sh_page_shows_main_numbers_without_a_verdict():
    j = _sh_json()
    html = _render("backtest", j)
    base, sh = j["buckets"]["base"]["w"]["20"], j["buckets"]["A"]["w"]["20"]
    assert ('<div class="card"><h2>主の数字</h2><div class="k k4 big">'
            + _tile(f'{base["reach20_pct"]}%', "ベース(全日) 20日 +20%到達率") + _tile(f'{sh["reach20_pct"]}%', "S高 20日 +20%到達率")
            + _tile(f'{base["expectancy_pct"]:+.2f}%', "ベース(全日) 20日 期待値") + _tile(f'{sh["expectancy_pct"]:+.2f}%', "S高 20日 期待値")
            + "</div></div>") in html
    for w in ("判定：", "合格", "結論", "採用", 'class="hl"', "有利", "買い", "おすすめ", "エッジがある", "プラスなら"):
        assert w not in html, f"元のページに無い判定・勧める言葉を足さない: {w}"
    assert html.index("<h1>") < html.index("<h2>主の数字") < html.index("<table") < html.index(REF_HEAD) < html.index("<b>読み方")
    assert ".k{display:grid;grid-template-columns:repeat(4,minmax(0,1fr))" in html and "@media(max-width:760px){.k{grid-template-columns:repeat(2,1fr)}" in html
    for line in SH_NOTES:
        assert line in html, line
    made = j["generated_at"]
    assert "<h1>S高シグナル × フィルタ別　+20%到達 的中率</h1>" in html
    assert (f"この検証は {made[:10]} に作ったもので、毎日は更新されない<br>\n東証グロースだけ（スタンダードは入っていない）") in html
    assert (f"期間: {j['period']} ／ 東証グロース {j['codes']}銘柄 ／ 生成: {made[:10]} {made[11:16]} JST<br>\n"
            "目標+20% / 損切り-8% ／ 各セル＝[+20%到達率] ／ [期待値 / 母数n]") in html


def test_sh_tables_come_from_the_json_and_the_reference_table_is_separate():
    """今の表（buckets）が先、参考の表（buckets_open）がその下。どちらも同じ形の6行で、値は JSON のまま。"""
    j = _sh_json()
    html = _render("backtest", j)
    tables, cls = _tables(html)
    want = [[["条件"] + [f"{w}日\n到達/期待値" for w in (5, 10, 20)]]
            + [[b["label"]] + [f'{b["w"][w]["reach20_pct"]}%\n{b["w"][w]["expectancy_pct"]}% / n={b["w"][w]["n"]:,}' for w in ("5", "10", "20")]
               for b in (j[key][k] for k in ("base", "A", "A_po", "A_notaboo", "A_fund", "A_full"))] for key in ("buckets", "buckets_open")]
    assert tables == want and want[0] != want[1]
    assert {c for x in cls for c in x} == {""}
    assert html.count(REF_HEAD) == html.count(REF_WHY) == 1
    assert html.index("</table>") < html.index(REF_HEAD) < html.index(REF_WHY) < html.rindex("<table>"), "見出し → 説明の1行 → 参考の表"


def test_sh_page_from_an_unmeasured_json_shows_neither():
    """直す前に作った JSON のベースの期待値 0.0 は測った値ではない。タイルに出さず、参考の表も出さない（表は前のまま）。"""
    j = _sh_json(measured=False)
    html = _render("backtest", j)
    base, sh = j["buckets"]["base"]["w"]["20"], j["buckets"]["A"]["w"]["20"]
    assert ('<div class="k k3 big">' + _tile(f'{base["reach20_pct"]}%', "ベース(全日) 20日 +20%到達率")
            + _tile(f'{sh["reach20_pct"]}%', "S高 20日 +20%到達率") + _tile(f'{sh["expectancy_pct"]:+.2f}%', "S高 20日 期待値") + "</div></div>") in html
    assert "ベース(全日) 20日 期待値" not in html and REF_HEAD not in html and REF_WHY not in html and html.count("<table") == 1


def test_missing_values_are_dashes_not_zero():
    j = _sh_json()
    none = {"n": 0, "reach20_pct": None, "expectancy_pct": None}
    j["buckets"]["A"]["w"]["20"], j["buckets"]["base"]["w"]["20"], j["buckets_open"]["A_full"]["w"]["10"] = none, none, none
    html = _render("backtest", j)
    (now, ref), _ = _tables(html)
    assert now[2][3] == now[1][3] == ref[6][2] == "—\n— / n=0"
    for name in ("S高", "ベース(全日)"):
        assert f"<b>—</b><span>{name} 20日 +20%到達率</span>" in html and f"<b>—</b><span>{name} 20日 期待値</span>" in html
    assert "None" not in html
    d = bp.load(_json("backtest_dip"))
    d["buckets"]["signal_all"] = {"n": 0, "tp_rate": None, "sl_rate": None, "avg_pnl": None, "win_rate": None}
    html = _render("backtest_dip", d)
    assert _tables(html)[0][0][3][1:] == ["—", "—", "—", "—", "0"]
    assert "<b>—</b><span>主条件 平均損益</span>" in html and '<p class="verdict">判定：—</p>' in html
    assert "None" not in html
    assert bp.signed_pct(0.0) == "+0.00%" and bp.pct(0.0) == "0.0%", "0 は「—」にしない"


# ----------------------------------------------------------------------
# 平行線検証（backtest_flat.html）
# ----------------------------------------------------------------------
def test_flat_page_keeps_its_cards():
    html = _render("backtest_flat")
    heads = re.findall(r"<h2>(.*?)</h2>", html)
    assert heads[:3] == ["結論", "判定（結果を見る前に固定した (a)〜(f)）", "読み方（結果を見た後に書いた・判定は変えていない）"]
    assert heads[-1] == "定義と制約" and len(heads) == 12
    assert "定義は 2026-12-17 に固定・検証の期間は定義を作るときに見ていない期間" in html
    assert "分析補助のための一回限りの検証であり投資助言ではない。" in html


# ----------------------------------------------------------------------
# --render-only と、通常の実行
# ----------------------------------------------------------------------
@contextlib.contextmanager
def _workdir(argv=None, key=None):
    """一時フォルダを作業場所にする（docs/ には書かない）。通信しようとしたら落ちる。"""
    env = {k: v for k, v in os.environ.items() if k != "JQUANTS_API_KEY"}
    if key:
        env["JQUANTS_API_KEY"] = key
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "docs", "data"))
        try:
            os.chdir(d)
            with mock.patch.object(requests.Session, "request", side_effect=AssertionError("API を呼んだ")), \
                    mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(sys, "argv", argv or sys.argv), \
                    contextlib.redirect_stdout(io.StringIO()):
                yield d
        finally:
            os.chdir(cwd)


def test_render_only_makes_the_page_without_the_api():
    """API キーなし・通信すると落ちる状態で動く。JSON は書き換えない。できるのはコミットしたページと同じもの。"""
    for name in ("backtest", "backtest_dip"):
        with _workdir([name + ".py", "--render-only"]) as d:
            data = os.path.join(d, "docs", "data", name + ".json")
            shutil.copy(_json(name), data)
            try:
                runpy.run_path(os.path.join(ROOT, name + ".py"), run_name="__main__")
                raise AssertionError("終了しない")
            except SystemExit as e:
                assert e.code in (0, None), e.code
            assert _read(data, "rb") == _read(_json(name), "rb"), "JSON を書き換えた"
            assert _read(os.path.join(d, "docs", name + ".html")) == _read(os.path.join(ROOT, "docs", name + ".html"))
            assert sorted(os.listdir(os.path.join(d, "docs"))) == [name + ".html", "data"]


def test_render_only_of_flat_does_not_recompute():
    before = _read(_json("backtest_flat"), "rb")
    with _workdir() as d, mock.patch.object(bf, "analyze_all", side_effect=AssertionError("集計し直した")):
        dst = os.path.join(d, "x.html")
        assert bf.main(["--render-only", "--out-html", dst]) == 0
        assert _read(dst) == _read(os.path.join(ROOT, "docs", "backtest_flat.html"))
    assert _read(_json("backtest_flat"), "rb") == before


def test_without_render_only_the_api_key_is_still_required():
    for name, mod in (("backtest", bt), ("backtest_dip", bd)):
        with _workdir() as d:
            assert mod.main() == 1
            assert os.listdir(os.path.join(d, "docs", "data")) == [], name


class _StubClient:
    """作り物の日足（2銘柄・260本・S高2回・その後は出来高が枯れて8日続けて下げる）を返す JQuants の代わり。"""

    def __init__(self, key):
        assert key == "dummy"

    def get(self, path, params=None):
        if path == "/equities/master":
            return [{"Code": "10010", "MktNm": "グロース"}, {"Code": "20020", "MktNm": "スタンダード"}]
        if path == "/fins/summary":
            return []
        assert path == "/equities/bars/daily", path
        k, px, rows = int(params["code"][0]), 500.0, []
        for i in range(260):
            up, fall = i in (205, 231), any(0 < i - u <= 8 for u in (205, 231))
            o, px = px, px * (1.2 if up else 0.98 if fall else 1 + 0.02 * math.sin(i * (k + 0.7)))
            rows.append({"Date": f"D{i:03d}", "UL": "1" if up else "0", "AdjO": o, "AdjC": px, "AdjH": max(o, px) * 1.01,
                         "AdjL": min(o, px) * 0.99, "AdjVo": 5e5 if up else 1e5})
        return rows


def test_the_normal_run_writes_the_same_page_as_render_only():
    """手動のワークフロー（backtest.yml・backtest_dip.yml）で回しても、同じ描画で書き出される。"""
    for name, mod in (("backtest", bt), ("backtest_dip", bd)):
        with _workdir(key="dummy") as d, mock.patch.object(mod, "JQuants", _StubClient):
            assert mod.main() == 0
            j = bp.load(os.path.join(d, "docs", "data", name + ".json"))
            html = _read(os.path.join(d, "docs", name + ".html"))
        assert (j["buckets"]["A"]["w"]["20"]["n"] if name == "backtest" else j["buckets"]["signal_all"]["n"]) > 0, "作り物のデータでシグナルが出ていない"
        assert name != "backtest" or (html.count("<table") == 2 and REF_HEAD in html and "ベース(全日) 20日 期待値" in html), "回し直すと参考の表とベースの期待値が出る"
        assert html == _render(name, j) and _nav(html) == site_nav.rail_html(f"./{name}.html")


# ----------------------------------------------------------------------
# 計算の部分は凍結（白カード型にする前のソースのハッシュ。変えてよいのは本人が指示したときだけ）
# ----------------------------------------------------------------------
CALC = {
    "backtest.py": {
        "API_BASE": "33acad2dc909b958", "JST": "4c589b2da9214184", "LOOKBACK_DAYS": "9dfe79538a5ca585",
        "FWD_WINDOWS": "e97f626ef04c08b3", "TARGET_UP": "b2d64e0f9bd99e6c", "STOP_DN": "393d9a4f2f8ff3a1",
        "MARKET_NAME": "b971e66a48b0a3b8", "MAX_CODES": "2748af927ea10314", "BUCKETS": "0d7701a34a38fed2",
        "BUCKET_LABEL": "68e59d5b6923aff9", "JQuants": "194feee5465cd8f9", "fnum": "de7ca6038e737232",
        "sma_at": "d5a6fef736bca685", "growth_codes": "cd809dda4f43da48", "forward_outcome": "3c15900f3e1cdbfd",
        "fy_summary": "8d172c385fcd4e86", "eval_filters": "7882023899ca37b0", "main": "39d097bd284aa161",
        # 参考の表（翌営業日の始値で買った場合）。数え方は結果を見る前に固定した（2026-12-26）
        "forward_outcome_open": "ac62c9f9081d5e3a", "add_open": "fb7ad2ed3fd775b2"},
    "backtest_dip.py": {
        "API_BASE": "33acad2dc909b958", "JST": "4c589b2da9214184", "LOOKBACK_DAYS": "9dfe79538a5ca585",
        "MARKETS": "63e010c0a0aca5be", "SH_WINDOW": "88e854b87775ab00", "HOLD": "37b00067c9363408", "TP,SL": "dcd54cffc417423b",
        "COST": "e6582109693e52ff", "DD_BAND": "2b4cfd65f56b796b", "DRY_MAX": "8d2ce9df04561e7f", "MAX_CODES": "2748af927ea10314",
        "GRID": "ff381c9a26b26608", "JQuants": "194feee5465cd8f9", "fnum": "de7ca6038e737232", "universe_codes": "ab01de142d268d1a",
        "bracket": "3675d1f439f08cb0", "new_stat": "35adc5bc016420fa", "add": "281550488fc817c5", "summarize": "5c438903d1868832",
        "main": "55ec2a1ff9ff323a"},
}
JSON_DUMP = "json.dump(result, f, ensure_ascii=False, indent=2)\n"

# 2026-12-26 に本人の指示で backtest.py の main() に足した行（依頼書「S高検証のベース期待値の修正と回し直し」）。
# この行を抜くと、凍結したときの main() と1文字も違わない＝今の表の数え方は、ほかに何も変えていない
MAIN_BEFORE = "3abb531f13730ce2"
ADDED_TO_MAIN = [
    '                        stats["base"][w]["exp"] += res[1]\n',          # A-1: ベースの損益（足していなかった＝0.0% のまま）
    # A-3: 参考の表（今の表の集計には触らない）
    '    stats_open = {b: {w: {"n": 0, "reach": 0, "exp": 0.0} for w in FWD_WINDOWS} for b in BUCKETS}   # 参考の表\n',
    '        adjo = [fnum(r.get("AdjO")) for r in rows]          # 参考の表だけで使う\n',
    '            add_open(stats_open, ["base"], adjo, adjc, i)\n',
    '            add_open(stats_open, [b for b, ok in fired.items() if ok], adjo, adjc, i)\n',
    '    result["buckets_open"] = {b: {"label": BUCKET_LABEL[b],\n'
    '                                  "w": {w: {"n": stats_open[b][w]["n"], "reach20_pct": rate(stats_open[b][w]),\n'
    '                                            "expectancy_pct": expv(stats_open[b][w])} for w in FWD_WINDOWS}} for b in BUCKETS}\n',
]


def test_calculation_part_of_the_backtests_is_unchanged():
    """定数・関数・main() の「JSON を書くまで」。HTML の書き出し（render_page）だけが対象の外。"""
    for name, want in CALC.items():
        src = _read(os.path.join(ROOT, name))
        lines, got = src.splitlines(True), {}
        for n in ast.parse(src).body:
            seg = "".join(lines[n.lineno - 1:n.end_lineno])
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
                key = n.name
                if key == "main":
                    seg, rest = seg.split(JSON_DUMP)
                    assert rest.count("render_page()") == 1 and "jq." not in rest, "JSON を書いた後は描画だけ"
            elif isinstance(n, (ast.Assign, ast.AnnAssign)):
                target = n.targets[0] if isinstance(n, ast.Assign) else n.target
                key = ",".join(x.id for x in ast.walk(target) if isinstance(x, ast.Name))
            else:
                continue
            got[key] = hashlib.sha256(seg.encode("utf-8")).hexdigest()[:16]
        assert set(got) - set(want) == {"render_page"} and not set(want) - set(got), name
        assert {k: got[k] for k in want} == want, f"{name}: 計算の部分が変わっている"


def test_main_of_backtest_differs_from_the_frozen_one_only_by_the_added_lines():
    src = _read(os.path.join(ROOT, "backtest.py"))
    seg = src[src.index("def main() -> int:"):].split(JSON_DUMP)[0]
    for line in ADDED_TO_MAIN:
        assert seg.count(line) == 1, line
        seg = seg.replace(line, "")
    assert hashlib.sha256(seg.encode("utf-8")).hexdigest()[:16] == MAIN_BEFORE


def _run_all():
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"\n{len(fns)} passed")


if __name__ == "__main__":
    _run_all()
