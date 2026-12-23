"""Shared MR-Mem v0.2 HTTP transport, URL validation, auth, error-mapping, and pagination."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

MAX_EXPORT_LIMIT = 200
EMPTY_META_ID = "meta:no_recorded_evidence"
FORGOTTEN_TOMBSTONE_ID = "meta:forgotten_tombstone"
_CONTAINER_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def is_local_or_private_host(hostname: str) -> bool:
    """Allow loopback, RFC1918 private nets, .local, and single-label container names."""
    host = hostname.strip().lower().rstrip(".")
    if not host:
        return False
    if host in ("localhost", "host.docker.internal") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (
            "." not in host
            and ":" not in host
            and any(ch.isalpha() for ch in host)
            and bool(_CONTAINER_HOST_RE.match(host))
        )
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local)


def validate_base_url(url: str) -> tuple[str, str]:
    if not isinstance(url, str) or not url.strip():
        raise ValueError("MR-Mem URL must be a nonempty HTTP(S) service root")
    cleaned = url.strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "MR-Mem URL must be https://host or loopback/private/container http://host "
            "without embedded credentials, query, or fragment"
        )
    if parsed.scheme == "http" and not is_local_or_private_host(parsed.hostname):
        raise ValueError(
            "MR-Mem plaintext http:// URLs are restricted to loopback, RFC1918 private, "
            ".local, or single-label container hosts"
        )
    return cleaned, parsed.hostname


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OSError(f"MR-Mem HTTP redirects are forbidden (status {code})")


def build_http_opener(hostname: str) -> urllib.request.OpenerDirector:
    handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
    if is_local_or_private_host(hostname):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def resolve_bearer_token(
    explicit: str | None,
    env_var: str | None,
    fallback_envs: tuple[str, ...],
    *,
    required_env_error: bool = False,
) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    if env_var:
        val = os.environ.get(env_var, "").strip()
        if val:
            return val
        if required_env_error:
            raise ValueError(f"MR-Mem service token unavailable in {env_var}")
    for env_name in fallback_envs:
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    return None


def http_json_request(
    opener: urllib.request.OpenerDirector,
    base_url: str,
    method: str,
    path: str,
    *,
    timeout: float,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    headers: dict[str, str] = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if extra_headers:
        headers.update(extra_headers)
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(
        f"{base_url}{path}", data=data, headers=headers, method=method
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except (OSError, UnicodeError):
            err_body = str(exc.reason)
        finally:
            exc.close()
        if status in (401, 403):
            raise PermissionError(
                f"MR-Mem authentication failed ({status}): {err_body}"
            ) from None
        if status in (400, 409, 422):
            raise ValueError(f"MR-Mem rejected request ({status}): {err_body}") from None
        raise OSError(f"MR-Mem service unavailable ({status}): {err_body}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OSError(f"MR-Mem service request failed: {exc}") from None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise OSError("MR-Mem returned invalid JSON") from None
    if not isinstance(parsed, dict):
        raise OSError("MR-Mem returned non-object JSON response")
    return parsed


def paginate_export(
    fetch_page: Callable[[int, int], dict[str, Any]],
    *,
    max_items: int,
    page_size: int = MAX_EXPORT_LIMIT,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    offset = 0
    while len(collected) < max_items:
        page_limit = min(page_size, max_items - len(collected))
        resp = fetch_page(offset, page_limit)
        batch = resp.get("data") or []
        if not batch:
            break
        collected.extend(batch)
        offset += len(batch)
        total = resp.get("total")
        if isinstance(total, int):
            if offset >= total:
                break
        elif len(batch) < page_limit:
            break
    return collected[:max_items]
