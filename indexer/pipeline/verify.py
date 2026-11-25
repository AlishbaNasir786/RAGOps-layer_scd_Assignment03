"""Stage 2b: Verification. Runs after extract+clean, before chunk.

Checks each document for:
  1. Quality       – sufficient text, alpha-ratio, low control/mojibake ratio
  2. Completeness  – required metadata (source, title, doc_version/date, page_count), no truncation
  3. Recency       – policy_family version ordering against active batch and data-lake state.json
  4. Uniqueness    – SHA-256 hash dedup + near-duplicate embedding cosine (with TF-IDF fallback)

Outputs:
  * VerificationResult per document
  * VerificationReport JSON  -> REPORTS_DIR/verification_<timestamp>.json (+ latest_verification_report.json)
  * Failed docs              -> QUARANTINE_DIR/<ts>_<name>.quarantined + .reason.json
  * Superseded versions      -> ARCHIVE_DIR/<policy_family>/<version>/<name>
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from .config import IndexerSettings
from .models import Document

# Common English stopwords for offline TF-IDF fallback when Ollama is offline
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "have", "he", "in", "is", "it", "its", "of", "on", "or", "shall", "should",
    "that", "the", "this", "to", "was", "were", "will", "with", "may", "must",
})


@dataclass
class CheckResult:
    """Outcome of a single verification check."""

    passed: bool
    reason: str


@dataclass
class VerificationResult:
    """Four-check result for a single document."""

    doc: Document
    quality: CheckResult
    completeness: CheckResult
    recency: CheckResult
    uniqueness: CheckResult

    @property
    def passed(self) -> bool:
        return all([
            self.quality.passed,
            self.completeness.passed,
            self.recency.passed,
            self.uniqueness.passed,
        ])


@dataclass
class VerificationReport:
    """Serialisable summary of a full verification run."""

    timestamp: str
    total: int
    passed: int
    quarantined: int
    archived: int
    superseded_existing: list[dict[str, str]] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Metadata and directory helpers
# ---------------------------------------------------------------------------

def _writable_dir(configured: str, subdir: str) -> Path:
    """Use configured path when writable; fallback cleanly to temp dir only for local runs."""
    target = Path(configured)
    try:
        target.mkdir(parents=True, exist_ok=True)
        probe = target / ".write_probe"
        probe.touch()
        probe.unlink()
        return target
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "rahbar-datalake" / subdir
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _full_text(doc: Document) -> str:
    return "\n".join(p.text for p in doc.pages)


def _content_hash(doc: Document) -> str:
    text = re.sub(r"\s+", " ", _full_text(doc).lower()).strip()
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def doc_id_for(source: str) -> str:
    """Stable identifier derived from basename without extension."""
    return Path(source).stem.lower().replace(" ", "_")


def infer_policy_family(source: str, meta: dict[str, str] | None = None) -> str:
    """Resolve policy family from metadata or by stripping version suffixes."""
    if meta and meta.get("policy_family"):
        return meta["policy_family"].strip().lower()
    stem = doc_id_for(source)
    stripped = re.sub(r"([_-]v\d+|[_-](?:19|20)\d{2}(?:[_-]\d{2})?|[_-]stale)$", "", stem)
    return stripped or stem


def extract_doc_metadata(path: Path | None, doc: Document) -> dict[str, str]:
    """Read title, date, and policy_family from Markdown front matter or body headings."""
    meta: dict[str, str] = {"source": Path(doc.source).name}
    if path is not None and path.is_file() and path.suffix.lower() == ".md":
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        if lines and lines[0].strip() == "---":
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                key, sep, val = line.partition(":")
                if sep:
                    meta[key.strip().lower()] = val.strip().strip('"').strip("'")
    # Resolve title from front-matter first, then first heading/non-empty line
    if not meta.get("title"):
        text = _full_text(doc)
        for line in text.splitlines():
            clean_line = line.strip()
            if clean_line.startswith("#"):
                candidate = clean_line.lstrip("#").strip()
                if candidate:
                    meta["title"] = candidate
                    break
            elif Path(doc.source).suffix.lower() != ".md" and len(clean_line) >= 3:
                meta["title"] = clean_line[:120]
                break
    return meta


def _parse_version(v: str) -> tuple[int, ...]:
    nums = [int(p) for p in re.findall(r"\d+", v)]
    return tuple(nums) if nums else (0,)


# ---------------------------------------------------------------------------
# Check 1: Quality
# ---------------------------------------------------------------------------

def _check_quality(doc: Document) -> CheckResult:
    """Text must be nonempty, readable, supported extension, and not garbled."""
    text = _full_text(doc)
    ext = Path(doc.source).suffix.lower()
    if ext not in {".pdf", ".md", ".html", ".htm", ".txt"}:
        return CheckResult(False, f"unsupported file extension: {ext!r}")
    if len(text.strip()) < 50:
        return CheckResult(False, f"text too short ({len(text.strip())} chars < 50)")
    alpha = sum(1 for c in text if c.isalpha())
    alpha_ratio = alpha / len(text)
    if alpha_ratio < 0.30:
        return CheckResult(
            False,
            f"low alpha ratio ({alpha_ratio:.2f} < 0.30); likely garbled or non-text",
        )
    non_print = sum(1 for c in text if not c.isprintable() and c not in "\n\r\t")
    if non_print / len(text) > 0.05:
        return CheckResult(
            False,
            f"high non-printable ratio ({non_print}/{len(text)} > 5%); extraction failure",
        )
    replacement_ratio = text.count("\ufffd") / len(text)
    if replacement_ratio > 0.02:
        return CheckResult(
            False,
            f"mojibake replacement characters detected ({replacement_ratio:.2%})",
        )
    words = re.findall(r"[A-Za-z]{2,}", text)
    if len(words) < 8:
        return CheckResult(False, f"too few valid alphabetic words ({len(words)} < 8)")
    return CheckResult(True, "quality ok")


# ---------------------------------------------------------------------------
# Check 2: Completeness
# ---------------------------------------------------------------------------

def _check_completeness(doc: Document, meta: dict[str, str] | None = None) -> CheckResult:
    """Verify source, title, date/doc_version, page_count > 0, and non-truncated body."""
    meta = meta or {}
    if not doc.source or not Path(doc.source).name.strip():
        return CheckResult(False, "missing required metadata: source")
    has_version = bool(doc.doc_version and doc.doc_version.strip().lower() not in {"", "unknown"})
    has_date = bool(meta.get("date", "").strip())
    if not has_version and not has_date:
        return CheckResult(False, "missing required metadata: doc_version or date")
    title = meta.get("title", "").strip()
    if Path(doc.source).suffix.lower() == ".md" and not title:
        return CheckResult(False, "missing required metadata: title")
    if not doc.pages:
        return CheckResult(False, "page_count == 0")
    text = _full_text(doc)
    min_expected = len(doc.pages) * 30
    if len(text.strip()) < min_expected:
        return CheckResult(
            False,
            f"text ({len(text.strip())} chars) suspiciously short for {len(doc.pages)} pages",
        )
    tail = text.strip()[-200:]
    if re.search(r"\[TRUNCATED|\bcut off\b|\.{3}\s*$", tail, re.I):
        return CheckResult(False, "text appears truncated before end marker")
    return CheckResult(True, "completeness ok")


# ---------------------------------------------------------------------------
# Check 3: Recency
# ---------------------------------------------------------------------------

def _check_recency(
    doc: Document,
    family: str,
    batch_newest: dict[str, tuple[tuple[int, ...], str]],
    lake_state: dict[str, Any],
    newly_superseded: list[dict[str, str]],
) -> CheckResult:
    """Detect newer/older versions within policy_family across lake state and batch."""
    did = doc_id_for(doc.source)
    cur_ver_str = doc.doc_version
    cur_ver = _parse_version(cur_ver_str)

    # Check if batch itself already contains a strictly newer version of the same family
    if family in batch_newest:
        batch_ver, batch_src = batch_newest[family]
        if cur_ver < batch_ver and Path(doc.source).name != batch_src:
            if doc.superseded:
                return CheckResult(
                    True,
                    f"explicitly marked superseded historical edition ({cur_ver_str} < {batch_src}); archived",
                )
            return CheckResult(
                False,
                f"superseded in batch: {cur_ver_str} older than {batch_src}",
            )

    # Check active entries in existing data lake state
    for other_id, entry in lake_state.items():
        if other_id == did or entry.get("archived") or entry.get("superseded"):
            continue
        other_family = entry.get("policy_family") or infer_policy_family(entry.get("source", other_id))
        if other_family != family:
            continue
        lake_ver_str = str(entry.get("doc_version", "unknown"))
        if lake_ver_str.lower() == "unknown":
            continue
        lake_ver = _parse_version(lake_ver_str)
        if cur_ver < lake_ver:
            if doc.superseded:
                return CheckResult(
                    True,
                    f"explicitly marked superseded ({cur_ver_str} < active {lake_ver_str}); archived",
                )
            return CheckResult(
                False,
                f"superseded: {cur_ver_str} older than active lake version {lake_ver_str} ({entry.get('source')})",
            )
        if cur_ver > lake_ver:
            newly_superseded.append({
                "doc_id": other_id,
                "source": str(entry.get("source", "")),
                "old_version": lake_ver_str,
                "new_version": cur_ver_str,
                "policy_family": family,
            })
            return CheckResult(
                True,
                f"newer version {cur_ver_str} supersedes active {other_id} ({lake_ver_str})",
            )

    if doc.superseded:
        return CheckResult(True, f"explicit historical edition ({cur_ver_str}); archived copy retained")
    return CheckResult(True, f"latest active version for {family} ({cur_ver_str})")


# ---------------------------------------------------------------------------
# Check 4: Uniqueness (exact SHA-256 + embedding cosine similarity)
# ---------------------------------------------------------------------------

def _embed_via_ollama(texts: list[str], settings: IndexerSettings) -> list[list[float]] | None:
    """Compute document embeddings from Ollama /api/embed if reachable; else None."""
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(
                settings.ollama_url.rstrip("/") + "/api/embed",
                json={
                    "model": settings.embed_model,
                    "input": ["search_document: " + t[:2000] for t in texts],
                    "truncate": True,
                },
            )
            resp.raise_for_status()
            vecs = resp.json().get("embeddings")
            if isinstance(vecs, list) and len(vecs) == len(texts):
                return vecs
    except Exception:
        return None
    return None


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _tfidf_cosine(text_a: str, text_b: str, all_docs: list[str] | None = None) -> float:
    """Stopword-filtered cosine similarity fallback when no embedding service is running."""
    def tokens(t: str) -> Counter[str]:
        words = [w for w in re.findall(r"[a-z]{2,}", t.lower()) if w not in _STOPWORDS]
        return Counter(words)

    ca = tokens(text_a)
    cb = tokens(text_b)
    if not ca or not cb:
        return 0.0
    vocab = set(ca) | set(cb)
    corpus_tokens = [set(tokens(d)) for d in (all_docs or [text_a, text_b])]
    n_docs = len(corpus_tokens)
    va: dict[str, float] = {}
    vb: dict[str, float] = {}
    for term in vocab:
        df = sum(1 for doc_set in corpus_tokens if term in doc_set)
        idf = math.log((n_docs + 1) / (df + 1)) + 1.0
        va[term] = ca.get(term, 0) * idf
        vb[term] = cb.get(term, 0) * idf
    dot = sum(va[t] * vb[t] for t in vocab)
    na = math.sqrt(sum(v * v for v in va.values()))
    nb = math.sqrt(sum(v * v for v in vb.values()))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def _check_uniqueness(
    doc: Document,
    family: str,
    accepted_hashes: dict[str, str],
    accepted_entries: list[tuple[str, str, str, list[float] | None]],
    lake_state: dict[str, Any],
    settings: IndexerSettings,
    embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
) -> CheckResult:
    """Exact SHA-256 hash + near-duplicate embedding similarity across other families."""
    did = doc_id_for(doc.source)
    name = Path(doc.source).name
    h = _content_hash(doc)

    if h in accepted_hashes:
        return CheckResult(False, f"exact duplicate of {accepted_hashes[h]} in batch (hash={h[:12]})")

    for other_id, entry in lake_state.items():
        if other_id != did and not entry.get("archived") and entry.get("content_hash") == h:
            return CheckResult(
                False,
                f"exact duplicate of indexed doc {entry.get('source', other_id)} (hash={h[:12]})",
            )

    text = _full_text(doc)
    threshold = settings.near_dup_threshold
    cur_vec: list[float] | None = None
    method = "tfidf_fallback"
    if embed_fn is not None:
        cur_vec = embed_fn([text])[0]
        method = "embedding"

    pool_texts = [e[2] for e in accepted_entries] + [text]
    for other_name, other_family, other_text, other_vec in accepted_entries:
        if other_family == family:
            continue
        if cur_vec is not None and other_vec is not None:
            sim = _cosine(cur_vec, other_vec)
        else:
            sim = _tfidf_cosine(text, other_text, pool_texts)
        if sim >= threshold:
            return CheckResult(
                False,
                f"near-duplicate of {other_name} (cosine={sim:.3f} >= {threshold}, method={method})",
            )

    accepted_hashes[h] = name
    accepted_entries.append((name, family, text, cur_vec))
    return CheckResult(True, "unique")


# ---------------------------------------------------------------------------
# Quarantine / archive / reporting
# ---------------------------------------------------------------------------

def _quarantine(doc: Document, vr: VerificationResult, settings: IndexerSettings, ts: str) -> None:
    q_dir = _writable_dir(settings.quarantine_dir, "quarantine")
    stem = Path(doc.source).name
    dest = q_dir / f"{ts}_{stem}.quarantined"
    src = Path(doc.source)
    if src.is_file():
        shutil.copy2(src, dest)
    else:
        dest.write_text(_full_text(doc), encoding="utf-8")
    reasons = {
        "source": stem,
        "doc_version": doc.doc_version,
        "quality": asdict(vr.quality),
        "completeness": asdict(vr.completeness),
        "recency": asdict(vr.recency),
        "uniqueness": asdict(vr.uniqueness),
    }
    (q_dir / f"{ts}_{stem}.reason.json").write_text(json.dumps(reasons, indent=2), encoding="utf-8")


def archive_document(source_path: Path | None, family: str, version: str, settings: IndexerSettings,
                     fallback_text: str = "", source_name: str | None = None) -> Path:
    """Copy a superseded document into ARCHIVE_DIR/<family>/<version>/ for rollback."""
    arc_dir = _writable_dir(settings.archive_dir, "archive") / family / version
    arc_dir.mkdir(parents=True, exist_ok=True)
    name = source_name or (source_path.name if source_path else f"{family}_{version}.md")
    dest = arc_dir / name
    if source_path is not None and source_path.is_file():
        shutil.copy2(source_path, dest)
    elif fallback_text:
        dest.write_text(fallback_text, encoding="utf-8")
    return dest


def _load_lake_state(settings: IndexerSettings) -> dict[str, Any]:
    state_path = Path(settings.data_lake_dir) / "state.json"
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def verify_batch(
    docs: list[Document],
    settings: IndexerSettings,
    *,
    lake_state: dict[str, Any] | None = None,
    source_paths: dict[str, Path] | None = None,
    embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    use_ollama_embed: bool = False,
) -> tuple[list[Document], VerificationReport]:
    """Run all 4 verification checks on a cleaned batch and return (accepted, report)."""
    if lake_state is None:
        lake_state = _load_lake_state(settings)
    source_paths = source_paths or {}
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())

    doc_metas: list[dict[str, str]] = []
    doc_families: list[str] = []
    batch_newest: dict[str, tuple[tuple[int, ...], str]] = {}
    for doc in docs:
        path = source_paths.get(doc.source) or (Path(doc.source) if Path(doc.source).is_file() else None)
        meta = extract_doc_metadata(path, doc)
        family = infer_policy_family(doc.source, meta)
        doc_metas.append(meta)
        doc_families.append(family)
        ver = _parse_version(doc.doc_version)
        if not doc.superseded and doc.doc_version.lower() != "unknown":
            prev = batch_newest.get(family)
            if prev is None or ver > prev[0]:
                batch_newest[family] = (ver, Path(doc.source).name)

    resolved_embed_fn = embed_fn
    if resolved_embed_fn is None and use_ollama_embed and docs:
        vecs = _embed_via_ollama([_full_text(d) for d in docs], settings)
        if vecs is not None:
            text_to_vec = {_full_text(d): vec for d, vec in zip(docs, vecs, strict=True)}

            def _lookup_vec(items: list[str]) -> list[list[float]]:
                return [text_to_vec[t] for t in items]

            resolved_embed_fn = _lookup_vec

    accepted: list[Document] = []
    accepted_hashes: dict[str, str] = {}
    accepted_entries: list[tuple[str, str, str, list[float] | None]] = []
    newly_superseded: list[dict[str, str]] = []
    results: list[VerificationResult] = []
    quarantined = 0
    archived = 0

    for doc, meta, family in zip(docs, doc_metas, doc_families, strict=True):
        q_result = _check_quality(doc)
        c_result = _check_completeness(doc, meta)
        r_result = _check_recency(doc, family, batch_newest, lake_state, newly_superseded)
        u_result = _check_uniqueness(
            doc, family, accepted_hashes, accepted_entries, lake_state,
            settings, embed_fn=resolved_embed_fn,
        )
        vr = VerificationResult(
            doc=doc, quality=q_result, completeness=c_result,
            recency=r_result, uniqueness=u_result,
        )
        results.append(vr)
        if vr.passed:
            accepted.append(doc)
            if doc.superseded:
                src_path = source_paths.get(doc.source) or (
                    Path(doc.source) if Path(doc.source).is_file() else None
                )
                archive_document(src_path, family, doc.doc_version, settings,
                                 fallback_text=_full_text(doc), source_name=Path(doc.source).name)
                archived += 1
        else:
            _quarantine(doc, vr, settings, ts)
            quarantined += 1
            if not r_result.passed:
                src_path = source_paths.get(doc.source) or (
                    Path(doc.source) if Path(doc.source).is_file() else None
                )
                archive_document(src_path, family, doc.doc_version, settings,
                                 fallback_text=_full_text(doc), source_name=Path(doc.source).name)
                archived += 1

    for item in newly_superseded:
        archived += 1
        old_entry = lake_state.get(item["doc_id"], {})
        old_src = old_entry.get("source_path")
        archive_document(
            Path(old_src) if old_src else None,
            item["policy_family"],
            item["old_version"],
            settings,
            fallback_text=old_entry.get("raw_text", ""),
            source_name=Path(item["source"]).name if item["source"] else None,
        )

    report = VerificationReport(
        timestamp=ts,
        total=len(docs),
        passed=len(accepted),
        quarantined=quarantined,
        archived=archived,
        superseded_existing=newly_superseded,
        results=[
            {
                "source": Path(r.doc.source).name,
                "doc_version": r.doc.doc_version,
                "superseded": r.doc.superseded,
                "passed": r.passed,
                "quality": asdict(r.quality),
                "completeness": asdict(r.completeness),
                "recency": asdict(r.recency),
                "uniqueness": asdict(r.uniqueness),
            }
            for r in results
        ],
    )
    _write_report(report, settings, ts)
    return accepted, report


def _write_report(report: VerificationReport, settings: IndexerSettings, ts: str) -> None:
    rep_dir = _writable_dir(settings.reports_dir, "reports")
    payload = json.dumps(asdict(report), indent=2)
    (rep_dir / f"verification_{ts}.json").write_text(payload, encoding="utf-8")
    (rep_dir / "latest_verification_report.json").write_text(payload, encoding="utf-8")
