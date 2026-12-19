import json
import hashlib
from datetime import datetime
from typing import Any, Dict, List
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

def scrape_css_feed(page_url: str, css_config_json: str, timeout: int = 15) -> List[Dict[str, Any]]:
    cfg = json.loads(css_config_json) if isinstance(css_config_json, str) else css_config_json
    item_sel = (cfg.get("item_selector") or "").strip()
    title_sel = (cfg.get("title_selector") or "").strip()
    link_sel = (cfg.get("link_selector") or "").strip()
    img_sel = (cfg.get("image_selector") or "").strip()
    summary_sel = (cfg.get("summary_selector") or "").strip()

    if not item_sel:
        return []

    resp = requests.get(page_url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    items = []
    for node in soup.select(item_sel)[:40]:
        t_el = node.select_one(title_sel) if title_sel else node
        title = t_el.get_text(" ", strip=True) if t_el else ""
        if not title:
            continue

        l_el = node.select_one(link_sel) if link_sel else (t_el if t_el and t_el.name == "a" else node.find("a"))
        href = l_el.get("href", "") if l_el else ""
        url = urljoin(page_url, href) if href else page_url

        img_url = ""
        if img_sel:
            i_el = node.select_one(img_sel)
            if i_el:
                img_url = urljoin(page_url, i_el.get("src") or i_el.get("data-src") or "")
        else:
            i_el = node.find("img")
            if i_el:
                img_url = urljoin(page_url, i_el.get("src") or i_el.get("data-src") or "")

        summary = ""
        if summary_sel:
            s_el = node.select_one(summary_sel)
            if s_el:
                summary = s_el.get_text(" ", strip=True)[:320]

        guid = hashlib.sha256(f"{url}|{title}".encode("utf-8")).hexdigest()[:24]
        items.append({
            "guid": guid,
            "title": title,
            "url": url,
            "author": "",
            "summary": summary,
            "content": summary,
            "image_url": img_url,
            "published_at": now_str,
            "is_short": False,
        })
    return items
