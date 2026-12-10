#!/usr/bin/env python3
"""Fetch agricultural futures headlines and build a transparent, rule-based market brief."""
from __future__ import annotations
import datetime as dt
import email.utils
import html
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "news.json"
NOW = dt.datetime.now(dt.timezone.utc)

GOOGLE_QUERIES = [
    ("Google News｜棕榈油", '棕榈油 马来西亚 MPOB 出口 库存 产量 when:7d', "palm"),
    ("Google News｜豆油", '豆油 生物柴油 大豆压榨 库存 出口 when:7d', "soy_oil"),
    ("Google News｜豆粕", '豆粕 巴西 阿根廷 天气 大豆 供需 when:7d', "soy_meal"),
    ("Google News｜USDA大豆与油籽", 'USDA WASDE 大豆 油籽 出口销售 农业报告 when:7d', "usda"),
    ("Google News｜原油与宏观", '原油 美元 汇率 生物柴油 油脂 农产品 市场 when:7d', "macro"),
]
OFFICIAL_FEEDS = [
    ("USDA NASS｜农业报告", "https://www.nass.usda.gov/rss/reports.xml", "usda"),
    ("USDA NASS｜新闻", "https://www.nass.usda.gov/rss/news.xml", "usda"),
    ("EIA｜能源资讯", "https://www.eia.gov/rss/todayinenergy.xml", "macro"),
    ("EIA｜能源公告", "https://www.eia.gov/rss/press_rss.xml", "macro"),
]

def clean_text(value: str) -> str:
    value = html.unescape(value or "")
    value = re.sub(r"<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", value).strip()

def parse_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        d = email.utils.parsedate_to_datetime(value)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc).isoformat()
    except Exception:
        try:
            d = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return d.astimezone(dt.timezone.utc).isoformat()
        except Exception:
            return None

def fetch_feed(name: str, url: str, default_tag: str) -> tuple[list[dict], str | None]:
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; FuturesMarketBrief/1.0; +https://github.com/CoffeeSW/demo1)",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
    })
    try:
        with urllib.request.urlopen(req, timeout=22) as response:
            raw = response.read(3_000_000)
        root = ET.fromstring(raw)
        entries = root.findall(".//item")
        if not entries:
            entries = root.findall(".//{http://www.w3.org/2005/Atom}entry")
        items = []
        for entry in entries:
            def child_text(names):
                for name in names:
                    node = entry.find(name)
                    if node is not None:
                        if name.endswith("link") and node.attrib.get("href"):
                            return node.attrib["href"]
                        if node.text:
                            return node.text
                return ""
            title = clean_text(child_text(["title", "{http://www.w3.org/2005/Atom}title"]))
            link = child_text(["link", "{http://www.w3.org/2005/Atom}link"])
            desc = clean_text(child_text(["description", "summary", "{http://www.w3.org/2005/Atom}summary", "content"]))
            date_raw = child_text(["pubDate", "published", "updated", "{http://www.w3.org/2005/Atom}published", "{http://www.w3.org/2005/Atom}updated"])
            date_iso = parse_date(date_raw)
            source_node = entry.find("source")
            source = clean_text(source_node.text if source_node is not None else name)
            if not title or not link or not link.startswith("http"):
                continue
            if date_iso:
                try:
                    published = dt.datetime.fromisoformat(date_iso)
                    if (NOW - published).days > 30:
                        continue
                except Exception:
                    pass
            items.append({
                "title": title[:260],
                "url": link,
                "source": source[:100] or name,
                "published_at": date_iso,
                "summary": desc[:520],
                "tag": default_tag,
            })
        return items, None
    except Exception as exc:
        return [], f"{name}: {type(exc).__name__}: {exc}"

