"""The indexer Job's entry point. It runs once and exits (section 4.2).

    python -m pipeline.run --dummy                  # week 1: three fake chunks, no model needed
    python -m pipeline.run                          # extract -> clean -> verify -> incremental embed/store
    python -m pipeline.run --rollback <family> <v>  # restore an archived superseded document version

Exit code 0 means the index was written (or confirmed unchanged); anything else fails the Job.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from .config import IndexerSettings, get_settings
from .models import Chunk, Document, Page


def log(msg: str, **fields: object) -> None:
    print(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "logger": "rahbar.indexer", "msg": msg, **fields}), flush=True)


def _front_matter(path: Path) -> dict[str, str]:
    """Read `key: value` lines between leading '---' markers (used by eval/fixtures)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta


def discover(corpus_dir: str) -> list[tuple[Path, str, bool]]:
    """List (path, doc_version, superseded) for every document to index.

    corpus/fetch.py writes _index.json next to the files it downloads; use it when
    present. Otherwise read Markdown front matter (the CI fixtures and Batch B work this way).
    """
    root = Path(corpus_dir)
    index = root / "_index.json"
    if index.exists():
        entries = json.loads(index.read_text(encoding="utf-8"))
        return [(root / e["file"], str(e.get("doc_version", "unknown")),
                 bool(e.get("superseded", False))) for e in entries]
    found = []
    for path in sorted(root.glob("*")):
        if path.suffix.lower() not in {".pdf", ".md", ".html", ".htm", ".txt"}:
            continue
        if path.name.lower().startswith("readme"):
            continue
        meta = _front_matter(path) if path.suffix.lower() == ".md" else {}
        found.append((path, meta.get("doc_version", "unknown"),
                      meta.get("superseded", "false").lower() == "true"))
    return found


def _extract_safe(path: Path, doc_version: str, superseded: bool) -> Document:
    """Call pipeline.extract.extract; fall back to stdlib text extraction for .md/.txt if pdfplumber is absent."""
    try:
        from .extract import extract
        return extract(str(path), doc_version, superseded)
    except ModuleNotFoundError:
        if path.suffix.lower() in {".md", ".txt"}:
            raw = path.read_text(encoding="utf-8-sig", errors="replace")
            if path.suffix.lower() == ".md":
                lines = raw.splitlines(keepends=True)
                if lines and lines[0].strip() == "---":
                    for idx, line in enumerate(lines[1:], 1):
                        if line.strip() == "---":
                            raw = "".join(lines[idx + 1:])
                            break
            return Document(
                source=path.name,
                doc_version=doc_version,
                superseded=superseded,
                pages=[Page(source=path.name, page=1, text=raw)],
            )
        raise


def _resolve_active_collection(client: Any, base: str) -> Any | None:
    """Return active Chroma collection if published, else None."""
    try:
        control = client.get_collection(name=f"{base}_active", embedding_function=None)
        col_name = (control.metadata or {}).get("collection")
        if col_name:
            return client.get_collection(name=col_name, embedding_function=None)
    except Exception:
        return None
    return None


def _read_reused_from_collection(
    collection: Any, source: str, superseded_override: bool | None = None,
) -> tuple[list[Chunk], list[list[float]]]:
    """Fetch unchanged chunks and embeddings from the active collection without re-embedding."""
    rows = collection.get(
        where={"source": source},
        include=["documents", "metadatas", "embeddings"],
    )
    ids = rows.get("ids") or []
    docs = rows.get("documents") or []
    metas = rows.get("metadatas") or []
    embs = rows.get("embeddings")
    if embs is None:
        embs = []
    chunks: list[Chunk] = []
    vectors: list[list[float]] = []
    for cid, text, meta, vec in zip(ids, docs, metas, embs, strict=True):
        sup = bool(superseded_override) if superseded_override is not None else bool(meta["superseded"])
        chunks.append(Chunk(
            id=str(cid),
            text=str(text),
            source=str(meta["source"]),
            section=str(meta["section"]),
            page=int(meta["page"]),
            doc_version=str(meta["doc_version"]),
            superseded=sup,
        ))
        vectors.append([float(v) for v in vec])
    return chunks, vectors


