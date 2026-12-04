"""Upload captured records to the benchvision-web platform.

Protocol: POST /api/upload with JSON body
    {"token": "...", "runs": [{...}], "sessions": [{...}]}
Response: {"accepted": N, "sessions": N, "duplicates": N}

"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from . import config

_TIMEOUT = 10


def _endpoint(url: str) -> str:
    """Resolve the upload endpoint from a base URL.

    - Vibe OpenAPI gateway base (contains '/faas/'): append '/upload'
    - standalone benchvision-web base: append '/api/upload' (legacy protocol)
    """
    url = (url or "").rstrip("/")
    if url.endswith("/upload"):
        return url
    if "/faas/" in url:
        return url + "/upload"
    return url + "/api/upload"


def _unwrap(data) -> dict:
    """Unwrap the Vibe OpenAPI gateway envelope {success, data:{result:"<json>"}}.

    Raises on gateway-level failures; passes through any other shape as-is.
    """
    if (isinstance(data, dict) and "success" in data
            and isinstance(data.get("data"), dict) and "result" in data["data"]):
        if not data.get("success"):
            raise RuntimeError(f"平台网关返回失败: {data.get('message') or data}")
        raw = data["data"]["result"]
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            return data
    return data


def upload_batch(url: str, token: str, runs: list, sessions: list,
                 extra_headers: dict | None = None) -> dict:
    """POST a batch of records; returns the platform response dict.

    extra_headers: optional dict of additional HTTP headers, e.g. the
    ``x-auth-token`` header for the Vibe OpenAPI gateway or ACE auth
    cookies for platforms behind corporate SSO (BMV_UPLOAD_HEADERS env,
    JSON format: '{"x-auth-token": "...", "Cookie": "..."}').
    """
    url = _endpoint(url)
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    body = json.dumps({"token": token or "", "runs": runs, "sessions": sessions}).encode()
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return _unwrap(json.loads(resp.read().decode("utf-8", errors="replace")))


def _marker_path() -> Path:
    return config.home_dir() / ".uploaded"


def get_uploaded_ids() -> set:
    try:
        return {ln.strip() for ln in _marker_path().read_text(encoding="utf-8").splitlines() if ln.strip()}
    except OSError:
        return set()


def mark_uploaded(ids) -> None:
    if not ids:
        return
    try:
        with open(_marker_path(), "a", encoding="utf-8") as f:
            for i in ids:
                f.write(f"{i}\n")
    except OSError:
        pass


def collect_unuploaded(include_uploaded: bool = False) -> tuple:
    """Return (runs, sessions) that haven't been uploaded yet."""
    uploaded = set() if include_uploaded else get_uploaded_ids()
    runs, sessions = [], []
    for path in sorted(config.runs_dir().glob("*.json")):
        if path.stem in uploaded:
            continue
        try:
            obj = config.read_json(path)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("schema_version"):
            runs.append(obj)
    for path in sorted(config.servers_dir().glob("*.json")):
        if path.stem in uploaded:
            continue
        try:
            obj = config.read_json(path)
        except Exception:
            continue
        if isinstance(obj, dict) and obj.get("schema_version"):
            sessions.append(obj)
    return runs, sessions


def _extra_headers() -> dict:
    """Extra upload headers from settings.json or BMV_UPLOAD_HEADERS (JSON dict)."""
    raw = config._setting("upload_headers", "BMV_UPLOAD_HEADERS", "")
    if not raw:
        return {}
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    try:
        obj = json.loads(str(raw))
        return {str(k): str(v) for k, v in obj.items()} if isinstance(obj, dict) else {}
    except (ValueError, TypeError):
        return {}


def resolve_upload_settings(url: str | None = None, token: str | None = None) -> tuple:
    """Use the explicitly configured destination and credentials."""
    rurl = url or config._setting("upload_url", "BMV_UPLOAD_URL")
    if not rurl:
        raise ValueError("请通过 --url 或 BMV_UPLOAD_URL 设置上传地址")
    rtoken = token or config._setting("upload_token", "BMV_UPLOAD_TOKEN") or ""
    headers = _extra_headers()
    return rurl, rtoken, headers


def do_upload(url: str | None = None, token: str | None = None,
              upload_all: bool = False) -> dict:
    """Manual upload entry point; raises on failure."""
    url, token, headers = resolve_upload_settings(url, token)
    runs, sessions = collect_unuploaded(include_uploaded=upload_all)
    if not runs and not sessions:
        return {"accepted": 0, "sessions": 0, "duplicates": 0, "message": "没有待上传的记录"}
    result = upload_batch(url, token, runs, sessions, extra_headers=headers)
    mark_uploaded([r.get("id") for r in runs] + [s.get("id") for s in sessions])
    return result
