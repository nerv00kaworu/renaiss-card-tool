#!/usr/bin/env python3
"""Renaiss WebUI — Renaiss 查詢 + Web2 比價（後端爬蟲 + 直達連結混合模式）"""
from datetime import datetime
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor, as_completed
import html as html_mod
import json
import re
import threading
import traceback
import webbrowser
import urllib.parse

import requests
from bs4 import BeautifulSoup
from flask import Flask, request, render_template_string, Response

from renaiss_offline import fetch_all, filter_cards, strict_groups, fmt

app = Flask(__name__)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
SESS = requests.Session()
SESS.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,ja;q=0.8,zh-TW;q=0.7"})

# ─────────────────────── Web2 Scrapers ───────────────────────

def _get(url, timeout=15):
    r = SESS.get(url, timeout=timeout)
    r.raise_for_status()
    return r


def scrape_pricecharting(q):
    """PriceCharting: table scrape — 穩定可爬"""
    url = f"https://www.pricecharting.com/search-products?q={urllib.parse.quote(q)}&type=prices"
    r = _get(url)
    soup = BeautifulSoup(r.text, "html.parser")
    items = []
    tbl = soup.select_one("table")
    if not tbl:
        return items
    for tr in tbl.select("tr")[1:21]:  # skip header
        tds = tr.select("td")
        if len(tds) < 5:
            continue
        a = tds[1].select_one("a") if len(tds) > 1 else None
        title = tds[1].get_text(strip=True) if len(tds) > 1 else ""
        console = tds[2].get_text(strip=True) if len(tds) > 2 else ""
        # tds[3]=loose, tds[4]=complete, tds[5]=new/graded
        prices = []
        for i in range(3, min(len(tds), 7)):
            p = tds[i].get_text(strip=True)
            if p and p != "-":
                prices.append(p)
        link = ""
        if a and a.get("href"):
            href = a["href"]
            link = href if href.startswith("http") else "https://www.pricecharting.com" + href
        if title:
            items.append({
                "title": title,
                "console": console,
                "prices": prices,
                "url": link,
            })
    return items


def scrape_yahoojp(q):
    """Yahoo JP Auctions — 穩定可爬"""
    url = f"https://auctions.yahoo.co.jp/search/search?p={urllib.parse.quote(q)}&va={urllib.parse.quote(q)}"
    r = _get(url)
    soup = BeautifulSoup(r.text, "html.parser")
    items = []
    for li in soup.select(".Product")[:15]:
        a = li.select_one(".Product__titleLink") or li.select_one("a")
        price_el = li.select_one(".Product__priceValue")
        bid_el = li.select_one(".Product__bid")
        img_el = li.select_one("img")

        title = a.get_text(strip=True) if a else ""
        link = a["href"] if a and a.get("href") else ""
        price = price_el.get_text(strip=True) if price_el else "N/A"
        bids = bid_el.get_text(strip=True) if bid_el else ""
        img = ""
        if img_el:
            img = img_el.get("src", "") or img_el.get("data-src", "")

        if title:
            items.append({"title": title, "price": price, "bids": bids, "url": link, "img": img})
    return items


