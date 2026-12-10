#!/usr/bin/env python3
"""Collect official agricultural fundamentals plus news for the futures dashboard."""
from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NEWS_OUT = ROOT / "news.json"
FUND_OUT = ROOT / "fundamentals.json"
NOW = dt.datetime.now(dt.timezone.utc)
USER_AGENT = "Mozilla/5.0 (compatible; FuturesMarketBrief/2.0; +https://github.com/CoffeeSW/demo1)"
ESMIS = "https://esmis.nal.usda.gov"

GOOGLE_QUERIES = [
    ("Google News｜棕榈油", "棕榈油 马来西亚 MPOB 出口 库存 产量 when:7d", "palm"),
    ("Google News｜豆油", "豆油 生物柴油 大豆压榨 库存 出口 when:7d", "soy_oil"),
    ("Google News｜豆粕", "豆粕 巴西 阿根廷 天气 大豆 供需 when:7d", "soy_meal"),
    ("Google News｜USDA大豆与油籽", "USDA WASDE 大豆 油籽 出口销售 农业报告 when:7d", "usda"),
    ("Google News｜原油与宏观", "原油 美元 汇率 生物柴油 油脂 农产品 市场 when:7d", "macro"),
]
OFFICIAL_FEEDS = [
    ("USDA NASS｜农业报告", "https://www.nass.usda.gov/rss/reports.xml", "usda"),
    ("USDA NASS｜新闻", "https://www.nass.usda.gov/rss/news.xml", "usda"),
    ("EIA｜能源资讯", "https://www.eia.gov/rss/todayinenergy.xml", "macro"),
    ("EIA｜能源公告", "https://www.eia.gov/rss/press_rss.xml", "macro"),
]
OFFICIAL_LINKS = [
    {"name": "MPOB马来西亚棕榈油月度报告", "url": "https://bepi.mpob.gov.my/index.php/monthly-release"},
    {"name": "USDA WASDE供需报告", "url": "https://usda.azureedge.us/about-usda/general-information/staff-offices/office-chief-economist/commodity-markets/wasde-report"},
    {"name": "USDA ESMIS公开报告数据库", "url": "https://esmis.nal.usda.gov/"},
    {"name": "USDA出口销售报告", "url": "https://www.fas.usda.gov/programs/export-sales-reporting-program"},
    {"name": "USDA NASS Quick Stats", "url": "https://www.nass.usda.gov/Quick_Stats/"},
    {"name": "EIA生物柴油产量历史序列", "url": "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?f=M&n=PET&s=M_EPOORDB_YNP_NUS_MBBLD"},
    {"name": "EIA美国商业原油库存周度序列", "url": "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?f=W&n=PET&s=WCESTUS1"},
    {"name": "EIA能源数据总入口", "url": "https://www.eia.gov/opendata/"},
]

