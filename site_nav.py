#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
site_nav.py : 公開5ページに共通の左レール（メニュー）の唯一の定義（2026-12-26）

  rail_html(active) … レールの HTML。開いているページ（active）だけ class="on" と aria-current を付ける
  rail_css()        … レールの CSS（860px 以下の横並びも含む）。色は呼ぶ側の :root の --rail・--accent を使う

index.html・flat.html は screener.py から、backtest.html・backtest_dip.html・backtest_flat.html は
backtest_page.py から呼ぶ。検証スクリプトは screener.py を import しない決まりなので、screener.py の外に置く。
標準ライブラリも使わない（CI の requirements.txt は変わらない）。API も計算も知らない。

ページを足すときは RAIL_PAGES に1行足し、検証の3ページを --render-only で作り直してコミットする
（index.html・flat.html は次の Actions の実行で変わる）。
"""

# 上から順に (リンク先, 表示名)。None は区切り線（ここまで毎日の一覧・ここから検証）
RAIL_PAGES = [
    ("./", "S高<br>押し目"),
    ("./flat.html", "平行線"),
    None,
    ("./backtest_dip.html", "押し目<br>検証"),
    ("./backtest.html", "S高<br>検証"),
    ("./backtest_flat.html", "平行線<br>検証"),
    ("https://kitachikara-coder.github.io/kabu-charts/", "kabu<br>charts"),
]

# 項目は縮めない・折り返さない（flex:0 0 auto・nowrap）。入りきらないときはレールの中だけスクロールする
# （狭い画面は横・背の低い窓は縦）＝メニューの項目が画面の外に消えない
_RAIL_CSS = """.rail{position:fixed;left:0;top:0;bottom:0;width:64px;background:var(--rail);display:flex;flex-direction:column;align-items:center;padding:14px 0;gap:8px;z-index:5;overflow:auto;box-sizing:border-box}
.rail a{flex:0 0 auto;width:48px;height:48px;border-radius:14px;display:flex;align-items:center;justify-content:center;color:#fff;text-decoration:none;font-size:11px;font-weight:700;text-align:center;line-height:1.15;white-space:nowrap;opacity:.75;box-sizing:border-box}
.rail a:hover{background:rgba(255,255,255,.12);opacity:1}
.rail a.on{background:var(--accent);opacity:1;box-shadow:0 4px 12px rgba(0,0,0,.25)}
.rail .sep{flex:0 0 auto;width:28px;height:1px;background:rgba(255,255,255,.3)}
@media(max-width:860px){
 .rail{position:static;width:auto;height:auto;flex-direction:row;padding:8px 10px;gap:4px;justify-content:flex-start}
 .rail a{height:38px;width:auto;padding:0 10px}
 .rail .sep{width:1px;height:24px}
}
"""


def rail_css() -> str:
    return _RAIL_CSS


def rail_html(active: str) -> str:
    """active は開いているページのリンク先（"./"・"./flat.html"・"./backtest.html" など）。一覧に無ければ止める。"""
    if active not in [p[0] for p in RAIL_PAGES if p]:
        raise ValueError(f"レールに無いページ: {active}")
    out = ['<nav class="rail" aria-label="ページ">']
    for p in RAIL_PAGES:
        if p is None:
            out.append('  <span class="sep" aria-hidden="true"></span>')
        elif p[0] == active:
            out.append(f'  <a class="on" href="{p[0]}" aria-current="page">{p[1]}</a>')
        else:
            out.append(f'  <a href="{p[0]}">{p[1]}</a>')
    out.append("</nav>")
    return "\n".join(out)
