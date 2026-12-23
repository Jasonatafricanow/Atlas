"""Structured, scoped HTTP read projections over MR-Mem v0.2 (/v1/export/*).

Optional display-only metadata (precision, session_display_name, source_kind,
sensitive) may live in Atlas's own read-only ``<data_dir>/atlas_precision.sqlite``.
MR-Mem's internal SQLite files are never accessed.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Collection
from contextlib import closing
from pathlib import Path
from typing import Any

from .mrmem_reader import MrMemReader

_SENSITIVE_BATCH_LIMIT = 200


def sqlite_readonly_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def _include_sensitive(params: dict[str, Any] | None) -> bool:
    if not params:
        return False
    val = params.get("sensitive")
    return val is True or str(val) == "1"


def _resolve_precision_ts(meta: dict[str, Any], fallback: Any) -> Any:
    if meta.get("precision") == "day" and meta.get("source_date"):
        return meta["source_date"]
    return fallback


def _iter_relations(
    memories: list[dict[str, Any]],
    visible_ids: Collection[str],
) -> list[tuple[str, str, str]]:
    relations: list[tuple[str, str, str]] = []
    for mem in memories:
        src = mem["memory_id"]
        for field, kind in (
            ("supports_memory_ids", "supports"),
            ("contradicts_memory_ids", "contradicts"),
        ):
            for dst in mem.get(field) or []:
                if dst in visible_ids:
                    relations.append((src, dst, kind))
    return relations


class MrMemFull(MrMemReader):
    def _has_precision_db(self) -> bool:
        return self.data_dir is not None and (self.data_dir / "atlas_precision.sqlite").is_file()

    def precision(self, record_id: str) -> dict[str, Any]:
        if self.data_dir is None:
            return {}
        db_path = self.data_dir / "atlas_precision.sqlite"
        if not db_path.is_file():
            return {}
        with closing(sqlite3.connect(sqlite_readonly_uri(db_path), uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='atlas_source_precision'"
            ).fetchone()
            if not exists:
                return {}
            row = db.execute(
                "SELECT * FROM atlas_source_precision WHERE record_id=?", (record_id,)
            ).fetchone()
        return dict(row) if row else {}

    def _fetch_sensitive_flags(self, memory_ids: list[str]) -> dict[str, bool]:
        unique_ids = list(dict.fromkeys(memory_ids))
        if not unique_ids:
            return {}
        extra = self.service.export_memories(
            self.user_id,
            memory_ids=unique_ids,
            active_only=True,
            limit=min(_SENSITIVE_BATCH_LIMIT, len(unique_ids)),
        )
        return {
            mem["memory_id"]: bool(self._project_item(mem).get("sensitive", False))
            for mem in (extra.get("data") or [])
        }

    def _project_item(self, memory: dict[str, Any]) -> dict[str, Any]:
        result = super()._project_item(memory)
        dates: list[str] = []
        sensitive = False
        for ref in memory.get("source_refs") or []:
            meta = self.precision(ref["record_id"])
            sensitive = sensitive or bool(meta.get("sensitive"))
            ts = _resolve_precision_ts(meta, result["ts"])
            if ts:
                dates.append(ts)
        if dates:
            result["ts"] = min(dates)
        result["sensitive"] = sensitive
        return result

    def _project_enriched(self, memory: dict[str, Any]) -> dict[str, Any]:
        item = self._project_item(memory)
        item.update(
            known_at=memory.get("known_at"),
            compiler_version=memory.get("compiler_version"),
            attributes=dict(memory.get("attributes") or {}),
            supports=list(memory.get("supports_memory_ids") or []),
            contradicts=list(memory.get("contradicts_memory_ids") or []),
        )
        return item

    @staticmethod
    def _history_row(memory: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": memory["memory_id"],
            "lifecycle": memory["lifecycle"],
            "known_at": memory.get("known_at"),
        }

    @staticmethod
    def _attach_precision_meta(
        payload: dict[str, Any], meta: dict[str, Any], is_sensitive: bool
    ) -> dict[str, Any]:
        payload.update(
            source_kind=meta.get("source_kind"),
            time_precision=meta.get("precision"),
            sensitive=is_sensitive,
        )
        return payload

    def overview(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        result = super().overview(params)
        sensitive_by_id: dict[str, bool] = {
            item["id"]: bool(item.get("sensitive", False)) for item in result["items"]
        }
        missing_ids = [
            mid
            for seg in result["segments"]
            for mid in seg.get("member_ids", [])
            if mid not in sensitive_by_id
        ]
        sensitive_by_id.update(self._fetch_sensitive_flags(missing_ids))
        for seg in result["segments"]:
            seg["sensitive"] = any(sensitive_by_id.get(mid, False) for mid in seg["member_ids"])
        if not include_sensitive:
            visible_items = [item for item in result["items"] if not item.get("sensitive")]
            visible_segments = [seg for seg in result["segments"] if not seg.get("sensitive")]
            if len(visible_items) != len(result["items"]):
                result["memory_count"] = max(
                    0, result["memory_count"] - (len(result["items"]) - len(visible_items))
                )
            if len(visible_segments) != len(result["segments"]):
                result["segment_count"] = max(
                    0, result["segment_count"] - (len(result["segments"]) - len(visible_segments))
                )
            result["items"] = visible_items
            result["segments"] = visible_segments
        return result

    def catalog(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        offset = max(0, int(params.get("offset", 0)))
        limit = min(100, max(1, int(params.get("limit", 50))))
        if not include_sensitive and self._has_precision_db():
            all_mems = self.service.export_all_memories(self.user_id, active_only=True)
            visible: list[dict[str, Any]] = []
            for mem in all_mems:
                item = self._project_enriched(mem)
                if not item.get("sensitive"):
                    visible.append(item)
            return {
                "items": visible[offset : offset + limit],
                "total": len(visible),
                "offset": offset,
                "limit": limit,
            }
        resp = self.service.export_memories(
            self.user_id,
            active_only=True,
            include_segments=False,
            offset=offset,
            limit=limit,
        )
        items = [self._project_enriched(mem) for mem in (resp.get("data") or [])]
        if not include_sensitive:
            items = [item for item in items if not item.get("sensitive")]
        return {
            "items": items,
            "total": int(resp.get("total", len(items))),
            "offset": offset,
            "limit": limit,
        }

    def detail(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        mem_id = params["id"]
        resp = self.service.export_memories(
            self.user_id,
            memory_ids=[mem_id],
            active_only=True,
            include_segments=True,
            limit=1,
        )
        rows = resp.get("data") or []
        if not rows:
            raise KeyError("memory unavailable")
        mem = rows[0]
        item = self._project_enriched(mem)
        if item.get("sensitive") and not include_sensitive:
            raise KeyError("memory unavailable")
        segments = [self._project_segment(s) for s in (mem.get("segments") or [])]
        if not include_sensitive and segments and self._has_precision_db():
            member_ids = [
                mid
                for seg in segments
                for mid in seg.get("member_ids", [])
                if mid != mem_id
            ]
            sensitive_flags = self._fetch_sensitive_flags(member_ids)
            sensitive_members = {mid for mid, is_sens in sensitive_flags.items() if is_sens}
            segments = [
                seg
                for seg in segments
                if not any(mid in sensitive_members for mid in seg.get("member_ids", []))
            ]
        item["segments"] = segments
        return item

    def history(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        offset = max(0, int(params.get("offset", 0)))
        if not include_sensitive and self._has_precision_db():
            all_mems = self.service.export_all_memories(self.user_id, active_only=False)
            visible = [
                self._history_row(m)
                for m in all_mems
                if not self._project_item(m).get("sensitive")
            ]
            return {
                "items": visible[offset : offset + 100],
                "total": len(visible),
                "offset": offset,
                "limit": 100,
            }
        resp = self.service.export_memories(
            self.user_id,
            active_only=False,
            offset=offset,
            limit=100,
        )
        rows = [self._history_row(m) for m in (resp.get("data") or [])]
        return {
            "items": rows,
            "total": int(resp.get("total", len(rows))),
            "offset": offset,
            "limit": 100,
        }

    def evidence(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        result = super().evidence(params)
        meta = self.precision(result["ref"]["record_id"])
        is_sensitive = bool(meta.get("sensitive"))
        if is_sensitive and not include_sensitive:
            raise KeyError("evidence unavailable")
        result["ts"] = _resolve_precision_ts(meta, result.get("ts"))
        return self._attach_precision_meta(result, meta, is_sensitive)

    def raw_evidence(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        record_id = params["id"]
        meta = self.precision(record_id)
        is_sensitive = bool(meta.get("sensitive"))
        if is_sensitive and not include_sensitive:
            raise KeyError("source unavailable")
        expected_fp = params.get("fingerprint")
        expected_map = {record_id: expected_fp} if expected_fp else None
        resp = self.service.export_evidence(
            self.user_id,
            record_ids=[record_id],
            expected_fingerprints=expected_map,
        )
        rows = resp.get("data") or []
        if rows:
            ev = rows[0]
            payload = self._evidence_payload(
                ev, _resolve_precision_ts(meta, ev.get("occurred_at"))
            )
            return self._attach_precision_meta(payload, meta, is_sensitive)

        # Fingerprint mismatch -> 409 ValueError; missing/forbidden/forgotten -> 404 KeyError.
        if expected_fp:
            probe = self.service.export_evidence(self.user_id, record_ids=[record_id])
            if probe.get("data"):
                raise ValueError("source version changed")
        raise KeyError("source unavailable")

    def search(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        result, visible_by_id = self._search_with_context(params)
        sensitive_by_id: dict[str, bool] = {
            mid: bool(self._project_item(mem).get("sensitive", False))
            for mid, mem in visible_by_id.items()
        }
        for item in result["items"]:
            item["sensitive"] = any(
                sensitive_by_id.get(mid, False) for mid in item.get("memory_ids", [])
            )
            if not item["id"].startswith("raw:"):
                continue
            record_id = item["id"][4:]
            ev_resp = self.service.export_evidence(self.user_id, record_ids=[record_id])
            rows = ev_resp.get("data") or []
            if not rows:
                continue
            ev = rows[0]
            meta = self.precision(record_id)
            item["raw_source"] = {"id": record_id, "fingerprint": ev["fingerprint"]}
            item["ts"] = _resolve_precision_ts(meta, ev.get("occurred_at"))
            item["sensitive"] = item["sensitive"] or bool(meta.get("sensitive"))
        if not include_sensitive:
            result["items"] = [item for item in result["items"] if not item.get("sensitive")]
        return result

    def sources(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        offset = max(0, int(params.get("offset", 0)))
        limit = 50
        all_mems = self.service.export_all_memories(self.user_id, active_only=True)
        ordered_refs: list[dict[str, Any]] = []
        seen: set[str] = set()
        for mem in all_mems:
            for ref in mem.get("source_refs") or []:
                rid = ref.get("record_id")
                if rid and rid not in seen:
                    seen.add(rid)
                    if not include_sensitive and bool(self.precision(rid).get("sensitive")):
                        continue
                    ordered_refs.append(ref)
        total = len(ordered_refs)
        page_refs = ordered_refs[offset : offset + limit]
        ev_by_id: dict[str, dict[str, Any]] = {}
        if page_refs:
            ev_resp = self.service.export_evidence(
                self.user_id,
                record_ids=[r["record_id"] for r in page_refs],
            )
            for ev in ev_resp.get("data") or []:
                ev_by_id[ev["record_id"]] = ev
        items: list[dict[str, Any]] = []
        for idx, ref in enumerate(page_refs):
            rid = ref["record_id"]
            ev = ev_by_id.get(rid)
            if ev is None:
                continue
            meta = self.precision(rid)
            items.append(
                {
                    "id": rid,
                    "session_id": ev["session_id"],
                    "session_display_name": meta.get("session_display_name"),
                    "role": ev["role"],
                    "ts": _resolve_precision_ts(meta, ev.get("occurred_at")),
                    "fingerprint": ev["fingerprint"],
                    "position": offset + idx + 1,
                    "time_precision": meta.get("precision"),
                    "source_kind": meta.get("source_kind"),
                    "sensitive": bool(meta.get("sensitive")),
                }
            )
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def products(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        all_mems = self.service.export_all_memories(self.user_id, active_only=True)
        all_segs = self.service.export_all_segments(self.user_id)
        visible = {m["memory_id"] for m in all_mems}
        private = {
            m["memory_id"]
            for m in all_mems
            if self._project_item(m).get("sensitive", False)
        }

        semantic_relations = [
            {
                "from_memory_id": src,
                "to_memory_id": dst,
                "relation": kind,
                "sensitive": src in private or dst in private,
            }
            for src, dst, kind in _iter_relations(all_mems, visible)
        ]

        memory_threads: list[dict[str, Any]] = []
        for seg in all_segs:
            mids = [mid for mid in (seg.get("member_ids") or []) if mid in visible]
            memory_threads.append(
                {
                    "thread_id": seg["thread_id"],
                    "window_id": seg.get("window_id"),
                    "last_seq": seg["last_seq"],
                    "summary": seg["summary"],
                    "member_ids": mids,
                    "sensitive": any(mid in private for mid in mids),
                }
            )

        if not include_sensitive:
            semantic_relations = [rel for rel in semantic_relations if not rel["sensitive"]]
            memory_threads = [thr for thr in memory_threads if not thr["sensitive"]]

        return {
            "semantic_relations": semantic_relations,
            "memory_threads": memory_threads,
            "memory_attention": [],
        }

    def graph(self, params: dict[str, Any]) -> dict[str, Any]:
        include_sensitive = _include_sensitive(params)
        all_mems = self.service.export_all_memories(self.user_id, active_only=True)
        all_segs = self.service.export_all_segments(self.user_id)
        projected = {m["memory_id"]: self._project_item(m) for m in all_mems}
        if not include_sensitive:
            private = {mid for mid, proj in projected.items() if proj.get("sensitive", False)}
            all_mems = [m for m in all_mems if m["memory_id"] not in private]
            all_segs = [
                seg
                for seg in all_segs
                if not any(mid in private for mid in (seg.get("member_ids") or []))
            ]
        visible_by_id = {m["memory_id"]: m for m in all_mems}

        thread_by_mem: dict[str, str] = {}
        for seg in all_segs:
            tid = seg["thread_id"]
            for mid in seg.get("member_ids") or []:
                if mid in visible_by_id and mid not in thread_by_mem:
                    thread_by_mem[mid] = tid

        edges = [
            {
                "line_id": thread_by_mem.get(src, "relations"),
                "parent_node_id": src,
                "child_node_id": dst,
                "kind": kind,
            }
            for src, dst, kind in _iter_relations(all_mems, visible_by_id)
        ]

        if not all_segs and not edges:
            return {
                "available": False,
                "lines": [],
                "nodes": [],
                "edges": [],
                "tense": [],
                "settled": [],
                "reason": "当前作用域尚无可见记忆关系或成熟段投影",
            }

        nodes: list[dict[str, Any]] = []
        for mem in all_mems:
            mid = mem["memory_id"]
            proj = projected[mid]
            nodes.append(
                {
                    "id": mid,
                    "line_id": thread_by_mem.get(mid, "relations"),
                    "block_id": mid,
                    "memory_id": mid,
                    "known_at": mem.get("known_at"),
                    "text": mem["content"],
                    "lifecycle": mem.get("lifecycle", "active"),
                    "evidence_complete": True,
                    "sensitive": bool(proj.get("sensitive", False)),
                }
            )
        return {
            "available": True,
            "lines": sorted({n["line_id"] for n in nodes}),
            "nodes": nodes,
            "edges": edges,
            "tense": [],
            "settled": [],
        }
