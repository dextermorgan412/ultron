"""Unified long-term memory for Ultron.

A small SQLite-backed store for short facts/memories scoped by
``scope`` and ``project``. Retrieval ranks memories by cosine
similarity over the deterministic hashed embeddings from
``ultron.vault.store``, with recency as the tiebreak.

Conversation summarization here is deliberately *extractive and
heuristic* — no LLM is called. Sentences are scored by term
frequency, length, and position, with a boost for first-person
preference/project statements. Returned summaries and facts are
always verbatim sentences from the input conversation.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ultron.vault.store import (
    _split_sentences,
    cosine_similarity,
    hashed_embedding,
)

try:
    from ultron.core.paths import get_config_dir
except Exception:  # pragma: no cover - fallback for unusual installs
    get_config_dir = None  # type: ignore[assignment]

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_PREFERENCE_PATTERNS = (
    re.compile(r"\bI (prefer|like|work on|am building|use|live in|need)\b", re.I),
    re.compile(r"\bmy (project|goal|name is)\b", re.I),
)
_KEYWORD_RE = re.compile(r"\b(remember|always|never)\b", re.I)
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
        "you",
        "your",
    }
)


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


def _normalize_project(value: Any) -> str:
    """Normalize a project for storage.

    ``None`` is stored as ``''`` so the UNIQUE(text, scope, project)
    constraint can dedupe unspecified-project memories (SQLite treats
    NULLs as distinct). Reads convert ``''`` back to ``None``.
    """
    if value is None:
        return ""
    return str(value).strip()


class UnifiedMemory:
    """SQLite-backed scoped memory store for Ultron."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            self.db_path = _default_db_path("ultron_memory.db")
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
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'user',
                    project TEXT,
                    kind TEXT NOT NULL DEFAULT 'fact',
                    source TEXT NOT NULL DEFAULT 'chat',
                    embedding_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(text, scope, project)
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_scope "
                "ON memories(scope, project, kind)"
            )
            self._conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row, score: float = 0.0) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "text": row["text"],
            "scope": row["scope"],
            "project": row["project"] or None,
            "kind": row["kind"],
            "source": row["source"],
            "score": round(float(score), 4),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def remember(
        self,
        text: str,
        *,
        scope: str = "user",
        project: str | None = None,
        kind: str = "fact",
        source: str = "chat",
    ) -> int:
        """Store a memory and return its id.

        Empty text raises ``ValueError``. Remembering identical
        ``(text, scope, project)`` again returns the existing id.
        """
        if text is None or not str(text).strip():
            raise ValueError("Memory text must not be empty.")
        cleaned = str(text).strip()
        scope_norm = str(scope).strip() if scope and str(scope).strip() else "user"
        project_norm = _normalize_project(project)
        kind_norm = str(kind).strip() if kind and str(kind).strip() else "fact"
        source_norm = str(source).strip() if source and str(source).strip() else "chat"
        embedding_json = json.dumps(hashed_embedding(cleaned))
        now = _utc_now()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM memories WHERE text = ? AND scope = ? AND project = ?",
                (cleaned, scope_norm, project_norm),
            ).fetchone()
            if existing is not None:
                return int(existing["id"])
            try:
                cursor = self._conn.execute(
                    "INSERT INTO memories (text, scope, project, kind, "
                    "source, embedding_json, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        cleaned,
                        scope_norm,
                        project_norm,
                        kind_norm,
                        source_norm,
                        embedding_json,
                        now,
                        now,
                    ),
                )
                self._conn.commit()
            except sqlite3.IntegrityError:
                self._conn.rollback()
                existing = self._conn.execute(
                    "SELECT id FROM memories "
                    "WHERE text = ? AND scope = ? AND project = ?",
                    (cleaned, scope_norm, project_norm),
                ).fetchone()
                if existing is None:
                    raise
                return int(existing["id"])
            return int(cursor.lastrowid)

    def _fetch_filtered(
        self,
        *,
        scope: str | None = None,
        project: str | None = None,
        kind: str | None = None,
    ) -> list[sqlite3.Row]:
        clauses: list[str] = []
        params: list[Any] = []
        if scope is not None:
            clauses.append("scope = ?")
            params.append(str(scope))
        if project is not None:
            clauses.append("project = ?")
            params.append(_normalize_project(project))
        if kind is not None:
            clauses.append("kind = ?")
            params.append(str(kind))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT id, text, scope, project, kind, source, "
            "embedding_json, created_at, updated_at FROM memories "
            f"{where} ORDER BY created_at DESC, id DESC"
        )
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def recall(
        self,
        query: str = "",
        *,
        scope: str | None = None,
        project: str | None = None,
        kind: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Recall memories matching *query*, best ranked first.

        Ranking is cosine similarity over hashed embeddings with a
        recency tiebreak. An empty query returns the most recent
        memories (with score 0.0).
        """
        if limit is None or int(limit) <= 0:
            return []
        rows = self._fetch_filtered(scope=scope, project=project, kind=kind)
        query_text = str(query) if query is not None else ""
        if not query_text.strip():
            return [self._row_to_dict(row, 0.0) for row in rows[: int(limit)]]
        query_embedding = hashed_embedding(query_text)
        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            try:
                embedding = json.loads(row["embedding_json"])
                if not isinstance(embedding, list) or len(embedding) != len(
                    query_embedding
                ):
                    embedding = hashed_embedding(row["text"])
            except Exception:
                embedding = hashed_embedding(row["text"])
            score = cosine_similarity(query_embedding, embedding)
            scored.append((score, row))
        scored.sort(
            key=lambda item: (item[0], item[1]["created_at"], item[1]["id"]),
            reverse=True,
        )
        return [self._row_to_dict(row, score) for score, row in scored[: int(limit)]]

    def forget(
        self,
        memory_id: int | None = None,
        *,
        text: str | None = None,
    ) -> bool:
        """Delete a memory by id or by exact text. True if deleted."""
        if memory_id is None and text is None:
            raise ValueError("Provide memory_id or text to forget.")
        with self._lock:
            if memory_id is not None:
                cursor = self._conn.execute(
                    "DELETE FROM memories WHERE id = ?", (memory_id,)
                )
            else:
                cleaned = str(text).strip()  # type: ignore[arg-type]
                if not cleaned:
                    raise ValueError("Memory text must not be empty.")
                cursor = self._conn.execute(
                    "DELETE FROM memories WHERE text = ?", (cleaned,)
                )
            self._conn.commit()
            return cursor.rowcount > 0

    def list_memories(
        self,
        *,
        scope: str | None = None,
        project: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List memories, most recent first."""
        if limit is None or int(limit) <= 0:
            return []
        rows = self._fetch_filtered(scope=scope, project=project)
        return [self._row_to_dict(row, 0.0) for row in rows[: int(limit)]]

    @staticmethod
    def _message_texts(messages: Any) -> list[str]:
        texts: list[str] = []
        if messages is None:
            return texts
        if isinstance(messages, (str, dict)):
            messages = [messages]
        for message in messages:
            content: Any = ""
            if isinstance(message, dict):
                content = message.get("content")
                if content is None:
                    content = message.get("text") or message.get("message") or ""
            elif isinstance(message, str):
                content = message
            else:
                content = getattr(message, "content", None)
                if content is None:
                    content = str(message)
            if isinstance(content, list):
                parts: list[str] = []
                for part in content:
                    if isinstance(part, dict):
                        value = part.get("text") or part.get("content") or ""
                        parts.append(str(value))
                    elif isinstance(part, str):
                        parts.append(part)
                content = " ".join(parts)
            elif content is None:
                content = ""
            cleaned = str(content).strip()
            if cleaned:
                texts.append(cleaned)
        return texts

    @staticmethod
    def _preference_boost(sentence: str) -> float:
        boost = 0.0
        for pattern in _PREFERENCE_PATTERNS:
            if pattern.search(sentence):
                boost += 2.0
        boost += 0.75 * len(_KEYWORD_RE.findall(sentence))
        return boost

    def summarize_conversation(
        self,
        messages: Any,
        *,
        scope: str = "user",
        project: str | None = None,
        save: bool = True,
        max_facts: int = 10,
    ) -> dict[str, Any]:
        """Extractive/heuristic conversation summary (no LLM).

        *messages* may be dicts with ``role``/``content`` or plain
        strings. Candidate sentences are scored by term frequency,
        length, and position, boosted for first-person
        preference/project statements and ``remember``/``always``/
        ``never``. The summary is the top 3-5 sentences in original
        order; facts are the top preference/project sentences, saved
        via :meth:`remember` with ``kind='summary_fact'`` when
        ``save=True``.
        """
        sentences: list[str] = []
        seen: set[str] = set()
        for text in self._message_texts(messages):
            for sentence in _split_sentences(text):
                cleaned = sentence.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    sentences.append(cleaned)
        if not sentences:
            return {"summary": "", "facts_added": [], "facts": []}

        frequencies: Counter[str] = Counter()
        sentence_tokens: list[list[str]] = []
        for sentence in sentences:
            tokens = [t for t in _tokens(sentence) if t not in _STOPWORDS]
            sentence_tokens.append(tokens)
            frequencies.update(tokens)

        scores: list[float] = []
        boosts: list[float] = []
        for index, tokens in enumerate(sentence_tokens):
            boost = self._preference_boost(sentences[index])
            boosts.append(boost)
            if not tokens:
                scores.append(boost)
                continue
            tf_density = sum(frequencies[t] for t in tokens) / len(tokens)
            position_bonus = 1.0 + 0.5 * math.exp(-index / 3.0)
            length_bonus = 0.01 * min(len(tokens), 25)
            scores.append(tf_density * position_bonus + length_bonus + boost)

        summary_count = min(5, len(sentences))
        ranked = sorted(range(len(sentences)), key=lambda i: (-scores[i], i))
        chosen = sorted(ranked[:summary_count])
        summary = " ".join(sentences[i] for i in chosen)

        facts: list[str] = []
        if max_facts is not None and int(max_facts) > 0:
            candidates = [i for i, boost in enumerate(boosts) if boost > 0]
            candidates.sort(key=lambda i: (-scores[i], i))
            chosen_facts = sorted(candidates[: int(max_facts)])
            facts = [sentences[i] for i in chosen_facts]

        facts_added: list[int] = []
        if save:
            for fact in facts:
                facts_added.append(
                    self.remember(
                        fact,
                        scope=scope,
                        project=project,
                        kind="summary_fact",
                        source="conversation_summary",
                    )
                )
        return {
            "summary": summary,
            "facts_added": facts_added,
            "facts": facts,
        }

    def stats(self) -> dict[str, Any]:
        """Return totals grouped by scope, project, and kind."""
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()[
                "n"
            ]
            scope_rows = self._conn.execute(
                "SELECT scope, COUNT(*) AS n FROM memories "
                "GROUP BY scope ORDER BY scope ASC"
            ).fetchall()
            kind_rows = self._conn.execute(
                "SELECT kind, COUNT(*) AS n FROM memories "
                "GROUP BY kind ORDER BY kind ASC"
            ).fetchall()
            project_rows = self._conn.execute(
                "SELECT project, COUNT(*) AS n FROM memories GROUP BY project"
            ).fetchall()
        by_project: dict[Any, int] = {}
        for row in project_rows:
            key = row["project"] or None
            by_project[key] = by_project.get(key, 0) + int(row["n"])
        return {
            "total": int(total),
            "by_scope": {row["scope"]: int(row["n"]) for row in scope_rows},
            "by_project": by_project,
            "by_kind": {row["kind"]: int(row["n"]) for row in kind_rows},
        }

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> UnifiedMemory:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = ["UnifiedMemory"]
