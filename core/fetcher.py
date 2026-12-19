import hashlib
import html
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import feedparser
import requests
from bs4 import BeautifulSoup

from Feed2VR.core.db import AppDatabase
from Feed2VR.core.paths import THUMBS_DIR
from Feed2VR.core.rss_builder import scrape_css_feed
from Feed2VR.core import errlog

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.8",
}

YT_VID_RE = re.compile(r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)([A-Za-z0-9_-]{11})")

def clean_html_text(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    if "<" in text and ">" in text:
        soup = BeautifulSoup(text, "lxml")
        text = soup.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()

def extract_image_from_entry(entry: Any, url: str) -> str:
    thumbs = entry.get("media_thumbnail") or []
    if thumbs and isinstance(thumbs, list) and thumbs[0].get("url"):
        return thumbs[0]["url"]

    media = entry.get("media_content") or []
    for m in media:
        if m.get("url") and ("image" in (m.get("type") or "") or m.get("medium") == "image" or re.search(r"\.(jpg|jpeg|png|webp)", m.get("url", ""), re.I)):
            return m["url"]

    for enc in entry.get("enclosures") or []:
        if "image" in (enc.get("type") or "") and enc.get("href"):
            return enc["href"]

    m = YT_VID_RE.search(url or "")
    if m:
        return f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"

    html_blobs = []
    if entry.get("content"):
        for c in entry["content"]:
            if c.get("value"):
                html_blobs.append(c["value"])
    if entry.get("summary"):
        html_blobs.append(entry["summary"])
    for blob in html_blobs:
        if "<img" in blob.lower():
            soup = BeautifulSoup(blob, "lxml")
            for img in soup.find_all("img"):
                src = img.get("src") or img.get("data-src") or ""
                if src and not src.startswith("data:") and "1x1" not in src and "pixel" not in src.lower():
                    return src
    return ""

def fetch_og_image(article_url: str, timeout: int = 6) -> str:
    try:
        resp = requests.get(article_url, headers=HEADERS, timeout=timeout, stream=True)
        if resp.status_code != 200:
            return ""
        chunk = b""
        for part in resp.iter_content(chunk_size=8192):
            chunk += part
            if len(chunk) >= 65536 or b"</head>" in chunk.lower():
                break
        resp.close()
        soup = BeautifulSoup(chunk.decode("utf-8", errors="ignore"), "lxml")
        for prop in ("og:image", "twitter:image", "twitter:image:src"):
            tag = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
            if tag and tag.get("content"):
                return tag["content"].strip()
    except Exception as _e:
        errlog.log("core/fetcher.py:fetch_og_image", _e)
    return ""

def parse_entry_date(entry: Any) -> str:
    for field in ("published_parsed", "updated_parsed"):
        st = entry.get(field)
        if st:
            try:
                return datetime(*st[:6]).strftime("%Y-%m-%d %H:%M:%S")
            except Exception as _e:
                errlog.log("core/fetcher.py:parse_entry_date", _e)
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

def is_youtube_short(title: str, url: str) -> bool:
    u = (url or "").lower()
    t = (title or "").lower()
    if "/shorts/" in u:
        return True
    if "#shorts" in t or "#short" in t:
        return True
    return False

def fetch_single_feed(feed: Dict[str, Any], og_fallback: bool = True, ignore_cache_headers: bool = False) -> Tuple[int, str, str, str, List[Dict[str, Any]]]:
    url = feed["xml_url"]
    if feed.get("feed_type") == "newsletter":   # filled by MyFactory from Gmail, nothing to fetch here
        return 200, "", "", "", []
    if feed.get("feed_type") == "css":
        try:
            items = scrape_css_feed(url, feed.get("css_config", "{}"))
            return 200, "", "", "", items
        except Exception as e:
            return 0, str(e), "", "", []

    req_headers = dict(HEADERS)
    if not ignore_cache_headers:
        if feed.get("etag"):
            req_headers["If-None-Match"] = feed["etag"]
        if feed.get("last_modified"):
            req_headers["If-Modified-Since"] = feed["last_modified"]

    try:
        resp = requests.get(url, headers=req_headers, timeout=15)
        if resp.status_code == 304:
            return 304, "", feed.get("etag", ""), feed.get("last_modified", ""), []
        if resp.status_code >= 400:
            return resp.status_code, f"HTTP {resp.status_code}", "", "", []

        parsed = feedparser.parse(resp.content)
        if parsed.bozo and not parsed.entries:
            return resp.status_code, f"Invalid feed XML ({parsed.bozo_exception})", "", "", []

        etag = resp.headers.get("ETag", "")
        last_mod = resp.headers.get("Last-Modified", "")
        items = []
        og_budget = 4

        for entry in (parsed.entries or [])[:40]:
            link = (entry.get("link") or "").strip()
            raw_title = entry.get("title") or "Untitled"
            title = clean_html_text(raw_title) or "Untitled"
            guid = (entry.get("id") or link or hashlib.sha256(title.encode("utf-8")).hexdigest()[:24]).strip()
            summary = clean_html_text(entry.get("summary") or entry.get("description") or "")[:360]
            content = ""
            if entry.get("content"):
                content = clean_html_text(entry["content"][0].get("value") or "")
            if not content:
                content = summary
            author = clean_html_text(entry.get("author") or "")
            pub_at = parse_entry_date(entry)
            img_url = extract_image_from_entry(entry, link)

            if not img_url and og_fallback and og_budget > 0 and link and "youtube.com" not in link:
                img_url = fetch_og_image(link)
                og_budget -= 1

            items.append({
                "guid": guid,
                "title": title,
                "url": link,
                "author": author,
                "summary": summary,
                "content": content,
                "image_url": img_url,
                "published_at": pub_at,
                "is_short": is_youtube_short(title, link),
            })

        return resp.status_code, "", etag, last_mod, items
    except Exception as e:
        return 0, str(e), "", "", []

def get_cached_thumb_path(image_url: str) -> str:
    h = hashlib.sha256(image_url.encode("utf-8")).hexdigest()[:24]
    return os.path.join(THUMBS_DIR, f"{h}.jpg")

def download_thumbnail(image_url: str) -> Optional[str]:
    if not image_url:
        return None
    path = get_cached_thumb_path(image_url)
    if os.path.exists(path) and os.path.getsize(path) > 200:
        return path
    try:
        resp = requests.get(image_url, headers=HEADERS, timeout=8)
        if resp.status_code == 200 and len(resp.content) > 200:
            with open(path, "wb") as f:
                f.write(resp.content)
            return path
    except Exception as _e:
        errlog.log("core/fetcher.py:download_thumbnail", _e)
    return None

MAX_PARALLEL_FEEDS = 6      # feeds fetched at once overall
MAX_PARALLEL_PER_SITE = 2   # feeds fetched at once from the same site (throttled polling)


def _site_of(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _fetch_throttled(site_slots: Dict[str, threading.Semaphore], feed: Dict[str, Any],
                     og_fallback: bool, ignore_cache_headers: bool):
    """Same as fetch_single_feed, but waits while 2 feeds from the same site are in flight
    (about 200 YouTube channels share one host)."""
    with site_slots[_site_of(feed.get("xml_url", ""))]:
        return fetch_single_feed(feed, og_fallback, ignore_cache_headers)


def refresh_feeds_batch(
    db: AppDatabase,
    feeds: List[Dict[str, Any]],
    og_fallback: bool = True,
    ignore_cache_headers: bool = False,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[int, int]:
    total = len(feeds)
    if total == 0:
        return 0, 0
    done = 0
    total_added = 0
    errors = 0

    site_slots = {_site_of(fd.get("xml_url", "")): threading.Semaphore(MAX_PARALLEL_PER_SITE) for fd in feeds}
    # Interleave sites so the workers rarely wait on the same site's slots.
    by_site: Dict[str, List[Dict[str, Any]]] = {}
    for fd in feeds:
        by_site.setdefault(_site_of(fd.get("xml_url", "")), []).append(fd)
    queues = list(by_site.values())
    feeds = []
    while queues:
        feeds.extend(q.pop(0) for q in queues)
        queues = [q for q in queues if q]
    with ThreadPoolExecutor(max_workers=MAX_PARALLEL_FEEDS) as pool:
        fut_map = {pool.submit(_fetch_throttled, site_slots, fd, og_fallback, ignore_cache_headers): fd for fd in feeds}
        for fut in as_completed(fut_map):
            if cancel_check and cancel_check():
                break
            fd = fut_map[fut]
            done += 1
            try:
                status, err, etag, last_mod, items = fut.result()
                last_pub = max((it["published_at"] for it in items), default="")
                if items:
                    total_added += db.upsert_articles(fd["id"], items)
                db.update_feed_fetch_status(fd["id"], status, err, etag, last_mod, last_pub)
                if err:
                    errors += 1
            except Exception as e:
                db.update_feed_fetch_status(fd["id"], 0, str(e))
                errors += 1
            if progress_cb:
                progress_cb(done, total, fd["title"])

    days = int(db.get_setting("retention_days", 15))
    db.prune_old_read_articles(days)
    return total_added, errors
