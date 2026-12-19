"""Briefing data layer (pure sqlite3, no Qt): stories = the same news from several sources, scored by interests.
Used by the Briefing window (UI) and by MyFactory (background build + local-AI summaries)."""
import difflib
import hashlib
import math
import os
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta

SCHEMA = """
CREATE TABLE IF NOT EXISTS briefing_story (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL, snippet TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
    summarised INTEGER NOT NULL DEFAULT 0,         -- 0 = waiting for local AI, 1 = done, 2 = AI unavailable
    score REAL NOT NULL DEFAULT 0, n_sources INTEGER NOT NULL DEFAULT 1,
    first_at TEXT, updated_at TEXT,
    state TEXT NOT NULL DEFAULT 'new',              -- new | read | saved | sent | muted
    kind TEXT NOT NULL DEFAULT 'news'               -- news | newsletter
);
CREATE TABLE IF NOT EXISTS briefing_item (
    story_id INTEGER NOT NULL, article_id INTEGER NOT NULL UNIQUE,
    url TEXT, source TEXT, title TEXT, published_at TEXT
);
CREATE TABLE IF NOT EXISTS briefing_signal (       -- from the window; MyFactory writes them into Interests.md
    id INTEGER PRIMARY KEY AUTOINCREMENT, term TEXT NOT NULL, weight REAL NOT NULL, kind TEXT NOT NULL DEFAULT 'topic',
    at TEXT NOT NULL, applied INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_bitem_story ON briefing_item(story_id);
CREATE INDEX IF NOT EXISTS idx_bstory_score ON briefing_story(state, score DESC);
"""

EXCLUDED_FOLDERS = {"youtube", "trailers"}
STOP = set("this that with from have will been were their about after into over more than what when they your which would could there also says said new".split())


def connect(db_path):
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.executescript(SCHEMA)
    return conn


def norm(text):
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", t)


def tokens(title):
    return {w for w in norm(title).split() if len(w) >= 4 and w not in STOP}


def similar(a, b):
    ta, tb = a["tok"], b["tok"]
    inter = len(ta & tb)
    if inter >= 3 and inter / max(1, len(ta | tb)) >= 0.5:
        return True
    if inter < 2:          # cheap exit: titles with fewer than 2 shared words are not the same story
        return False
    return difflib.SequenceMatcher(None, a["norm"], b["norm"]).ratio() >= 0.8


def parse_interests(path):
    """Interests.md -> (topics {term: weight}, avoid {term: weight}, sources {name: weight})."""
    topics, avoid, sources = {}, {}, {}
    if not path or not os.path.exists(path):
        return topics, avoid, sources
    section = ""
    for ln in open(path, encoding="utf-8"):
        if ln.startswith("## "):
            section = ln[3:].strip().lower(); continue
        m = re.match(r"\s*-\s+(.+?)(?:\s+\(([+-]?\d+(?:\.\d+)?)\))?\s*$", ln)
        if not m: continue
        term, w = m.group(1).strip().lower(), m.group(2)
        if section.startswith("topic"):
            topics[term] = float(w) if w else 2.0
        elif section.startswith("avoid"):
            avoid[term] = float(w) if w else -3.0
        elif section.startswith("source"):
            sources[term] = float(w) if w else 1.0
        elif section.startswith("signal"):
            (topics if (float(w) if w else 1) >= 0 else avoid)[term] = float(w) if w else 1.0
    return topics, avoid, sources