# 無法穩定爬取的站——只提供直達搜尋連結
LINK_ONLY_SITES = {
    "ebay": {
        "name": "eBay",
        "url": lambda q: f"https://www.ebay.com/sch/i.html?_nkw={urllib.parse.quote(q)}&_sacat=0&LH_BIN=1&_sop=15",
        "note": "eBay 封鎖自動化爬蟲（503），請點連結前往搜尋",
    },
    "tcgplayer": {
        "name": "TCGPlayer",
        "url": lambda q: f"https://www.tcgplayer.com/search/all/product?q={urllib.parse.quote(q)}",
        "note": "TCGPlayer 為 JS 渲染，無法直接爬取",
    },
    "cardmarket": {
        "name": "Cardmarket",
        "url": lambda q: f"https://www.cardmarket.com/en/Pokemon/Products/Search?searchString={urllib.parse.quote(q)}",
        "note": "Cardmarket 返回 403 Forbidden",
    },
    "130point": {
        "name": "130point (eBay 已成交)",
        "url": lambda q: f"https://130point.com/sales/?search={urllib.parse.quote(q)}",
        "note": "130point 返回 403，請直接前往搜尋",
    },
    "mercari": {
        "name": "Mercari JP",
        "url": lambda q: f"https://jp.mercari.com/search?keyword={urllib.parse.quote(q)}",
        "note": "Mercari 為 JS 渲染（skeleton loading），無法直接爬取",
    },
    "surugaya": {
        "name": "駿河屋",
        "url": lambda q: f"https://www.suruga-ya.jp/search?category=&search_word={urllib.parse.quote(q)}",
        "note": "可嘗試爬取，但結構不穩定",
    },
    "shopee": {
        "name": "蝦皮",
        "url": lambda q: f"https://shopee.tw/search?keyword={urllib.parse.quote(q)}",
        "note": "蝦皮為純 JS 渲染 + 反爬蟲",
    },
    "ruten": {
        "name": "露天拍賣",
        "url": lambda q: f"https://www.ruten.com.tw/find/?q={urllib.parse.quote(q)}",
        "note": "露天拍賣頁面結構不穩定",
    },
    "magi": {
        "name": "Magi",
        "url": lambda q: f"https://magi.camp/search/{urllib.parse.quote(q)}",
        "note": "Magi 為 JS 渲染",
    },
    "gemrate": {
        "name": "GemRate",
        "url": lambda q: f"https://www.gemrate.com/search?q={urllib.parse.quote(q)}",
        "note": "PSA/BGS/CGC 鑑定卡評級趨勢與價格追蹤",
    },
    "snkrdunk": {
        "name": "SNKRDUNK",
        "url": lambda q: f"https://snkrdunk.com/products?keyword={urllib.parse.quote(q)}",
        "note": "日本潮流/卡片交易平台",
    },
    "psacert": {
        "name": "PSA Cert 查詢",
        "url": lambda q: f"https://www.psacard.com/cert/{urllib.parse.quote(q)}",
        "note": "輸入 PSA 序號可查鑑定資訊",
    },
    "yahootw": {
        "name": "Yahoo 拍賣 TW",
        "url": lambda q: f"https://tw.bid.yahoo.com/search/auction/product?p={urllib.parse.quote(q)}",
        "note": "",
    },
    "ptt": {
        "name": "PTT PokeMon 板",
        "url": lambda q: f"https://www.google.com/search?q=site:ptt.cc+Pokemon+{urllib.parse.quote(q)}",
        "note": "透過 Google 搜尋 PTT 寶可夢板",
    },
}

# 可爬取的站
SCRAPERS = {
    "pricecharting": ("PriceCharting", scrape_pricecharting),
    "yahoojp":       ("Yahoo JP 拍賣", scrape_yahoojp),
}


def run_web2(q, sites):
    """Run scrapers + collect link-only sites"""
    results = {}

    # Scrape-able sites (parallel)
    scrape_keys = [k for k in sites if k in SCRAPERS]
    def _run(key):
        name, fn = SCRAPERS[key]
        try:
            items = fn(q)
            return key, {"name": name, "items": items, "error": None, "type": "scraped"}
        except Exception as e:
            return key, {"name": name, "items": [], "error": str(e), "type": "scraped"}

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {pool.submit(_run, k): k for k in scrape_keys}
        for f in as_completed(futs):
            key, data = f.result()
            results[key] = data

    # Link-only sites
    for k in sites:
        if k in LINK_ONLY_SITES and k not in results:
            info = LINK_ONLY_SITES[k]
            results[k] = {
                "name": info["name"],
                "url": info["url"](q),
                "note": info["note"],
                "type": "link",
            }

    # Preserve order
    ordered = {}
    for k in sites:
        if k in results:
            ordered[k] = results[k]
    return ordered


