"""Knowledge vault for Ultron.

Stores documents as hashed-embedding chunks in SQLite and retrieves them
with a hybrid of cosine similarity over deterministic hashed embeddings
and a lexical token-overlap bonus. Everything is offline and
deterministic: no network calls and no LLM are involved.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import sqlite3
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from ultron.core.paths import get_config_dir
except Exception:  # pragma: no cover - fallback for unusual installs
    get_config_dir = None  # type: ignore[assignment]

try:
    from ultron.tools.storage.chunking import ChunkConfig as _UpstreamChunkConfig
    from ultron.tools.storage.chunking import chunk_text as _upstream_chunk_text
except Exception:  # pragma: no cover - own splitter is used instead
    _UpstreamChunkConfig = None  # type: ignore[assignment]
    _upstream_chunk_text = None  # type: ignore[assignment]

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)

_PDF_ERROR = "PDF support requires pdfplumber: uv sync --extra pdf"


class VaultError(Exception):
    """Raised when a vault operation cannot be completed."""


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_db_path(filename: str) -> Path:
    if get_config_dir is not None:
        try:
            return get_config_dir() / filename
        except Exception:
            pass
    return Path.home() / ".openjarvis" / filename


def _split_sentences(text: str) -> list[str]:
    """Split *text* into sentences (splitting on terminal punctuation
    followed by whitespace, and on newlines), preserving wording."""
    if not text or not text.strip():
        return []
    parts = re.split(r"(?<=[.!?])\s+|[\n\r]+", text.strip())
    return [part.strip() for part in parts if part and part.strip()]


def hashed_embedding(text: str, dim: int = 128) -> list[float]:
    """Return a deterministic hashed embedding for *text*.

    Each lowercase token is hashed with SHA-256; the first eight digest
    bytes select a bucket and another digest byte selects a +/-1 sign.
    Token occurrences (term frequency) add to the bucket. The result is
    L2-normalized, so identical token multisets give cosine 1.0.
    """
    if isinstance(dim, bool) or not isinstance(dim, int) or dim < 1:
        raise ValueError("dim must be a positive integer")
    vector = [0.0] * dim
    for token in _tokens(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:8], "little") % dim
        sign = 1.0 if digest[8] % 2 == 0 else -1.0
        vector[bucket] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Return the cosine similarity of two vectors (0.0 if either is 0)."""
    if not a or not b:
        return 0.0
    dot = sum(float(x) * float(y) for x, y in zip(a, b))
    norm_a = math.sqrt(sum(float(x) * float(x) for x in a))
    norm_b = math.sqrt(sum(float(y) * float(y) for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def extractive_summarize(text: str, max_sentences: int = 5) -> str:
    """Return an extractive summary of *text*.

    Sentences are scored by term-frequency density, a mild preference
    for medium-length sentences, and earlier position. The highest
    scoring sentences are returned in their original order. Text is
    never invented: every returned sentence is verbatim from the input.
    """
    if max_sentences is None or int(max_sentences) <= 0:
        return ""
    sentences = _split_sentences(text)
    if not sentences:
        return ""
    limit = int(max_sentences)
    if len(sentences) <= limit:
        return " ".join(sentences)

    frequencies: Counter[str] = Counter()
    sentence_tokens: list[list[str]] = []
    for sentence in sentences:
        tokens = [t for t in _tokens(sentence) if t not in _STOPWORDS]
        sentence_tokens.append(tokens)
        frequencies.update(tokens)

    scores: list[float] = []
    for index, tokens in enumerate(sentence_tokens):
        if not tokens:
            scores.append(0.0)
            continue
        tf_density = sum(frequencies[t] for t in tokens) / len(tokens)
        position_bonus = 1.0 + 0.5 * math.exp(-index / 3.0)
        length_bonus = 0.01 * min(len(tokens), 25)
        scores.append(tf_density * position_bonus + length_bonus)

    ranked = sorted(range(len(sentences)), key=lambda i: (-scores[i], i))
    chosen = sorted(ranked[:limit])
    return " ".join(sentences[i] for i in chosen)


def _fallback_chunk_text(text: str, size: int = 800, overlap: int = 100) -> list[str]:
    """Whitespace-aware character splitter with approximate overlap."""
    if not text or not text.strip():
        return []
    overlap = max(0, min(int(overlap), int(size) - 1))
    chunks: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        if length - start <= size:
            piece = text[start:].strip()
            if piece:
                chunks.append(piece)
            break
        end = start + size
        break_at = text.rfind(" ", start + size // 2, end)
        cut = break_at if break_at > start else end
        piece = text[start:cut].strip()
        if piece:
            chunks.append(piece)
        step_overlap = min(overlap, max(0, (cut - start) // 2))
        next_start = cut - step_overlap
        if next_start <= start:
            next_start = start + 1
        start = next_start
    return chunks


def chunk_text(text: str, size: int = 800, overlap: int = 100) -> list[str]:
    """Split *text* into roughly ``size``-character chunks.

    Uses ``ultron.tools.storage.chunking.chunk_text`` when available
    (guarded at import time), converting the character budget to an
    approximate token budget, and splits any oversized chunk with the
    fallback character splitter. Returns a list of chunk strings.
    """
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise ValueError("size must be a positive integer")
    if isinstance(overlap, bool) or not isinstance(overlap, int) or overlap < 0:
        raise ValueError("overlap must be a non-negative integer")
    if not text or not text.strip():
        return []
    overlap = min(overlap, size - 1) if size > 1 else 0

    if _upstream_chunk_text is not None and _UpstreamChunkConfig is not None:
        try:
            config = _UpstreamChunkConfig(
                chunk_size=max(1, size // 5),
                chunk_overlap=max(0, overlap // 5),
                min_chunk_size=1,
            )
            pieces: list[str] = []
            for chunk in _upstream_chunk_text(text, config=config):
                content = getattr(chunk, "content", None) or str(chunk)
                if len(content) <= size:
                    pieces.append(content)
                else:
                    pieces.extend(_fallback_chunk_text(content, size, overlap))
            if pieces:
                return pieces
        except Exception:
            pass
    return _fallback_chunk_text(text, size, overlap)


def _is_sensitive_file(path: Path) -> bool:
    """Return True if an available sensitive-file checker flags *path*."""
    checker = None
    try:
        from ultron.tools.storage.ingest import is_sensitive_file

        checker = is_sensitive_file
    except Exception:
        try:
            from ultron.security.file_policy import is_sensitive_file

            checker = is_sensitive_file
        except Exception:
            return False
    try:
        return bool(checker(path))
    except Exception:
        return False


def _read_document_text(path: Path) -> str:
    """Read *path* via the shared ingest reader, with a clear PDF error."""
    if path.suffix.lower() == ".pdf":
        if importlib.util.find_spec("pdfplumber") is None:
            raise ValueError(_PDF_ERROR)
    try:
        from ultron.tools.storage.ingest import read_document
    except Exception:  # pragma: no cover - direct text fallback
        if path.suffix.lower() in {".pdf", ".docx"}:
            raise VaultError(
                f"Document reader is unavailable for this file type: {path}"
            ) from None
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return path.read_text(encoding="latin-1")
    try:
        text, _meta = read_document(path)
    except ImportError as exc:
        if path.suffix.lower() == ".pdf" or "pdfplumber" in str(exc).lower():
            raise ValueError(_PDF_ERROR) from exc
        raise VaultError(str(exc)) from exc
    except FileNotFoundError as exc:
        raise VaultError(f"File not found: {path}") from exc
    except OSError as exc:
        raise VaultError(f"Could not read {path}: {exc}") from exc
    return text


def _make_snippet(text: str, query_tokens: set[str], max_len: int = 300) -> str:
    """Return at most ``max_len`` chars of *text* around the best match."""
    if len(text) <= max_len:
        return text.strip()
    lower = text.lower()
    best_pos: int | None = None
    for token in sorted(query_tokens, key=len, reverse=True):
        position = lower.find(token)
        if position >= 0 and (best_pos is None or position < best_pos):
            best_pos = position
    if best_pos is None:
        return text[:max_len].strip()
    start = max(0, best_pos - 80)
    end = min(len(text), start + max_len)
    start = max(0, end - max_len)
    snippet = text[start:end].strip()
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return (prefix + snippet + suffix)[:max_len]


_DOCUMENT_COLUMNS = (
    "id, title, project, doc_type, source_url, source_path, "
    "created_at, updated_at, content_hash, context"
)


class KnowledgeVault:
    """SQLite-backed searchable document store for Ultron.

    Documents are chunked and stored with deterministic hashed
    embeddings. Decisions share the ``documents`` table with
    ``doc_type='decision'`` and their context in the ``context`` column.
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            self.db_path = _default_db_path("knowledge_vault.db")
        else:
            self.db_path = Path(db_path).expanduser()
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    project TEXT NOT NULL DEFAULT 'default',
                    doc_type TEXT NOT NULL DEFAULT 'document',
                    source_url TEXT,
                    source_path TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    context TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL
                        REFERENCES documents(id) ON DELETE CASCADE,
                    chunk_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_documents_hash_project
                    ON documents(content_hash, project);
                CREATE INDEX IF NOT EXISTS idx_documents_project
                    ON documents(project);
                CREATE INDEX IF NOT EXISTS idx_documents_doc_type
                    ON documents(doc_type);
                CREATE INDEX IF NOT EXISTS idx_chunks_doc
                    ON chunks(doc_id, chunk_index);
                """
            )
            self._conn.commit()

    def add_document(
        self,
        *,
        title: str | None = None,
        text: str | None = None,
        path: str | Path | None = None,
        project: str = "default",
        doc_type: str = "document",
        source_url: str | None = None,
        context: str = "",
    ) -> int:
        """Add a document from *text* or from a file at *path*.

        Exactly one of ``text``/``path`` is required. Returns the
        document id; if the same content hash already exists for the
        same project, the existing id is returned (dedupe).
        """
        has_text = text is not None
        has_path = path is not None
        if has_text == has_path:
            raise VaultError("Exactly one of text or path is required.")

        source_path: str | None = None
        if has_path:
            raw_path = Path(path)  # type: ignore[arg-type]
            try:
                resolved = raw_path.expanduser().resolve()
            except Exception:
                resolved = raw_path.expanduser().absolute()
            if _is_sensitive_file(resolved) or _is_sensitive_file(raw_path):
                raise VaultError(f"Refusing to index sensitive file: {raw_path}")
            if not resolved.exists():
                raise VaultError(f"File not found: {resolved}")
            if resolved.is_dir():
                raise VaultError(f"Path is a directory, not a file: {resolved}")
            content = _read_document_text(resolved)
            source_path = str(resolved)
        else:
            content = str(text)

        if not content or not content.strip():
            raise VaultError("Document text is empty.")

        if title and str(title).strip():
            title_norm = str(title).strip()
        elif path is not None:
            title_norm = Path(path).stem or Path(path).name or "Untitled"
        else:
            title_norm = "Untitled"
        project_norm = (
            str(project).strip() if project and str(project).strip() else "default"
        )
        doc_type_norm = (
            str(doc_type).strip() if doc_type and str(doc_type).strip() else "document"
        )
        context_norm = str(context) if context is not None else ""
        source_url_norm = str(source_url) if source_url is not None else None

        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        pieces = chunk_text(content)
        if not pieces:
            raise VaultError("Document text is empty.")
        now = _utc_now()

        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM documents "
                "WHERE content_hash = ? AND project = ? ORDER BY id ASC LIMIT 1",
                (content_hash, project_norm),
            ).fetchone()
            if existing is not None:
                return int(existing["id"])
            try:
                cursor = self._conn.execute(
                    "INSERT INTO documents (title, project, doc_type, "
                    "source_url, source_path, created_at, updated_at, "
                    "content_hash, context) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        title_norm,
                        project_norm,
                        doc_type_norm,
                        source_url_norm,
                        source_path,
                        now,
                        now,
                        content_hash,
                        context_norm,
                    ),
                )
                doc_id = int(cursor.lastrowid)
                for chunk_index, piece in enumerate(pieces):
                    self._conn.execute(
                        "INSERT INTO chunks (doc_id, chunk_index, text, "
                        "embedding_json, created_at) VALUES (?, ?, ?, ?, ?)",
                        (
                            doc_id,
                            chunk_index,
                            piece,
                            json.dumps(hashed_embedding(piece)),
                            now,
                        ),
                    )
                self._conn.commit()
            except sqlite3.Error as exc:
                self._conn.rollback()
                raise VaultError(f"Could not store document: {exc}") from exc
            return doc_id

    def add_file(self, path: str | Path, **kwargs: Any) -> int:
        """Add the file at *path*; see :meth:`add_document` for options."""
        title = kwargs.pop("title", None)
        if not title:
            title = Path(path).stem or Path(path).name
        return self.add_document(title=title, path=path, **kwargs)

    def search(
        self,
        query: str,
        *,
        project: str | None = None,
        doc_type: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Hybrid-search chunks for *query*, best matches first.

        Score combines cosine similarity over hashed embeddings with a
        lexical token-overlap bonus (the fraction of query tokens present
        in the chunk). Displayed scores are bounded to [0, 1] and rounded
        to 4dp; ranking uses the unclamped hybrid score so a lexical match
        is not hidden by hashed-embedding bucket collisions.
        """
        if query is None or not str(query).strip():
            return []
        if limit is None or int(limit) <= 0:
            return []
        query_text = str(query)
        query_embedding = hashed_embedding(query_text)
        query_tokens = set(_tokens(query_text))

        clauses: list[str] = []
        params: list[Any] = []
        if project is not None:
            clauses.append("d.project = ?")
            params.append(str(project))
        if doc_type is not None:
            clauses.append("d.doc_type = ?")
            params.append(str(doc_type))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT d.id AS doc_id, d.title, d.project, d.doc_type, "
            "d.source_url, c.chunk_index, c.text, c.embedding_json "
            "FROM chunks c JOIN documents d ON d.id = c.doc_id "
            f"{where} ORDER BY c.doc_id ASC, c.chunk_index ASC"
        )

        results: list[dict[str, Any]] = []
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        for row in rows:
            try:
                embedding = json.loads(row["embedding_json"])
                if not isinstance(embedding, list) or len(embedding) != len(
                    query_embedding
                ):
                    embedding = hashed_embedding(row["text"])
            except Exception:
                embedding = hashed_embedding(row["text"])
            cosine = cosine_similarity(query_embedding, embedding)
            if query_tokens:
                chunk_tokens = set(_tokens(row["text"]))
                overlap = len(query_tokens & chunk_tokens) / len(query_tokens)
            else:
                overlap = 0.0
            raw = cosine + overlap
            score = round(max(0.0, min(1.0, raw)), 4)
            results.append(
                {
                    "doc_id": int(row["doc_id"]),
                    "title": row["title"],
                    "project": row["project"],
                    "doc_type": row["doc_type"],
                    "source_url": row["source_url"],
                    "chunk_index": int(row["chunk_index"]),
                    "snippet": _make_snippet(row["text"], query_tokens),
                    "score": score,
                    "_raw_score": raw,
                }
            )
        results.sort(
            key=lambda item: (
                -item["_raw_score"],
                item["doc_id"],
                item["chunk_index"],
            )
        )
        limited = results[: int(limit)]
        for item in limited:
            del item["_raw_score"]
        return limited

    def list_documents(
        self,
        *,
        project: str | None = None,
        doc_type: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List documents, most recently created first."""
        if limit is None or int(limit) <= 0:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if project is not None:
            clauses.append("project = ?")
            params.append(str(project))
        if doc_type is not None:
            clauses.append("doc_type = ?")
            params.append(str(doc_type))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT {_DOCUMENT_COLUMNS} FROM documents {where} "
            "ORDER BY created_at DESC, id DESC LIMIT ?"
        )
        params.append(int(limit))

        documents: list[dict[str, Any]] = []
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            for row in rows:
                chunks = self._conn.execute(
                    "SELECT text FROM chunks WHERE doc_id = ? ORDER BY chunk_index ASC",
                    (row["id"],),
                ).fetchall()
                full_text = "\n\n".join(chunk["text"] for chunk in chunks)
                documents.append(
                    {
                        "id": int(row["id"]),
                        "title": row["title"],
                        "project": row["project"],
                        "doc_type": row["doc_type"],
                        "source_url": row["source_url"],
                        "source_path": row["source_path"],
                        "created_at": row["created_at"],
                        "chunk_count": len(chunks),
                        "summary": extractive_summarize(full_text, 2),
                        "context": row["context"],
                    }
                )
        return documents

    def get_document(self, doc_id: int) -> dict[str, Any]:
        """Return metadata, full joined text, and chunk dicts for a doc.

        Raises :class:`VaultError` if no such document exists.
        """
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_DOCUMENT_COLUMNS} FROM documents WHERE id = ?",
                (doc_id,),
            ).fetchone()
            if row is None:
                raise VaultError(f"Document not found: {doc_id}")
            chunk_rows = self._conn.execute(
                "SELECT id, doc_id, chunk_index, text, created_at "
                "FROM chunks WHERE doc_id = ? ORDER BY chunk_index ASC",
                (doc_id,),
            ).fetchall()
        chunks = [
            {
                "id": int(chunk["id"]),
                "doc_id": int(chunk["doc_id"]),
                "chunk_index": int(chunk["chunk_index"]),
                "text": chunk["text"],
                "created_at": chunk["created_at"],
            }
            for chunk in chunk_rows
        ]
        return {
            "id": int(row["id"]),
            "title": row["title"],
            "project": row["project"],
            "doc_type": row["doc_type"],
            "source_url": row["source_url"],
            "source_path": row["source_path"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "content_hash": row["content_hash"],
            "context": row["context"],
            "chunk_count": len(chunks),
            "text": "\n\n".join(chunk["text"] for chunk in chunks),
            "chunks": chunks,
        }

    def summarize_document(self, doc_id: int, max_sentences: int = 5) -> str:
        """Return an extractive summary of a stored document."""
        document = self.get_document(doc_id)
        return extractive_summarize(document["text"], max_sentences)

    def log_decision(
        self,
        *,
        title: str,
        decision: str,
        context: str = "",
        project: str = "default",
    ) -> int:
        """Store a decision (``doc_type='decision'``) and return its id."""
        if decision is None or not str(decision).strip():
            raise VaultError("Decision text is empty.")
        effective_title = (
            str(title).strip() if title and str(title).strip() else "Decision"
        )
        return self.add_document(
            title=effective_title,
            text=str(decision),
            project=project,
            doc_type="decision",
            context=context or "",
        )

    def delete_document(self, doc_id: int) -> bool:
        """Delete a document and its chunks. Returns True if it existed."""
        with self._lock:
            self._conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            cursor = self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def stats(self) -> dict[str, Any]:
        """Return document/chunk counts, projects, and per-type counts."""
        with self._lock:
            documents = self._conn.execute(
                "SELECT COUNT(*) AS n FROM documents"
            ).fetchone()["n"]
            chunks = self._conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()[
                "n"
            ]
            project_rows = self._conn.execute(
                "SELECT DISTINCT project FROM documents ORDER BY project ASC"
            ).fetchall()
            type_rows = self._conn.execute(
                "SELECT doc_type, COUNT(*) AS n FROM documents "
                "GROUP BY doc_type ORDER BY doc_type ASC"
            ).fetchall()
        return {
            "documents": int(documents),
            "chunks": int(chunks),
            "projects": [row["project"] for row in project_rows],
            "by_doc_type": {row["doc_type"]: int(row["n"]) for row in type_rows},
        }

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> KnowledgeVault:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = [
    "KnowledgeVault",
    "VaultError",
    "chunk_text",
    "cosine_similarity",
    "extractive_summarize",
    "hashed_embedding",
]
