"""Single-request CMSG Responses client for the CrystalFlow planning assistant."""
import json
import os
import re
from threading import Lock

import jsonschema
import requests


ENDPOINT = "https://api.cmsg666.xyz/v1/responses"
MODEL = "gpt-6.3-astra"
request_lock = Lock()


def configured():
    scope = os.getenv("CRYSTALFLOW_ENABLE_CMSG")
    return scope in ("1", "admin") and bool(os.getenv("CMSG_API_KEY", "").strip())


def available_to(user):
    """A server credential may be limited to administrators or shared with all invited accounts."""
    return bool(user and configured() and (user["admin"] or os.getenv("CRYSTALFLOW_ENABLE_CMSG") == "1"))


def completed_response(response):
    """Accept complete Responses JSON or SSE. Never apply a partial plan."""
    if "application/json" in response.headers.get("Content-Type", "").lower():
        return response.json(), ""
    parts = []
    for line in response.iter_lines():
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            break
        event = json.loads(payload)
        kind = event["type"]
        if kind == "response.output_text.delta":
            parts.append(event["delta"])
        elif kind == "response.output_text.done":
            parts = [event["text"]]
        elif kind == "response.completed":
            return event["response"], "".join(parts)
        elif kind in ("error", "response.failed", "response.incomplete", "response.refusal.done"):
            break
    raise ValueError("Incomplete response")


def parse_plan(result, streamed_text, schema):
    if result.get("status") != "completed" or result.get("error"):
        raise ValueError("Incomplete response")
    parts = [part for entry in result.get("output", []) if entry.get("type") == "message"
             for part in entry["content"]]
    if any(part["type"] == "refusal" for part in parts):
        raise ValueError("Refused response")
    content = "".join(part["text"] for part in parts if part["type"] == "output_text")
    content = (content or result.get("output_text") or streamed_text).strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content, re.S | re.I)
    plan = json.loads(fence[1] if fence else content)
    jsonschema.validate(plan, schema)
    model = result.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", model):
        model = None
    usage = result.get("usage") or {}
    counts = {k: usage[k] for k in ("input_tokens", "output_tokens", "total_tokens")
              if type(usage.get(k)) is int and usage[k] >= 0}
    return plan, dict(provider="cmsg", requested_model=MODEL, response_model=model, usage=counts,
                      engine="CMSG · " + (model or f"{MODEL}（请求型号）"))


def extract(system, user, schema):
    key = os.getenv("CMSG_API_KEY", "").strip()
    if not configured():
        raise ValueError("服务端未配置 CMSG_API_KEY，请选择本机助手或手动设置。")
    instructions = system + "\n严格按以下 JSON Schema 返回一个 JSON 对象，不加说明和 Markdown。\n"
    body = dict(model=MODEL, store=False, stream=True, reasoning={"effort": "low"},
                instructions=instructions + json.dumps(schema, ensure_ascii=False),
                input=[{"role": "user", "content": [{"type": "input_text", "text": user}]}])
    if not request_lock.acquire(blocking=False):
        raise ValueError("CMSG 正在拟定另一份方案，请等本次请求结束。")
    try:
        # Each authorized planning or replanning step makes one request, without transport retries.
        with requests.post(ENDPOINT, headers={"Authorization": "Bearer " + key},
                           json=body, stream=True, allow_redirects=False, timeout=(10, 100)) as response:
            if response.status_code != 200:
                raise ValueError(f"CMSG 返回 HTTP {response.status_code}，请检查服务配置或切换至本机助手。")
            try:
                result, text = completed_response(response)
                return parse_plan(result, text, schema)
            except (ValueError, TypeError, KeyError, AttributeError, jsonschema.ValidationError):
                raise ValueError("CMSG 返回的方案不完整或格式不符，请切换至本机助手或手动填写。") from None
    except requests.RequestException:
        raise ValueError("CMSG 连接失败或超时，请检查网络或切换至本机助手。") from None
    finally:
        request_lock.release()
