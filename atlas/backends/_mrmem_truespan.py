"""TrueSpan v4.1 (/v1/memory/*) HTTP projection adapter for Atlas MrMemService.

Bridges MR-Mem TrueSpan servers onto Atlas's read/export/search/write service
contract without direct SQLite access, client-side proposal fabrication, or
destructive text rewriting.
"""

from __future__ import annotations

import contextvars
import hashlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from ._mrmem_common import FORGOTTEN_TOMBSTONE_ID

RequestFn = Callable[..., dict[str, Any]]

TRUESPAN_MAX_BLOCKS = 2000

_PROJECTION_CACHE: contextvars.ContextVar[dict[tuple[Any, ...], tuple[Any, ...]] | None] = (
    contextvars.ContextVar("atlas_truespan_projection_cache", default=None)
)


@contextmanager
def truespan_request_cache() -> Iterator[None]:
    """Scope an in-memory timeline projection cache to a single Atlas request."""
    existing = _PROJECTION_CACHE.get()
    if existing is not None:
        yield
        return
    token = _PROJECTION_CACHE.set({})
    try:
        yield
    finally:
        _PROJECTION_CACHE.reset(token)


def _clean_id_list(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        val = str(raw or "").strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _build_explicit_governance_proposal(
    raw_messages: list[dict[str, Any]],
    *,
    forgets: list[str],
    updates: list[str],
    contradicts: list[str],
    after: list[str],
    standing: bool | None,
    occurred_at_hint: str | None,
) -> dict[str, Any] | None:
    """Build a structural proposal ONLY when the caller explicitly requested governance edges."""
    if not (
        forgets
        or updates
        or contradicts
        or after
        or standing is not None
        or occurred_at_hint
    ):
        return None
    first_msg = raw_messages[0] if raw_messages else {}
    raw_text = " ".join(str(first_msg.get("content") or "").replace("```", " ").split())
    if len(raw_text) > 320:
        raw_text = raw_text[:319].rstrip() + "…"
    role_raw = str(first_msg.get("role") or "user").strip().lower()
    anchor = "assistant" if role_raw == "assistant" else "user"

    item: dict[str, Any] = {
        "standing": bool(standing) if standing is not None else False,
        "text": raw_text or "Memory governance update",
    }
    if len(raw_messages) == 1:
        item["anchors"] = [anchor]
    else:
        item["id"] = "B1"
        item["message_indices"] = list(range(len(raw_messages)))

    if forgets:
        item["action"] = "forgets"
        item["target_id"] = forgets[0]
        item["forgets"] = forgets
        if len(item["text"]) < 14:
            item["text"] = f"Forget memory {', '.join(forgets)}"
    elif updates:
        item["action"] = "updates"
        item["target_id"] = updates[0]
        item["updates"] = updates
    elif contradicts:
        item["action"] = "contradicts"
        item["target_id"] = contradicts[0]
        item["contradicts"] = contradicts
    else:
        item["action"] = "new"

    if after:
        item["after"] = after
    if occurred_at_hint:
        item["occurred_at_hint"] = occurred_at_hint
    return {"v": 1, "items": [item]}


def _format_truespan_messages(raw_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ts_messages: list[dict[str, Any]] = []
    for m in raw_messages:
        msg_out: dict[str, Any] = {
            "role": str(m.get("role") or "user"),
            "content": str(m.get("content") or ""),
        }
        if m.get("source_kind"):
            msg_out["source_kind"] = str(m["source_kind"])
        if "timestamp" in m and m["timestamp"] is not None:
            raw_ts = m["timestamp"]
            if not (isinstance(raw_ts, str) and not raw_ts.strip()):
                msg_out["timestamp"] = raw_ts
        if m.get("speaker"):
            msg_out["speaker"] = m["speaker"]
        ts_messages.append(msg_out)
    return ts_messages


def truespan_add(
    request_fn: RequestFn,
    *,
    user_id: str,
    session_id: str,
    raw_messages: list[dict[str, Any]],
    request_id: str,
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
    payload: dict[str, Any] = {
        "request_id": request_id,
        "user_id": user_id,
        "session_id": session_id,
        "messages": _format_truespan_messages(raw_messages),
    }
    if source_kind:
        payload["source_kind"] = source_kind
    if compile_profile:
        payload["compile_profile"] = compile_profile
    if isinstance(raw_compiler_output, str) and raw_compiler_output.strip():
        payload["raw_compiler_output"] = raw_compiler_output
    if isinstance(defer_compile, bool):
        payload["defer_compile"] = defer_compile

    clean_facets = _clean_id_list(facets)
    clean_contra = _clean_id_list(contradicts)
    clean_forgets = _clean_id_list(forgets)
    clean_updates = _clean_id_list(updates)
    clean_after = _clean_id_list(after)
    clean_occ = str(occurred_at_hint).strip() if occurred_at_hint else None

    if clean_facets:
        payload["facets"] = clean_facets
    if clean_contra:
        payload["contradicts"] = clean_contra
    if clean_occ:
        payload["occurred_at_hint"] = clean_occ

    eff_proposal = inline_proposal
    if eff_proposal is None:
        eff_proposal = _build_explicit_governance_proposal(
            raw_messages,
            forgets=clean_forgets,
            updates=clean_updates,
            contradicts=clean_contra,
            after=clean_after,
            standing=standing,
            occurred_at_hint=clean_occ,
        )
    if isinstance(eff_proposal, dict):
        payload["inline_proposal"] = eff_proposal

    resp = request_fn("POST", "/v1/memory/add", payload=payload)
    touched_ids = list(resp.get("touched_ids") or [])
    span_ids = list(resp.get("span_ids") or [])
    deduped_existing = list(resp.get("deduped_existing_span_ids") or [])
    return {
        "ok": True,
        "success": True,
        "engine_mode": "truespan_v41",
        "request_id": request_id,
        "user_id": user_id,
        "session_id": session_id,
        "window_id": resp.get("window_id", ""),
        "window_sha256": resp.get("window_sha256", ""),
        "span_count": int(resp.get("span_count", len(span_ids))),
        "span_ids": span_ids,
        "deduped_span_count": int(resp.get("deduped_span_count", 0)),
        "deduped_existing_span_ids": deduped_existing,
        "msg_range": list(resp.get("msg_range") or []),
        "pending_span_ids": list(resp.get("pending_span_ids") or []),
        "admission_path": resp.get("admission_path"),
        "compiler_used": resp.get("compiler_used"),
        "compiler_llm_calls": int(resp.get("compiler_llm_calls", 0)),
        "touched_ids": touched_ids,
        "blocks": len(touched_ids),
    }


def truespan_flush(
    request_fn: RequestFn,
    *,
    user_ids: list[str],
) -> dict[str, Any]:
    targets = [u for u in dict.fromkeys(user_ids) if u] or ["default"]
    last_resp: dict[str, Any] = {}
    for uid in targets:
        last_resp = request_fn(
            "POST",
            "/v1/memory/sleep",
            payload={"user_id": uid},
            use_admin_token=True,
        )
    return {
        "ok": True,
        "flushed": True,
        "user_id": targets[0] if len(targets) == 1 else None,
        "flushed_users": targets,
        **last_resp,
    }


def truespan_search(
    request_fn: RequestFn,
    *,
    user_id: str,
    query: str,
    limit: int,
    as_of: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "user_id": user_id,
        "query": query,
        "preset": "v4.1_interactive",
    }
    if as_of is not None:
        body["as_of"] = as_of
    resp = request_fn("POST", "/v1/memory/search", payload=body)
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for ft in resp.get("forget_tombstones") or ():
        if isinstance(ft, dict) and str(ft.get("text") or "").strip():
            out.append(
                {
                    "id": FORGOTTEN_TOMBSTONE_ID,
                    "content": str(ft["text"]).strip(),
                    "score": 1.0,
                }
            )
            break

    for sb in resp.get("summaries") or ():
        if not isinstance(sb, dict):
            continue
        gid = str(sb.get("global_id") or sb.get("id") or "").strip()
        txt = str(sb.get("text") or sb.get("summary") or "").strip()
        if not gid or not txt or gid in seen_ids:
            continue
        seen_ids.add(gid)
        raw_score = sb.get("z_score", sb.get("score", 0.0))
        score = float(raw_score) if isinstance(raw_score, (int, float)) else 0.0
        entry: dict[str, Any] = {"id": gid, "content": txt, "score": score}
        if sb.get("timestamp"):
            entry["created_at"] = sb["timestamp"]
        out.append(entry)

    for sp in (*(resp.get("hot_tail_spans") or ()), *(resp.get("spans") or ())):
        if len(out) >= limit or not isinstance(sp, dict):
            break
        if not sp.get("raw_fallback") and out:
            continue
        sid = str(sp.get("span_id") or sp.get("id") or "").strip()
        ftxt = str(sp.get("full_text") or sp.get("text") or "").strip()
        raw_id = f"raw:{sid}" if sid else ""
        if not raw_id or not ftxt or raw_id in seen_ids:
            continue
        seen_ids.add(raw_id)
        sp_entry: dict[str, Any] = {"id": raw_id, "content": ftxt, "score": 0.5}
        if sp.get("timestamp"):
            sp_entry["created_at"] = sp["timestamp"]
        out.append(sp_entry)

    return {"data": out[:limit]}


def span_fingerprint(session_id: str, role: str, content: str) -> str:
    digest = hashlib.sha256(f"{session_id}\0{role}\0{content}".encode()).hexdigest()
    return f"sha256:{digest}"


def _project_block(
    blk: dict[str, Any],
    ref_by_id: dict[str, dict[str, Any]],
    segs_by_member: dict[str, list[dict[str, Any]]],
) -> dict[str, Any] | None:
    gid = str(blk.get("global_id") or "").strip()
    if not gid:
        return None
    updated_by = _clean_id_list(blk.get("updated_by"))
    supersedes = _clean_id_list(blk.get("updates"))
    supports = _clean_id_list(blk.get("after"))
    contradicts = _clean_id_list(blk.get("contradicts"))
    contradicted_by = _clean_id_list(blk.get("contradicted_by"))
    facets = _clean_id_list(blk.get("facets"))
    attrs: dict[str, str] = {"standing": "true" if blk.get("standing") else "false"}
    if facets:
        attrs["facets"] = ",".join(facets)
    occ = str(blk.get("occurred_at_hint") or blk.get("timestamp") or "").strip() or None
    known = str(blk.get("timestamp") or blk.get("occurred_at_hint") or "").strip() or None
    refs = [ref_by_id[sid] for sid in (blk.get("spans") or ()) if sid in ref_by_id]
    return {
        "memory_id": gid,
        "content": str(blk.get("text") or ""),
        "occurred_at": occ,
        "known_at": known,
        "lifecycle": "superseded" if updated_by else "active",
        "compiler_version": "truespan_v41",
        "attributes": attrs,
        "supports_memory_ids": supports,
        "supersedes_memory_ids": supersedes,
        "superseded_by_memory_ids": updated_by,
        "contradicts_memory_ids": contradicts,
        "contradicted_by_memory_ids": contradicted_by,
        "source_refs": refs,
        "segments": list(segs_by_member.get(gid, ())),
    }


def _fetch_timeline_projection(
    request_fn: RequestFn,
    *,
    user_id: str,
    as_of: str | None = None,
    sb_ids: list[str] | None = None,
    start_ts: str | None = None,
    end_ts: str | None = None,
    include_stretches: bool = True,
    expand_hops: int = 1,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, Any]], bool]:
    cache = _PROJECTION_CACHE.get()
    clean_sbs = tuple(_clean_id_list(sb_ids)) if sb_ids is not None else None
    full_key = (user_id, as_of, None, None, None, True)
    if cache is not None and full_key in cache:
        return cache[full_key]  # type: ignore[return-value]

    is_full_scan = clean_sbs is None and not start_ts and not end_ts
    eff_stretches = True if (cache is not None and is_full_scan) else bool(include_stretches)
    cache_key = (user_id, as_of, clean_sbs, start_ts, end_ts, eff_stretches)
    if cache is not None and cache_key in cache:
        return cache[cache_key]  # type: ignore[return-value]

    body: dict[str, Any] = {
        "user_id": user_id,
        "include_spans": True,
        "include_stretches": eff_stretches,
        "include_project_tree": False,
        "max_blocks": TRUESPAN_MAX_BLOCKS,
    }
    if as_of is not None:
        body["as_of"] = as_of
    if clean_sbs is not None:
        body["sb_ids"] = list(clean_sbs)
        body["expand_hops"] = max(0, min(2, int(expand_hops)))
    if start_ts:
        body["start_ts"] = start_ts
    if end_ts:
        body["end_ts"] = end_ts

    tl = request_fn("POST", "/v1/memory/export_timeline", payload=body)
    raw_blocks = [b for b in (tl.get("blocks") or ()) if isinstance(b, dict)]
    raw_spans = [s for s in (tl.get("spans") or ()) if isinstance(s, dict)]
    raw_stretches = [st for st in (tl.get("stretches") or ()) if isinstance(st, dict)]
    truncated = len(raw_blocks) >= TRUESPAN_MAX_BLOCKS

    ev_by_id: dict[str, dict[str, Any]] = {}
    ref_by_id: dict[str, dict[str, Any]] = {}
    for sp in raw_spans:
        sid = str(sp.get("span_id") or "").strip()
        if not sid:
            continue
        sess = str(sp.get("session_id") or "default")
        role = str(sp.get("role") or "user")
        content = str(sp.get("full_text") or "")
        fp = span_fingerprint(sess, role, content)
        occ = str(sp.get("timestamp") or "").strip() or None
        if not sp.get("time_given", bool(occ)):
            occ = None
        ev_by_id[sid] = {
            "record_id": sid,
            "session_id": sess,
            "role": role,
            "content": content,
            "occurred_at": occ,
            "fingerprint": fp,
            "verification": "source_fingerprint_matched",
        }
        ref_by_id[sid] = {
            "session_id": sess,
            "record_id": sid,
            "fingerprint": fp,
        }

    text_by_gid = {
        str(b.get("global_id") or ""): str(b.get("text") or "")
        for b in raw_blocks
        if b.get("global_id")
    }
    segments = (
        _project_timeline_segments(raw_stretches, raw_blocks, text_by_gid)
        if eff_stretches
        else []
    )
    segs_by_member: dict[str, list[dict[str, Any]]] = {}
    for seg in segments:
        for mid in seg.get("member_ids") or ():
            segs_by_member.setdefault(mid, []).append(seg)

    memories: list[dict[str, Any]] = []
    for blk in raw_blocks:
        projected = _project_block(blk, ref_by_id, segs_by_member)
        if projected is not None:
            memories.append(projected)

    result = (memories, segments, ev_by_id, truncated)
    if cache is not None:
        cache[cache_key] = result
    return result


def _project_timeline_segments(
    raw_stretches: list[dict[str, Any]],
    raw_blocks: list[dict[str, Any]],
    text_by_gid: dict[str, str],
) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    for idx, st in enumerate(raw_stretches, start=1):
        tid = str(st.get("stretch_id") or f"ST_{idx}").strip()
        mids = [str(m) for m in (st.get("member_sb_ids") or ()) if str(m).strip()]
        if not mids:
            continue
        summary = str(st.get("stretch_summary") or "").strip()
        if not summary:
            summary = " -> ".join(text_by_gid.get(m, m)[:80] for m in mids[:4])
        sess_list = [str(s) for s in (st.get("session_ids") or ()) if str(s).strip()]
        segments.append(
            {
                "thread_id": tid,
                "window_id": sess_list[0] if sess_list else None,
                "summary": summary,
                "last_seq": idx,
                "member_ids": mids,
            }
        )
    if segments or not raw_blocks:
        return segments

    by_sess: dict[str, list[str]] = {}
    for blk in raw_blocks:
        gid = str(blk.get("global_id") or "").strip()
        if gid and not blk.get("updated_by"):
            sess = str(blk.get("session_id") or "default")
            by_sess.setdefault(sess, []).append(gid)
    for idx, (sess, mids) in enumerate(by_sess.items(), start=1):
        segments.append(
            {
                "thread_id": f"session:{sess}",
                "window_id": sess,
                "summary": " -> ".join(text_by_gid.get(m, m)[:80] for m in mids[:4]),
                "last_seq": idx,
                "member_ids": mids,
            }
        )
    return segments


def truespan_export_memories(
    request_fn: RequestFn,
    *,
    user_id: str,
    as_of: str | None = None,
    occurred_from: str | None = None,
    occurred_to: str | None = None,
    memory_ids: list[str] | None = None,
    active_only: bool = True,
    include_segments: bool = False,
    offset: int = 0,
    limit: int = 50,
) -> dict[str, Any]:
    memories, _, _, truncated = _fetch_timeline_projection(
        request_fn,
        user_id=user_id,
        as_of=as_of,
        sb_ids=memory_ids,
        start_ts=occurred_from,
        end_ts=occurred_to,
        include_stretches=include_segments,
        expand_hops=1 if include_segments else 0,
    )
    want_ids = {m.upper() for m in memory_ids} if memory_ids is not None else None
    raw_want = set(memory_ids) if memory_ids is not None else None
    filtered: list[dict[str, Any]] = []
    for mem in memories:
        if active_only and mem["lifecycle"] != "active":
            continue
        mid = mem["memory_id"]
        if want_ids is not None and mid not in (raw_want or set()) and mid.upper() not in want_ids:
            continue
        occ = mem.get("occurred_at") or ""
        if occurred_from and occ and occ < occurred_from:
            continue
        if occurred_to and occ and occ > occurred_to:
            continue
        item = dict(mem)
        if not include_segments:
            item.pop("segments", None)
        filtered.append(item)
    eff_off = max(0, int(offset))
    eff_lim = max(1, int(limit))
    page = filtered[eff_off : eff_off + eff_lim]
    resp: dict[str, Any] = {
        "data": page,
        "total": len(filtered),
        "offset": eff_off,
        "limit": eff_lim,
        "has_more": eff_off + len(page) < len(filtered),
    }
    if truncated:
        resp["truncated"] = True
        resp["max_blocks"] = TRUESPAN_MAX_BLOCKS
    return resp


def truespan_export_segments(
    request_fn: RequestFn,
    *,
    user_id: str,
    as_of: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> dict[str, Any]:
    _, segments, _, truncated = _fetch_timeline_projection(
        request_fn,
        user_id=user_id,
        as_of=as_of,
        include_stretches=True,
    )
    eff_off = max(0, int(offset))
    eff_lim = max(1, int(limit))
    page = segments[eff_off : eff_off + eff_lim]
    resp: dict[str, Any] = {
        "data": page,
        "total": len(segments),
        "offset": eff_off,
        "limit": eff_lim,
        "has_more": eff_off + len(page) < len(segments),
    }
    if truncated:
        resp["truncated"] = True
    return resp


def truespan_export_evidence(
    request_fn: RequestFn,
    *,
    user_id: str,
    as_of: str | None = None,
    record_ids: list[str] | None = None,
    expected_fingerprints: dict[str, str] | None = None,
    memory_id: str | None = None,
    ref_index: int | None = None,
    expected_fingerprint: str | None = None,
) -> dict[str, Any]:
    if record_ids is not None:
        _, _, ev_by_id, _ = _fetch_timeline_projection(
            request_fn,
            user_id=user_id,
            as_of=as_of,
            include_stretches=False,
        )
        rows: list[dict[str, Any]] = []
        exp_map = expected_fingerprints or {}
        for rid in record_ids:
            ev = ev_by_id.get(rid)
            if ev is None:
                continue
            if rid in exp_map and exp_map[rid] and exp_map[rid] != ev["fingerprint"]:
                continue
            rows.append(dict(ev))
        return {"data": rows}

    if memory_id is not None:
        memories, _, ev_by_id, _ = _fetch_timeline_projection(
            request_fn,
            user_id=user_id,
            as_of=as_of,
            sb_ids=[memory_id],
            include_stretches=False,
            expand_hops=0,
        )
        target = next(
            (
                m
                for m in memories
                if (m["memory_id"] == memory_id or m["memory_id"].upper() == memory_id.upper())
                and m["lifecycle"] == "active"
            ),
            None,
        )
        if target is None:
            return {"data": []}
        refs = target.get("source_refs") or []
        idx = 0 if ref_index is None else int(ref_index)
        if idx < 0 or idx >= len(refs):
            return {"data": []}
        ref = refs[idx]
        if expected_fingerprint and ref.get("fingerprint") != expected_fingerprint:
            return {"data": []}
        ev = ev_by_id.get(ref["record_id"])
        return {"data": [dict(ev)] if ev is not None else []}

    return {"data": []}
