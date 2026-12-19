import re
from difflib import SequenceMatcher
from typing import Any, Dict, List
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
from Feed2VR.core import errlog

TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "fbclid", "gclid"}

def normalize_url(url: str) -> str:
    try:
        p = urlparse((url or "").strip())
        qs = [(k, v) for k, v in parse_qsl(p.query) if k.lower() not in TRACKING_PARAMS]
        return urlunparse((p.scheme.lower(), p.netloc.lower().replace("www.", ""), p.path.rstrip("/"), "", urlencode(qs), ""))
    except Exception:
        return (url or "").strip().lower()

def normalize_title(title: str) -> str:
    t = re.sub(r"[^a-z0-9\s]", " ", (title or "").lower())
    return re.sub(r"\s+", " ", t).strip()

def apply_mute_filters(articles: List[Dict[str, Any]], filters: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not filters:
        return articles
    out = []
    for art in articles:
        muted = False
        title = (art.get("title") or "").lower()
        summary = (art.get("summary") or "").lower()
        author = (art.get("author") or "").lower()
        url = (art.get("url") or "").lower()
        folder_id = art.get("folder_id")

        for flt in filters:
            if not flt.get("enabled", 1):
                continue
            scope = flt.get("scope_folder_id")
            if scope is not None and scope != folder_id:
                continue
            pat = (flt.get("pattern") or "").strip()
            if not pat:
                continue
            mtype = flt.get("match_type", "keyword")
            if mtype == "keyword":
                pl = pat.lower()
                if pl in title or pl in summary:
                    muted = True
                    break
            elif mtype == "regex":
                try:
                    if re.search(pat, art.get("title") or "", re.IGNORECASE) or re.search(pat, art.get("summary") or "", re.IGNORECASE):
                        muted = True
                        break
                except re.error as _e:
                    errlog.log("core/dedup.py:apply_mute_filters", _e)
            elif mtype == "domain":
                if pat.lower() in url:
                    muted = True
                    break
            elif mtype == "author":
                if pat.lower() in author:
                    muted = True
                    break
        if not muted:
            out.append(art)
    return out

def deduplicate_articles(articles: List[Dict[str, Any]], threshold: float = 0.72) -> List[Dict[str, Any]]:
    kept: List[Dict[str, Any]] = []
    seen_urls: Dict[str, int] = {}
    seen_titles: List[tuple] = []

    for art in articles:
        art = dict(art)
        art["similar_count"] = 0
        art["similar_items"] = []
        nurl = normalize_url(art.get("url", ""))
        ntitle = normalize_title(art.get("title", ""))

        matched_idx = None
        if nurl and nurl in seen_urls:
            matched_idx = seen_urls[nurl]
        elif len(ntitle) >= 18:
            for idx, prev_title in seen_titles:
                if abs(len(ntitle) - len(prev_title)) > max(len(ntitle), len(prev_title)) * 0.45:
                    continue
                if SequenceMatcher(None, ntitle, prev_title).ratio() >= threshold:
                    matched_idx = idx
                    break

        if matched_idx is not None:
            kept[matched_idx]["similar_count"] += 1
            kept[matched_idx]["similar_items"].append(art)
        else:
            idx = len(kept)
            kept.append(art)
            if nurl:
                seen_urls[nurl] = idx
            if len(ntitle) >= 18:
                seen_titles.append((idx, ntitle))

    return kept
