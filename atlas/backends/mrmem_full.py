"""Structured, scoped HTTP read projections over MR-Mem v0.2 (/v1/export/*).

Optional display-only metadata (precision, session_display_name, source_kind,
sensitive) may live in Atlas's own read-only ``<data_dir>/atlas_precision.sqlite``.
MR-Mem's internal SQLite files are never accessed.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from .mrmem_reader import MrMemReader


def sqlite_readonly_uri(path: Path) -> str:
    return path.resolve().as_uri() + "?mode=ro"


def _include_sensitive(params: dict[str, Any] | None) -> bool:
    if not params:
        return False
    val = params.get("sensitive")
    return val is True or str(val) == "1"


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

    def _project_item(self, memory: dict[str, Any]) -> dict[str, Any]:
        result = super()._project_item(memory)
        dates: list[str] = []
        sensitive = False
        for ref in memory.get("source_refs") or []:
            meta = self.precision(ref["record_id"])
            sensitive = sensitive or bool(meta.get("sensitive"))
            if meta.get("precision") == "day" and meta.get("source_date"):
                dates.append(meta["source_date"])
            elif result["ts"]:
                dates.append(result["ts"])
        if dates:
            result["ts"] = min(dates)
        result["sensitive"] = sensitive
        return result

    def _enrich_memory_fields(self, item: dict[str, Any], memory: dict[str, Any]) -> dict[str, Any]:
        raw_attrs = memory.get("attributes") or {}
        attrs = dict(raw_attrs) if not isinstance(raw_attrs, dict) else dict(raw_attrs)
        item.update(
            known_at=memory.get("known_at"),
            compiler_version=memory.get("compiler_version"),
            attributes=attrs,
            supports=list(memory.get("supports_memory_ids") or []),
            contradicts=list(memory.get("contradicts_memory_ids") or []),
        )
        return item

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
        if missing_ids:
            extra = self.service.export_memories(
                self.user_id,
                memory_ids=list(dict.fromkeys(missing_ids)),
                active_only=True,
                limit=min(200, len(set(missing_ids))),
            )
            for mem in extra.get("data") or []:
                sensitive_by_id[mem["memory_id"]] = bool(
                    self._project_item(mem).get("sensitive", False)
                )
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
            visible = []
            for mem in all_mems:
                item = self._enrich_memory_fields(self._project_item(mem), mem)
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
        items = [
            self._enrich_memory_fields(self._project_item(mem), mem)
            for mem in (resp.get("data") or [])
        ]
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
        item = self._enrich_memory_fields(self._project_item(mem), mem)
        if item.get("sensitive") and not include_sensitive:
            raise KeyError("memory unavailable")
        segments = [self._project_segment(s) for s in (mem.get("segments") or [])]
        if not include_sensitive and segments and self._has_precision_db():
            member_ids = list(
                dict.fromkeys(
                    mid
                    for seg in segments
                    for mid in seg.get("member_ids", [])
                    if mid != mem_id
                )
            )
            sensitive_members: set[str] = set()
            if member_ids:
                extra = self.service.export_memories(
                    self.user_id,
                    memory_ids=member_ids,
                    active_only=True,
                    limit=min(200, len(member_ids)),
                )
                for other in extra.get("data") or []:
                    if self._project_item(other).get("sensitive"):
                        sensitive_members.add(other["memory_id"])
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
                {
                    "id": m["memory_id"],
                    "lifecycle": m["lifecycle"],
                    "known_at": m.get("known_at"),
                }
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
        rows = [
            {
                "id": m["memory_id"],
                "lifecycle": m["lifecycle"],
                "known_at": m.get("known_at"),
            }
            for m in (resp.get("data") or [])
        ]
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
        if meta.get("precision") == "day" and meta.get("source_date"):
            result["ts"] = meta["source_date"]
        result.update(
            source_kind=meta.get("source_kind"),
            time_precision=meta.get("precision"),
            sensitive=is_sensitive,
        )
        return result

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
            ref = {
                "source_namespace": "aml",
                "session_id": ev["session_id"],
                "record_id": ev["record_id"],
                "fingerprint": ev["fingerprint"],
            }
            ts = (
                meta["source_date"]
                if meta.get("precision") == "day" and meta.get("source_date")
                else ev.get("occurred_at")
            )
            return {
                "ref": ref,
                "quote": ev["content"],
                "role": ev["role"],
                "ts": ts,
                "verification": ev.get("verification", "source_fingerprint_matched"),
                "source_kind": meta.get("source_kind"),
                "time_precision": meta.get("precision"),
                "sensitive": is_sensitive,
            }

        # Distinguish fingerprint mismatch (409 ValueError) from missing/forbidden/forgotten (404 KeyError).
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
            ts = (
                meta["source_date"]
                if meta.get("precision") == "day" and meta.get("source_date")
                else ev.get("occurred_at")
            )
            item["raw_source"] = {"id": record_id, "fingerprint": ev["fingerprint"]}
            item["ts"] = ts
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
            ts = (
                meta["source_date"]
                if meta.get("precision") == "day" and meta.get("source_date")
                else ev.get("occurred_at")
            )
            items.append(
                {
                    "id": rid,
                    "session_id": ev["session_id"],
                    "session_display_name": meta.get("session_display_name"),
                    "role": ev["role"],
                    "ts": ts,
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

        semantic_relations: list[dict[str, Any]] = []
        for mem in all_mems:
            src = mem["memory_id"]
            for dst in mem.get("supports_memory_ids") or []:
                if dst in visible:
                    semantic_relations.append(
                        {
                            "from_memory_id": src,
                            "to_memory_id": dst,
                            "relation": "supports",
                            "sensitive": src in private or dst in private,
                        }
                    )
            for dst in mem.get("contradicts_memory_ids") or []:
                if dst in visible:
                    semantic_relations.append(
                        {
                            "from_memory_id": src,
                            "to_memory_id": dst,
                            "relation": "contradicts",
                            "sensitive": src in private or dst in private,
                        }
                    )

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

        edges: list[dict[str, Any]] = []
        for mem in all_mems:
            src = mem["memory_id"]
            line_id = thread_by_mem.get(src, "relations")
            for dst in mem.get("supports_memory_ids") or []:
                if dst in visible_by_id:
                    edges.append(
                        {
                            "line_id": line_id,
                            "parent_node_id": src,
                            "child_node_id": dst,
                            "kind": "supports",
                        }
                    )
            for dst in mem.get("contradicts_memory_ids") or []:
                if dst in visible_by_id:
                    edges.append(
                        {
                            "line_id": line_id,
                            "parent_node_id": src,
                            "child_node_id": dst,
                            "kind": "contradicts",
                        }
                    )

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