def render_web2_html(q, results):
    lines = []
    lines.append(f'<b>💰 Web2 比價結果</b>')
    lines.append(f'搜尋: <b>{html_mod.escape(q)}</b> | 時間: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}')
    lines.append("=" * 60)

    for key, data in results.items():
        name = html_mod.escape(data["name"])

        if data["type"] == "link":
            url = data["url"]
            note = html_mod.escape(data.get("note", ""))
            lines.append(f'\n<b>【{name}】</b> 🔗 直達連結')
            lines.append(f'  <a href="{url}" target="_blank">👉 前往 {name} 搜尋 ↗</a>')
            if note:
                lines.append(f'  <span style="color:#888">({note})</span>')
            continue

        # Scraped results
        items = data["items"]
        error = data["error"]
        lines.append(f'\n<b>【{name}】</b> 🕷️ 爬蟲結果')

        if error:
            lines.append(f'  ⚠️ 爬取失敗: {html_mod.escape(error[:120])}')
            continue
        if not items:
            lines.append('  （無結果）')
            continue

        for i, item in enumerate(items[:12], 1):
            title = html_mod.escape(item.get("title", "")[:80])
            url = item.get("url", "")

            # PriceCharting format
            if "prices" in item:
                prices = item["prices"]
                console = html_mod.escape(item.get("console", ""))
                price_str = " | ".join(prices) if prices else "N/A"
                if url:
                    lines.append(f'  {i}. <a href="{url}" target="_blank">{title}</a>')
                else:
                    lines.append(f'  {i}. {title}')
                if console:
                    lines.append(f'     📦 {console}')
                lines.append(f'     💲 {html_mod.escape(price_str)}')
            # Yahoo JP format
            else:
                price = html_mod.escape(item.get("price", "N/A"))
                bids = item.get("bids", "")
                extra = f" ({html_mod.escape(bids)})" if bids else ""
                if url:
                    lines.append(f'  {i}. <a href="{url}" target="_blank">{title}</a>')
                else:
                    lines.append(f'  {i}. {title}')
                lines.append(f'     💲 {price}{extra}')

        lines.append(f'  — 共 {len(items)} 筆' + (' (顯示前12)' if len(items) > 12 else ''))

    return "\n".join(lines)


# ─────────────────────── HTML Template ───────────────────────

