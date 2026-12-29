"""Unified HTTP client for MR-Mem v0.2 AML & Export APIs.

Covers /v1/export/*, /search, /add, and /admin/flush. Prefers delegating to the
official ``mr_mem.client.MrMemClient`` SDK when installed, falling back to a
zero-dependency stdlib urllib transport with identical wire semantics.
"""
from __future__ import annotations

import urllib.request
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ._mrmem_common import (
    EMPTY_META_ID,
    MAX_EXPORT_LIMIT,
    NoRedirect,
    build_http_opener,
    http_json_request,
    is_local_or_private_host,
    paginate_export,
    resolve_bearer_token,
    validate_base_url,
)
from ._mrmem_truespan import (
    span_fingerprint,
    truespan_add,
    truespan_export_evidence,
    truespan_export_memories,
    truespan_export_segments,
    truespan_flush,
    truespan_request_cache,
    truespan_search,
)

__all__ = [
    "MrMemSearch",
    "MrMemService",
    "NoRedirect",
    "is_local_or_private_host",
    "span_fingerprint",
]


def _normalize_timestamp_ms(ts: Any) -> int:
    if isinstance(ts, bool):
        raise ValueError("timestamp must be Unix milliseconds or ISO-8601 string")
    if isinstance(ts, int):
        return ts
    if isinstance(ts, float):
        return round(ts)
    if isinstance(ts, str):
        cleaned = ts.strip()
        if cleaned.lstrip("+-").isdigit():
            return int(cleaned)
        iso = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError as exc:
            raise ValueError(f"invalid ISO-8601 timestamp: {ts!r}") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return round(dt.timestamp() * 1000)
    raise ValueError(f"unsupported timestamp type: {type(ts).__name__}")


def _normalize_add_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            raise ValueError("each message must be an object")
        item = dict(msg)
        if "timestamp" in item:
            raw_ts = item["timestamp"]
            if raw_ts is None or (isinstance(raw_ts, str) and not raw_ts.strip()):
                item.pop("timestamp", None)
            else:
                item["timestamp"] = _normalize_timestamp_ms(raw_ts)
        normalized.append(item)
    return normalized


