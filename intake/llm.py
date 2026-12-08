"""OpenRouter client with a record/replay cache.

Every response is stored under fixtures/llm_cache keyed by (file hash, model,
prompt version). That gives three things:
  * reviewers can run the whole pipeline without an API key (LLM_MODE=replay),
  * re-runs during development cost nothing,
  * we keep the exact model output that each accounting entry came from (audit).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

from . import config


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    data: dict
    model: str
    from_cache: bool
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Optional[float]
    seconds: float


def _cache_path(file_sha: str, model: str):
    safe_model = model.replace("/", "__").replace(":", "_")
    return config.CACHE_DIR / f"{file_sha[:16]}__{safe_model}__{config.PROMPT_VERSION}.json"


def _post(body: dict, timeout: int = 120) -> dict:
    request = urllib.request.Request(
        config.OPENROUTER_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
            "Content-Type": "application/json",
            "X-Title": "invoice-intake-take-home",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _parse_json_content(content: str) -> dict:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise LLMError(f"model did not return JSON: {content[:200]!r}")
    return json.loads(text[start : end + 1])


def call_vision_json(
    *,
    file_sha: str,
    model: str,
    system: str,
    user_text: str,
    images_b64_png: list,
    schema: dict,
    max_retries: int = 4,
) -> LLMResult:
    path = _cache_path(file_sha, model)
    if config.LLM_MODE in ("replay", "auto") and path.exists():
        cached = json.loads(path.read_text(encoding="utf-8"))
        return LLMResult(
            data=cached["data"],
            model=model,
            from_cache=True,
            prompt_tokens=cached.get("usage", {}).get("prompt_tokens", 0),
            completion_tokens=cached.get("usage", {}).get("completion_tokens", 0),
            cost_usd=cached.get("usage", {}).get("cost"),
            seconds=cached.get("seconds", 0.0),
        )
    if config.LLM_MODE == "replay":
        raise LLMError(f"no recorded response for {model} at {path.name} (LLM_MODE=replay)")
    if not config.OPENROUTER_API_KEY:
        raise LLMError("OPENROUTER_API_KEY is not set and no recorded response exists")

    content = [{"type": "text", "text": user_text}]
    for image in images_b64_png:
        content.append(
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image}"}}
        )
    body = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": content},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "invoice", "strict": True, "schema": schema},
        },
        "usage": {"include": True},
    }

    last_error = None
    started = time.time()
    for attempt in range(max_retries):
        try:
            response = _post(body)
            if "error" in response:
                raise LLMError(str(response["error"])[:300])
            message = response["choices"][0]["message"]["content"]
            if not isinstance(message, str):
                raise LLMError(f"empty response content: {message!r}")
            data = _parse_json_content(message)
            if not isinstance(data.get("lines"), list) or not isinstance(data.get("tax_lines"), list)                     or not all(isinstance(x, dict) for x in data["lines"] + data["tax_lines"]):
                raise LLMError("response does not match the schema (lines/tax_lines)")
            usage = response.get("usage", {}) or {}
            seconds = round(time.time() - started, 2)
            config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "model": model,
                        "resolved_model": response.get("model"),
                        "prompt_version": config.PROMPT_VERSION,
                        "file_sha256": file_sha,
                        "usage": usage,
                        "seconds": seconds,
                        "data": data,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            return LLMResult(
                data=data,
                model=model,
                from_cache=False,
                prompt_tokens=usage.get("prompt_tokens", 0),
                completion_tokens=usage.get("completion_tokens", 0),
                cost_usd=usage.get("cost"),
                seconds=seconds,
            )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            last_error = LLMError(f"HTTP {exc.code}: {detail}")
            if exc.code in (400, 401, 402, 403):
                break  # not retryable
        except (urllib.error.URLError, TimeoutError, LLMError, json.JSONDecodeError,
                KeyError, IndexError, TypeError, AttributeError) as exc:
            last_error = exc
        time.sleep(2 ** attempt)
    raise LLMError(f"{model} failed after retries: {last_error}")
