"""Runtime configuration. Everything comes from environment variables or `.env`."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Tiny .env loader so the project needs no python-dotenv."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")

ACCOUNTING_API_URL = os.environ.get("ACCOUNTING_API_URL", "http://localhost:8080")
ACCOUNTING_API_KEY = os.environ.get("ACCOUNTING_API_KEY", "demo-key-1234")

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
OPENROUTER_URL = os.environ.get(
    "OPENROUTER_URL", "https://openrouter.ai/api/v1/chat/completions"
)
# Primary extractor: cheap multimodal model that reads Japanese well.
PRIMARY_MODEL = os.environ.get("PRIMARY_MODEL", "google/gemini-3.1-flash-lite")
# Independent second reader from a different model family. Empty string disables it.
SECOND_MODEL = os.environ.get("SECOND_MODEL", "qwen/qwen3-vl-235b-a22b-instruct")

# replay = only use recorded LLM responses (no key needed, deterministic demo)
# live   = call the LLM, record responses into fixtures/llm_cache
# auto   = replay when a recording exists, otherwise live
LLM_MODE = os.environ.get("LLM_MODE", "auto")

CACHE_DIR = ROOT / "fixtures" / "llm_cache"
STATE_DIR = ROOT / "state"
DB_PATH = STATE_DIR / "intake.sqlite3"
PAGES_DIR = STATE_DIR / "pages"
INVOICE_DIR = Path(os.environ.get("INVOICE_DIR", ROOT / "samples" / "invoices"))

# Our own company: every invoice must be addressed to it.
CUSTOMER_NAME = os.environ.get("CUSTOMER_NAME", "サンプル商事")

REVIEW_PORT = int(os.environ.get("REVIEW_PORT", "8765"))

# Bump when the prompt or schema changes: it is part of the cache key.
PROMPT_VERSION = "v5"
