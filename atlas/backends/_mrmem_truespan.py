"""TrueSpan v4.1 (/v1/memory/*) HTTP projection adapter for Atlas MrMemService.

Bridges MR-Mem TrueSpan-only servers (post Gen-1 retirement in 8e048af) onto
Atlas's read/export/search/write service contract without direct SQLite access.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ._mrmem_common import FORGOTTEN_TOMBSTONE_ID

RequestFn = Callable[..., dict[str, Any]]

_FENCED_CODE_RE = re.compile(r"```[\s\S]*?(?:```|$)")
_TRACEBACK_RE = re.compile(
    r"Traceback \(most recent call last\):[\s\S]*?(?=\n\s*\n|\Z)",
    re.IGNORECASE,
)
_FORMULA_EQ_RE = re.compile(
    r"([A-Za-z0-9_)\]])\s*=\s*([A-Za-z0-9_(\[-]+\s*[+*/]\s*[A-Za-z0-9_(\[]+)"
)
_STEP_MARKER_RE = re.compile(r"(?:^|(?<=[\s；;]))([1-9])[.)、]\s*")
_FORGET_ECHO_RE = re.compile(
    r"\b(?:forgot|forgotten|erased|deleted|removed|retracted)\b"
    r"|已(?:彻底)?(?:封存|遗忘|忘掉|抹除|抹掉|删除|作废)|不再记住",
    re.IGNORECASE,
)
_ISO_DT_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:19|20)\d{2}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])"
    r"(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?(?!\d)"
)
_CURRENCY_RE = re.compile(r"[$€£¥]\s*\d+(?:,\d{3})*(?:\.\d+)?")
_CLOCK_RE = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)")
_PERCENT_RE = re.compile(r"(?<!\d)\d+(?:\.\d+)?\s*%")
_MEASURE_RE = re.compile(
    r"(?<!\d)\d+(?:\.\d+)?\s*(?:ms|msec|sec|seconds|MB|GB|KB|chars|tokens|毫秒|秒|字符)(?![a-zA-Z])",
    re.IGNORECASE,
)
_PROPER_ENTITY_RE = re.compile(
    r"(?:\b[vV]\d+(?:\.\d+)*\b"
    r"|\b(?:Stage|Phase|Tier|Step|Wave|Layer|Batch|Rule|Gen)[-\s]?\d+[A-Za-z]?\b"
    r"|\b(?:Python|PostgreSQL|Postgres|SQLite|MySQL|Redis|Node(?:\.js)?|TrueSpan|Atlas|MR-Mem|HTTP|TLS)"
    r"[-\s/]?(?:[vV]?\d+(?:\.\d+)*(?:-[A-Za-z0-9.]+)?)\b)"
)
_DECIMAL_RE = re.compile(r"(?<!\d)\d+(?:\.\d+)+(?!\d)")
_BIG_NUM_RE = re.compile(r"(?<![A-Za-z0-9_-])\d{5,}(?![A-Za-z0-9_-])")


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _sanitize_proposal_sb_text(raw_content: str) -> str:
    use_zh = _has_cjk(raw_content)
    txt = _FENCED_CODE_RE.sub(" 代码片段 " if use_zh else " code snippet ", raw_content or "")
    txt = _TRACEBACK_RE.sub(" 堆栈摘要 " if use_zh else " stack trace ", txt)
    txt = _FORMULA_EQ_RE.sub(r"\1 corresponds to \2", txt)
    txt = _STEP_MARKER_RE.sub("• ", txt)
    txt = _FORGET_ECHO_RE.sub("记录状态变更" if use_zh else "status noted", txt)
    protected: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x00ENT{len(protected) - 1}\x00"

    txt = _PROPER_ENTITY_RE.sub(_stash, txt)
    txt = _ISO_DT_SCRUB_RE.sub("", txt)
    txt = _CURRENCY_RE.sub("若干金额" if use_zh else "an amount", txt)
    txt = _CLOCK_RE.sub("特定时刻" if use_zh else "a timestamp", txt)
    txt = _PERCENT_RE.sub("一定比例" if use_zh else "a ratio", txt)
    txt = _MEASURE_RE.sub("实测开销" if use_zh else "measured duration", txt)
    txt = _DECIMAL_RE.sub("实测指标" if use_zh else "metric value", txt)
    txt = _BIG_NUM_RE.sub("多位数标识" if use_zh else "numeric id", txt)
    for idx, ent in enumerate(protected):
        txt = txt.replace(f"\x00ENT{idx}\x00", ent)
    txt = " ".join(txt.split()).strip(" ,;，；、:：-")
    if len(txt) > 310:
        txt = txt[:309].rstrip(" ,;，；、:：.-") + "…"
    if len(txt) < 20:
        prefix = "记忆归档记录：" if use_zh else "Archived memory note: "
        suffix = "（原文已完整保存）" if use_zh else " (verbatim source preserved)"
        fallback_mid = "会话条目" if use_zh else "entry"
        txt = f"{prefix}{txt or fallback_mid}{suffix}"
    return txt[:330]


def _build_inline_proposal(norm_msgs: list[dict[str, Any]]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    single = len(norm_msgs) == 1
    for idx, msg in enumerate(norm_msgs, start=1):
        role_raw = str(msg.get("role") or "user").strip().lower()
        anchor = "assistant" if role_raw == "assistant" else "user"
        item: dict[str, Any] = {
            "action": "new",
            "standing": bool(msg.get("standing", False)),
            "text": _sanitize_proposal_sb_text(str(msg.get("content") or "")),
        }
        if single:
            item["anchors"] = [anchor]
        else:
            item["id"] = f"B{idx}"
            item["message_indices"] = [idx - 1]
            if idx > 1:
                item["after"] = [f"B{idx - 1}"]
        ts_val = msg.get("timestamp")
        if isinstance(ts_val, int):
            item["occurred_at_hint"] = datetime.fromtimestamp(
                ts_val / 1000.0, tz=UTC
            ).strftime("%Y-%m-%d")
        items.append(item)
    return {"v": 1, "items": items}


def truespan_add(
    request_fn: RequestFn,
    *,
    user_id: str,
    session_id: str,
    norm_messages: list[dict[str, Any]],
    request_id: str,
) -> dict[str, Any]:
    ts_messages = [
        {
            "role": str(m.get("role") or "user"),
            "content": str(m.get("content") or ""),
            "source_kind": "user_authored",
            **({"timestamp": m["timestamp"]} if "timestamp" in m else {}),
            **({"speaker": m["speaker"]} if "speaker" in m else {}),
        }
        for m in norm_messages
    ]
    payload: dict[str, Any] = {
        "request_id": request_id,
        "user_id": user_id,
        "session_id": session_id,
        "source_kind": "user_authored",
        "messages": ts_messages,
        "inline_proposal": _build_inline_proposal(norm_messages),
    }
    resp = request_fn("POST", "/v1/memory/add", payload=payload)
    return {
        "ok": True,
        "success": True,
        "engine_mode": "truespan_v41",
        "request_id": request_id,
        "user_id": user_id,
        "session_id": session_id,
        "window_id": resp.get("window_id", ""),
        "window_sha256": resp.get("window_sha256", ""),
        "touched_ids": list(resp.get("touched_ids") or []),
        "blocks": len(resp.get("touched_ids") or ()),
    }


def truespan_flush(request_fn: RequestFn, *, user_id: str) -> dict[str, Any]:
    resp = request_fn(
        "POST",
        "/v1/memory/sleep",
        payload={"user_id": user_id},
        use_admin_token=True,
    )
    return {"ok": True, "flushed": True, "user_id": user_id, **resp}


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


def _span_fingerprint(session_id: str, role: str, content: str) -> str:
    digest = hashlib.sha256(f"{session_id}\0{role}\0{content}".encode()).hexdigest()
    return f"sha256:{digest}"


def _fetch_timeline_projection(
    request_fn: RequestFn,
    *,
    user_id: str,
    as_of: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    body: dict[str, Any] = {
        "user_id": user_id,
        "include_spans": True,
        "include_stretches": True,
        "include_project_tree": True,
    }
    if as_of is not None:
        body["as_of"] = as_of
    tl = request_fn("POST", "/v1/memory/export_timeline", payload=body)
    raw_blocks = [b for b in (tl.get("blocks") or ()) if isinstance(b, dict)]
    raw_spans = [s for s in (tl.get("spans") or ()) if isinstance(s, dict)]
    raw_stretches = [st for st in (tl.get("stretches") or ()) if isinstance(st, dict)]

    ev_by_id: dict[str, dict[str, Any]] = {}
    ref_by_id: dict[str, dict[str, Any]] = {}
    for sp in raw_spans:
        sid = str(sp.get("span_id") or "").strip()
        if not sid:
            continue
        sess = str(sp.get("session_id") or "default")
        role = str(sp.get("role") or "user")
        content = str(sp.get("full_text") or "")
        fp = _span_fingerprint(sess, role, content)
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
    segments = _project_timeline_segments(raw_stretches, raw_blocks, text_by_gid)
    segs_by_member: dict[str, list[dict[str, Any]]] = {}
    for seg in segments:
        for mid in seg.get("member_ids") or ():
            segs_by_member.setdefault(mid, []).append(seg)

    memories: list[dict[str, Any]] = []
    for blk in raw_blocks:
        gid = str(blk.get("global_id") or "").strip()
        if not gid:
            continue
        updated_by = [str(x) for x in (blk.get("updated_by") or ()) if str(x).strip()]
        supports = list(
            dict.fromkeys(
                str(x)
                for x in (*(blk.get("updates") or ()), *(blk.get("after") or ()))
                if str(x).strip()
            )
        )
        contradicts = list(
            dict.fromkeys(
                str(x)
                for x in (*(blk.get("contradicts") or ()), *(blk.get("contradicted_by") or ()))
                if str(x).strip()
            )
        )
        facets = [str(f) for f in (blk.get("facets") or ()) if str(f).strip()]
        attrs: dict[str, str] = {"standing": "true" if blk.get("standing") else "false"}
        if facets:
            attrs["facets"] = ",".join(facets)
        occ = str(blk.get("occurred_at_hint") or blk.get("timestamp") or "").strip() or None
        known = str(blk.get("timestamp") or blk.get("occurred_at_hint") or "").strip() or None
        refs = [ref_by_id[sid] for sid in (blk.get("spans") or ()) if sid in ref_by_id]
        memories.append(
            {
                "memory_id": gid,
                "content": str(blk.get("text") or ""),
                "occurred_at": occ,
                "known_at": known,
                "lifecycle": "superseded" if updated_by else "active",
                "compiler_version": "truespan_v41",
                "attributes": attrs,
                "supports_memory_ids": supports,
                "contradicts_memory_ids": contradicts,
                "source_refs": refs,
                "segments": list(segs_by_member.get(gid, ())),
            }
        )
    return memories, segments, ev_by_id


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
    memories, _, _ = _fetch_timeline_projection(request_fn, user_id=user_id, as_of=as_of)
    want_ids = set(memory_ids) if memory_ids is not None else None
    filtered: list[dict[str, Any]] = []
    for mem in memories:
        if active_only and mem["lifecycle"] != "active":
            continue
        if want_ids is not None and mem["memory_id"] not in want_ids:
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
    return {
        "data": page,
        "total": len(filtered),
        "offset": eff_off,
        "limit": eff_lim,
        "has_more": eff_off + len(page) < len(filtered),
    }


def truespan_export_segments(
    request_fn: RequestFn,
    *,
    user_id: str,
    as_of: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> dict[str, Any]:
    _, segments, _ = _fetch_timeline_projection(request_fn, user_id=user_id, as_of=as_of)
    eff_off = max(0, int(offset))
    eff_lim = max(1, int(limit))
    page = segments[eff_off : eff_off + eff_lim]
    return {
        "data": page,
        "total": len(segments),
        "offset": eff_off,
        "limit": eff_lim,
        "has_more": eff_off + len(page) < len(segments),
    }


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
    memories, _, ev_by_id = _fetch_timeline_projection(request_fn, user_id=user_id, as_of=as_of)
    if record_ids is not None:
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
        target = next(
            (m for m in memories if m["memory_id"] == memory_id and m["lifecycle"] == "active"),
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