def score_story(title, text, n_sources, newest, sources, kind, interests):
    topics, avoid, srcw = interests
    blob = norm(title + " " + text)
    s = 0.0
    for term, w in {**topics, **avoid}.items():
        if norm(term).strip() and re.search(r"\b" + re.escape(norm(term).strip()), blob):
            s += w
    s += 1.5 * math.log2(max(1, n_sources))
    for src in sources:
        s += srcw.get(src.lower(), 0)
    if kind == "newsletter":
        s += 1.0
    try:
        age_h = (datetime.now() - datetime.strptime(newest[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
        s += max(0.0, 2.0 - age_h / 24)
    except Exception:
        pass
    return round(s, 2)


def _muted(title, url, filters):
    t = norm(title)
    for f in filters:
        p = (f["pattern"] or "").strip()
        if not p: continue
        mt = f.get("match_type", "keyword")
        try:
            if mt == "regex" and re.search(p, title or "", re.I): return True
            if mt == "domain" and p.lower() in (url or "").lower(): return True
            if mt in ("keyword", "phrase") and norm(p).strip() and norm(p).strip() in t: return True
        except re.error:
            pass
    return False


def build_stories(conn, interests, hours=72, max_articles=1500):
    """Group recent unread articles into stories; keep story ids stable. Returns (stories_touched, new_stories)."""
    cutoff = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute("""
        SELECT a.id, a.title, a.url, a.summary, a.content, a.published_at, a.fetched_at, f.title AS source, f.feed_type, fo.name AS folder
        FROM articles a JOIN feeds f ON f.id = a.feed_id JOIN folders fo ON fo.id = f.folder_id
        WHERE fo.is_archived = 0 AND f.is_muted = 0 AND a.is_read = 0 AND a.is_short = 0
          AND COALESCE(NULLIF(a.published_at,''), a.fetched_at) >= ?
        ORDER BY a.id DESC LIMIT ?""", (cutoff, max_articles)).fetchall()
    filters = [dict(r) for r in conn.execute("SELECT * FROM mute_filters WHERE enabled=1").fetchall()]
    arts = []
    for r in rows:
        fl = (r["folder"] or "").lower()
        if fl in EXCLUDED_FOLDERS or fl.startswith("z.") or _muted(r["title"], r["url"], filters):
            continue
        d = dict(r); d["norm"] = norm(r["title"]); d["tok"] = tokens(r["title"])
        d["when"] = r["published_at"] or r["fetched_at"]
        arts.append(d)
    # union-find grouping
    parent = list(range(len(arts)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]; i = parent[i]
        return i
    for i in range(len(arts)):
        for j in range(i + 1, len(arts)):
            if arts[i]["source"] != arts[j]["source"] and similar(arts[i], arts[j]):
                parent[find(j)] = find(i)
    groups = {}
    for i, a in enumerate(arts):
        groups.setdefault(find(i), []).append(a)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_n = 0
    for members in groups.values():
        ids = [m["id"] for m in members]
        q = ",".join("?" * len(ids))
        old = [r[0] for r in conn.execute(f"SELECT DISTINCT story_id FROM briefing_item WHERE article_id IN ({q})", ids)]
        members.sort(key=lambda m: len(m["summary"] or "") + len(m["content"] or ""), reverse=True)
        lead = members[0]
        snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", lead["summary"] or lead["content"] or "")).strip()[:260]
        kind = "newsletter" if all(m["feed_type"] == "newsletter" for m in members) else "news"
        newest = max(m["when"] for m in members)
        text = " ".join((m["summary"] or "")[:400] for m in members)
        sc = score_story(lead["title"], text, len({m["source"] for m in members}), newest, {m["source"] for m in members}, kind, interests)
        if old:
            sid = min(old)
            for o in old:
                if o != sid:
                    conn.execute("UPDATE briefing_item SET story_id=? WHERE story_id=?", (sid, o))
                    conn.execute("DELETE FROM briefing_story WHERE id=?", (o,))
            conn.execute("UPDATE briefing_story SET snippet=?, score=?, n_sources=?, updated_at=?, kind=? WHERE id=?",
                         (snippet, sc, len({m['source'] for m in members}), now, kind, sid))
        else:
            sid = conn.execute("INSERT INTO briefing_story(title,snippet,score,n_sources,first_at,updated_at,kind) VALUES(?,?,?,?,?,?,?)",
                               (lead["title"], snippet, sc, len({m['source'] for m in members}), now, now, kind)).lastrowid
            new_n += 1
        for m in members:
            conn.execute("INSERT OR REPLACE INTO briefing_item(story_id,article_id,url,source,title,published_at) VALUES(?,?,?,?,?,?)",
                         (sid, m["id"], m["url"], m["source"], m["title"], m["when"]))
    # forget stories older than 5 days that were never touched
    old_cut = (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S")
    gone = [r[0] for r in conn.execute("SELECT id FROM briefing_story WHERE updated_at < ? AND state IN ('new','read','muted')", (old_cut,))]
    for g in gone:
        conn.execute("DELETE FROM briefing_item WHERE story_id=?", (g,)); conn.execute("DELETE FROM briefing_story WHERE id=?", (g,))
    conn.commit()
    return len(groups), new_n


def list_stories(conn, include_read=False, limit=200):
    where = "state IN ('new','saved','sent')" if not include_read else "state != 'muted'"
    return [dict(r) for r in conn.execute(
        f"SELECT * FROM briefing_story WHERE {where} ORDER BY score DESC, updated_at DESC LIMIT ?", (limit,))]


def story_items(conn, story_id):
    return [dict(r) for r in conn.execute("SELECT * FROM briefing_item WHERE story_id=? ORDER BY published_at", (story_id,))]


def set_state(conn, story_id, state):
    conn.execute("UPDATE briefing_story SET state=? WHERE id=?", (state, story_id)); conn.commit()


def add_signal(conn, term, weight, kind="topic"):
    conn.execute("INSERT INTO briefing_signal(term,weight,kind,at) VALUES(?,?,?,?)",
                 (term.strip().lower(), weight, kind, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))); conn.commit()


def key_terms(title, n=3):
    """Words of a title that best describe it (longest first), for 'more like this' / 'mute topic'."""
    ws = sorted(tokens(title), key=len, reverse=True)
    return ws[:n]