def classify(item: dict) -> str:
    text = (item["title"] + " " + item.get("summary", "")).lower()
    if any(k in text for k in ["palm oil", "crude palm", "mpob", "棕榈油", "棕油"]):
        return "palm"
    if any(k in text for k in ["soybean oil", "soyoil", "soy oil", "豆油", "生物柴油", "biodiesel"]):
        return "soy_oil"
    if any(k in text for k in ["soybean meal", "soy meal", "豆粕", "豆菜粕", "菜粕", "蛋白粕"]):
        return "soy_meal"
    if any(k in text for k in ["wasde", "usda", "export sales", "crop production", "油籽", "大豆报告"]):
        return "usda"
    if any(k in text for k in ["crude oil", "energy", "美元", "汇率", "原油", "biofuel"]):
        return "macro"
    return item.get("tag", "general")

def is_relevant(item: dict) -> bool:
    text = (item["title"] + " " + item.get("summary", "")).lower()
    tag = item["tag"]
    terms = {
        "palm": ["palm", "mpob", "棕榈油", "棕油", "棕榈"],
        "soy_oil": ["soybean oil", "soy oil", "soyoil", "biodiesel", "biofuel", "豆油", "生物柴油", "大豆油"],
        "soy_meal": ["soybean meal", "soy meal", "soybean", "豆粕", "豆菜粕", "菜粕", "大豆", "压榨"],
        "usda": ["soybean", "oilseed", "wasde", "export sales", "crop production", "grain", "大豆", "油籽", "豆油", "豆粕", "棕榈油", "玉米", "小麦", "作物", "农产品"],
        "macro": ["crude oil", "crude prices", "oil prices", "petroleum stocks", "petroleum production", "petroleum exports", "diesel prices", "biodiesel", "biofuel", "renewable diesel", "原油", "油价", "柴油价格", "生物柴油", "可再生柴油"],
        "general": ["棕榈油", "豆油", "豆粕", "大豆", "油籽", "压榨", "库存", "出口", "生物柴油", "原油"],
    }
    return any(term in text for term in terms.get(tag, terms["general"]))

def signal(items: list[dict], up_words: list[str], down_words: list[str]) -> dict:
    up_hits, down_hits = [], []
    for item in items:
        text = (item["title"] + " " + item.get("summary", "")).lower()
        if any(w in text for w in up_words):
            up_hits.append(item["title"])
        if any(w in text for w in down_words):
            down_hits.append(item["title"])
    if up_hits and not down_hits:
        bias = "偏多线索"
        detail = "本轮标题/摘要中出现库存下降、出口改善、减产或需求增强等偏多关键词。"
    elif down_hits and not up_hits:
        bias = "偏空线索"
        detail = "本轮标题/摘要中出现库存增加、出口走弱、增产或需求减弱等偏空关键词。"
    elif up_hits and down_hits:
        bias = "多空交织"
        detail = "本轮资讯同时出现偏多和偏空关键词，暂不据此给出单边方向。"
    else:
        bias = "中性观察"
        detail = "本轮没有足够明确的供需方向关键词，暂不作方向判断。"
    evidence = []
    for title in (up_hits[:2] + down_hits[:2]):
        if title not in evidence:
            evidence.append(title)
    return {
        "bias": bias,
        "detail": detail,
        "evidence": evidence,
        "count": len(items),
        "caveat": "这是基于公开新闻标题/摘要的关键词初筛，不等同于报告数据核验或交易信号；需结合实际数值、市场预期和盘面反应判断。",
    }

