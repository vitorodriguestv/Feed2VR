import json
import os
import sqlite3
import time
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from Feed2VR.core import errlog
from Feed2VR.core.paths import DB_PATH

DEFAULT_SETTINGS = {
    "refresh_on_startup": True,
    "refresh_timer_enabled": True,
    "refresh_interval_min": 30,
    "retention_days": 15,
    "scroll_mark_read": True,
    "hide_youtube_shorts": True,
    "dedup_enabled": True,
    "dedup_threshold": 0.72,
    "og_image_fallback": True,
    "middle_click_tab_queue": True,
    "audit_inactive_months": 6,
    "default_view_mode": "cards",
    "reader_font_size": 15,
    "chrome_path": "",
    "obsidian_folder": os.path.join(os.path.expanduser("~"), "Documents", "Feed2VR"),
    "window_geometry": "",
    "window_maximized": False,
    "splitter_sizes": [240, 1040],
}

READ_LATER = "Read Later"


class AppDatabase:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._lock = threading.RLock()
        self._set_journal_mode()
        self._init_db()

    def _set_journal_mode(self):
        """OneDrive guard (from TL2VR): WAL files synced mid-write can be damaged
        or duplicated as conflict copies, so cloud-synced paths use DELETE.
        The journal mode is stored in the database file, so it is set once here."""
        p = os.path.abspath(self.db_path).lower()
        self._cloud = cloud = any(k in p for k in ("onedrive", "dropbox", "icloud", "google drive"))
        conn = sqlite3.connect(self.db_path, timeout=60.0)
        try:
            conn.execute("PRAGMA busy_timeout=60000;")
            conn.execute("PRAGMA journal_mode=DELETE;" if cloud else "PRAGMA journal_mode=WAL;")
        except sqlite3.Error as e:
            errlog.log("core/db.py:AppDatabase._set_journal_mode", e)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=60.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=60000;")
        # FULL on cloud paths: with journal DELETE, NORMAL can damage the file on a power cut.
        conn.execute("PRAGMA synchronous=FULL;" if self._cloud else "PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _execute_retry(self, fn):
        last_err = None
        for attempt in range(5):
            try:
                with self._lock:
                    conn = self._connect()
                    try:
                        res = fn(conn)
                        conn.commit()
                        return res
                    finally:
                        conn.close()
            except sqlite3.OperationalError as e:
                last_err = e
                if "locked" in str(e).lower() or "busy" in str(e).lower():
                    time.sleep(0.15 * (attempt + 1))
                else:
                    raise
        raise last_err

    def _init_db(self):
        def _setup(conn):
            conn.executescript("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_archived INTEGER NOT NULL DEFAULT 0,
                is_favorite INTEGER NOT NULL DEFAULT 0,
                view_mode TEXT NOT NULL DEFAULT 'cards',
                refresh_interval_min INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS feeds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                folder_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                xml_url TEXT NOT NULL,
                html_url TEXT DEFAULT '',
                feed_type TEXT NOT NULL DEFAULT 'rss',
                css_config TEXT DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                etag TEXT DEFAULT '',
                last_modified TEXT DEFAULT '',
                last_fetch_at TEXT DEFAULT '',
                last_pub_at TEXT DEFAULT '',
                last_status INTEGER DEFAULT 0,
                last_error TEXT DEFAULT '',
                is_muted INTEGER NOT NULL DEFAULT 0,
                custom_refresh_min INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(folder_id) REFERENCES folders(id) ON DELETE CASCADE,
                UNIQUE(folder_id, xml_url)
            );

            CREATE TABLE IF NOT EXISTS articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                feed_id INTEGER NOT NULL,
                guid TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                author TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                content TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                published_at TEXT NOT NULL,
                fetched_at TEXT NOT NULL,
                is_read INTEGER NOT NULL DEFAULT 0,
                read_at TEXT DEFAULT '',
                is_short INTEGER NOT NULL DEFAULT 0,
                dedup_group TEXT DEFAULT '',
                FOREIGN KEY(feed_id) REFERENCES feeds(id) ON DELETE CASCADE,
                UNIQUE(feed_id, guid)
            );

            CREATE TABLE IF NOT EXISTS tab_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id INTEGER DEFAULT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                feed_title TEXT DEFAULT '',
                folder_name TEXT DEFAULT '',
                added_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_articles_feed ON articles(feed_id);
            CREATE INDEX IF NOT EXISTS idx_articles_pub ON articles(published_at DESC);
            CREATE INDEX IF NOT EXISTS idx_articles_read ON articles(is_read);
            CREATE INDEX IF NOT EXISTS idx_articles_url ON articles(url);

            CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
                title, summary, author, content='articles', content_rowid='id'
            );

            CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
                INSERT INTO articles_fts(rowid, title, summary, author)
                VALUES (new.id, new.title, new.summary, new.author);
            END;
            CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
                INSERT INTO articles_fts(articles_fts, rowid, title, summary, author)
                VALUES ('delete', old.id, old.title, old.summary, old.author);
            END;
            CREATE TRIGGER IF NOT EXISTS articles_au AFTER UPDATE ON articles BEGIN
                INSERT INTO articles_fts(articles_fts, rowid, title, summary, author)
                VALUES ('delete', old.id, old.title, old.summary, old.author);
                INSERT INTO articles_fts(rowid, title, summary, author)
                VALUES (new.id, new.title, new.summary, new.author);
            END;

            -- 0.4: Read Later and boards. Items keep a copy of the article, so they
            -- survive the 15-day clean-up and a removed feed.
            CREATE TABLE IF NOT EXISTS boards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_system INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS board_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                board_id INTEGER NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                author TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                content TEXT DEFAULT '',
                image_url TEXT DEFAULT '',
                feed_title TEXT DEFAULT '',
                folder_name TEXT DEFAULT '',
                published_at TEXT DEFAULT '',
                added_at TEXT NOT NULL,
                FOREIGN KEY(board_id) REFERENCES boards(id) ON DELETE CASCADE,
                UNIQUE(board_id, url)
            );
            CREATE INDEX IF NOT EXISTS idx_board_items_url ON board_items(url);

            CREATE TABLE IF NOT EXISTS mute_filters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pattern TEXT NOT NULL,
                match_type TEXT NOT NULL DEFAULT 'keyword',
                scope_folder_id INTEGER DEFAULT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            """)
            # Migration safeguard if upgrading an older DB without feeds.sort_order
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(feeds)").fetchall()]
            if "sort_order" not in cols:
                conn.execute("ALTER TABLE feeds ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")

            conn.execute(
                "INSERT OR IGNORE INTO boards(name, sort_order, is_system, created_at) VALUES (?, 0, 1, ?)",
                (READ_LATER, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            )

            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (k, json.dumps(v))
                )
        self._execute_retry(_setup)

    # --- Settings ---
    def get_setting(self, key: str, default: Any = None) -> Any:
        def _q(conn):
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            if row is None:
                return DEFAULT_SETTINGS.get(key, default)
            return json.loads(row["value"])
        return self._execute_retry(_q)

    def set_setting(self, key: str, value: Any):
        def _q(conn):
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value))
            )
        self._execute_retry(_q)

    def get_all_settings(self) -> Dict[str, Any]:
        def _q(conn):
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            out = dict(DEFAULT_SETTINGS)
            for r in rows:
                try:
                    out[r["key"]] = json.loads(r["value"])
                except Exception as _e:
                    errlog.log("core/db.py:AppDatabase.get_all_settings._q", _e)
            return out
        return self._execute_retry(_q)

    # --- Folders ---
    def get_folders(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        def _q(conn):
            where = "" if include_archived else "WHERE f.is_archived = 0"
            rows = conn.execute(f"""
                SELECT f.*,
                       (SELECT COUNT(*) FROM articles a
                        JOIN feeds fd ON fd.id = a.feed_id
                        WHERE fd.folder_id = f.id AND a.is_read = 0) AS unread_count,
                       (SELECT COUNT(*) FROM feeds fd WHERE fd.folder_id = f.id) AS feed_count
                FROM folders f
                {where}
                ORDER BY f.is_favorite DESC, f.sort_order ASC, f.name COLLATE NOCASE ASC
            """).fetchall()
            return [dict(r) for r in rows]
        return self._execute_retry(_q)

    def add_folder(self, name: str, is_archived: int = 0) -> int:
        def _q(conn):
            row = conn.execute("SELECT id FROM folders WHERE name=?", (name,)).fetchone()
            if row:
                return row["id"]
            mx = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM folders").fetchone()["m"]
            cur = conn.execute(
                "INSERT INTO folders(name, sort_order, is_archived) VALUES (?, ?, ?)",
                (name, mx + 1, is_archived)
            )
            return cur.lastrowid
        return self._execute_retry(_q)

    def rename_folder(self, folder_id: int, new_name: str):
        self._execute_retry(lambda c: c.execute("UPDATE folders SET name=? WHERE id=?", (new_name, folder_id)))

    def set_folder_archived(self, folder_id: int, archived: bool):
        self._execute_retry(lambda c: c.execute("UPDATE folders SET is_archived=? WHERE id=?", (1 if archived else 0, folder_id)))

    def set_folder_favorite(self, folder_id: int, fav: bool):
        self._execute_retry(lambda c: c.execute("UPDATE folders SET is_favorite=? WHERE id=?", (1 if fav else 0, folder_id)))

    def set_folder_view_mode(self, folder_id: int, mode: str):
        self._execute_retry(lambda c: c.execute("UPDATE folders SET view_mode=? WHERE id=?", (mode, folder_id)))

    def delete_folder(self, folder_id: int):
        self._execute_retry(lambda c: c.execute("DELETE FROM folders WHERE id=?", (folder_id,)))

    def save_folder_order(self, folder_ids: List[int]):
        def _q(conn):
            for idx, fid in enumerate(folder_ids):
                conn.execute("UPDATE folders SET sort_order=? WHERE id=?", (idx, fid))
        self._execute_retry(_q)

    def sort_folders_alphabetically(self):
        def _q(conn):
            rows = conn.execute("SELECT id FROM folders ORDER BY is_favorite DESC, name COLLATE NOCASE ASC").fetchall()
            for idx, r in enumerate(rows):
                conn.execute("UPDATE folders SET sort_order=? WHERE id=?", (idx, r["id"]))
        self._execute_retry(_q)

    def reorder_folder(self, folder_id: int, direction: str):
        def _q(conn):
            rows = conn.execute("SELECT id FROM folders WHERE is_archived=0 ORDER BY is_favorite DESC, sort_order ASC, name COLLATE NOCASE ASC").fetchall()
            ids = [r["id"] for r in rows]
            if folder_id not in ids:
                return
            idx = ids.index(folder_id)
            if direction == "up" and idx > 0:
                ids[idx - 1], ids[idx] = ids[idx], ids[idx - 1]
            elif direction == "down" and idx < len(ids) - 1:
                ids[idx + 1], ids[idx] = ids[idx], ids[idx + 1]
            elif direction == "top":
                ids.insert(0, ids.pop(idx))
            elif direction == "bottom":
                ids.append(ids.pop(idx))
            for pos, fid in enumerate(ids):
                conn.execute("UPDATE folders SET sort_order=? WHERE id=?", (pos, fid))
        self._execute_retry(_q)

    # --- Feeds ---
    def get_feeds(self, folder_id: Optional[int] = None, include_archived: bool = False) -> List[Dict[str, Any]]:
        def _q(conn):
            conds = []
            params = []
            if folder_id is not None:
                conds.append("fd.folder_id = ?")
                params.append(folder_id)
            if not include_archived:
                conds.append("fl.is_archived = 0")
            where = ("WHERE " + " AND ".join(conds)) if conds else ""
            rows = conn.execute(f"""
                SELECT fd.*, fl.name AS folder_name, fl.is_archived AS folder_archived,
                       (SELECT COUNT(*) FROM articles a WHERE a.feed_id = fd.id AND a.is_read = 0) AS unread_count,
                       (SELECT MAX(a.published_at) FROM articles a WHERE a.feed_id = fd.id) AS latest_article_at
                FROM feeds fd
                JOIN folders fl ON fl.id = fd.folder_id
                {where}
                ORDER BY fd.sort_order ASC, fd.title COLLATE NOCASE ASC
            """, params).fetchall()
            return [dict(r) for r in rows]
        return self._execute_retry(_q)

    def add_feed(self, folder_id: int, title: str, xml_url: str, html_url: str = "", feed_type: str = "rss", css_config: str = "") -> int:
        def _q(conn):
            mx = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM feeds WHERE folder_id=?", (folder_id,)).fetchone()["m"]
            cur = conn.execute("""
                INSERT INTO feeds(folder_id, title, xml_url, html_url, feed_type, css_config, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(folder_id, xml_url) DO UPDATE SET
                    title=excluded.title,
                    html_url=CASE WHEN excluded.html_url != '' THEN excluded.html_url ELSE feeds.html_url END
            """, (folder_id, title.strip(), xml_url.strip(), html_url.strip(), feed_type, css_config, mx + 1))
            return cur.lastrowid
        return self._execute_retry(_q)

    def update_feed(self, feed_id: int, title: str, xml_url: str, folder_id: int, custom_refresh_min: int = 0):
        self._execute_retry(lambda c: c.execute(
            "UPDATE feeds SET title=?, xml_url=?, folder_id=?, custom_refresh_min=? WHERE id=?",
            (title.strip(), xml_url.strip(), folder_id, custom_refresh_min, feed_id)
        ))

    def delete_feed(self, feed_id: int):
        self._execute_retry(lambda c: c.execute("DELETE FROM feeds WHERE id=?", (feed_id,)))

    def save_feed_order(self, folder_id: int, feed_ids: List[int]):
        def _q(conn):
            for idx, fid in enumerate(feed_ids):
                conn.execute("UPDATE feeds SET folder_id=?, sort_order=? WHERE id=?", (folder_id, idx, fid))
        self._execute_retry(_q)

    def sort_feeds_alphabetically(self, folder_id: Optional[int] = None):
        def _q(conn):
            if folder_id is not None:
                fids = [folder_id]
            else:
                fids = [r["id"] for r in conn.execute("SELECT id FROM folders").fetchall()]
            for fid in fids:
                rows = conn.execute("SELECT id FROM feeds WHERE folder_id=? ORDER BY title COLLATE NOCASE ASC", (fid,)).fetchall()
                for idx, r in enumerate(rows):
                    conn.execute("UPDATE feeds SET sort_order=? WHERE id=?", (idx, r["id"]))
        self._execute_retry(_q)

    def reorder_feed(self, folder_id: int, feed_id: int, direction: str):
        def _q(conn):
            rows = conn.execute("SELECT id FROM feeds WHERE folder_id=? ORDER BY sort_order ASC, title COLLATE NOCASE ASC", (folder_id,)).fetchall()
            ids = [r["id"] for r in rows]
            if feed_id not in ids:
                return
            idx = ids.index(feed_id)
            if direction == "up" and idx > 0:
                ids[idx - 1], ids[idx] = ids[idx], ids[idx - 1]
            elif direction == "down" and idx < len(ids) - 1:
                ids[idx + 1], ids[idx] = ids[idx], ids[idx + 1]
            for pos, fid in enumerate(ids):
                conn.execute("UPDATE feeds SET sort_order=? WHERE id=?", (pos, fid))
        self._execute_retry(_q)

    def update_feed_fetch_status(self, feed_id: int, status: int, error: str = "", etag: str = "", last_modified: str = "", last_pub_at: str = ""):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        def _q(conn):
            conn.execute("""
                UPDATE feeds SET
                    last_fetch_at = ?,
                    last_status = ?,
                    last_error = ?,
                    etag = CASE WHEN ? != '' THEN ? ELSE etag END,
                    last_modified = CASE WHEN ? != '' THEN ? ELSE last_modified END,
                    last_pub_at = CASE WHEN ? != '' AND (? > COALESCE(last_pub_at, '')) THEN ? ELSE last_pub_at END
                WHERE id = ?
            """, (now, status, error, etag, etag, last_modified, last_modified, last_pub_at, last_pub_at, last_pub_at, feed_id))
        self._execute_retry(_q)

    # --- Source Audit (Errors & Inactive Sources) ---
    def get_source_audit(self, inactive_months: int = 6, include_archived: bool = False) -> List[Dict[str, Any]]:
        feeds = self.get_feeds(include_archived=include_archived)
        cutoff = datetime.now() - timedelta(days=int(inactive_months * 30.44))
        audited = []
        for fd in feeds:
            err = (fd.get("last_error") or "").strip()
            status = int(fd.get("last_status") or 0)
            last_pub = fd.get("last_pub_at") or fd.get("latest_article_at") or ""
            has_error = bool(err) or (status >= 400)
            is_inactive = False
            inactive_label = ""
            if last_pub:
                try:
                    dt = datetime.strptime(last_pub[:19], "%Y-%m-%d %H:%M:%S")
                    if dt < cutoff:
                        is_inactive = True
                        months_ago = max(1, int((datetime.now() - dt).days / 30.44))
                        inactive_label = f"No updates in ~{months_ago} mo"
                except Exception as _e:
                    errlog.log("core/db.py:AppDatabase.get_source_audit", _e)
            elif fd.get("last_fetch_at") and not has_error:
                is_inactive = True
                inactive_label = "No dated posts found"

            issues = []
            if has_error:
                issues.append(err or f"HTTP {status}")
            if is_inactive:
                issues.append(inactive_label)

            item = dict(fd)
            item["has_error"] = has_error
            item["is_inactive"] = is_inactive
            item["effective_last_pub"] = last_pub
            item["issue_summary"] = " | ".join(issues) if issues else "OK"
            audited.append(item)
        return audited

    # --- Global Background Tab Queue ---
    def get_tab_queue(self) -> List[Dict[str, Any]]:
        def _q(conn):
            rows = conn.execute("SELECT * FROM tab_queue ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]
        return self._execute_retry(_q)

    def add_to_tab_queue(self, article: Dict[str, Any]) -> bool:
        url = (article.get("url") or "").strip()
        if not url:
            return False
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        def _q(conn):
            cur = conn.execute("""
                INSERT OR IGNORE INTO tab_queue(article_id, title, url, feed_title, folder_name, added_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                article.get("id"),
                article.get("title") or url,
                url,
                article.get("feed_title", ""),
                article.get("folder_name", ""),
                now
            ))
            return cur.rowcount > 0
        return self._execute_retry(_q)

    def remove_from_tab_queue(self, queue_id: int):
        self._execute_retry(lambda c: c.execute("DELETE FROM tab_queue WHERE id=?", (queue_id,)))

    def clear_tab_queue(self):
        self._execute_retry(lambda c: c.execute("DELETE FROM tab_queue"))

    def get_queued_urls(self) -> set:
        def _q(conn):
            rows = conn.execute("SELECT url FROM tab_queue").fetchall()
            return {r["url"] for r in rows}
        return self._execute_retry(_q)

    # --- Articles ---
    def upsert_articles(self, feed_id: int, items: List[Dict[str, Any]]) -> int:
        if not items:
            return 0
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        def _q(conn):
            added = 0
            for it in items:
                cur = conn.execute("""
                    INSERT OR IGNORE INTO articles
                    (feed_id, guid, title, url, author, summary, content, image_url, published_at, fetched_at, is_short)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    feed_id,
                    it["guid"],
                    it["title"],
                    it["url"],
                    it.get("author", ""),
                    it.get("summary", ""),
                    it.get("content", ""),
                    it.get("image_url", ""),
                    it["published_at"],
                    now,
                    1 if it.get("is_short") else 0
                ))
                if cur.rowcount > 0:
                    added += 1
            return added
        return self._execute_retry(_q)

    def get_articles(
        self,
        scope: str = "all",
        folder_id: Optional[int] = None,
        feed_id: Optional[int] = None,
        unread_only: bool = True,
        hide_shorts: bool = True,
        search_query: str = "",
        limit: int = 300,
    ) -> List[Dict[str, Any]]:
        def _q(conn):
            conds = ["fl.is_archived = 0"]
            params: List[Any] = []

            if scope == "today":
                today_prefix = datetime.now().strftime("%Y-%m-%d")
                conds.append("a.published_at >= ?")
                params.append(today_prefix + " 00:00:00")
            elif scope == "recently_read":
                conds.append("a.is_read = 1")

            if scope != "recently_read" and unread_only:
                conds.append("a.is_read = 0")

            if folder_id is not None:
                conds.append("fd.folder_id = ?")
                params.append(folder_id)
            if feed_id is not None:
                conds.append("a.feed_id = ?")
                params.append(feed_id)
            if hide_shorts:
                conds.append("a.is_short = 0")

            join_fts = ""
            if search_query.strip():
                join_fts = "JOIN articles_fts fts ON fts.rowid = a.id"
                # Every word must appear, in any order ("climate policy" finds
                # "policy on climate"); the last letters of each word may vary.
                words = [w.replace('"', '""') for w in search_query.split() if w.replace('"', '')]
                conds.append("articles_fts MATCH ?")
                params.append(" AND ".join(f'"{w}"*' for w in words))

            order = "a.read_at DESC" if scope == "recently_read" else "a.published_at DESC"
            where = "WHERE " + " AND ".join(conds)
            rows = conn.execute(f"""
                SELECT a.*, fd.title AS feed_title, fd.html_url AS feed_html_url,
                       fd.folder_id, fl.name AS folder_name
                FROM articles a
                JOIN feeds fd ON fd.id = a.feed_id
                JOIN folders fl ON fl.id = fd.folder_id
                {join_fts}
                {where}
                ORDER BY {order}
                LIMIT ?
            """, params + [limit]).fetchall()
            return [dict(r) for r in rows]
        return self._execute_retry(_q)

    def mark_articles_read(self, article_ids: List[int], is_read: bool = True):
        if not article_ids:
            return
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if is_read else ""
        def _q(conn):
            placeholders = ",".join("?" for _ in article_ids)
            conn.execute(
                f"UPDATE articles SET is_read=?, read_at=? WHERE id IN ({placeholders})",
                [1 if is_read else 0, now] + article_ids
            )
        self._execute_retry(_q)

    def mark_scope_read(self, scope: str = "all", folder_id: Optional[int] = None, feed_id: Optional[int] = None) -> List[int]:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        def _q(conn):
            conds = ["a.is_read = 0", "fl.is_archived = 0"]
            params: List[Any] = []
            if scope == "today":
                conds.append("a.published_at >= ?")
                params.append(datetime.now().strftime("%Y-%m-%d") + " 00:00:00")
            if folder_id is not None:
                conds.append("fd.folder_id = ?")
                params.append(folder_id)
            if feed_id is not None:
                conds.append("a.feed_id = ?")
                params.append(feed_id)
            rows = conn.execute(f"""
                SELECT a.id FROM articles a
                JOIN feeds fd ON fd.id = a.feed_id
                JOIN folders fl ON fl.id = fd.folder_id
                WHERE {' AND '.join(conds)}
            """, params).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                ph = ",".join("?" for _ in ids)
                conn.execute(f"UPDATE articles SET is_read=1, read_at=? WHERE id IN ({ph})", [now] + ids)
            return ids
        return self._execute_retry(_q)

    def get_total_unread(self) -> int:
        def _q(conn):
            row = conn.execute("""
                SELECT COUNT(*) AS c FROM articles a
                JOIN feeds fd ON fd.id = a.feed_id
                JOIN folders fl ON fl.id = fd.folder_id
                WHERE a.is_read = 0 AND fl.is_archived = 0
            """).fetchone()
            return row["c"] if row else 0
        return self._execute_retry(_q)

    def prune_old_read_articles(self, days: int) -> int:
        if days <= 0:
            return 0
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        def _q(conn):
            # Articles on Read Later or a board stay (0.4).
            cur = conn.execute(
                "DELETE FROM articles WHERE is_read = 1 AND published_at < ? "
                "AND url NOT IN (SELECT url FROM board_items)", (cutoff,))
            return cur.rowcount
        return self._execute_retry(_q)

    # --- Read Later and boards (0.4) ---
    def get_boards(self) -> List[Dict[str, Any]]:
        def _q(conn):
            rows = conn.execute("""
                SELECT b.*, (SELECT COUNT(*) FROM board_items i WHERE i.board_id = b.id) AS item_count
                FROM boards b ORDER BY b.is_system DESC, b.sort_order, b.name COLLATE NOCASE
            """).fetchall()
            return [dict(r) for r in rows]
        return self._execute_retry(_q)

    def read_later_board_id(self) -> int:
        def _q(conn):
            row = conn.execute("SELECT id FROM boards WHERE is_system = 1 ORDER BY id LIMIT 1").fetchone()
            if row:
                return row["id"]
            cur = conn.execute(
                "INSERT INTO boards(name, sort_order, is_system, created_at) VALUES (?, 0, 1, ?)",
                (READ_LATER, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            return cur.lastrowid
        return self._execute_retry(_q)

    def add_board(self, name: str) -> int:
        name = name.strip()
        def _q(conn):
            row = conn.execute("SELECT id FROM boards WHERE name=?", (name,)).fetchone()
            if row:
                return row["id"]
            mx = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM boards").fetchone()["m"]
            cur = conn.execute(
                "INSERT INTO boards(name, sort_order, is_system, created_at) VALUES (?, ?, 0, ?)",
                (name, mx + 1, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            return cur.lastrowid
        return self._execute_retry(_q)

    def rename_board(self, board_id: int, new_name: str):
        self._execute_retry(lambda c: c.execute(
            "UPDATE boards SET name=? WHERE id=? AND is_system=0", (new_name.strip(), board_id)))

    def delete_board(self, board_id: int):
        def _q(conn):
            conn.execute("DELETE FROM board_items WHERE board_id=? AND board_id IN "
                         "(SELECT id FROM boards WHERE is_system=0)", (board_id,))
            conn.execute("DELETE FROM boards WHERE id=? AND is_system=0", (board_id,))
        self._execute_retry(_q)

    def add_to_board(self, board_id: int, art: Dict[str, Any]) -> bool:
        url = (art.get("url") or "").strip()
        if not url:
            return False
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        def _q(conn):
            cur = conn.execute("""
                INSERT OR IGNORE INTO board_items(board_id, url, title, author, summary, content,
                    image_url, feed_title, folder_name, published_at, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (board_id, url, art.get("title") or url, art.get("author") or "",
                  art.get("summary") or "", art.get("content") or "", art.get("image_url") or "",
                  art.get("feed_title") or "", art.get("folder_name") or "",
                  art.get("published_at") or "", now))
            return cur.rowcount > 0
        return self._execute_retry(_q)

    def remove_from_board(self, board_id: int, url: str):
        self._execute_retry(lambda c: c.execute(
            "DELETE FROM board_items WHERE board_id=? AND url=?", (board_id, url)))

    def get_board_items(self, board_id: int, search_query: str = "") -> List[Dict[str, Any]]:
        def _q(conn):
            params: List[Any] = [board_id]
            extra = ""
            for w in search_query.split():
                extra += " AND (title LIKE ? OR summary LIKE ? OR feed_title LIKE ? OR author LIKE ?)"
                params += [f"%{w}%"] * 4
            rows = conn.execute(
                f"SELECT * FROM board_items WHERE board_id=?{extra} ORDER BY added_at DESC", params
            ).fetchall()
            return [dict(r) for r in rows]
        return self._execute_retry(_q)

    def get_board_urls(self, board_id: Optional[int] = None) -> set:
        def _q(conn):
            if board_id is None:
                rows = conn.execute("SELECT DISTINCT url FROM board_items").fetchall()
            else:
                rows = conn.execute("SELECT url FROM board_items WHERE board_id=?", (board_id,)).fetchall()
            return {r["url"] for r in rows}
        return self._execute_retry(_q)

    # --- Mute Filters ---
    def get_mute_filters(self, enabled_only: bool = False) -> List[Dict[str, Any]]:
        def _q(conn):
            where = "WHERE enabled = 1" if enabled_only else ""
            rows = conn.execute(f"""
                SELECT m.*, f.name AS folder_name
                FROM mute_filters m
                LEFT JOIN folders f ON f.id = m.scope_folder_id
                {where}
                ORDER BY m.id DESC
            """).fetchall()
            return [dict(r) for r in rows]
        return self._execute_retry(_q)

    def add_mute_filter(self, pattern: str, match_type: str = "keyword", scope_folder_id: Optional[int] = None):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._execute_retry(lambda c: c.execute(
            "INSERT INTO mute_filters(pattern, match_type, scope_folder_id, enabled, created_at) VALUES (?, ?, ?, 1, ?)",
            (pattern.strip(), match_type, scope_folder_id, now)
        ))

    def delete_mute_filter(self, filter_id: int):
        self._execute_retry(lambda c: c.execute("DELETE FROM mute_filters WHERE id=?", (filter_id,)))

    # --- Backup / Restore ---
    def export_backup_json(self) -> Dict[str, Any]:
        return {
            "settings": self.get_all_settings(),
            "folders": self.get_folders(include_archived=True),
            "feeds": self.get_feeds(include_archived=True),
            "mute_filters": self.get_mute_filters(enabled_only=False),
            "boards": [
                {"name": b["name"], "is_system": b["is_system"],
                 "items": self.get_board_items(b["id"])}
                for b in self.get_boards()
            ],
        }

    def import_backup_json(self, data: Dict[str, Any]):
        for k, v in data.get("settings", {}).items():
            self.set_setting(k, v)
        folder_map = {}
        for fl in data.get("folders", []):
            fid = self.add_folder(fl["name"], is_archived=fl.get("is_archived", 0))
            self.set_folder_favorite(fid, bool(fl.get("is_favorite", 0)))
            self.set_folder_view_mode(fid, fl.get("view_mode", "cards"))
            folder_map[fl["id"]] = fid
        for fd in data.get("feeds", []):
            fid = folder_map.get(fd["folder_id"])
            if fid:
                self.add_feed(fid, fd["title"], fd["xml_url"], fd.get("html_url", ""), fd.get("feed_type", "rss"), fd.get("css_config", ""))
        for mf in data.get("mute_filters", []):
            sfid = folder_map.get(mf.get("scope_folder_id")) if mf.get("scope_folder_id") else None
            self.add_mute_filter(mf["pattern"], mf.get("match_type", "keyword"), sfid)
        for b in data.get("boards", []):
            bid = self.read_later_board_id() if b.get("is_system") else self.add_board(b["name"])
            for it in b.get("items", []):
                self.add_to_board(bid, it)