def run_pipeline(settings: IndexerSettings, *, dry_run: bool = False,
                 client: Any = None, merge_existing: bool = False) -> int:
    from .chunk import TOKEN_COUNTER, chunk, chunking_stats
    from .clean import clean
    from .embed import embed
    from .incremental import (
        Action,
        chunk_counts_by_doc,
        decide_action,
        load_lake_state,
        prune_deleted_docs,
        save_ingestion_report,
        save_lake_state,
        update_lake_state,
        verify_no_orphans,
    )
    from .store import get_client, store
    from .verify import (
        archive_document,
        doc_id_for,
        extract_doc_metadata,
        infer_policy_family,
        verify_batch,
    )

    raw_documents = discover(settings.corpus_dir)
    if not raw_documents:
        raise SystemExit(f"no documents found in {settings.corpus_dir}")

    cleaned_docs: list[Document] = []
    source_paths: dict[str, Path] = {}
    extract_failures: list[dict[str, str]] = []
    for path, doc_version, superseded in raw_documents:
        try:
            doc = clean(_extract_safe(path, doc_version, superseded))
            cleaned_docs.append(doc)
            source_paths[doc.source] = path
        except Exception as exc:
            failed_doc = Document(source=path.name, doc_version=doc_version,
                                  superseded=superseded, pages=[])
            cleaned_docs.append(failed_doc)
            source_paths[path.name] = path
            extract_failures.append({"source": path.name, "error": str(exc)})

    lake_state = load_lake_state(settings)
    accepted_docs, v_report = verify_batch(
        cleaned_docs,
        settings,
        lake_state=lake_state,
        source_paths=source_paths,
        use_ollama_embed=not dry_run,
    )
    log("verification", total=v_report.total, passed=v_report.passed,
        quarantined=v_report.quarantined, archived=v_report.archived)
    if not accepted_docs:
        raise SystemExit("all documents failed verification; nothing to index")

    superseded_ids = {item["doc_id"] for item in v_report.superseded_existing}
    for did in superseded_ids:
        if did in lake_state:
            lake_state[did]["superseded"] = True

    connection = None if dry_run else (client if client is not None else get_client(settings))
    active_col = _resolve_active_collection(connection, settings.collection) if connection else None

    current_sources = {Path(d.source).name for d in accepted_docs}
    deleted_chunks_count = 0
    deleted_sources: list[str] = []
    if not merge_existing:
        deleted_chunks_count, deleted_sources = prune_deleted_docs(current_sources, lake_state)

    new_chunks: list[Chunk] = []
    reused_chunks: list[Chunk] = []
    reused_vectors: list[list[float]] = []
    skipped_sources: list[str] = []
    replaced_sources: list[str] = []
    new_sources: list[str] = []

    for doc in accepted_docs:
        action = decide_action(doc, settings, lake_state)
        did = doc_id_for(doc.source)
        if action == Action.SKIP and (active_col is not None or dry_run):
            if active_col is not None:
                c_list, v_list = _read_reused_from_collection(
                    active_col, doc.source, superseded_override=bool(doc.superseded),
                )
                if len(c_list) == len(lake_state.get(did, {}).get("chunk_ids", [])) and c_list:
                    reused_chunks.extend(c_list)
                    reused_vectors.extend(v_list)
                    skipped_sources.append(doc.source)
                    log("incremental_skip", source=doc.source, chunks_reused=len(c_list))
                    continue
            else:
                skipped_sources.append(doc.source)
                reused_count = int(lake_state.get(did, {}).get("chunk_count", 0))
                log("incremental_skip", source=doc.source, chunks_reused=reused_count)
                continue

        if action == Action.REPLACE:
            replaced_sources.append(doc.source)
            log("incremental_replace", source=doc.source)
        else:
            new_sources.append(doc.source)

        pieces = chunk(doc, settings.chunk_size, settings.chunk_overlap)
        stats = chunking_stats(doc, pieces)
        log("chunked", source=doc.source, chunks=len(pieces), action=action.value,
            original_tokens=stats.original_tokens, stored_tokens=stats.stored_tokens,
            amplification=round(stats.amplification, 6), token_counter=TOKEN_COUNTER)
        new_chunks.extend(pieces)

    # Carry forward active lake docs when adding a supplemental batch (--merge)
    if merge_existing:
        for did, entry in lake_state.items():
            src = str(entry.get("source", ""))
            if entry.get("archived") or src in current_sources:
                continue
            if active_col is not None:
                c_list, v_list = _read_reused_from_collection(
                    active_col, src, superseded_override=bool(entry.get("superseded", False)),
                )
                reused_chunks.extend(c_list)
                reused_vectors.extend(v_list)
            skipped_sources.append(src)

    if not new_chunks and not deleted_sources and not superseded_ids:
        total_reused = sum(
            int(lake_state.get(doc_id_for(s), {}).get("chunk_count", 0))
            for s in skipped_sources
        )
        summary = {
            "timestamp": v_report.timestamp,
            "mode": "incremental_noop",
            "embedded_chunks": 0,
            "reused_chunks": total_reused,
            "deleted_chunks": 0,
            "orphan_chunks": 0,
            "skipped_docs": len(skipped_sources),
            "replaced_docs": 0,
            "new_docs": 0,
            "deleted_docs": [],
        }
        save_ingestion_report(summary, settings)
        log("incremental_noop", embedded_chunks=0, reused_chunks=total_reused,
            deleted_chunks=0, orphan_chunks=0)
        return 0

    embedded_count = len(new_chunks)
    new_vectors = embed([c.text for c in new_chunks], settings) if (new_chunks and not dry_run) else []

    combined_chunks = reused_chunks + new_chunks
    combined_vectors = reused_vectors + new_vectors

    total_stored = 0
    orphan_count = 0
    per_doc_counts: dict[str, int] = {}

    if not dry_run and combined_chunks:
        total_stored = store(combined_chunks, combined_vectors, settings, client=connection)
        new_active = _resolve_active_collection(connection, settings.collection)
        if new_active is not None:
            for d_src in deleted_sources:
                if not verify_no_orphans(d_src, new_active):
                    orphan_count += 1
            per_doc_counts = chunk_counts_by_doc(new_active, list(current_sources))
    else:
        for c in new_chunks:
            per_doc_counts[doc_id_for(c.source)] = per_doc_counts.get(doc_id_for(c.source), 0) + 1
        for src in skipped_sources:
            did = doc_id_for(src)
            per_doc_counts[did] = int(lake_state.get(did, {}).get("chunk_count", 0))

    chunk_by_source: dict[str, list[str]] = {}
    for c in combined_chunks:
        chunk_by_source.setdefault(c.source, []).append(c.id)
    for doc in accepted_docs:
        src_path = source_paths.get(doc.source)
        meta = extract_doc_metadata(src_path, doc)
        family = infer_policy_family(doc.source, meta)
        if doc.source not in skipped_sources:
            cids = chunk_by_source.get(doc.source, [c.id for c in new_chunks if c.source == doc.source])
            update_lake_state(doc, cids, settings, lake_state,
                              policy_family=family,
                              source_path=str(src_path) if src_path else doc.source)
        if doc.superseded:
            archive_document(src_path, family, doc.doc_version, settings,
                             fallback_text="\n".join(p.text for p in doc.pages),
                             source_name=Path(doc.source).name)

    save_lake_state(lake_state, settings)

    summary = {
        "timestamp": v_report.timestamp,
        "mode": "dry_run" if dry_run else "incremental_update",
        "embedded_chunks": embedded_count,
        "reused_chunks": len(reused_chunks),
        "deleted_chunks": deleted_chunks_count,
        "orphan_chunks": orphan_count,
        "total_stored": total_stored,
        "skipped_docs": len(skipped_sources),
        "replaced_docs": len(replaced_sources),
        "new_docs": len(new_sources),
        "deleted_docs": deleted_sources,
        "per_doc_chunk_counts": per_doc_counts,
        "extract_failures": extract_failures,
    }
    save_ingestion_report(summary, settings)
    log("incremental_summary", embedded_chunks=embedded_count, reused_chunks=len(reused_chunks),
        deleted_chunks=deleted_chunks_count, orphan_chunks=orphan_count,
        total_stored=total_stored)
    return embedded_count if embedded_count > 0 else total_stored


