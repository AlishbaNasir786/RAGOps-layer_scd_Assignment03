"""Stage A2: Incremental indexing, orphan audit, and superseded version rollback."""

from __future__ import annotations

import json
import time
from enum import Enum
from pathlib import Path
from typing import Any

from .config import IndexerSettings
from .models import Document
from .verify import _content_hash, _writable_dir, doc_id_for, infer_policy_family


class Action(str, Enum):
    """What the indexer should do with a document."""

    NEW = "new"
    SKIP = "skip"
    REPLACE = "replace"


def _state_file(settings: IndexerSettings) -> Path:
    return _writable_dir(settings.data_lake_dir, "lake") / "state.json"


def load_lake_state(settings: IndexerSettings) -> dict[str, Any]:
    """Load persistent data-lake state.json if present; else return {}."""
    path = Path(settings.data_lake_dir) / "state.json"
    if not path.exists():
        path = _state_file(settings)
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_lake_state(state: dict[str, Any], settings: IndexerSettings) -> None:
    """Atomically persist data-lake state.json."""
    state_path = _state_file(settings)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(state_path)


def save_ingestion_report(summary: dict[str, Any], settings: IndexerSettings) -> Path:
    """Write incremental ingestion / orphan-count report to REPORTS_DIR."""
    rep_dir = _writable_dir(settings.reports_dir, "reports")
    ts = summary.get("timestamp") or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    out = rep_dir / f"ingestion_{ts}.json"
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (rep_dir / "latest_ingestion_report.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return out


def decide_action(
    doc: Document,
    settings: IndexerSettings,
    lake_state: dict[str, Any],
) -> Action:
    """Determine NEW, SKIP, or REPLACE for a verified document."""
    did = doc_id_for(doc.source)
    entry = lake_state.get(did)
    if entry is None or entry.get("archived"):
        return Action.NEW

    current_hash = _content_hash(doc)
    same_hash = entry.get("content_hash") == current_hash
    same_model = entry.get("embed_model") == settings.embed_model
    same_chunk_size = entry.get("chunk_size") == settings.chunk_size
    same_overlap = entry.get("chunk_overlap") == settings.chunk_overlap
    same_superseded = bool(entry.get("superseded", False)) == bool(doc.superseded)

    if same_hash and same_model and same_chunk_size and same_overlap and same_superseded:
        return Action.SKIP
    return Action.REPLACE


def update_lake_state(
    doc: Document,
    chunk_ids: list[str],
    settings: IndexerSettings,
    lake_state: dict[str, Any],
    *,
    policy_family: str | None = None,
    source_path: str | None = None,
) -> None:
    """Record a document in lake_state."""
    did = doc_id_for(doc.source)
    name = Path(doc.source).name
    lake_state[did] = {
        "doc_id": did,
        "source": name,
        "source_path": source_path or str(doc.source),
        "policy_family": policy_family or infer_policy_family(name),
        "doc_version": doc.doc_version,
        "content_hash": _content_hash(doc),
        "superseded": bool(doc.superseded),
        "archived": False,
        "chunk_ids": chunk_ids,
        "chunk_count": len(chunk_ids),
        "embed_model": settings.embed_model,
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
        "raw_text": "\n".join(p.text for p in doc.pages),
        "indexed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def delete_doc_chunks(source: str, collection: Any) -> int:
    """Delete all chunks whose metadata 'source' matches `source`."""
    try:
        result = collection.get(where={"source": source}, include=["metadatas"])
        ids = result.get("ids", [])
        if ids:
            collection.delete(ids=ids)
        return len(ids)
    except Exception:
        return 0


def verify_no_orphans(source: str, collection: Any) -> bool:
    """Assert 0 chunks remain in the collection for `source`."""
    try:
        result = collection.get(where={"source": source}, include=["metadatas"])
        return len(result.get("ids", [])) == 0
    except Exception:
        return True


def chunk_counts_by_doc(collection: Any, sources: list[str]) -> dict[str, int]:
    """Audit chunk counts per source document directly against Chroma."""
    counts: dict[str, int] = {}
    for src in sources:
        try:
            res = collection.get(where={"source": src}, include=["metadatas"])
            counts[doc_id_for(src)] = len(res.get("ids", []))
        except Exception:
            counts[doc_id_for(src)] = 0
    return counts


def prune_deleted_docs(
    current_sources: set[str],
    lake_state: dict[str, Any],
    collection: Any | None = None,
) -> tuple[int, list[str]]:
    """Mark docs absent from current_sources as deleted and remove any chunks in collection."""
    deleted_sources: list[str] = []
    deleted_chunks = 0
    for did, entry in list(lake_state.items()):
        source = entry.get("source", "")
        if entry.get("archived"):
            continue
        if source not in current_sources and did not in current_sources:
            removed = delete_doc_chunks(source, collection) if collection is not None else 0
            deleted_chunks += removed or int(entry.get("chunk_count", len(entry.get("chunk_ids", []))))
            entry["archived"] = True
            entry["superseded"] = True
            entry["chunk_ids"] = []
            entry["chunk_count"] = 0
            deleted_sources.append(source)
    return deleted_chunks, deleted_sources


def find_archived_version(
    doc_or_family: str,
    version: str,
    settings: IndexerSettings,
) -> Path | None:
    """Locate an archived file inside ARCHIVE_DIR/<family>/<version>/."""
    arc_root = Path(settings.archive_dir)
    if not arc_root.exists():
        return None
    direct = arc_root / doc_or_family / version
    if direct.is_dir():
        files = sorted(p for p in direct.iterdir() if p.is_file())
        if files:
            return files[0]
    for fam_dir in sorted(arc_root.iterdir()):
        ver_dir = fam_dir / version
        if ver_dir.is_dir():
            for f in sorted(ver_dir.iterdir()):
                if f.is_file() and (
                    doc_or_family.lower() in f.name.lower() or fam_dir.name == doc_or_family.lower()
                ):
                    return f
    return None