HTML = r"""
<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Renaiss 卡片工具</title>
  <style>
    * { margin:0; padding:0; box-sizing:border-box; }
    body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif; background:#0d0d14; color:#e0e0e0; min-height:100vh; }

    .tab-nav { display:flex; background:#111118; border-bottom:2px solid #222; position:sticky; top:0; z-index:10; }
    .tab-btn {
      flex:1; padding:14px 20px; background:none; border:none; color:#888;
      font-size:15px; font-weight:600; cursor:pointer; border-bottom:3px solid transparent; transition:all .2s;
    }
    .tab-btn:hover { color:#ccc; background:#16161f; }
    .tab-btn.active { color:#7c6aff; border-bottom-color:#7c6aff; }

    .page { display:none; padding:24px 20px; max-width:960px; margin:0 auto; }
    .page.active { display:block; }

    h2 { font-size:22px; margin-bottom:4px; }
    .subtitle { color:#888; font-size:13px; margin-bottom:20px; }

    .form-section {
      background:#13131a; border:1px solid #2a2a3a; border-radius:12px;
      padding:16px 20px; margin-bottom:16px;
    }
    .form-section h3 { font-size:14px; color:#aaa; margin-bottom:10px; }
    .form-row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin-bottom:8px; }
    label { font-size:13px; color:#999; }
    input, select {
      padding:8px 12px; border-radius:8px; border:1px solid #333;
      background:#1a1a25; color:#fff; font-size:14px; outline:none;
    }
    input:focus, select:focus { border-color:#7c6aff; }
    input::placeholder { color:#555; }
    .btn {
      padding:10px 20px; border-radius:8px; border:none;
      background:#7c6aff; color:#fff; font-weight:600; font-size:14px; cursor:pointer;
    }
    .btn:hover { background:#6a58e8; }
    .btn-green { background:#2a7a2a; }
    .btn-green:hover { background:#238a23; }

    .result-box {
      background:#111118; border:1px solid #2a2a3a; border-radius:12px;
      padding:16px 20px; max-height:75vh; overflow:auto; font-size:13px; line-height:1.8;
      white-space:pre-wrap;
    }
    .result-box a { color:#7db7ff; text-decoration:none; }
    .result-box a:hover { text-decoration:underline; }

    input[type="checkbox"] { width:18px; height:18px; accent-color:#7c6aff; }

    .site-checks { display:flex; flex-wrap:wrap; gap:4px 12px; margin-top:8px; }
    .site-checks label {
      font-size:12px; color:#bbb; cursor:pointer;
      display:inline-flex; align-items:center; gap:3px;
    }
    .site-checks input[type="checkbox"] { width:14px; height:14px; }

    .section-label { font-size:11px; color:#666; margin-top:6px; display:block; }

    .legend { display:flex; gap:16px; margin-bottom:12px; font-size:12px; color:#888; }
    .legend span { display:flex; align-items:center; gap:4px; }
  </style>
</head>
<body>

<nav class="tab-nav">
  <button class="tab-btn {% if active_tab == 'web2' %}active{% endif %}" onclick="switchTab('web2')">💰 Web2 比價</button>
  <button class="tab-btn {% if active_tab == 'renaiss' %}active{% endif %}" onclick="switchTab('renaiss')">🃏 Renaiss 搜尋</button>
</nav>

<!-- ==================== Page 1: Web2 比價 ==================== -->
<div id="page-web2" class="page {% if active_tab == 'web2' %}active{% endif %}">
  <h2>💰 卡片 Web2 比價</h2>
  <p class="subtitle">可爬取的站顯示結果，擋爬蟲的站提供一鍵直達連結</p>

  <form method="post" action="/web2">
    <div class="form-section">
      <div class="form-row">
        <input name="web2_q" value="{{form.web2_q}}" placeholder="輸入卡片名稱，例: Charizard PSA 10" style="flex:1; min-width:200px">
        <button type="submit" class="btn">🔍 搜尋</button>
      </div>

      <div class="site-checks">
        <span class="section-label">🕷️ 可爬取：</span>
        <label><input type="checkbox" name="site" value="pricecharting" {% if 'pricecharting' in form.sites %}checked{% endif %}> PriceCharting</label>
        <label><input type="checkbox" name="site" value="yahoojp" {% if 'yahoojp' in form.sites %}checked{% endif %}> Yahoo JP</label>
      </div>
      <div class="site-checks">
        <span class="section-label">🔗 直達連結：</span>
        <label><input type="checkbox" name="site" value="ebay" {% if 'ebay' in form.sites %}checked{% endif %}> eBay</label>
        <label><input type="checkbox" name="site" value="tcgplayer" {% if 'tcgplayer' in form.sites %}checked{% endif %}> TCGPlayer</label>
        <label><input type="checkbox" name="site" value="cardmarket" {% if 'cardmarket' in form.sites %}checked{% endif %}> Cardmarket</label>
        <label><input type="checkbox" name="site" value="130point" {% if '130point' in form.sites %}checked{% endif %}> 130point</label>
        <label><input type="checkbox" name="site" value="mercari" {% if 'mercari' in form.sites %}checked{% endif %}> Mercari</label>
        <label><input type="checkbox" name="site" value="shopee" {% if 'shopee' in form.sites %}checked{% endif %}> 蝦皮</label>
        <label><input type="checkbox" name="site" value="ruten" {% if 'ruten' in form.sites %}checked{% endif %}> 露天</label>
        <label><input type="checkbox" name="site" value="surugaya" {% if 'surugaya' in form.sites %}checked{% endif %}> 駿河屋</label>
        <label><input type="checkbox" name="site" value="magi" {% if 'magi' in form.sites %}checked{% endif %}> Magi</label>
        <label><input type="checkbox" name="site" value="gemrate" {% if 'gemrate' in form.sites %}checked{% endif %}> GemRate</label>
        <label><input type="checkbox" name="site" value="snkrdunk" {% if 'snkrdunk' in form.sites %}checked{% endif %}> SNKRDUNK</label>
        <label><input type="checkbox" name="site" value="psacert" {% if 'psacert' in form.sites %}checked{% endif %}> PSA Cert</label>
        <label><input type="checkbox" name="site" value="yahootw" {% if 'yahootw' in form.sites %}checked{% endif %}> Yahoo TW</label>
        <label><input type="checkbox" name="site" value="ptt" {% if 'ptt' in form.sites %}checked{% endif %}> PTT</label>
      </div>
    </div>
  </form>

  <div class="legend">
    <span>🕷️ = 後端爬蟲抓取，結果直接顯示</span>
    <span>🔗 = 一鍵直達搜尋頁面</span>
  </div>

  <div class="result-box">{{web2_html|safe}}</div>
</div>

<!-- ==================== Page 2: Renaiss 搜尋 ==================== -->
<div id="page-renaiss" class="page {% if active_tab == 'renaiss' %}active{% endif %}">
  <h2>🃏 Renaiss 查詢器</h2>
  <p class="subtitle">查詢 Renaiss 上架卡片、連號分析、PSA 查連號</p>

  <div class="form-section">
    <h3>📋 卡片查詢</h3>
    <form method="post" action="/query">
      <div class="form-row">
        <label>上架狀態</label>
        <select name="listed">
          {% for v in ['all','listed','unlisted'] %}
            <option value="{{v}}" {% if form.listed==v %}selected{% endif %}>{{v}}</option>
          {% endfor %}
        </select>
        <label>PSA等級</label>
        <input name="grade" value="{{form.grade}}" placeholder="如 10, Gem Mint" style="width:120px" />
        <label>嚴格連號</label>
        <input type="checkbox" name="strict" {% if form.strict %}checked{% endif %} />
        <label>連號數量</label>
        <select name="group_size">
          {% for v in ['2','3'] %}
            <option value="{{v}}" {% if form.group_size==v %}selected{% endif %}>{{v}}</option>
          {% endfor %}
        </select>
      </div>
      <div class="form-row">
        <label>掛單價上限</label>
        <input name="max_ask" value="{{form.max_ask}}" style="width:80px" />
        <label>FMV上限</label>
        <input name="max_fmv" value="{{form.max_fmv}}" style="width:80px" />
        <label>最低利潤$</label>
        <input name="min_profit" value="{{form.min_profit}}" style="width:80px" />
        <label>最低利潤%</label>
        <input name="min_profit_pct" value="{{form.min_profit_pct}}" style="width:80px" />
        <button type="submit" class="btn">🔍 查詢</button>
      </div>
    </form>
  </div>

  <div class="form-section">
    <h3>🔗 PSA 快速查連號</h3>
    <form method="post" action="/probe">
      <div class="form-row">
        <label>PSA 序號</label>
        <input name="target_serial" value="{{form.target_serial}}" placeholder="如 105923028" style="width:160px" />
        <button type="submit" class="btn btn-green">查連號</button>
      </div>
    </form>
  </div>

  <div class="result-box">{{result_html|safe}}</div>
</div>

<script>
function switchTab(tab) {
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
  document.getElementById('page-' + tab).classList.add('active');
  const btns = document.querySelectorAll('.tab-btn');
  if (tab === 'web2') btns[0].classList.add('active');
  else btns[1].classList.add('active');
}
</script>
</body>
</html>
"""