def rollback_version(doc_or_family: str, version: str, settings: IndexerSettings,
                     *, dry_run: bool = False, client: Any = None) -> int:
    """Restore an archived superseded version and mark the current active version superseded."""
    from .chunk import chunk
    from .clean import clean
    from .embed import embed
    from .incremental import (
        find_archived_version,
        load_lake_state,
        save_ingestion_report,
        save_lake_state,
        update_lake_state,
    )
    from .store import get_client, store
    from .verify import archive_document, infer_policy_family

    archived_file = find_archived_version(doc_or_family, version, settings)
    if archived_file is None:
        raise SystemExit(
            f"Archived version not found: {doc_or_family} {version} under {settings.archive_dir}"
        )

    lake_state = load_lake_state(settings)
    restored_doc = clean(_extract_safe(archived_file, version, False))
    target_family = infer_policy_family(archived_file.name, {"policy_family": doc_or_family})

    demoted: list[str] = []
    for did, entry in lake_state.items():
        fam = entry.get("policy_family") or infer_policy_family(entry.get("source", did))
        if fam == target_family and not entry.get("superseded") and entry.get("doc_version") != version:
            entry["superseded"] = True
            demoted.append(str(entry.get("source", did)))
            old_src = entry.get("source_path")
            archive_document(
                Path(old_src) if old_src else None,
                fam,
                str(entry.get("doc_version", "unknown")),
                settings,
                fallback_text=entry.get("raw_text", ""),
                source_name=entry.get("source"),
            )

    restored_chunks = chunk(restored_doc, settings.chunk_size, settings.chunk_overlap)
    update_lake_state(restored_doc, [c.id for c in restored_chunks], settings, lake_state,
                      policy_family=target_family, source_path=str(archived_file))

    if not dry_run:
        connection = client if client is not None else get_client(settings)
        active_col = _resolve_active_collection(connection, settings.collection)
        combined_chunks = list(restored_chunks)
        restored_vecs = embed([c.text for c in restored_chunks], settings)
        combined_vecs = list(restored_vecs)
        if active_col is not None:
            for entry in lake_state.values():
                if entry.get("archived") or entry.get("source") == restored_doc.source:
                    continue
                c_list, v_list = _read_reused_from_collection(
                    active_col,
                    str(entry["source"]),
                    superseded_override=bool(entry.get("superseded", False)),
                )
                combined_chunks.extend(c_list)
                combined_vecs.extend(v_list)
        store(combined_chunks, combined_vecs, settings, client=connection)

    save_lake_state(lake_state, settings)
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    save_ingestion_report({
        "timestamp": ts,
        "mode": "rollback",
        "restored_source": restored_doc.source,
        "restored_version": version,
        "policy_family": target_family,
        "demoted_sources": demoted,
        "restored_chunks": len(restored_chunks),
    }, settings)
    log("rollback_completed", source=restored_doc.source, version=version,
        policy_family=target_family, chunks=len(restored_chunks), demoted=demoted)
    return len(restored_chunks)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the RAHBAR index, then exit.")
    parser.add_argument("--dummy", action="store_true", help="write three fake chunks")
    parser.add_argument("--dry-run", action="store_true",
                        help="run extract/verify/chunk/state without calling Ollama/Chroma")
    parser.add_argument("--merge", action="store_true",
                        help="merge new batch onto active lake state without pruning existing docs")
    parser.add_argument("--corpus-dir", help="override CORPUS_DIR")
    parser.add_argument("--rollback", nargs=2, metavar=("FAMILY_OR_DOC", "VERSION"),
                        help="restore an archived version and mark newer version superseded")
    args = parser.parse_args()
    settings = get_settings()
    if args.corpus_dir:
        settings = replace(settings, corpus_dir=args.corpus_dir)

    log("indexer starting", dummy=args.dummy, dry_run=args.dry_run,
        embed_model=settings.embed_model, collection=settings.collection,
        chroma=f"{settings.chroma_host}:{settings.chroma_port}",
        pod=os.environ.get("HOSTNAME", "-"))
    started = time.perf_counter()
    try:
        if args.dummy:
            from .dummy import write_dummy_index
            from .store import get_client
            count = write_dummy_index(settings, get_client(settings))
        elif args.rollback:
            count = rollback_version(args.rollback[0], args.rollback[1], settings, dry_run=args.dry_run)
        else:
            count = run_pipeline(settings, dry_run=args.dry_run, merge_existing=args.merge)
    except NotImplementedError as exc:
        log("indexer stage not implemented yet", error=str(exc))
        return 2
    log("indexer finished", chunks=count, seconds=round(time.perf_counter() - started, 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
