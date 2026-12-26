#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backtest_page.py : 検証の3ページに共通の描画（白カード型・2026-12-26）

backtest.html（S高検証）・backtest_dip.html（押し目検証）・backtest_flat.html（平行線検証）の
CSS と、ページの枠（左レール・カード・表・数字のタイル）だけを持つ。
数字と文は各スクリプトが docs/data/*.json から読んで渡す。**ここでは計算しない・API も呼ばない**。
検証スクリプトは screener.py を import しない決まりなので、共通の部品は screener.py の外に置く。

色の約束: 上げ下げ・良し悪しの色は付けない。目印は主条件の行の --soft だけ。
"""

import json
from typing import Any, Dict, Iterable, List, Tuple

import site_nav

# 色の値は index.html（screener.py の _STYLE）と同じ（tests/test_backtest_pages.py が一致を確かめる）
CSS = """
:root{--bg:#eef0fb;--card:#fff;--ink:#1f2340;--ink2:#5c6080;--note:#7b7f9e;--row:#eef0f7;--ctrl:#fafbff;--rail:#2b2f55;
--accent:#c27a00;--soft:#fbf1dd;--shadow:0 6px 24px rgba(68,72,140,.08);--r:16px}
body{margin:0;padding-left:64px;background:var(--bg);color:var(--ink);font:13.5px/1.7 system-ui,-apple-system,"Hiragino Sans","Yu Gothic UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:18px 14px 60px}
.card{background:var(--card);border-radius:var(--r);box-shadow:var(--shadow);padding:16px 18px;margin-bottom:14px}
h1{font-size:19px;margin:0 0 4px}h2{font-size:15px;margin:0 0 8px}h3{font-size:13.5px;margin:12px 0 6px}
.sub{color:var(--note);font-size:12px}
table{border-collapse:collapse;width:100%;font-size:12.5px}th,td{padding:6px 8px;border-bottom:1px solid var(--row);text-align:right;white-space:nowrap}
th{color:var(--ink2);font-weight:600;background:var(--ctrl)}td.l,th.l{text-align:left;white-space:normal}
.k{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.k div{background:var(--ctrl);border-radius:12px;padding:10px 12px}
.k b{display:block;font-size:20px}.k span{font-size:11.5px;color:var(--ink2)}
.scroll{overflow-x:auto}.hl{background:var(--soft)}.v{font-weight:700}.jt td{white-space:normal}.jt td.l{width:48%}.rp td.l{min-width:230px}
ul{margin:4px 0 0 18px;padding:0}
.k3{grid-template-columns:repeat(3,minmax(0,1fr));margin-top:12px}.k3 b{font-size:17px}
.cl{list-style:none;margin:0;padding:0}.cl li{display:flex;gap:10px;padding:8px 0;border-bottom:1px solid var(--row)}.cl li:last-child{border-bottom:0}
.cl .cn{font-weight:700;font-size:15px;line-height:1.5}.cl b{font-size:14.5px}.cl p{margin:2px 0 0}
.old{margin:6px 0;font-weight:700}.verdict{margin:0 0 12px;font-size:17px;line-height:1.6}
.big b{font-size:24px;line-height:1.4}.k2{grid-template-columns:repeat(2,minmax(0,1fr))}.big.k3{grid-template-columns:repeat(3,minmax(0,1fr));margin-top:0}
.nt p{margin:0 0 10px}.nt p:last-child{margin:0}
.hd h1,.old,.verdict,.big span,.tb td.l{word-break:keep-all;overflow-wrap:break-word}.wl td.l{min-width:150px}
@media(max-width:860px){body{padding-left:0}}
@media(max-width:760px){.k{grid-template-columns:repeat(2,1fr)}.k3{grid-template-columns:1fr}.big{gap:8px}.big div{padding:8px 10px}.big b{font-size:20px}
.tb th,.tb td{padding:6px 5px}.tb td .sub{white-space:normal}.wl th{white-space:normal;word-break:keep-all}}
"""


def load(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def page(title: str, active: str, cards: List[str]) -> str:
    """1ページ分の HTML。active は左レールで強調するページ（site_nav.RAIL_PAGES のリンク先）。"""
    return ("<!doctype html><html lang=\"ja\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{title}</title><style>" + CSS + site_nav.rail_css() + "</style></head><body>"
            + site_nav.rail_html(active) + "<main>" + "\n".join(cards) + "</main></body></html>\n")


def write(path: str, title: str, active: str, cards: List[str]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(page(title, active, cards))


def head_card(h1: str, generated_at: str, meta: str, extra: str = "") -> str:
    """見出しのカード。題名のすぐ下に「毎日は更新されない」ことを出す（extra は S高検証の「グロースだけ」の1行）。"""
    return (f'<div class="card hd"><h1>{h1}</h1>\n'
            f'<p class="old">この検証は {generated_at[:10]} に作ったもので、毎日は更新されない'
            + (f"<br>\n{extra}" if extra else "") + f'</p>\n<div class="sub">{meta}</div></div>')


def made_at(generated_at: str) -> str:
    """JSON の generated_at（JST の ISO 形式）→「YYYY-MM-DD HH:MM」。"""
    return generated_at[:16].replace("T", " ")


def pct(v) -> str:
    """表の数字（JSON の値のまま）。取れない値は「—」（0% と書かない）。"""
    return "—" if v is None else f"{v}%"


def signed_pct(v) -> str:
    """平均損益・期待値のタイル用（符号つき・小数2桁）。"""
    return "—" if v is None else f"{v:+.2f}%"


def tiles(items: List[Tuple[str, str]]) -> str:
    """数字のタイル（2〜4枚。4枚は狭い画面で 2×2）。items は (数字, 説明)。"""
    return (f'<div class="k k{len(items)} big">'
            + "".join(f"<div><b>{v}</b><span>{label}</span></div>" for v, label in items) + "</div>")


def table(head: List[str], rows: List[List[str]], mark: Iterable[int] = (), wide_label: bool = False) -> str:
    """表。1列目は左寄せ・数字の列は右寄せ。mark の行だけ --soft の背景。狭い画面では表だけ横にスクロールする
    （wide_label＝1列目の条件名が長い表。狭い画面で「DD-20〜-10」の途中で折れないように最小の幅を持たせる）。"""
    mark = set(mark)

    def tr(cells, tag):
        return "".join(f'<{tag} class="l">{x}</{tag}>' if i == 0 else f"<{tag}>{x}</{tag}>" for i, x in enumerate(cells)) + "</tr>"
    body = "\n".join(('<tr class="hl">' if j in mark else "<tr>") + tr(r, "td") for j, r in enumerate(rows))
    cls = "scroll tb wl" if wide_label else "scroll tb"
    return f'<div class="{cls}"><table><thead><tr>{tr(head, "th")}</thead><tbody>\n{body}\n</tbody></table></div>'
