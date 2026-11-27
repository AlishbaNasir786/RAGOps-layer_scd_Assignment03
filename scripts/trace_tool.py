#!/usr/bin/env python3
"""Part D2 Trace Reconstruction Tool.

Reconstructs the exact retrieved context passages and exact rendered prompt
(`system` + `user`) that produced a given `trace_id`.

Usage:
    python scripts/trace_tool.py <trace_id> [--file traces/traces.jsonl]
    python scripts/trace_tool.py --list [--file traces/traces.jsonl]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def load_traces(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Trace log not found: {path}")
    records: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line:
            continue
        obj = json.loads(line)
        # Support either raw trace JSON or JsonFormatter stdout line wrapping {"trace": {...}}
        if "trace" in obj and isinstance(obj["trace"], dict):
            obj = obj["trace"]
        records.append(obj)
    return records


def find_trace(records: list[dict[str, Any]], trace_id: str) -> dict[str, Any] | None:
    for rec in records:
        if rec.get("trace_id") == trace_id:
            return rec
    return None


def format_reconstruction(rec: dict[str, Any]) -> str:
    lines: list[str] = [
        f"TRACE RECONSTRUCTION: {rec.get('trace_id')}",
        "=" * 72,
        f"Timestamp         : {rec.get('timestamp')}",
        f"User Query        : {rec.get('user_query')}",
        f"Rewritten Query   : {rec.get('rewritten_query')}",
        f"Collection        : {rec.get('collection_name')} (version={rec.get('collection_version')})",
        f"Embedding         : {rec.get('embedding_model')} (version={rec.get('embedding_version')})",
        f"Model / Params    : {rec.get('model')} | {json.dumps(rec.get('parameters', {}))}",
        f"Filters Applied   : {json.dumps(rec.get('filters_applied', {}))}",
        f"Reranked Order    : {rec.get('reranked_order', [])}",
        f"Cache Status      : {rec.get('cache_status')} (cache_hit={rec.get('cache_hit')}, {rec.get('cache_reason')})",
        f"Latency/Stage (ms): {json.dumps(rec.get('latency_per_stage') or rec.get('latency_ms', {}))}",
        f"Guardrail Actions : {json.dumps(rec.get('guardrail_actions', []))}",
        "",
        "--- EXACT RETRIEVED CONTEXT PASSAGES ---",
    ]
    chunks = rec.get("retrieved_chunks") or []
    if not chunks:
        lines.append("(no chunks retrieved)")
    for idx, ch in enumerate(chunks, 1):
        lines.append(
            f"[{idx}] chunk_id={ch.get('chunk_id')} doc_id={ch.get('doc_id')} "
            f"source={ch.get('source')} doc_version={ch.get('doc_version')} "
            f"section={ch.get('section')} page={ch.get('page')} score={ch.get('score')}"
        )
        lines.append(f"    text: {ch.get('text')}")

    prompt = rec.get("full_prompt")
    lines.extend([
        "",
        f"--- EXACT PROMPT (hash={rec.get('prompt_hash')}) ---",
    ])
    if isinstance(prompt, dict):
        lines.append("[SYSTEM]")
        lines.append(str(prompt.get("system", "")))
        lines.append("")
        lines.append("[USER]")
        lines.append(str(prompt.get("user", "")))
    elif prompt:
        lines.append(str(prompt))
    else:
        lines.append("(no prompt generated: abstained before generation or cache hit)")

    resp = rec.get("response") or {}
    lines.extend([
        "",
        "--- RESPONSE & CITATIONS ---",
        f"Answered From Context : {resp.get('answered_from_context')} (confidence={resp.get('confidence')})",
        f"Answer                : {resp.get('answer')}",
        f"Citations             : {json.dumps(rec.get('citations', []))}",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconstruct retrieved context & prompt for a trace ID.")
    parser.add_argument("trace_id", nargs="?", help="Trace ID to inspect")
    parser.add_argument("--file", type=Path, default=Path("traces/traces.jsonl"))
    parser.add_argument("--list", action="store_true", help="List available trace IDs")
    parser.add_argument("--json", action="store_true", help="Emit reconstructed trace as JSON")
    args = parser.parse_args()

    records = load_traces(args.file)
    if args.list:
        for rec in records:
            resp = rec.get("response") or {}
            print(
                f"{rec.get('trace_id')}  {rec.get('timestamp')}  "
                f"cache={rec.get('cache_status')}  "
                f"abstained={not resp.get('answered_from_context', False)}  "
                f"q={str(rec.get('user_query', ''))[:60]}"
            )
        return 0

    if not args.trace_id:
        parser.error("Provide trace_id or pass --list")

    rec = find_trace(records, args.trace_id)
    if rec is None:
        print(f"Trace ID not found: {args.trace_id}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(rec, indent=2, ensure_ascii=False))
    else:
        print(format_reconstruction(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())