def _preserve_truespan_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate messages and timestamps while preserving original ISO-8601 timezone offsets."""
    preserved: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            raise ValueError("each message must be an object")
        item = dict(msg)
        if "timestamp" in item:
            raw_ts = item["timestamp"]
            if raw_ts is None or (isinstance(raw_ts, str) and not raw_ts.strip()):
                item.pop("timestamp", None)
            else:
                _normalize_timestamp_ms(raw_ts)
                if isinstance(raw_ts, str):
                    item["timestamp"] = raw_ts.strip()
        preserved.append(item)
    return preserved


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
        self.base_url, self._hostname = validate_base_url(url)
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
        self._truespan_mode: bool | None = None
        self._last_user_id: str | None = None
        self._seen_user_ids: list[str] = []
        self._opener = self._build_opener()

        if client is None:
            self._init_sdk_client()

    def _build_opener(self) -> urllib.request.OpenerDirector:
        return build_http_opener(self._hostname)

    def _init_sdk_client(self) -> None:
        try:
            from mr_mem.client import (  # type: ignore[import-not-found]
                MrMemAuthError,
                MrMemClient,
                MrMemError,
                MrMemValidationError,
            )
        except ImportError:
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
        return resolve_bearer_token(
            self.token,
            self.token_env,
            ("ATLAS_MRMEM_TOKEN", "MR_MEM_TOKEN"),
            required_env_error=True,
        )

    def _resolve_admin_token(self) -> str | None:
        tok = resolve_bearer_token(
            self.admin_token,
            self.admin_token_env,
            ("ATLAS_MRMEM_ADMIN_TOKEN", "MR_MEM_ADMIN_TOKEN"),
        )
        return tok if tok is not None else self._resolve_token()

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

    def _call_sdk(self, call: Callable[[Any], Any]) -> Any:
        try:
            return call(self._prepare_sdk())
        except self._sdk_errors as exc:
            self._translate_sdk_error(exc)

    def _http_request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        use_admin_token: bool = False,
    ) -> dict[str, Any]:
        tok = self._resolve_admin_token() if use_admin_token else self._resolve_token()
        return http_json_request(
            self._opener,
            self.base_url,
            method,
            path,
            timeout=self.timeout,
            token=tok,
            payload=payload,
            extra_headers=extra_headers,
        )

    # -- core runtime methods -------------------------------------------

    @staticmethod
    def _is_not_found_os_error(exc: OSError) -> bool:
        msg = str(exc)
        return "(404)" in msg or "HTTP 404" in msg

    def request_cache(self):
        return truespan_request_cache()

    def _remember_user(self, user_id: str | None) -> None:
        if isinstance(user_id, str) and user_id.strip():
            uid = user_id.strip()
            self._last_user_id = uid
            if uid not in self._seen_user_ids:
                self._seen_user_ids.append(uid)

    def _ensure_engine_mode(self) -> None:
        if self._truespan_mode is not None or self._injected_client is not None:
            return
        try:
            resp = self._http_request("GET", "/health")
        except PermissionError:
            raise
        except (OSError, ValueError):
            return
        if isinstance(resp, dict):
            self._truespan_mode = resp.get("engine_mode") == "truespan_v41"

    def _run_with_truespan_fallback(
        self,
        legacy_call: Callable[[], Any],
        ts_call: Callable[[], Any],
    ) -> Any:
        self._ensure_engine_mode()
        if self._truespan_mode is True:
            return ts_call()
        try:
            return legacy_call()
        except OSError as exc:
            if self._truespan_mode is None and self._is_not_found_os_error(exc):
                self._truespan_mode = True
                return ts_call()
            raise

    def health(self) -> dict[str, Any]:
        if self._injected_client is not None:
            return self._injected_client.health()
        if self._sdk_client is not None and self._truespan_mode is not True:
            resp = self._call_sdk(lambda sdk: sdk.health())
        else:
            resp = self._http_request("GET", "/health")
        if isinstance(resp, dict):
            self._truespan_mode = resp.get("engine_mode") == "truespan_v41"
        return resp

    def add(
        self,
        *,
        user_id: str,
        session_id: str,
        messages: list[dict[str, Any]],
        request_id: str | None = None,
        inline_proposal: dict[str, Any] | None = None,
        raw_compiler_output: str | None = None,
        compile_profile: str | None = None,
        source_kind: str | None = None,
        facets: list[str] | None = None,
        contradicts: list[str] | None = None,
        forgets: list[str] | None = None,
        updates: list[str] | None = None,
        after: list[str] | None = None,
        standing: bool | None = None,
        occurred_at_hint: str | None = None,
        defer_compile: bool | None = None,
    ) -> dict[str, Any]:
        self._remember_user(user_id)
        if self._injected_client is not None:
            return self._injected_client.add(
                user_id=user_id,
                session_id=session_id,
                messages=messages,
                request_id=request_id,
            )
        eff_request_id = (
            request_id.strip()
            if isinstance(request_id, str) and request_id.strip()
            else str(uuid.uuid4())
        )
        ts_msgs = _preserve_truespan_messages(messages)
        norm_msgs = _normalize_add_messages(messages)

        def _legacy() -> dict[str, Any]:
            if self._sdk_client is not None:
                return self._call_sdk(
                    lambda sdk: sdk.add(
                        user_id=user_id,
                        session_id=session_id,
                        messages=norm_msgs,
                        request_id=eff_request_id,
                    )
                )
            body: dict[str, Any] = {
                "request_id": eff_request_id,
                "user_id": user_id,
                "session_id": session_id,
                "messages": norm_msgs,
            }
            return self._http_request("POST", "/add", payload=body)

        return self._run_with_truespan_fallback(
            _legacy,
            lambda: truespan_add(
                self._http_request,
                user_id=user_id,
                session_id=session_id,
                raw_messages=ts_msgs,
                request_id=eff_request_id,
                inline_proposal=inline_proposal,
                raw_compiler_output=raw_compiler_output,
                compile_profile=compile_profile,
                source_kind=source_kind,
                facets=facets,
                contradicts=contradicts,
                forgets=forgets,
                updates=updates,
                after=after,
                standing=standing,
                occurred_at_hint=occurred_at_hint,
                defer_compile=defer_compile,
            ),
        )

    def flush(self, *, user_id: str | None = None) -> dict[str, Any]:
        self._remember_user(user_id)
        if self._injected_client is not None:
            return self._injected_client.flush(user_id=user_id)

        def _legacy() -> dict[str, Any]:
            if self._sdk_client is not None:
                return self._call_sdk(lambda sdk: sdk.flush(user_id=user_id))
            body = {"user_id": user_id} if user_id is not None else {}
            return self._http_request("POST", "/admin/flush", payload=body, use_admin_token=True)

        targets = (
            [user_id.strip()]
            if isinstance(user_id, str) and user_id.strip()
            else (list(self._seen_user_ids) or ["default"])
        )
        return self._run_with_truespan_fallback(
            _legacy,
            lambda: truespan_flush(self._http_request, user_ids=targets),
        )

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
        self._remember_user(user_id)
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
        else:

            def _legacy_search() -> dict[str, Any]:
                if self._sdk_client is not None:
                    return self._call_sdk(
                        lambda sdk: sdk.search_clean(
                            query,
                            user_id=user_id,
                            top_k=limit,
                            as_of=as_of,
                            policy_profile=profile,
                            search_mode="path_a",
                            read_profile="elastic",
                        )
                    )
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
                return self._http_request("POST", "/search", payload=body, extra_headers=headers)

            res = self._run_with_truespan_fallback(
                _legacy_search,
                lambda: truespan_search(
                    self._http_request,
                    user_id=user_id,
                    query=query,
                    limit=limit,
                    as_of=as_of,
                ),
            )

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
            if item["id"] == EMPTY_META_ID:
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
        self._remember_user(user_id)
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

        def _legacy_mems() -> dict[str, Any]:
            if self._sdk_client is not None:
                return self._call_sdk(
                    lambda sdk: sdk.export_memories(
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
                )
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

        return self._run_with_truespan_fallback(
            _legacy_mems,
            lambda: truespan_export_memories(
                self._http_request,
                user_id=user_id,
                as_of=as_of,
                occurred_from=occurred_from,
                occurred_to=occurred_to,
                memory_ids=memory_ids,
                active_only=active_only,
                include_segments=include_segments,
                offset=offset,
                limit=limit,
            ),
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
        self._remember_user(user_id)
        profile = policy_profile or self.policy_profile
        if self._injected_client is not None:
            return self._injected_client.export_segments(
                user_id=user_id,
                as_of=as_of,
                offset=offset,
                limit=limit,
                policy_profile=profile,
            )

        def _legacy_segs() -> dict[str, Any]:
            if self._sdk_client is not None:
                return self._call_sdk(
                    lambda sdk: sdk.export_segments(
                        user_id=user_id,
                        as_of=as_of,
                        offset=offset,
                        limit=limit,
                        policy_profile=profile,
                    )
                )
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

        return self._run_with_truespan_fallback(
            _legacy_segs,
            lambda: truespan_export_segments(
                self._http_request,
                user_id=user_id,
                as_of=as_of,
                offset=offset,
                limit=limit,
            ),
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
        self._remember_user(user_id)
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

        def _legacy_ev() -> dict[str, Any]:
            if self._sdk_client is not None:
                return self._call_sdk(
                    lambda sdk: sdk.export_evidence(
                        user_id=user_id,
                        as_of=as_of,
                        record_ids=record_ids,
                        expected_fingerprints=expected_fingerprints,
                        memory_id=memory_id,
                        ref_index=ref_index,
                        expected_fingerprint=expected_fingerprint,
                        policy_profile=profile,
                    )
                )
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

        return self._run_with_truespan_fallback(
            _legacy_ev,
            lambda: truespan_export_evidence(
                self._http_request,
                user_id=user_id,
                as_of=as_of,
                record_ids=record_ids,
                expected_fingerprints=expected_fingerprints,
                memory_id=memory_id,
                ref_index=ref_index,
                expected_fingerprint=expected_fingerprint,
            ),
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
        return paginate_export(
            lambda offset, limit: self.export_memories(
                user_id,
                as_of=as_of,
                active_only=active_only,
                include_segments=include_segments,
                offset=offset,
                limit=limit,
                policy_profile=policy_profile,
            ),
            max_items=max_items,
            page_size=MAX_EXPORT_LIMIT,
        )

    def export_all_segments(
        self,
        user_id: str,
        *,
        as_of: str | None = None,
        max_items: int = 2000,
        policy_profile: str | None = None,
    ) -> list[dict[str, Any]]:
        return paginate_export(
            lambda offset, limit: self.export_segments(
                user_id,
                as_of=as_of,
                offset=offset,
                limit=limit,
                policy_profile=policy_profile,
            ),
            max_items=max_items,
            page_size=MAX_EXPORT_LIMIT,
        )


# Backward-compatible class alias.
MrMemSearch = MrMemService
