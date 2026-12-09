"""Unified HTTP client for MR-Mem v0.2 AML & Export APIs (/v1/export/*, /search, /add, /admin/flush).

Prefers delegating to the official ``mr_mem.client.MrMemClient`` SDK when installed,
falling back to a zero-dependency stdlib urllib transport with identical wire semantics.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_MAX_EXPORT_LIMIT = 200
_EMPTY_META_ID = "meta:no_recorded_evidence"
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


def _validate_base_url(url: str) -> tuple[str, str]:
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


class MrMemService:
    """Unified MR-Mem v0.2 HTTP client for Atlas read/export/search/runtime routes."""

    def __init__(
        self,
        url: str,
        token_env: str | None = None,
        *,
        token: str | None = None,
        admin_token: str | None = None,
        admin_token_env: str | None = None,
        policy_profile: str = "production_assistant",
        timeout: float = 120.0,
        client: Any | None = None,
    ) -> None:
        self.base_url, self._hostname = _validate_base_url(url)
        # Preserve legacy .url attribute expected by existing callers.
        self.url = self.base_url + "/search"
        self.token_env = token_env
        self.token = token
        self.admin_token = admin_token
        self.admin_token_env = admin_token_env
        self.policy_profile = policy_profile or "production_assistant"
        self.timeout = float(timeout)
        self._injected_client = client
        self._sdk_client: Any | None = None
        self._sdk_errors: tuple[type[BaseException], ...] = ()
        self._sdk_auth_err: type[BaseException] | None = None
        self._sdk_val_err: type[BaseException] | None = None
        self._opener = self._build_opener()

        if client is None:
            self._init_sdk_client()

    def _build_opener(self) -> urllib.request.OpenerDirector:
        handlers: list[urllib.request.BaseHandler] = [NoRedirect()]
        if is_local_or_private_host(self._hostname):
            handlers.append(urllib.request.ProxyHandler({}))
        return urllib.request.build_opener(*handlers)

    def _init_sdk_client(self) -> None:
        try:
            from mr_mem.client import (  # type: ignore[import-not-found]
                MrMemAuthError,
                MrMemClient,
                MrMemError,
                MrMemValidationError,
            )
        except Exception:
            return
        sdk = MrMemClient(
            self.base_url,
            policy_profile=self.policy_profile,
            timeout=self.timeout,
            exclusive_instance=True,
            bypass_local_proxy=True,
        )
        if is_local_or_private_host(self._hostname) and hasattr(sdk, "_opener"):
            sdk._opener = self._build_opener()
        self._sdk_client = sdk
        self._sdk_auth_err = MrMemAuthError
        self._sdk_val_err = MrMemValidationError
        self._sdk_errors = (MrMemError,)

    def _resolve_token(self) -> str | None:
        if isinstance(self.token, str) and self.token.strip():
            return self.token.strip()
        if self.token_env:
            val = os.environ.get(self.token_env, "").strip()
            if not val:
                raise ValueError(f"MR-Mem service token unavailable in {self.token_env}")
            return val
        for env_name in ("ATLAS_MRMEM_TOKEN", "MR_MEM_TOKEN"):
            val = os.environ.get(env_name, "").strip()
            if val:
                return val
        return None

    def _resolve_admin_token(self) -> str | None:
        if isinstance(self.admin_token, str) and self.admin_token.strip():
            return self.admin_token.strip()
        if self.admin_token_env:
            val = os.environ.get(self.admin_token_env, "").strip()
            if val:
                return val
        for env_name in ("ATLAS_MRMEM_ADMIN_TOKEN", "MR_MEM_ADMIN_TOKEN"):
            val = os.environ.get(env_name, "").strip()
            if val:
                return val
        return self._resolve_token()

    def _translate_sdk_error(self, exc: BaseException) -> None:
        if self._sdk_auth_err and isinstance(exc, self._sdk_auth_err):
            raise PermissionError(str(exc)) from None
        if self._sdk_val_err and isinstance(exc, self._sdk_val_err):
            raise ValueError(str(exc)) from None
        raise OSError(str(exc)) from None

    def _prepare_sdk(self) -> Any:
        sdk = self._sdk_client
        sdk.token = self._resolve_token()
        sdk.admin_token = self._resolve_admin_token()
        return sdk

    def _http_request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        use_admin_token: bool = False,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        tok = self._resolve_admin_token() if use_admin_token else self._resolve_token()
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        if extra_headers:
            headers.update(extra_headers)
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers, method=method
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                err_body = str(exc.reason)
            finally:
                exc.close()
            if status in (401, 403):
                raise PermissionError(f"MR-Mem authentication failed ({status}): {err_body}") from None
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

    # -- core runtime methods -------------------------------------------

    def health(self) -> dict[str, Any]:
        if self._injected_client is not None:
            return self._injected_client.health()
        if self._sdk_client is not None:
            try:
                return self._prepare_sdk().health()
            except self._sdk_errors as exc:
                self._translate_sdk_error(exc)
        return self._http_request("GET", "/health")

    def add(
        self,
        *,
        user_id: str,
        session_id: str,
        messages: list[dict[str, Any]],
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if self._injected_client is not None:
            return self._injected_client.add(
                user_id=user_id,
                session_id=session_id,
                messages=messages,
                request_id=request_id,
            )
        if self._sdk_client is not None:
            try:
                return self._prepare_sdk().add(
                    user_id=user_id,
                    session_id=session_id,
                    messages=messages,
                    request_id=request_id,
                )
            except self._sdk_errors as exc:
                self._translate_sdk_error(exc)
        body: dict[str, Any] = {
            "user_id": user_id,
            "session_id": session_id,
            "messages": list(messages),
        }
        if request_id is not None:
            body["request_id"] = request_id
        return self._http_request("POST", "/add", payload=body)

    def flush(self, *, user_id: str | None = None) -> dict[str, Any]:
        if self._injected_client is not None:
            return self._injected_client.flush(user_id=user_id)
        if self._sdk_client is not None:
            try:
                return self._prepare_sdk().flush(user_id=user_id)
            except self._sdk_errors as exc:
                self._translate_sdk_error(exc)
        body = {"user_id": user_id} if user_id is not None else {}
        return self._http_request("POST", "/admin/flush", payload=body, use_admin_token=True)

    def call(self, route: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Backward-compatible low-level route dispatch."""
        cleaned = route.lstrip("/")
        if cleaned == "health":
            return self.health()
        if cleaned == "add":
            body = dict(payload or {})
            return self.add(
                user_id=body["user_id"],
                session_id=body["session_id"],
                messages=body.get("messages", []),
                request_id=body.get("request_id"),
            )
        if cleaned == "admin/flush":
            uid = (payload or {}).get("user_id")
            return self.flush(user_id=uid)
        if cleaned == "search":
            body = dict(payload or {})
            return {
                "data": self.search(
                    body["user_id"],
                    body["query"],
                    top_k=int(body.get("top_k", 100)),
                    as_of=body.get("as_of"),
                )
            }
        raise ValueError(f"unsupported MR-Mem route: {route}")

    def search(
        self,
        user_id: str,
        query: str,
        top_k: int = 100,
        *,
        as_of: str | None = None,
        policy_profile: str | None = None,
    ) -> list[dict[str, Any]]:
        profile = policy_profile or self.policy_profile
        limit = max(1, min(100, int(top_k)))
        if self._injected_client is not None:
            if hasattr(self._injected_client, "search_clean"):
                res = self._injected_client.search_clean(
                    query,
                    user_id=user_id,
                    top_k=limit,
                    as_of=as_of,
                    policy_profile=profile,
                    read_profile="elastic",
                )
            else:
                res = self._injected_client.search(user_id, query, top_k=limit)
                if isinstance(res, list):
                    res = {"data": res}
        elif self._sdk_client is not None:
            try:
                res = self._prepare_sdk().search_clean(
                    query,
                    user_id=user_id,
                    top_k=limit,
                    as_of=as_of,
                    policy_profile=profile,
                    search_mode="path_a",
                    read_profile="elastic",
                )
            except self._sdk_errors as exc:
                self._translate_sdk_error(exc)
        else:
            body: dict[str, Any] = {
                "user_id": user_id,
                "query": query,
                "top_k": limit,
                "profile": "elastic",
            }
            if as_of is not None:
                body["as_of"] = as_of
            headers = {
                "X-MRMem-Policy-Profile": profile,
                "X-MRMem-Search-Mode": "path_a",
            }
            res = self._http_request("POST", "/search", payload=body, extra_headers=headers)

        if not isinstance(res, dict) or not isinstance(res.get("data"), list):
            raise OSError("MR-Mem search response invalid")
        items: list[dict[str, Any]] = []
        for item in res["data"]:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not isinstance(item.get("content"), str)
            ):
                raise OSError("MR-Mem search response invalid")
            if item["id"] == _EMPTY_META_ID:
                continue
            items.append(item)
        return items[:limit]

    # -- read-only export endpoints (/v1/export/*) ----------------------

    def export_memories(
        self,
        user_id: str,
        *,
        as_of: str | None = None,
        occurred_from: str | None = None,
        occurred_to: str | None = None,
        memory_ids: list[str] | None = None,
        active_only: bool = True,
        include_segments: bool = False,
        offset: int = 0,
        limit: int = 50,
        policy_profile: str | None = None,
    ) -> dict[str, Any]:
        profile = policy_profile or self.policy_profile
        if self._injected_client is not None:
            return self._injected_client.export_memories(
                user_id=user_id,
                as_of=as_of,
                occurred_from=occurred_from,
                occurred_to=occurred_to,
                memory_ids=memory_ids,
                active_only=active_only,
                include_segments=include_segments,
                offset=offset,
                limit=limit,
                policy_profile=profile,
            )
        if self._sdk_client is not None:
            try:
                return self._prepare_sdk().export_memories(
                    user_id=user_id,
                    as_of=as_of,
                    occurred_from=occurred_from,
                    occurred_to=occurred_to,
                    memory_ids=memory_ids,
                    active_only=active_only,
                    include_segments=include_segments,
                    offset=offset,
                    limit=limit,
                    policy_profile=profile,
                )
            except self._sdk_errors as exc:
                self._translate_sdk_error(exc)
        body: dict[str, Any] = {
            "user_id": user_id,
            "active_only": bool(active_only),
            "include_segments": bool(include_segments),
            "offset": int(offset),
            "limit": int(limit),
        }
        if as_of is not None:
            body["as_of"] = as_of
        if occurred_from is not None:
            body["occurred_from"] = occurred_from
        if occurred_to is not None:
            body["occurred_to"] = occurred_to
        if memory_ids is not None:
            body["memory_ids"] = list(memory_ids)
        return self._http_request(
            "POST",
            "/v1/export/memories",
            payload=body,
            extra_headers={"X-MRMem-Policy-Profile": profile},
        )

    def export_segments(
        self,
        user_id: str,
        *,
        as_of: str | None = None,
        offset: int = 0,
        limit: int = 50,
        policy_profile: str | None = None,
    ) -> dict[str, Any]:
        profile = policy_profile or self.policy_profile
        if self._injected_client is not None:
            return self._injected_client.export_segments(
                user_id=user_id,
                as_of=as_of,
                offset=offset,
                limit=limit,
                policy_profile=profile,
            )
        if self._sdk_client is not None:
            try:
                return self._prepare_sdk().export_segments(
                    user_id=user_id,
                    as_of=as_of,
                    offset=offset,
                    limit=limit,
                    policy_profile=profile,
                )
            except self._sdk_errors as exc:
                self._translate_sdk_error(exc)
        body: dict[str, Any] = {
            "user_id": user_id,
            "offset": int(offset),
            "limit": int(limit),
        }
        if as_of is not None:
            body["as_of"] = as_of
        return self._http_request(
            "POST",
            "/v1/export/segments",
            payload=body,
            extra_headers={"X-MRMem-Policy-Profile": profile},
        )

    def export_evidence(
        self,
        user_id: str,
        *,
        as_of: str | None = None,
        record_ids: list[str] | None = None,
        expected_fingerprints: dict[str, str] | None = None,
        memory_id: str | None = None,
        ref_index: int | None = None,
        expected_fingerprint: str | None = None,
        policy_profile: str | None = None,
    ) -> dict[str, Any]:
        profile = policy_profile or self.policy_profile
        if self._injected_client is not None:
            return self._injected_client.export_evidence(
                user_id=user_id,
                as_of=as_of,
                record_ids=record_ids,
                expected_fingerprints=expected_fingerprints,
                memory_id=memory_id,
                ref_index=ref_index,
                expected_fingerprint=expected_fingerprint,
                policy_profile=profile,
            )
        if self._sdk_client is not None:
            try:
                return self._prepare_sdk().export_evidence(
                    user_id=user_id,
                    as_of=as_of,
                    record_ids=record_ids,
                    expected_fingerprints=expected_fingerprints,
                    memory_id=memory_id,
                    ref_index=ref_index,
                    expected_fingerprint=expected_fingerprint,
                    policy_profile=profile,
                )
            except self._sdk_errors as exc:
                self._translate_sdk_error(exc)
        body: dict[str, Any] = {"user_id": user_id}
        if as_of is not None:
            body["as_of"] = as_of
        if record_ids is not None:
            body["record_ids"] = list(record_ids)
            if expected_fingerprints is not None:
                body["expected_fingerprints"] = dict(expected_fingerprints)
        else:
            if memory_id is not None:
                body["memory_id"] = memory_id
            if ref_index is not None:
                body["ref_index"] = int(ref_index)
            if expected_fingerprint is not None:
                body["expected_fingerprint"] = expected_fingerprint
        return self._http_request(
            "POST",
            "/v1/export/evidence",
            payload=body,
            extra_headers={"X-MRMem-Policy-Profile": profile},
        )

    def export_all_memories(
        self,
        user_id: str,
        *,
        as_of: str | None = None,
        active_only: bool = True,
        include_segments: bool = False,
        max_items: int = 5000,
        policy_profile: str | None = None,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        offset = 0
        while len(collected) < max_items:
            page_limit = min(_MAX_EXPORT_LIMIT, max_items - len(collected))
            resp = self.export_memories(
                user_id,
                as_of=as_of,
                active_only=active_only,
                include_segments=include_segments,
                offset=offset,
                limit=page_limit,
                policy_profile=policy_profile,
            )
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

    def export_all_segments(
        self,
        user_id: str,
        *,
        as_of: str | None = None,
        max_items: int = 2000,
        policy_profile: str | None = None,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        offset = 0
        while len(collected) < max_items:
            page_limit = min(_MAX_EXPORT_LIMIT, max_items - len(collected))
            resp = self.export_segments(
                user_id,
                as_of=as_of,
                offset=offset,
                limit=page_limit,
                policy_profile=policy_profile,
            )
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


# Backward-compatible class alias.
MrMemSearch = MrMemService
