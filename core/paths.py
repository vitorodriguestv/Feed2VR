import os
import sys

def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

APP_DIR = get_app_dir()
ASSETS_DIR = os.path.join(APP_DIR, "assets")
CACHE_DIR = os.path.join(APP_DIR, "cache")
THUMBS_DIR = os.path.join(CACHE_DIR, "thumbs")
LOGS_DIR = os.path.join(APP_DIR, "logs")
DB_PATH = os.path.join(APP_DIR, "app_data.db")
DEFAULT_OPML_PATH = os.path.join(APP_DIR, "default_feeds.opml")

for d in (ASSETS_DIR, CACHE_DIR, THUMBS_DIR, LOGS_DIR):
    os.makedirs(d, exist_ok=True)
