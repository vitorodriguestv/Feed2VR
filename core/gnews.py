"""Google News RSS addresses (0.4): top stories, a topic, or a search, per edition."""
from urllib.parse import quote_plus

# name, hl, gl, ceid. Portugal and United States first.
EDITIONS = (
    ("Portugal (Português)", "pt-PT", "PT", "PT:pt-150"),
    ("United States (English)", "en-US", "US", "US:en"),
    ("United Kingdom (English)", "en-GB", "GB", "GB:en"),
    ("Brasil (Português)", "pt-BR", "BR", "BR:pt-419"),
    ("España (Español)", "es", "ES", "ES:es"),
    ("France (Français)", "fr", "FR", "FR:fr"),
)

TOPICS = (
    ("World", "WORLD"),
    ("Nation", "NATION"),
    ("Business", "BUSINESS"),
    ("Technology", "TECHNOLOGY"),
    ("Science", "SCIENCE"),
    ("Health", "HEALTH"),
    ("Entertainment", "ENTERTAINMENT"),
    ("Sports", "SPORTS"),
)

PERIODS = (("Any time", ""), ("Past day", "1d"), ("Past week", "7d"), ("Past month", "30d"))


def _tail(edition) -> str:
    _name, hl, gl, ceid = edition
    return f"hl={hl}&gl={gl}&ceid={ceid}"


def top_stories_url(edition) -> str:
    return f"https://news.google.com/rss?{_tail(edition)}"


def topic_url(edition, topic_code: str) -> str:
    return f"https://news.google.com/rss/headlines/section/topic/{topic_code}?{_tail(edition)}"


def search_url(edition, query: str, period: str = "") -> str:
    q = query.strip()
    if period:
        q += f" when:{period}"
    return f"https://news.google.com/rss/search?q={quote_plus(q)}&{_tail(edition)}"
