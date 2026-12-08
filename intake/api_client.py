"""Thin client for the accounting API. Never retries a POST blindly."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Optional, Tuple

from . import config


class ApiUnavailable(RuntimeError):
    pass


def _request(method: str, path: str, body: Optional[dict] = None) -> Tuple[int, dict]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        config.ACCOUNTING_API_URL + path,
        data=data,
        method=method,
        headers={"X-API-Key": config.ACCOUNTING_API_KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
        raise ApiUnavailable(f"accounting API not reachable at {config.ACCOUNTING_API_URL}: {exc}")


def health() -> bool:
    try:
        status, _ = _request("GET", "/health")
        return status == 200
    except ApiUnavailable:
        return False


def partners() -> list:
    status, body = _request("GET", "/partners")
    if status != 200:
        raise ApiUnavailable(f"/partners returned {status}: {body}")
    return body["data"]["partners"]


def tax_codes() -> dict:
    status, body = _request("GET", "/tax-codes")
    if status != 200:
        raise ApiUnavailable(f"/tax-codes returned {status}: {body}")
    return {t["tax_code"]: t["rate"] for t in body["data"]["tax_codes"]}


def invoices() -> list:
    status, body = _request("GET", "/invoices")
    if status != 200:
        raise ApiUnavailable(f"/invoices returned {status}: {body}")
    return body["data"]["invoices"]


def register(payload: dict) -> Tuple[int, dict]:
    return _request("POST", "/invoices", payload)


def reset() -> None:
    _request("DELETE", "/invoices")
