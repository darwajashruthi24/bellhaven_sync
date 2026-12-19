import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_dotenv()

SITE_BASE = os.environ.get("BH_SITE_BASE", "https://analyst-assessment-production.up.railway.app")
CRM_BASE = os.environ.get("BH_CRM_BASE", SITE_BASE + "/api/v1")
CRM_TOKEN = os.environ.get("BH_CRM_TOKEN", "")
# Name of the parent account the website represents. The id is looked up at run time.
PARENT_NAME = os.environ.get("BH_PARENT_NAME", "Bellhaven Senior Living (Parent Account)")
DB_PATH = os.environ.get("BH_DB_PATH", str(ROOT / "data" / "bhsync.db"))
SNAPSHOT_DIR = ROOT / "data" / "snapshots"
CRM_BROWSER = f"{SITE_BASE}/crm/{CRM_TOKEN}/accounts"
