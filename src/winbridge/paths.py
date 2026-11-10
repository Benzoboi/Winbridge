"""All filesystem locations used by winbridge (XDG based)."""
import os
from pathlib import Path

HOME = Path.home()
DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share"))
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config"))
CACHE_HOME = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache"))

DATA_DIR = DATA_HOME / "winbridge"
PREFIXES_DIR = DATA_DIR / "prefixes"
RUNTIMES_DIR = DATA_DIR / "runtimes"
APPS_FILE = DATA_DIR / "apps.json"
LOG_DIR = CACHE_HOME / "winbridge" / "logs"
DOWNLOAD_DIR = CACHE_HOME / "winbridge" / "downloads"

APPLICATIONS_DIR = DATA_HOME / "applications"
ICONS_DIR = DATA_HOME / "icons" / "hicolor" / "256x256" / "apps"

MIME_DESKTOP_ID = "winbridge-open.desktop"


def ensure_dirs() -> None:
    for d in (DATA_DIR, PREFIXES_DIR, RUNTIMES_DIR, LOG_DIR, DOWNLOAD_DIR,
              APPLICATIONS_DIR, ICONS_DIR):
        d.mkdir(parents=True, exist_ok=True)