def http_get(url: str, timeout: int = 28, limit: int = 25_000_000) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/xml, text/xml, text/html, application/rss+xml, */*",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"response too large: {url}")
    return raw

def http_text(url: str, timeout: int = 28) -> str:
    return http_get(url, timeout).decode("utf-8", errors="replace")

def get_json(url: str) -> dict:
    return json.loads(http_text(url))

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

def parse_number(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value else None
    s = str(value).strip().replace(",", "").replace("$", "").replace("%", "")
    if not s or s in {"-", "—", "–", "NA", "N/A", "(NA)", "None"}:
        return None
    if re.search(r"[A-Za-z\u4e00-\u9fff]", s):
        return None
    negative = s.startswith("(") and s.endswith(")")
    if negative:
        s = s[1:-1].strip()
    s = re.sub(r"[^0-9.+-]", "", s)
    if not s or s in {"+", "-", ".", "+.", "-."}:
        return None
    try:
        n = float(s)
        return -n if negative else n
    except ValueError:
        return None

def pct_change(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None or previous == 0:
        return None
    return round((current - previous) / abs(previous) * 100, 2)

def fmt_period(value: str | None) -> str:
    if not value:
        return "日期未提供"
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).strftime("%Y-%m-%d")
    except Exception:
        return value[:10]

# ---------------- RSS news ----------------

def fetch_feed(name: str, url: str, default_tag: str) -> tuple[list[dict], str | None]:
    try:
        root = ET.fromstring(http_get(url, timeout=22, limit=3_000_000))
        entries = root.findall(".//item")
        if not entries:
            entries = root.findall(".//{http://www.w3.org/2005/Atom}entry")
        items = []
        for entry in entries:
            def child_text(names):
                for tag in names:
                    node = entry.find(tag)
                    if node is not None:
                        if tag.endswith("link") and node.attrib.get("href"):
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
                    if (NOW - dt.datetime.fromisoformat(date_iso)).days > 30:
                        continue
                except Exception:
                    pass
            items.append({
                "title": title[:260], "url": link, "source": source[:100] or name,
                "published_at": date_iso, "summary": desc[:520], "tag": default_tag,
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
    terms = {
        "palm": ["palm", "mpob", "棕榈油", "棕油", "棕榈"],
        "soy_oil": ["soybean oil", "soy oil", "soyoil", "biodiesel", "biofuel", "豆油", "生物柴油", "大豆油"],
        "soy_meal": ["soybean meal", "soy meal", "soybean", "豆粕", "豆菜粕", "菜粕", "大豆", "压榨"],
        "usda": ["soybean", "oilseed", "wasde", "export sales", "crop production", "grain", "大豆", "油籽", "豆油", "豆粕", "棕榈油", "玉米", "小麦", "作物", "农产品"],
        "macro": ["crude oil", "crude prices", "oil prices", "petroleum stocks", "petroleum production", "petroleum exports", "diesel prices", "biodiesel", "biofuel", "renewable diesel", "原油", "油价", "柴油价格", "生物柴油", "可再生柴油"],
        "general": ["棕榈油", "豆油", "豆粕", "大豆", "油籽", "压榨", "库存", "出口", "生物柴油", "原油"],
    }
    return any(term in text for term in terms.get(item["tag"], terms["general"]))

def signal_news(items: list[dict], up_words: list[str], down_words: list[str]) -> dict:
    up_hits, down_hits = [], []
    for item in items:
        text = (item["title"] + " " + item.get("summary", "")).lower()
        if any(w in text for w in up_words):
            up_hits.append(item["title"])
        if any(w in text for w in down_words):
            down_hits.append(item["title"])
    if up_hits and not down_hits:
        bias, detail = "偏多线索", "新闻标题/摘要出现偏多关键词，但尚未核验报告数值。"
    elif down_hits and not up_hits:
        bias, detail = "偏空线索", "新闻标题/摘要出现偏空关键词，但尚未核验报告数值。"
    elif up_hits and down_hits:
        bias, detail = "多空交织", "本轮资讯同时出现多空关键词，不据此形成单边判断。"
    else:
        bias, detail = "中性观察", "本轮未发现足够明确的方向性新闻线索。"
    evidence = list(dict.fromkeys(up_hits[:2] + down_hits[:2]))
    return {"bias": bias, "detail": detail, "evidence": evidence, "count": len(items),
            "caveat": "新闻关键词仅用于线索筛选；供需判断以官方数据区为准。"}

def build_news(items: list[dict], errors: list[str]) -> dict:
    palm = [x for x in items if x["tag"] == "palm"]
    oil = [x for x in items if x["tag"] == "soy_oil"]
    meal = [x for x in items if x["tag"] == "soy_meal"]
    for item in items:
        if item["tag"] == "usda":
            text = (item["title"] + " " + item.get("summary", "")).lower()
            if any(k in text for k in ["soybean", "soy oil", "soybean oil", "豆油", "大豆", "油籽"]):
                oil.append(item)
            if any(k in text for k in ["soybean", "soy meal", "soybean meal", "豆粕", "大豆", "油籽"]):
                meal.append(item)
    tags = {}
    for item in items:
        tags[item["tag"]] = tags.get(item["tag"], 0) + 1
    summary = (f"本轮采集到 {len(items)} 条近期开源资讯；" +
               "、".join(f"{k} {v} 条" for k, v in tags.items()) + "。") if items else "本轮没有可展示的新资讯；不以旧消息冒充最新消息。"
    return {
        "updated_at": NOW.isoformat(), "summary": summary, "items": items,
        "analysis": {
            "palm": signal_news(palm, ["库存下降", "出口增加", "减产", "供应收紧", "exports rise", "stocks fall", "production fall"],
                                ["库存增加", "出口下降", "增产", "需求疲弱", "难消化库存", "stocks rise", "weak demand"]),
            "soy_oil": signal_news(oil, ["生物柴油需求增加", "库存下降", "出口增加", "biofuel demand", "stocks fall"],
                                   ["库存增加", "出口下降", "需求疲弱", "stocks rise", "weak demand"]),
            "soy_meal": signal_news(meal, ["干旱", "减产", "出口增加", "需求增强", "short supply"],
                                    ["丰产", "天气有利", "增产", "出口下降", "需求疲弱", "record crop"]),
        },
        "source_status": {"successful_feeds": len(OFFICIAL_FEEDS) + len(GOOGLE_QUERIES) - len(errors),
                          "total_feeds": len(OFFICIAL_FEEDS) + len(GOOGLE_QUERIES), "errors": errors[:8]},
        "method": "公开RSS采集 + 标题/摘要关键词筛选；不将新闻关键词视为已核验供需数据。",
        "official_links": OFFICIAL_LINKS,
    }

# ---------------- USDA ESMIS reports ----------------

def esmis_results(data) -> list[dict]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("results"), list):
            return data["results"]
        if isinstance(data.get("result"), list):
            return data["result"]
    return []

def esmis_find_publication(query: str, identifier: str | None = None, agency: str | None = None) -> dict | None:
    candidates = []
    if identifier:
        url = f"{ESMIS}/api/v1/publication/findByIdentifier/{urllib.parse.quote(identifier)}"
        try:
            candidates.extend(esmis_results(get_json(url)))
        except Exception:
            pass
    if not candidates:
        url = ESMIS + "/api/v1/publication/search?" + urllib.parse.urlencode({"query": query, "page": 0})
        try:
            candidates.extend(esmis_results(get_json(url)))
        except Exception:
            pass
    if not candidates:
        return None
    if agency:
        agency_matches = []
        for item in candidates:
            agency_text = (str(item.get("agency", "")) + " " + str(item.get("agency_acronym", ""))).lower()
            if agency.lower() in agency_text:
                agency_matches.append(item)
        if agency_matches:
            candidates = agency_matches
    q = query.strip().lower()
    def score(item):
        title = str(item.get("title", "")).strip().lower()
        exact = 1000 if title == q else 0
        contains = 100 if q in title else 0
        agency_text = (str(item.get("agency", "")) + " " + str(item.get("agency_acronym", ""))).lower()
        agency_score = 200 if agency and agency.lower() in agency_text else 0
        active = 10 if str(item.get("status", "")).lower() == "active" else 0
        return exact + contains + agency_score + active, -len(title)
    candidates.sort(key=score, reverse=True)
    return candidates[0]

def esmis_latest_release(query: str, identifier: str | None = None, agency: str | None = None) -> dict:
    try:
        pub = esmis_find_publication(query, identifier, agency)
        if not pub:
            return {"status": "unavailable", "title": query, "message": "ESMIS未返回匹配的公开报告。"}
        pub_id = pub.get("id")
        if not pub_id:
            return {"status": "unavailable", "title": pub.get("title", query), "message": "报告元数据缺少 publication ID。"}
        url = f"{ESMIS}/api/v1/release/findByPubId/{pub_id}?page=0"
        releases = esmis_results(get_json(url))
        if not releases:
            return {"status": "unavailable", "title": pub.get("title", query), "message": "尚无可读取的发布记录。"}
        releases.sort(key=lambda x: str(x.get("release_datetime", "")), reverse=True)
        rel = releases[0]
        files = rel.get("files") or []
        if isinstance(files, str):
            files = [files]
        file_urls = [x for x in files if isinstance(x, str) and x.startswith("http")]
        preferred = next((x for x in file_urls if x.lower().endswith(".pdf")), None)
        if not preferred:
            preferred = file_urls[0] if file_urls else None
        return {
            "status": "available" if preferred else "metadata_only",
            "title": rel.get("title") or pub.get("title") or query,
            "release_date": rel.get("release_datetime"),
            "url": preferred or f"{ESMIS}/publication/{pub.get('id')}",
            "files": file_urls,
            "publication_id": pub_id,
            "publication_identifier": pub.get("identifier"),
            "message": "来自 USDA ESMIS 公开发布记录。",
        }
    except Exception as exc:
        return {"status": "unavailable", "title": query, "message": f"ESMIS读取失败：{type(exc).__name__}: {exc}"}

def esmis_page_latest_report(slug: str, title: str) -> dict:
    page_url = f"{ESMIS}/publication/{slug}"
    try:
        page_html = http_text(page_url)
        parser = LinkParser()
        parser.feed(page_html)
        files = []
        for text, href in parser.links:
            absolute = urllib.parse.urljoin(ESMIS, href)
            if "/sites/default/release-files/" in absolute:
                files.append((text, absolute))
        if not files:
            return {"status": "unavailable", "title": title, "url": page_url,
                    "message": "ESMIS报告页面暂未提供可识别的文件链接。"}
        pdf = next((x for x in files if x[1].lower().split("?")[0].endswith(".pdf")), None)
        txt = next((x for x in files if x[1].lower().split("?")[0].endswith(".txt")), None)
        chosen = pdf or txt or files[0]
        date_match = re.search(r"\b([A-Z][a-z]{2})\s+(\d{1,2})\s+(20\d{2})\b", chosen[0])
        release_date = None
        if date_match:
            try:
                release_date = dt.datetime.strptime(" ".join(date_match.groups()), "%b %d %Y").replace(tzinfo=dt.timezone.utc).isoformat()
            except Exception:
                pass
        return {
            "status": "available", "title": title, "release_date": release_date,
            "url": chosen[1], "files": [x[1] for x in files],
            "page_url": page_url, "message": "来自USDA ESMIS官方报告目录。",
        }
    except Exception as exc:
        return {"status": "unavailable", "title": title, "url": page_url,
                "message": f"ESMIS报告页面读取失败：{type(exc).__name__}: {exc}"}

def latest_wasde() -> dict:
    try:
        pub = esmis_find_publication("World Agricultural Supply and Demand Estimates", "WASDE")
        if not pub:
            pub = esmis_find_publication("World Agricultural Supply and Demand Estimates")
        if not pub:
            raise RuntimeError("ESMIS未找到WASDE publication")
        releases = esmis_results(get_json(f"{ESMIS}/api/v1/release/findByPubId/{pub['id']}?page=0"))
        if not releases:
            raise RuntimeError("ESMIS暂无WASDE release")
        releases.sort(key=lambda x: str(x.get("release_datetime", "")), reverse=True)
        rel = releases[0]
        files = rel.get("files") or []
        if isinstance(files, str):
            files = [files]
        urls = [x for x in files if isinstance(x, str) and x.startswith("http")]
        xls_url = next((x for x in urls if x.lower().endswith(".xls")), None)
        xml_url = next((x for x in urls if x.lower().endswith(".xml")), None)
        pdf_url = next((x for x in urls if x.lower().endswith(".pdf")), None)
        report_url = pdf_url or xml_url or xls_url or (urls[0] if urls else None)
        if not report_url:
            raise RuntimeError("WASDE发布记录没有文件链接")
        raw = http_get(xls_url, timeout=35) if xls_url else b""
        parsed = parse_wasde_xls(raw) if raw else {}
        if not parsed and xml_url:
            xml_raw = http_get(xml_url, timeout=35)
            parsed = parse_wasde_xml(xml_raw)
        return {
            "status": "available" if parsed else "metadata_only",
            "title": rel.get("title") or "World Agricultural Supply and Demand Estimates",
            "release_date": rel.get("release_datetime"),
            "url": report_url,
            "file_urls": urls,
            "market_year": next((v.get("market_year") for v in parsed.values() if v.get("market_year")), None),
            "commodities": parsed,
            "parser": "WASDE XLS" if xls_url and parsed else ("WASDE XML" if parsed else "metadata only"),
            "message": "WASDE数据来自USDA ESMIS发布文件；数值为报告原表口径。",
        }
    except Exception as exc:
        print("WARN WASDE:", type(exc).__name__, str(exc))
        return {"status": "unavailable", "title": "USDA WASDE", "message": f"官方数据读取失败：{type(exc).__name__}: {exc}"}

def parse_wasde_xls(raw: bytes) -> dict:
    try:
        import xlrd
    except Exception as exc:
        print("WARN xlrd unavailable:", exc)
        return {}
    book = xlrd.open_workbook(file_contents=raw)
    result = {}
    metric_aliases = {
        "beginning stocks": "beginning_stocks",
        "production": "production",
        "imports": "imports",
        "crushings": "crush",
        "crushing": "crush",
        "domestic disappearance": "domestic_use",
        "biofuel": "biofuel_use",
        "exports": "exports",
        "ending stocks": "ending_stocks",
        "avg. farm price": "average_price",
        "avg. price": "average_price",
    }
    for sheet in book.sheets():
        rows = [[str(sheet.cell_value(r, c)).strip() for c in range(sheet.ncols)] for r in range(sheet.nrows)]
        header_info = None
        for r in range(sheet.nrows):
            combined = []
            for c in range(sheet.ncols):
                pieces = []
                for rr in range(max(0, r - 2), min(sheet.nrows, r + 1)):
                    v = str(sheet.cell_value(rr, c)).strip()
                    if v and v.lower() not in [p.lower() for p in pieces]:
                        pieces.append(v)
                combined.append(" ".join(pieces))
            proj_cols = [c for c, v in enumerate(combined) if "proj" in v.lower()]
            if proj_cols:
                current_col = max(proj_cols)
                prev_cols = [c for c in proj_cols if c < current_col]
                current_header = combined[current_col]
                year_match = re.search(r"(20\d{2}/\d{2})", current_header)
                market_year = year_match.group(1) if year_match else None
                prior_year_col = None
                if market_year:
                    start_year = int(market_year[:4])
                    prior_matches = []
                    for c, v in enumerate(combined):
                        m = re.search(r"(20\d{2}/\d{2})", v)
                        if c < current_col and m and int(m.group(1)[:4]) == start_year - 1:
                            prior_matches.append(c)
                    if prior_matches:
                        prior_year_col = max(prior_matches)
                header_info = {
                    "current_col": current_col,
                    "previous_col": max(prev_cols) if prev_cols else None,
                    "prior_year_col": prior_year_col,
                    "market_year": market_year,
                }
        if not header_info:
            continue
        active = None
        unit = None
        for row in rows:
            if not row:
                continue
            current_col = header_info["current_col"]
            labels = [v for v in row[:current_col] if v and parse_number(v) is None]
            label = labels[0].strip() if labels else ""
            norm = re.sub(r"\s+", " ", label.lower()).strip(" :")
            if norm == "soybeans":
                active = "soybeans"
                unit = None
                continue
            if norm in {"soybean oil", "soybean oil "}:
                active = "soy_oil"
                unit = None
                continue
            if norm in {"soybean meal", "soybean meal "}:
                active = "soy_meal"
                unit = None
                continue
            row_text = " ".join(row).lower()
            for u in ["million bushels", "million pounds", "thousand short tons"]:
                if u in row_text:
                    unit = u
                    break
            if not active:
                continue
            metric = None
            for alias, key in metric_aliases.items():
                if norm.startswith(alias):
                    metric = key
                    break
            if not metric:
                continue
            def at(col):
                if col is None or col >= len(row):
                    return None
                return parse_number(row[col])
            current = at(header_info["current_col"])
            previous = at(header_info["previous_col"])
            prior_year = at(header_info["prior_year_col"])
            if current is None:
                continue
            metric_unit = unit
            if metric == "average_price":
                lower_label = norm.lower()
                if "bu" in lower_label:
                    metric_unit = "$/bushel"
                elif "lb" in lower_label:
                    metric_unit = "cents/lb"
                elif "s.t" in lower_label or "short ton" in lower_label:
                    metric_unit = "$/short ton"
            result.setdefault(active, {
                "market_year": header_info["market_year"],
                "unit": unit,
                "metrics": {},
            })
            if unit:
                result[active]["unit"] = unit
            result[active]["metrics"][metric] = {
                "value": current, "previous": previous, "prior_year": prior_year,
                "unit": metric_unit, "mom_pct": pct_change(current, previous),
                "yoy_pct": pct_change(current, prior_year),
            }
    print("DEBUG WASDE parsed metrics:", json.dumps(result, ensure_ascii=False)[:9000])
    for key, val in result.items():
        if len(val.get("metrics", {})) < 2:
            print("WARN WASDE sparse section:", key, list(val.get("metrics", {}).keys()))
    return result

def parse_wasde_xml(raw: bytes) -> dict:
    """Best-effort parser for USDA machine XML; keep empty rather than inventing values."""
    try:
        root = ET.fromstring(raw)
    except Exception:
        return {}
    result = {}
    for node in root.iter():
        text = " ".join((node.text or "").split())
        if text:
            # XML variants are not assumed to be a stable schema. XLS remains primary.
            pass
    return result

# ---------------- MPOB official monthly table ----------------

class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._href = None
        self._text = []
    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self._href = dict(attrs).get("href")
            self._text = []
    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)
    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._href is not None:
            self.links.append((" ".join(" ".join(self._text).split()), self._href))
            self._href = None
            self._text = []

class TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self._row = None
        self._cell = None
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")
    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)
    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"td", "th"} and self._row is not None and self._cell is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(x for x in self._row):
                self.rows.append(self._row)
            self._row = None

MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], 1)}

def month_from_text(value: str):
    for name, number in MONTHS.items():
        m = re.search(rf"\b{name}\s+(20\d{{2}})\b", value, re.I)
        if m:
            return int(m.group(1)), number
    return None

def parse_mpob_metrics(report_html: str) -> dict:
    parser = TableParser()
    parser.feed(report_html)
    section = None
    subsection = None
    metrics = {}
    for cells in parser.rows:
        joined = " ".join(cells).strip()
        upper = joined.upper()
        label = next((x.strip() for x in cells if x and parse_number(x) is None), "")
        label_u = label.upper().strip()
        if "PRODUCTION (TONNES)" in upper:
            section, subsection = "production", None
            continue
        if "STOCK (TONNES)" in upper:
            section, subsection = "stocks", None
            continue
        if "EXPORT (TONNES)" in upper:
            section, subsection = "exports", None
            continue
        if "IMPORT (TONNES)" in upper:
            section, subsection = "imports", None
            continue
        if "PRICE (1% OER" in upper:
            section, subsection = "price", None
            continue
        if label_u in {"CRUDE PALM OIL", "PROCESSED PALM OIL", "TOTAL PALM OIL"}:
            subsection = label_u
            continue
        nums = [parse_number(x) for x in cells if parse_number(x) is not None]
        if len(nums) < 2:
            continue
        previous, current = nums[0], nums[1]
        metric_key = None
        unit = "tonnes"
        if section == "production" and subsection == "CRUDE PALM OIL" and label_u == "TOTAL":
            metric_key = "production_cpo"
        elif section == "stocks" and subsection == "TOTAL PALM OIL" and label_u == "TOTAL":
            metric_key = "total_stocks"
        elif section == "exports" and label_u == "PALM OIL":
            metric_key = "exports"
        elif section == "imports" and label_u == "PALM OIL":
            metric_key = "imports"
        elif section == "exports" and "BIODIESEL" in label_u:
            metric_key = "biodiesel_exports"
        elif section == "price" and label_u.startswith("FFB"):
            metric_key = "ffb_price"
            unit = "RM / 1% OER equivalent"
        if metric_key:
            metrics[metric_key] = {
                "value": current, "previous": previous, "prior_year": None, "unit": unit,
                "mom_pct": pct_change(current, previous), "yoy_pct": None,
            }
    return metrics

def fetch_mpob() -> dict:
    base = "https://bepi.mpob.gov.my"
    archive_url = base + "/index.php/monthly-release"
    try:
        archive_html = http_text(archive_url)
        links = LinkParser()
        links.feed(archive_html)
        candidates = []
        for text, href in links.links:
            period = month_from_text(text + " " + href)
            if period and ("monthly-release" in href.lower() or "monthly-release" in text.lower()):
                candidates.append((period, urllib.parse.urljoin(base, href), text))
        if not candidates:
            home = http_text(base + "/")
            hp = LinkParser()
            hp.feed(home)
            for text, href in hp.links:
                period = month_from_text(text + " " + href)
                if period:
                    candidates.append((period, urllib.parse.urljoin(base, href), text))
        if not candidates:
            print("DEBUG MPOB archive links:", links.links[:25])
            return {"status": "unavailable", "message": "MPOB官方月报目录暂未提供可识别的月报链接。", "url": archive_url}
        candidates.sort(key=lambda x: (x[0][0], x[0][1]), reverse=True)
        period, article_url, article_title = candidates[0]
        article_html = http_text(article_url)
        ap = LinkParser()
        ap.feed(article_html)
        report_link = next((urllib.parse.urljoin(base, href) for text, href in ap.links if "web_report1.php" in href), None)
        if not report_link:
            match = re.search(r"""(?:href|src)\s*=\s*["']([^"']*web_report1\.php[^"']*)["']""", article_html, re.I)
            if match:
                report_link = urllib.parse.urljoin(base, html.unescape(match.group(1)))
        if not report_link:
            # MPOB monthly report IDs follow the observed official pattern: July 2026 = val 202675, val1=07.
            fallback_val = f"{period[0]}{period[1] + 68:02d}"
            fallback_url = f"{base}/stat/web_report1.php?val={fallback_val}&val1={period[1]:02d}"
            try:
                candidate_html = http_text(fallback_url)
                candidate_text = clean_text(candidate_html).upper()
                month_name = list(MONTHS.keys())[period[1]-1].upper()
                if "PERFORMANCE OF THE MALAYSIAN PALM OIL INDUSTRY" in candidate_text and month_name in candidate_text and str(period[0]) in candidate_text:
                    report_link = fallback_url
            except Exception:
                pass
        print("DEBUG MPOB article:", article_url, "anchor_count:", len(ap.links), "report_link:", report_link)
        if not report_link:
            return {"status": "metadata_only", "report_month": f"{period[0]}-{period[1]:02d}",
                    "title": article_title or f"MPOB {period[0]}-{period[1]:02d}",
                    "url": article_url, "message": "已找到MPOB月报目录，但官方统计表链接尚未出现。"}
        report_html = http_text(report_link)
        metrics = parse_mpob_metrics(report_html)
        if not metrics:
            raise ValueError("MPOB统计表已获取，但未能识别关键指标行")
        # Compare with the same month in the previous year when the official archive endpoint is available.
        prior_year = period[0] - 1
        prior_url = f"{base}/stat/web_report1.php?val={prior_year}75&val1={period[1]:02d}"
        try:
            prior_html = http_text(prior_url)
            prior_text = clean_text(prior_html).upper()
            month_name = list(MONTHS.keys())[period[1]-1].upper()
            if "PERFORMANCE OF THE MALAYSIAN PALM OIL INDUSTRY" in prior_text and month_name in prior_text and str(prior_year) in prior_text:
                prior_metrics = parse_mpob_metrics(prior_html)
                for key, metric in metrics.items():
                    prior_value = (prior_metrics.get(key) or {}).get("value")
                    metric["prior_year"] = prior_value
                    metric["yoy_pct"] = pct_change(metric.get("value"), prior_value)
        except Exception as prior_exc:
            print("INFO MPOB prior-year comparison unavailable:", type(prior_exc).__name__, str(prior_exc))
        report_text = clean_text(report_html)
        printed = re.search(r"Printed on\s+([A-Za-z]+\s+\d{1,2},\s+20\d{2})", report_text, re.I)
        release_date = None
        if printed:
            try:
                release_date = dt.datetime.strptime(printed.group(1), "%B %d, %Y").replace(tzinfo=dt.timezone.utc).isoformat()
            except Exception:
                pass
        report_month = f"{period[0]}-{period[1]:02d}"
        return {
            "status": "available", "report_month": report_month,
            "title": f"Performance of the Malaysian Palm Oil Industry, {report_month}",
            "release_date": release_date or NOW.isoformat(),
            "url": report_link, "article_url": article_url,
            "metrics": metrics, "message": "MPOB官方月度统计表；(p)为初步值，后续月份可能修订。",
        }
    except Exception as exc:
        print("WARN MPOB:", type(exc).__name__, str(exc))
        return {"status": "unavailable", "message": f"MPOB官方数据读取失败：{type(exc).__name__}: {exc}", "url": archive_url}

# ---------------- EIA public historical data pages ----------------

def fetch_eia_biodiesel() -> dict:
    url = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?f=M&n=PET&s=M_EPOORDB_YNP_NUS_MBBLD"
    try:
        raw_html = http_text(url)
        parser = TableParser()
        parser.feed(raw_html)
        year_now = NOW.year
        current_row = next((r for r in parser.rows if r and r[0].strip() == str(year_now)), None)
        prior_row = next((r for r in parser.rows if r and r[0].strip() == str(year_now - 1)), None)
        if not current_row:
            raise ValueError("EIA biodiesel table has no current-year row")
        month_values = [parse_number(x) for x in current_row[1:13]]
        populated = [i for i, value in enumerate(month_values) if value is not None]
        if not populated:
            raise ValueError("EIA biodiesel table has no published monthly values")
        idx = max(populated)
        current = month_values[idx]
        previous = month_values[idx - 1] if idx > 0 else None
        prior_values = [parse_number(x) for x in prior_row[1:13]] if prior_row else []
        prior_year = prior_values[idx] if idx < len(prior_values) else None
        plain = clean_text(raw_html)
        release_match = re.search(r"Release Date:\s*(\d{1,2}/\d{1,2}/\d{4})", plain, re.I)
        release_date = None
        if release_match:
            try:
                release_date = dt.datetime.strptime(release_match.group(1), "%m/%d/%Y").replace(tzinfo=dt.timezone.utc).isoformat()
            except Exception:
                pass
        month = idx + 1
        return {
            "status": "available", "title": "U.S. Biofuels Plant Net Production of Biodiesel",
            "data_month": f"{year_now}-{month:02d}", "release_date": release_date,
            "url": url, "metric": {
                "value": current, "previous": previous, "prior_year": prior_year,
                "unit": "thousand barrels per day",
                "mom_pct": pct_change(current, previous), "yoy_pct": pct_change(current, prior_year),
            },
            "message": "EIA公开历史序列；最新非空月份作为当前数据月。",
        }
    except Exception as exc:
        print("WARN EIA biodiesel:", type(exc).__name__, str(exc))
        return {"status": "unavailable", "title": "EIA Biodiesel Production", "url": url,
                "message": f"EIA生物柴油数据读取失败：{type(exc).__name__}: {exc}"}

def parse_eia_date(value: str):
    m = re.fullmatch(r"\s*(\d{1,2})/(\d{1,2})/(\d{2,4})\s*", value or "")
    if not m:
        return None
    month, day, year = map(int, m.groups())
    if year < 100:
        year += 2000 if year < 70 else 1900
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None

def fetch_eia_crude_stocks() -> dict:
    url = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?f=W&n=PET&s=WCESTUS1"
    try:
        raw_html = http_text(url)
        parser = TableParser()
        parser.feed(raw_html)
        values = []
        month_lookup = {name[:3].lower(): number for name, number in MONTHS.items()}
        for row in parser.rows:
            if not row:
                continue
            match = re.match(r"\s*(20\d{2})-([A-Za-z]{3})\s*$", row[0])
            if not match:
                continue
            year = int(match.group(1))
            month = month_lookup.get(match.group(2).lower())
            if not month:
                continue
            # EIA weekly series rows contain alternating date and value cells after the YYYY-Mmm label.
            for i in range(1, len(row) - 1, 2):
                day_match = re.match(r"\s*(\d{1,2})/(\d{1,2})\s*$", row[i])
                value = parse_number(row[i + 1])
                if day_match and value is not None:
                    try:
                        date_month, day = int(day_match.group(1)), int(day_match.group(2))
                        if date_month != month:
                            continue
                        parsed_date = dt.date(year, month, day)
                        if parsed_date > NOW.date():
                            continue
                        values.append((parsed_date, value))
                    except ValueError:
                        pass
        values.sort(key=lambda x: x[0])
        if len(values) < 2:
            raise ValueError("EIA weekly crude stock history has insufficient dated values")
        current_date, current = values[-1]
        previous = values[-2][1]
        plain = clean_text(raw_html)
        release_match = re.search(r"Release Date:\s*(\d{1,2}/\d{1,2}/\d{4})", plain, re.I)
        release_date = current_date.isoformat()
        if release_match:
            try:
                release_date = dt.datetime.strptime(release_match.group(1), "%m/%d/%Y").replace(tzinfo=dt.timezone.utc).isoformat()
            except Exception:
                pass
        return {
            "status": "available", "title": "U.S. Ending Stocks excluding SPR of Crude Oil",
            "data_week": current_date.isoformat(), "release_date": release_date,
            "url": url, "metric": {
                "value": current, "previous": previous, "prior_year": None,
                "unit": "thousand barrels",
                "mom_pct": pct_change(current, previous), "yoy_pct": None,
            },
            "message": "EIA官方周度原油库存序列（不含战略石油储备）；与前一周比较。",
        }
    except Exception as exc:
        print("WARN EIA crude stocks:", type(exc).__name__, str(exc))
        return {"status": "unavailable", "title": "EIA Commercial Crude Oil Stocks", "url": url,
                "message": f"EIA原油库存读取失败：{type(exc).__name__}: {exc}"}

def fetch_eia() -> dict:
    biodiesel = fetch_eia_biodiesel()
    crude = fetch_eia_crude_stocks()
    available = [x for x in [biodiesel, crude] if x.get("status") == "available"]
    return {
        "status": "available" if available else "unavailable",
        "biodiesel": biodiesel, "crude_stocks": crude,
        "title": "EIA生物柴油产量与商业原油库存",
        "release_date": max((x.get("release_date") for x in available if x.get("release_date")), default=None),
        "url": biodiesel.get("url"),
        "message": "EIA官方公开历史序列；生物柴油为月度、商业原油库存为周度，频率不同，不直接相加或混作同一供需指标。",
    }

# ---------------- Fundamental interpretation ----------------

def make_metric(value=None, previous=None, prior_year=None, unit=None):
    return {"value": value, "previous": previous, "prior_year": prior_year, "unit": unit,
            "mom_pct": pct_change(value, previous), "yoy_pct": pct_change(value, prior_year)}

def score_card(metrics: dict, rules: dict) -> dict:
    score, notes = 0, []
    for key, direction in rules.items():
        m = metrics.get(key) or {}
        current, previous = m.get("value"), m.get("previous")
        if current is None or previous is None or current == previous:
            continue
        change = current - previous
        if direction == "supply_bearish":
            points = -1 if change > 0 else 1
            reason = "增加偏空" if change > 0 else "减少偏多"
        else:
            points = 1 if change > 0 else -1
            reason = "增加偏多" if change > 0 else "减少偏空"
        score += points
        pct = m.get("mom_pct")
        notes.append(f"{key}环比{abs(pct):.2f}%（{reason}）" if pct is not None else f"{key}{reason}")
    if not notes:
        bias, detail = "数据待更新", "当前没有足够的连续官方数据可供比较。"
    elif score >= 2:
        bias, detail = "偏多基本面线索", "本期供需变化整体偏向收紧或需求改善；" + "；".join(notes[:3]) + "。"
    elif score <= -2:
        bias, detail = "偏空基本面线索", "本期供需变化整体偏向供应增加或需求走弱；" + "；".join(notes[:3]) + "。"
    else:
        bias, detail = "多空分化", "指标变化方向不一致，暂不形成单边判断；" + "；".join(notes[:3]) + "。"
    return {"bias": bias, "detail": detail, "score": score, "evidence": notes,
            "method": "仅比较同一官方报告中本期与上期估值；库存/产量/进口增加偏空，出口/压榨/消费/生物燃料用量增加偏多。"}

def build_fundamentals(previous_fund: dict | None) -> dict:
    wasde = latest_wasde()
    mpob = fetch_mpob()
    crop_progress = esmis_latest_release("Crop Progress", "CropProg", "NASS")
    crop_production = esmis_page_latest_report("crop-production", "Crop Production")
    export_sales = {
        "status": "link_only",
        "title": "USDA Weekly Export Sales",
        "release_date": None,
        "url": "https://www.fas.usda.gov/programs/export-sales-reporting-program",
        "message": "USDA FAS官方每周出口销售报告入口；当前看板未接入其需授权的数据查询接口，因此不显示未经核验的周度数量。",
    }
    eia = fetch_eia()
    commodities = {}
    wasde_map = wasde.get("commodities") or {}
    mapping = [
        ("soybeans", "美国大豆", {"production": "supply_bearish", "ending_stocks": "supply_bearish", "imports": "supply_bearish", "exports": "demand_bullish", "crush": "demand_bullish"}),
        ("soy_oil", "美国豆油", {"production": "supply_bearish", "ending_stocks": "supply_bearish", "imports": "supply_bearish", "exports": "demand_bullish", "biofuel_use": "demand_bullish", "domestic_use": "demand_bullish"}),
        ("soy_meal", "美国豆粕", {"production": "supply_bearish", "ending_stocks": "supply_bearish", "imports": "supply_bearish", "exports": "demand_bullish", "domestic_use": "demand_bullish"}),
    ]
    for key, label, rules in mapping:
        raw = wasde_map.get(key) or {}
        metrics = raw.get("metrics") or {}
        commodities[key] = {
            "label": label, "status": "available" if metrics else wasde.get("status", "unavailable"),
            "report_title": wasde.get("title"), "report_date": wasde.get("release_date"),
            "market_year": raw.get("market_year"), "unit": raw.get("unit"),
            "metrics": metrics, "bias": score_card(metrics, rules),
            "source_url": wasde.get("url"), "source_name": "USDA WASDE / ESMIS",
            "yoy_label": "较上年营销年度",
            "consensus": "未接入可追溯市场一致预期，不作预期差比较。",
        }
    energy_metrics = {}
    if (eia.get("biodiesel") or {}).get("metric"):
        energy_metrics["biodiesel_production"] = eia["biodiesel"]["metric"]
    if (eia.get("crude_stocks") or {}).get("metric"):
        energy_metrics["commercial_crude_stocks"] = eia["crude_stocks"]["metric"]
    commodities["energy"] = {
        "label": "能源与生物柴油", "status": eia.get("status", "unavailable"),
        "report_title": eia.get("title"), "report_date": eia.get("release_date"),
        "metrics": energy_metrics, "source_url": eia.get("url"),
        "period_label": "生物柴油数据月 " + str((eia.get("biodiesel") or {}).get("data_month") or "待更新") + "；原油库存周截至 " + str((eia.get("crude_stocks") or {}).get("data_week") or "待更新"),
        "source_name": "U.S. Energy Information Administration（EIA）",
        "bias": {"bias": "能源背景", "detail": "生物柴油产量可辅助观察豆油需求端；商业原油库存反映能源供需背景，不能直接等同于植物油需求变化。", "evidence": []},
        "consensus": "EIA为官方统计，不是市场一致预期。",
        "yoy_label": "同比",
    }
    old_history = (previous_fund or {}).get("mpob_history") or []
    old_mpob = (previous_fund or {}).get("commodities", {}).get("palm", {})
    if mpob.get("status") != "available" and old_mpob.get("metrics"):
        mpob = dict(old_mpob)
        mpob["status"] = "stale"
        mpob["message"] = "本轮未取得新的MPOB统计表，暂时保留上次成功读取的数据。"
    if mpob.get("status") in {"available", "stale"} and mpob.get("metrics"):
        if mpob.get("status") == "available":
            history_item = {"report_month": mpob.get("report_month"), "metrics": mpob.get("metrics"),
                            "report_date": mpob.get("release_date"), "url": mpob.get("url")}
            old_history = [x for x in old_history if x.get("report_month") != history_item["report_month"]]
            old_history.append(history_item)
            old_history = sorted(old_history, key=lambda x: x.get("report_month", ""))[-36:]
        prior = None
        try:
            year, month = map(int, mpob.get("report_month", "0-0").split("-"))
            prior = next((x for x in old_history if x.get("report_month") == f"{year-1}-{month:02d}"), None)
        except Exception:
            pass
        if prior:
            for k, m in mpob["metrics"].items():
                p = (prior.get("metrics") or {}).get(k, {}).get("value")
                m["prior_year"] = p
                m["yoy_pct"] = pct_change(m.get("value"), p)
        palm_rules = {"production_cpo": "supply_bearish", "total_stocks": "supply_bearish",
                      "imports": "supply_bearish", "exports": "demand_bullish"}
        mpob["label"] = "马来西亚棕榈油"
        mpob["bias"] = score_card(mpob["metrics"], palm_rules)
        mpob["consensus"] = "未接入可追溯市场一致预期，不作预期差比较。"
        mpob["source_name"] = "Malaysian Palm Oil Board（MPOB）"
        commodities["palm"] = mpob
    else:
        commodities["palm"] = {
            "label": "马来西亚棕榈油", "status": mpob.get("status", "unavailable"),
            "report_title": mpob.get("title"), "report_date": mpob.get("release_date"),
            "metrics": {}, "bias": score_card({}, {}),
            "source_url": mpob.get("url"), "source_name": "MPOB",
            "message": mpob.get("message", "等待官方统计表。"),
            "consensus": "未接入可追溯市场一致预期，不作预期差比较。",
        }
    source_reports = {
        "wasde": {k: wasde.get(k) for k in ["status", "title", "release_date", "url", "parser", "message"]},
        "mpob": {k: mpob.get(k) for k in ["status", "title", "report_month", "release_date", "url", "message"]},
        "nass_crop_progress": crop_progress,
        "nass_crop_production": crop_production,
        "usda_export_sales": export_sales,
        "eia": eia,
    }
    return {
        "updated_at": NOW.isoformat(),
        "commodities": commodities,
        "mpob_history": old_history,
        "reports": source_reports,
        "market_expectations": {"status": "not_available", "message": "尚无接入并可追溯的市场一致预期数据；不以新闻标题或单家机构预测冒充市场共识。"},
        "source_status": {
            "wasde": wasde.get("status"), "mpob": mpob.get("status"),
            "nass_crop_progress": crop_progress.get("status"),
            "nass_crop_production": crop_production.get("status"),
            "export_sales": export_sales.get("status"),
            "eia": eia.get("status"),
        },
        "method": "官方报告原始数值优先。环比为同一报告当前估值与上期估值比较；同比仅在可匹配上一年度同口径数据时计算。方向判断是规则化供需线索，不是价格预测。所有指标保留原报告单位。",
        "official_links": OFFICIAL_LINKS,
    }

# ---------------- tests and main ----------------

def self_test():
    assert parse_number("(3,469)") == -3469
    assert parse_number("1,234.5") == 1234.5
    assert pct_change(110, 100) == 10.0
    assert pct_change(90, 100) == -10.0
    assert pct_change(1, 0) is None
    assert parse_eia_date("12/04/26") == dt.date(2026, 12, 4)
    sample = {
        "ending_stocks": {"value": 90, "previous": 100, "mom_pct": -10},
        "exports": {"value": 120, "previous": 100, "mom_pct": 20},
    }
    scored = score_card(sample, {"ending_stocks": "supply_bearish", "exports": "demand_bullish"})
    assert scored["score"] == 2 and scored["bias"] == "偏多基本面线索"
    print("Self-tests passed.")

def main():
    if "--self-test" in sys.argv:
        self_test()
        return
    old_fund = {}
    try:
        old_fund = json.loads(FUND_OUT.read_text(encoding="utf-8"))
    except Exception:
        pass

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
        time.sleep(0.12)
    dedup, seen = [], set()
    for item in all_items:
        item["tag"] = classify(item)
        if not is_relevant(item):
            continue
        key = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", item["title"].lower())
        if key and key not in seen:
            seen.add(key)
            dedup.append(item)
    dedup.sort(key=lambda x: x.get("published_at") or "", reverse=True)
    news_data = build_news(dedup[:45], errors)

    fundamentals = build_fundamentals(old_fund)
    NEWS_OUT.write_text(json.dumps(news_data, ensure_ascii=False, indent=2), encoding="utf-8")
    FUND_OUT.write_text(json.dumps(fundamentals, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote news.json: {len(dedup[:45])} items; {len(errors)} feed errors")
    print("Fundamental source status:", json.dumps(fundamentals.get("source_status"), ensure_ascii=False))
    print("EIA details:", json.dumps(fundamentals.get("reports", {}).get("eia"), ensure_ascii=False)[:3000])
    for key, card in fundamentals.get("commodities", {}).items():
        print("FUNDAMENTAL", key, card.get("status"), card.get("bias", {}).get("bias"), list((card.get("metrics") or {}).keys()))
    print("Wrote fundamentals.json")

if __name__ == "__main__":
    main()
