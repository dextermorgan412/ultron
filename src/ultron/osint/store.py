"""Persistent storage for ULTRON OSINT investigations (stdlib SQLite)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from ultron.core.paths import get_config_dir
except Exception:  # pragma: no cover - import guard for stripped installs
    get_config_dir = None  # type: ignore[assignment]


def _default_db_path() -> Path:
    if get_config_dir is not None:
        try:
            return get_config_dir() / "osint.db"
        except Exception:
            pass
    return Path.home() / ".openjarvis" / "osint.db"


def _escape_md(value: Any) -> str:
    return (
        str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")
    )


def _brief(value: Any, limit: int = 240) -> str:
    text = " ".join(str(value).split())
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


class InvestigationStore:
    """Thread-safe-ish SQLite store for investigation result dicts."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else _default_db_path()
        parent = self.db_path.parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS investigations ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "kind TEXT, target TEXT, result_json TEXT, "
                "overall_confidence TEXT, created_at TEXT)"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def save(self, investigation: dict[str, Any]) -> int:
        inv = dict(investigation or {})
        created_at = str(
            inv.get("started_at")
            or inv.get("created_at")
            or datetime.now(timezone.utc).isoformat()
        )
        kind = str(inv.get("kind") or "")
        target = str(inv.get("target") or "")
        confidence = str(
            inv.get("overall_confidence") or inv.get("confidence") or "low"
        )
        payload = json.dumps(inv, default=str, ensure_ascii=False)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO investigations "
                "(kind, target, result_json, overall_confidence, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (kind, target, payload, confidence, created_at),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list(self, limit: int = 20, kind: str | None = None) -> list[dict[str, Any]]:
        safe_limit = max(1, int(limit)) if limit is not None else 20
        with self._lock:
            if kind:
                rows = self._conn.execute(
                    "SELECT id, kind, target, overall_confidence, created_at "
                    "FROM investigations WHERE kind = ? ORDER BY id DESC "
                    "LIMIT ?",
                    (str(kind), safe_limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, kind, target, overall_confidence, created_at "
                    "FROM investigations ORDER BY id DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
        return [
            {
                "id": int(row[0]),
                "kind": row[1] or "",
                "target": row[2] or "",
                "overall_confidence": row[3] or "low",
                "created_at": row[4] or "",
            }
            for row in rows
        ]

    def get(self, investigation_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, kind, target, result_json, "
                "overall_confidence, created_at FROM investigations "
                "WHERE id = ?",
                (int(investigation_id),),
            ).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row[3] or "{}")
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {"result": data}
        data.setdefault("id", int(row[0]))
        data.setdefault("kind", row[1] or "")
        data.setdefault("target", row[2] or "")
        data.setdefault("overall_confidence", row[4] or "low")
        data.setdefault("confidence", data.get("overall_confidence", "low"))
        data.setdefault("created_at", row[5] or "")
        return data

    def report_markdown(self, investigation_or_id: int | dict[str, Any] | str) -> str:
        inv: dict[str, Any] | None = None
        if isinstance(investigation_or_id, dict):
            inv = dict(investigation_or_id)
        elif isinstance(investigation_or_id, int) or (
            isinstance(investigation_or_id, str)
            and investigation_or_id.strip().isdigit()
        ):
            inv = self.get(int(investigation_or_id))
        if inv is None:
            return (
                "# ULTRON OSINT Report\n\nInvestigation not found in the OSINT store.\n"
            )
        target = str(inv.get("target") or "unknown")
        kind = str(inv.get("kind") or "unknown")
        date = str(inv.get("started_at") or inv.get("created_at") or "unknown")
        confidence = str(
            inv.get("overall_confidence") or inv.get("confidence") or "low"
        )
        sections = inv.get("sections")
        if not isinstance(sections, dict):
            sections = {}
        ok_count = sum(
            1
            for value in sections.values()
            if isinstance(value, dict) and value.get("ok")
        )
        lines: list[str] = [
            "# ULTRON OSINT Report",
            "",
            f"**Target:** {_escape_md(target)}  ",
            f"**Kind:** {_escape_md(kind)}  ",
            f"**Date:** {_escape_md(date)}  ",
            f"**Overall confidence:** {_escape_md(confidence)}",
            "",
            "## Executive Summary",
            "",
            (
                f"Public-source investigation of {_brief(target, 120)} "
                f"({_escape_md(kind)}) completed with {ok_count} of "
                f"{len(sections)} top-level section(s) reporting success; "
                f"overall confidence is {confidence}."
            ),
            "",
            "## Findings",
            "",
        ]
        if not sections:
            lines.append("No sections were recorded for this investigation.")
            lines.append("")
        for name, data in sections.items():
            # Company investigations also flatten subsections to the
            # top level; render those once, not nested + flat.
            if str(name) == "company" and len(sections) > 1:
                continue
            self._render_section(lines, str(name), data, level=3)
        sources = self._collect_sources(inv, sections)
        lines.extend(["## Sources", ""])
        if sources:
            lines.append("| Label | URL | Confidence |")
            lines.append("|---|---|---|")
            for src in sources:
                lines.append(
                    f"| {_escape_md(src.get('label', ''))} "
                    f"| {_escape_md(src.get('url', ''))} "
                    f"| {_escape_md(src.get('confidence', 'low'))} |"
                )
        else:
            lines.append("No source URLs were recorded.")
        lines.extend(
            [
                "",
                "## Limitations",
                "",
                "Public sources only. Findings are based on publicly "
                "available data at the time of collection and may be "
                "incomplete or change over time. No intrusive testing, "
                "private-data collection, or surveillance of private "
                "individuals was performed.",
                "",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _collect_sources(
        inv: dict[str, Any], sections: dict[str, Any]
    ) -> list[dict[str, Any]]:
        raw = inv.get("sources")
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        def add(label: Any, url: Any, conf: Any) -> None:
            url_text = str(url or "").strip()
            if not url_text:
                return
            key = (str(label or ""), url_text)
            if key in seen:
                return
            seen.add(key)
            out.append(
                {
                    "label": str(label or "source"),
                    "url": url_text,
                    "confidence": str(conf or "low"),
                }
            )

        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    add(
                        item.get("label") or item.get("source") or "source",
                        item.get("url") or item.get("source_url") or "",
                        item.get("confidence") or "low",
                    )
                elif isinstance(item, str):
                    add("source", item, "low")

        def walk(name: str, data: Any, depth: int = 0) -> None:
            if depth > 3 or not isinstance(data, dict):
                return
            for url in data.get("source_urls") or []:
                add(name, url, data.get("confidence") or "low")
            nested = data.get("sections")
            if isinstance(nested, dict):
                for sub_name, sub_data in nested.items():
                    walk(str(sub_name), sub_data, depth + 1)

        for sec_name, sec_data in sections.items():
            walk(str(sec_name), sec_data)
        return out

    def _render_section(
        self,
        lines: list[str],
        name: str,
        data: Any,
        level: int = 3,
    ) -> None:
        heading = "#" * level
        title = name.replace("_", " ").title()
        lines.append(f"{heading} {title}")
        lines.append("")
        if not isinstance(data, dict):
            lines.append(_brief(data))
            lines.append("")
            return
        status = "ok" if data.get("ok") else "failed"
        lines.append(f"- Status: {status}")
        if data.get("source"):
            lines.append(f"- Source: {_brief(data.get('source'), 120)}")
        if data.get("confidence"):
            lines.append(f"- Confidence: {_escape_md(data['confidence'])}")
        if data.get("error"):
            lines.append(f"- Error: {_brief(data.get('error'))}")
        skip = {
            "ok",
            "source",
            "confidence",
            "source_urls",
            "error",
            "kind",
            "sections",
        }
        for key, value in data.items():
            if key in skip or value in (None, "", [], {}):
                continue
            lines.extend(self._render_field(str(key), value))
        nested = data.get("sections")
        if isinstance(nested, dict) and nested:
            for sub_name, sub_data in nested.items():
                self._render_section(lines, str(sub_name), sub_data, level=level + 1)
        lines.append("")

    def _render_field(self, key: str, value: Any, depth: int = 0) -> list[str]:
        label = key.replace("_", " ").title()
        prefix = "  " * depth + "- "
        if isinstance(value, dict):
            parts = [
                f"{str(k).replace('_', ' ')}: {_brief(v, 120)}"
                for k, v in list(value.items())[:5]
                if v not in (None, "", [], {})
            ]
            if parts:
                return [f"{prefix}{label}: " + "; ".join(parts)]
            return []
        if isinstance(value, list):
            if not value:
                return []
            if all(not isinstance(item, (dict, list)) for item in value):
                joined = ", ".join(_brief(item, 80) for item in value[:12])
                suffix = "…" if len(value) > 12 else ""
                return [f"{prefix}{label}: {joined}{suffix}"]
            out = [f"{prefix}{label}:"]
            for item in value[:6]:
                if isinstance(item, dict):
                    parts = [
                        f"{str(k).replace('_', ' ')}: {_brief(v, 100)}"
                        for k, v in list(item.items())[:4]
                        if v not in (None, "", [], {})
                    ]
                    if parts:
                        out.append(f"  {prefix}{'; '.join(parts)}")
                elif isinstance(item, list):
                    out.append(
                        f"  {prefix}{', '.join(_brief(x, 80) for x in item[:6])}"
                    )
                else:
                    out.append(f"  {prefix}{_brief(item, 160)}")
            if len(value) > 6:
                out.append(f"  {prefix}… and {len(value) - 6} more")
            return out
        return [f"{prefix}{label}: {_brief(value)}"]


__all__ = ["InvestigationStore"]
