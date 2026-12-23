"""Read-only HTTP projection over MR-Mem v0.2 (/v1/export/* and /search).

All direct SQLite access to MR-Mem stores has been retired; multi-tenant
isolation, forgotten-edge pruning, SHA-256 verification, and time_given
invariants are enforced server-side by MR-Mem v0.2.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ._mrmem_common import EMPTY_META_ID, FORGOTTEN_TOMBSTONE_ID


class MrMemReader:
    def __init__(
        self,
        first: Any,
        second: Any = None,
        third: Any = None,
        *,
        data_dir: str | Path | None = None,
    ) -> None:
        """Initialize a read-only MR-Mem v0.2 HTTP reader.

        Preferred signature:
            ``MrMemReader(user_id, service, *, data_dir=None)``

        Backward-compatible legacy positional signature:
            ``MrMemReader(data_dir, user_id, service)``
        """
        if third is not None or isinstance(first, Path) or first is None or isinstance(second, str):
            resolved_data_dir = first if data_dir is None else data_dir
            resolved_user_id = second
            resolved_service = third
        else:
            resolved_user_id = first
            resolved_service = second
            resolved_data_dir = data_dir

        if not isinstance(resolved_user_id, str) or not resolved_user_id.strip():
            raise ValueError("MR-Mem requires an explicit user ID")
        if resolved_service is None:
            raise ValueError("MrMemReader requires an active MR-Mem HTTP service (--mrmem-url)")

        self.user_id: str = resolved_user_id.strip()
        self.service: Any = resolved_service
        self.search_service: Any = resolved_service
        self.data_dir: Path | None = (
            Path(resolved_data_dir).resolve() if resolved_data_dir else None
        )
        self.root: Path | None = self.data_dir

    def _pointer(self, ref: dict[str, Any]) -> dict[str, Any]:
        return {
            "source_namespace": "aml",
            "session_id": ref.get("session_id"),
            "record_id": ref.get("record_id"),
            "fingerprint": ref.get("fingerprint"),
        }

    @staticmethod
    def _evidence_payload(ev: dict[str, Any], ts: Any) -> dict[str, Any]:
        return {
            "ref": {
                "source_namespace": "aml",
                "session_id": ev["session_id"],
                "record_id": ev["record_id"],
                "fingerprint": ev["fingerprint"],
            },
            "quote": ev["content"],
            "role": ev["role"],
            "ts": ts,
            "verification": ev.get("verification", "source_fingerprint_matched"),
        }

    def _project_item(self, memory: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": memory["memory_id"],
            "text": memory["content"],
            "ts": memory.get("occurred_at"),
            "evidence": [self._pointer(r) for r in (memory.get("source_refs") or [])],
        }

    def _project_segment(self, seg: dict[str, Any]) -> dict[str, Any]:
        return {
            "thread_id": seg["thread_id"],
            "summary": seg["summary"],
            "last_seq": seg["last_seq"],
            "member_ids": list(seg.get("member_ids") or []),
        }

    def overview(self, params: dict[str, Any]) -> dict[str, Any]:
        mem_resp = self.service.export_memories(self.user_id, active_only=True, limit=100)
        seg_resp = self.service.export_segments(self.user_id, limit=100)
        items = [self._project_item(m) for m in (mem_resp.get("data") or [])]
        segments = [self._project_segment(s) for s in (seg_resp.get("data") or [])]
        return {
            "backend": "mrmem",
            "items": items,
            "segments": segments,
            "memory_count": int(mem_resp.get("total", len(items))),
            "segment_count": int(seg_resp.get("total", len(segments))),
            "lines": [],
            "nodes": [],
        }

    def detail(self, params: dict[str, Any]) -> dict[str, Any]:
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
        item = self._project_item(mem)
        item["segments"] = [self._project_segment(s) for s in (mem.get("segments") or [])]
        return item

    def evidence(self, params: dict[str, Any]) -> dict[str, Any]:
        mem_id = params["id"]
        index = int(params["index"])
        if index < 0:
            raise ValueError("invalid evidence index")
        expected_fp = params.get("fingerprint")
        if not isinstance(expected_fp, str) or not expected_fp.strip():
            raise ValueError("evidence fingerprint required")

        resp = self.service.export_evidence(
            self.user_id,
            memory_id=mem_id,
            ref_index=index,
            expected_fingerprint=expected_fp,
        )
        rows = resp.get("data") or []
        if rows:
            return self._evidence_payload(rows[0], rows[0].get("occurred_at"))

        # Missing/forgotten memory -> 404 KeyError; stale fingerprint/index -> 409 ValueError.
        mem_resp = self.service.export_memories(
            self.user_id,
            memory_ids=[mem_id],
            active_only=True,
            limit=1,
        )
        if not (mem_resp.get("data") or []):
            raise KeyError("memory unavailable")
        raise ValueError("evidence index out of range or source fingerprint changed")

    def _search_with_context(
        self, params: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        query = params.get("q", "").strip()
        if not query:
            return {"items": [], "search_mode": "mrmem_runtime", "limit": 100}, {}
        found = self.service.search(self.user_id, query, top_k=100)
        all_mems = self.service.export_all_memories(self.user_id, active_only=True)
        visible_by_id: dict[str, dict[str, Any]] = {m["memory_id"]: m for m in all_mems}
        by_record_id: dict[str, list[str]] = {}
        for mem in all_mems:
            mid = mem["memory_id"]
            for ref in mem.get("source_refs") or []:
                rid = ref.get("record_id")
                if rid:
                    by_record_id.setdefault(rid, []).append(mid)

        segments_by_thread: dict[str, list[str]] | None = None
        items: list[dict[str, Any]] = []
        for hit in found:
            identifier = hit["id"]
            if identifier == EMPTY_META_ID:
                continue
            if identifier == FORGOTTEN_TOMBSTONE_ID:
                linked: list[str] = []
            else:
                ids: list[str] = []
                if identifier in visible_by_id:
                    ids = [identifier]
                elif identifier.startswith(("line:", "stretch:", "conflict:")):
                    candidate = identifier.split(":", 1)[1]
                    if candidate in visible_by_id:
                        ids = [candidate]
                elif identifier.startswith("thread:"):
                    if segments_by_thread is None:
                        segments_by_thread = {
                            s["thread_id"]: list(s.get("member_ids") or [])
                            for s in self.service.export_all_segments(self.user_id)
                        }
                    tid = identifier[7:]
                    ids = [mid for mid in segments_by_thread.get(tid, []) if mid in visible_by_id]
                elif identifier.startswith("raw:"):
                    rid = identifier[4:]
                    ids = list(by_record_id.get(rid, []))
                linked = list(dict.fromkeys(ids))
            items.append(
                {
                    "id": identifier,
                    "text": hit["content"],
                    "score": hit.get("score"),
                    "ts": hit.get("created_at"),
                    "memory_ids": linked,
                }
            )
        return {"items": items, "search_mode": "mrmem_runtime", "limit": 100}, visible_by_id

    def search(self, params: dict[str, Any]) -> dict[str, Any]:
        result, _ = self._search_with_context(params)
        return result

    def unavailable(self, params: dict[str, Any]) -> dict[str, Any]:
        return {
            "backend": "mrmem",
            "message": (
                "当前 MR-Mem 阅读合同未提供实体图谱与画像接口。"
                "记忆过程、原生搜索和来源证据可从左侧访问。"
            ),
        }