def build_analysis(items: list[dict]) -> dict:
    palm = [x for x in items if x["tag"] == "palm"]
    soy_oil = [x for x in items if x["tag"] == "soy_oil"]
    soy_meal = [x for x in items if x["tag"] == "soy_meal"]
    for item in items:
        if item["tag"] == "usda":
            text = (item["title"] + " " + item.get("summary", "")).lower()
            if any(k in text for k in ["palm", "棕榈油", "棕油"]):
                palm.append(item)
            if any(k in text for k in ["soybean", "soy oil", "soybean oil", "豆油", "大豆", "油籽"]):
                soy_oil.append(item)
            if any(k in text for k in ["soybean", "soy meal", "soybean meal", "豆粕", "大豆", "油籽"]):
                soy_meal.append(item)
    return {
        "palm": signal(
            palm,
            ["inventory fall", "stocks fall", "exports rise", "export growth", "production fall", "output fall", "drought", "short supply", "库存下降", "出口增加", "减产", "干旱", "供应收紧"],
            ["inventory rise", "stocks rise", "exports fall", "export decline", "production rise", "output increase", "record production", "weak demand", "demand weak", "库存增加", "出口下降", "增产", "丰产", "供应增加", "需求疲弱", "需求低迷", "难消化库存", "库存压力", "累库"],
        ),
        "soy_oil": signal(
            soy_oil,
            ["biodiesel demand", "biofuel demand", "mandate increase", "stocks fall", "exports rise", "production fall", "库存下降", "出口增加", "生物柴油需求增加", "需求增强"],
            ["stocks rise", "inventory build", "exports fall", "production rise", "weak demand", "库存增加", "出口下降", "需求疲弱", "供应增加"],
        ),
        "soy_meal": signal(
            soy_meal,
            ["drought", "crop damage", "production fall", "exports rise", "strong demand", "short supply", "干旱", "减产", "出口增加", "需求增强", "供应收紧"],
            ["record crop", "favorable weather", "harvest pressure", "production rise", "exports fall", "weak demand", "丰产", "天气有利", "收割压力", "增产", "出口下降", "需求疲弱"],
        ),
    }

def main():
    all_items, errors = [], []
    feeds = list(OFFICIAL_FEEDS)
    for name, query, tag in GOOGLE_QUERIES:
        url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({
            "q": query, "hl": "en-US" if not any("\u4e00" <= c <= "\u9fff" for c in query) else "zh-CN",
            "gl": "US" if not any("\u4e00" <= c <= "\u9fff" for c in query) else "CN",
            "ceid": "US:en" if not any("\u4e00" <= c <= "\u9fff" for c in query) else "CN:zh-Hans",
        })
        feeds.append((name, url, tag))

    for name, url, tag in feeds:
        got, error = fetch_feed(name, url, tag)
        all_items.extend(got)
        if error:
            errors.append(error)
        time.sleep(0.15)

    dedup, seen = [], set()
    for item in all_items:
        item["tag"] = classify(item)
        if not is_relevant(item):
            continue
        key = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", item["title"].lower())
        if not key or key in seen:
            continue
        seen.add(key)
        dedup.append(item)

    def sort_key(x):
        return x.get("published_at") or ""
    dedup.sort(key=sort_key, reverse=True)
    dedup = dedup[:45]

    latest = dedup[0]["published_at"] if dedup else None
    if dedup:
        tags = {}
        for item in dedup:
            tags[item["tag"]] = tags.get(item["tag"], 0) + 1
        summary = f"本轮采集到 {len(dedup)} 条近期开源资讯；"
        summary += "、".join(f"{k} {v} 条" for k, v in tags.items()) + "。"
        summary += "优先关注下方与持仓品种直接相关的报告和供需消息。"
    else:
        summary = "本轮未能取得可展示的新资讯。请检查数据源状态；不以旧消息冒充最新消息。"

    data = {
        "updated_at": NOW.isoformat(),
        "summary": summary,
        "items": dedup,
        "analysis": build_analysis(dedup),
        "source_status": {
            "successful_feeds": len(feeds) - len(errors),
            "total_feeds": len(feeds),
            "errors": errors[:8],
        },
        "method": "RSS采集 + 标题/摘要关键词初筛；非人工研报，也未调用生成式AI。",
        "official_links": [
            {"name": "MPOB棕榈油行业月度数据", "url": "https://bepi.mpob.gov.my/"},
            {"name": "USDA WASDE供需报告", "url": "https://usda.azureedge.us/about-usda/general-information/staff-offices/office-chief-economist/commodity-markets/wasde-report"},
            {"name": "USDA NASS报告入口", "url": "https://www.nass.usda.gov/Publications/"},
            {"name": "EIA能源资讯与数据", "url": "https://www.eia.gov/"},
        ],
    }
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {OUT}: {len(dedup)} items; {len(errors)} feed errors")
    for error in errors:
        print("WARN:", error)

if __name__ == "__main__":
    main()