# ─────────────────────── Renaiss Logic ───────────────────────

def _f(v):
    v = (v or "").strip()
    return None if v == "" else float(v)


def build_args(form):
    return SimpleNamespace(
        listed=(form.get("listed") or "listed").strip(),
        grade=((form.get("grade") or "").strip() or None),
        max_ask=_f(form.get("max_ask")),
        max_fmv=_f(form.get("max_fmv")),
        min_profit=_f(form.get("min_profit")),
        min_profit_pct=_f(form.get("min_profit_pct")),
        group_size=int((form.get("group_size") or "3").strip()),
        strict=bool(form.get("strict")),
        limit_print=200,
    )


def default_form():
    return {
        "listed": "listed",
        "grade": "",
        "group_size": "3",
        "strict": False,
        "max_ask": "100",
        "max_fmv": "",
        "min_profit": "",
        "min_profit_pct": "",
        "target_serial": "",
        "web2_q": "",
        "sites": ["pricecharting", "yahoojp", "ebay", "tcgplayer", "130point"],
    }


def run_query(form):
    args = build_args(form)
    cards = fetch_all()
    cards = filter_cards(cards, args)

    lines = []
    lines.append(f"<b>Renaiss 查詢結果</b>")
    lines.append(f"時間: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"篩選後卡片數: <b>{len(cards)}</b>")
    lines.append("-" * 60)

    if args.strict:
        groups = strict_groups(cards, args.group_size)
        lines.append(f"嚴格連號組 (size={args.group_size}): <b>{len(groups)}</b>")
        lines.append("=" * 60)
        for idx, g in enumerate(groups[: args.limit_print], 1):
            total_ask = sum((c.ask_usd or 0.0) for c in g)
            lines.append(f"\n<b>[{idx}] PSA {g[0].serial} ~ {g[-1].serial} | Total Ask {fmt(total_ask)}</b>")
            for c in g:
                pct = "N/A" if c.profit_pct is None else f"{c.profit_pct:.2f}%"
                name_esc = html_mod.escape(c.name[:40])
                lines.append(
                    f'  PSA{c.serial} | {name_esc} | grade={c.grade or "N/A"} | ask={fmt(c.ask_usd)} | fmv={fmt(c.fmv_usd)} | profit={fmt(c.profit_usd)} ({pct})'
                )
                lines.append(f'    <a href="{c.url}" target="_blank">{c.url}</a>')
    else:
        lines.append("<b>卡片列表</b>")
        lines.append("=" * 60)
        for c in cards[: args.limit_print]:
            pct = "N/A" if c.profit_pct is None else f"{c.profit_pct:.2f}%"
            name_esc = html_mod.escape(c.name[:40])
            lines.append(
                f'PSA{c.serial} | {name_esc} | grade={c.grade or "N/A"} | listed={c.listed} | ask={fmt(c.ask_usd)} | fmv={fmt(c.fmv_usd)} | profit={fmt(c.profit_usd)} ({pct})'
            )
            lines.append(f'  <a href="{c.url}" target="_blank">{c.url}</a>')

    return "\n".join(lines)


def run_probe(form):
    target = int((form.get("target_serial") or "").strip())
    args = build_args(form)
    cards = fetch_all()
    cards = filter_cards(cards, args)

    by_serial = {c.serial: c for c in cards if c.serial in {target - 2, target - 1, target, target + 1, target + 2}}
    serial_set = set(by_serial.keys())

    lines = []
    lines.append(f"<b>PSA 快速查連號</b>")
    lines.append(f"目標: PSA{target}")
    lines.append(f"篩選後卡片總數: {len(cards)}")
    lines.append("-" * 60)

    if target in by_serial:
        c = by_serial[target]
        pct = "N/A" if c.profit_pct is None else f"{c.profit_pct:.2f}%"
        lines.append("<b>目標卡片：✅ 有</b>")
        name_esc = html_mod.escape(c.name[:40])
        lines.append(f'PSA{c.serial} | {name_esc} | grade={c.grade or "N/A"} | ask={fmt(c.ask_usd)} | fmv={fmt(c.fmv_usd)} | profit={fmt(c.profit_usd)} ({pct})')
        lines.append(f'  <a href="{c.url}" target="_blank">{c.url}</a>')
    else:
        lines.append("<b>目標卡片：❌ 不在篩選結果中</b>")

    lines.append(f"\n<b>可湊2連（必須包含 PSA{target}）：</b>")
    pairs = []
    for a in sorted(serial_set):
        if a + 1 in serial_set and target in {a, a + 1}:
            pairs.append((a, a + 1))
    if not pairs:
        lines.append("  無")
    else:
        for a, b in pairs[:100]:
            c1, c2 = by_serial[a], by_serial[b]
            total = (c1.ask_usd or 0) + (c2.ask_usd or 0)
            lines.append(f"  PSA{a}-{b} | total ask {fmt(total)}")
            lines.append(f'    <a href="{c1.url}" target="_blank">{c1.url}</a>')
            lines.append(f'    <a href="{c2.url}" target="_blank">{c2.url}</a>')

    lines.append(f"\n<b>可湊3連（必須包含 PSA{target}）：</b>")
    triples = []
    for a in sorted(serial_set):
        if a + 1 in serial_set and a + 2 in serial_set and target in {a, a + 1, a + 2}:
            triples.append((a, a + 1, a + 2))
    if not triples:
        lines.append("  無")
    else:
        for a, b, c in triples[:100]:
            c1, c2, c3 = by_serial[a], by_serial[b], by_serial[c]
            total = (c1.ask_usd or 0) + (c2.ask_usd or 0) + (c3.ask_usd or 0)
            lines.append(f"  PSA{a}-{c} | total ask {fmt(total)}")
            lines.append(f'    <a href="{c1.url}" target="_blank">{c1.url}</a>')
            lines.append(f'    <a href="{c2.url}" target="_blank">{c2.url}</a>')
            lines.append(f'    <a href="{c3.url}" target="_blank">{c3.url}</a>')

    return "\n".join(lines)


# ─────────────────────── Routes ───────────────────────

def render_page(form, result_html="請先查詢", web2_html="輸入卡片名稱後點搜尋", active_tab="renaiss"):
    return render_template_string(
        HTML,
        form=SimpleNamespace(**form),
        result_html=result_html,
        web2_html=web2_html,
        active_tab=active_tab,
    )


@app.get('/favicon.ico')
def favicon():
    return Response(status=204)


@app.get("/")
def home():
    return render_page(default_form(), "請先查詢", "輸入卡片名稱後點搜尋", "renaiss")


@app.post("/web2")
def web2():
    form = default_form()
    form.update({k: v for k, v in request.form.items() if k != "site"})
    form["sites"] = request.form.getlist("site")
    form["strict"] = "strict" in request.form

    q = (form.get("web2_q") or "").strip()
    if not q:
        return render_page(form, "請先查詢", "⚠️ 請輸入卡片名稱", "web2")

    sites = form.get("sites", [])
    if not sites:
        return render_page(form, "請先查詢", "⚠️ 請至少勾選一個網站", "web2")

    results = run_web2(q, sites)
    web2_html = render_web2_html(q, results)
    return render_page(form, "請先查詢", web2_html, "web2")


@app.post("/query")
def query():
    form = default_form()
    form.update(request.form.to_dict())
    form["strict"] = "strict" in request.form
    result = run_query(form)
    return render_page(form, result, "輸入卡片名稱後點搜尋", "renaiss")


@app.post("/probe")
def probe():
    form = default_form()
    form.update(request.form.to_dict())
    form["strict"] = "strict" in request.form
    try:
        result = run_probe(form)
    except Exception as e:
        result = f"錯誤: {html_mod.escape(str(e))}"
    return render_page(form, result, "輸入卡片名稱後點搜尋", "renaiss")


if __name__ == "__main__":
    url = "http://127.0.0.1:7860"
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=7860, debug=False)
