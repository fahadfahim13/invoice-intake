"""SQLite work queue + audit trail. One row per received file."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Optional

from . import config

# Status lifecycle:
#   NEEDS_REVIEW -> (human edits/approves) -> REGISTERED
#   NEEDS_REVIEW -> REJECTED  (human decides not to register)
#   REGISTERED   (automatic, all checks passed)
#   DUPLICATE    (same supplier + invoice number already registered or already in the queue)
#   FAILED       (could not read the file / LLM unavailable) -> retried on next run
FINAL = {"REGISTERED", "DUPLICATE", "REJECTED"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY,
  filename TEXT NOT NULL,
  sha256 TEXT NOT NULL UNIQUE,
  kind TEXT,
  status TEXT NOT NULL,
  partner_code TEXT,
  partner_match TEXT,
  invoice_number TEXT,
  total INTEGER,
  bank_account TEXT,
  issues TEXT,
  transcription TEXT,
  second_transcription TEXT,
  payload TEXT,
  api_response TEXT,
  accounting_id TEXT,
  llm_cost_usd REAL,
  llm_seconds REAL,
  duplicate_of INTEGER,
  created_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY,
  document_id INTEGER,
  at TEXT,
  actor TEXT,
  action TEXT,
  detail TEXT
);
"""

JSON_COLUMNS = {"issues", "transcription", "second_transcription", "payload", "api_response", "partner_match"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _decode(row: sqlite3.Row) -> dict:
    out = dict(row)
    for key in JSON_COLUMNS:
        if out.get(key):
            out[key] = json.loads(out[key])
    return out


def get(conn, doc_id: int) -> Optional[dict]:
    row = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    return _decode(row) if row else None


def by_sha(conn, sha: str) -> Optional[dict]:
    row = conn.execute("SELECT * FROM documents WHERE sha256=?", (sha,)).fetchone()
    return _decode(row) if row else None


def all_documents(conn) -> list:
    return [_decode(r) for r in conn.execute("SELECT * FROM documents ORDER BY filename")]


def find_same_invoice(conn, partner_code: str, invoice_number: str, exclude_id: int) -> Optional[dict]:
    row = conn.execute(
        "SELECT * FROM documents WHERE partner_code=? AND invoice_number=? AND id<>? "
        "AND status NOT IN ('REJECTED','DUPLICATE','FAILED') ORDER BY id LIMIT 1",
        (partner_code, invoice_number, exclude_id),
    ).fetchone()
    return _decode(row) if row else None


def previous_for_partner(conn, partner_code, exclude_id: int):
    """Bank line + filename of the latest other invoice from this supplier."""
    if not partner_code:
        return None
    row = conn.execute(
        "SELECT bank_account, filename FROM documents WHERE partner_code=? AND id<>? "
        "AND bank_account IS NOT NULL AND status NOT IN ('REJECTED','FAILED') ORDER BY id DESC LIMIT 1",
        (partner_code, exclude_id)).fetchone()
    return (row["bank_account"], row["filename"]) if row else None


def upsert(conn, fields: dict) -> int:
    data = {k: (json.dumps(v, ensure_ascii=False) if k in JSON_COLUMNS and v is not None else v)
            for k, v in fields.items()}
    data["updated_at"] = now()
    existing = conn.execute("SELECT id FROM documents WHERE sha256=?", (data["sha256"],)).fetchone()
    if existing:
        sets = ", ".join(f"{k}=?" for k in data)
        conn.execute(f"UPDATE documents SET {sets} WHERE id=?", (*data.values(), existing["id"]))
        doc_id = existing["id"]
    else:
        data["created_at"] = data["updated_at"]
        cols = ", ".join(data)
        marks = ", ".join("?" for _ in data)
        doc_id = conn.execute(f"INSERT INTO documents ({cols}) VALUES ({marks})", tuple(data.values())).lastrowid
    conn.commit()
    return doc_id


def update(conn, doc_id: int, fields: dict) -> None:
    data = {k: (json.dumps(v, ensure_ascii=False) if k in JSON_COLUMNS and v is not None else v)
            for k, v in fields.items()}
    data["updated_at"] = now()
    sets = ", ".join(f"{k}=?" for k in data)
    conn.execute(f"UPDATE documents SET {sets} WHERE id=?", (*data.values(), doc_id))
    conn.commit()


def audit(conn, doc_id: int, actor: str, action: str, detail=None) -> None:
    conn.execute(
        "INSERT INTO audit (document_id, at, actor, action, detail) VALUES (?,?,?,?,?)",
        (doc_id, now(), actor, action, json.dumps(detail, ensure_ascii=False) if detail is not None else None),
    )
    conn.commit()


def audit_for(conn, doc_id: int) -> list:
    rows = conn.execute("SELECT * FROM audit WHERE document_id=? ORDER BY id", (doc_id,)).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        if item.get("detail"):
            item["detail"] = json.loads(item["detail"])
        out.append(item)
    return out
