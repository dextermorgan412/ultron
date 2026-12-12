"""Tests for Ultron's unified memory (offline, tmp_path only)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from ultron.memory.unified import UnifiedMemory


@pytest.fixture()
def memory(tmp_path: Path) -> UnifiedMemory:
    return UnifiedMemory(tmp_path / "memory.db")


def test_remember_and_recall_ranking(memory: UnifiedMemory) -> None:
    python_id = memory.remember(
        "The user writes Python asyncio services for work."
    )
    memory.remember("The user loves spicy pasta with basil and tomatoes.")
    results = memory.recall("python asyncio programming")
    assert results
    assert results[0]["id"] == python_id
    assert "Python asyncio" in results[0]["text"]
    assert results[0]["score"] >= results[-1]["score"]


def test_remember_empty_raises(memory: UnifiedMemory) -> None:
    with pytest.raises(ValueError):
        memory.remember("")
    with pytest.raises(ValueError):
        memory.remember("   ")


def test_remember_dedupe(memory: UnifiedMemory) -> None:
    first_id = memory.remember("Prefers concise answers.", scope="user")
    second_id = memory.remember("  Prefers concise answers.  ", scope="user")
    assert first_id == second_id
    assert memory.stats()["total"] == 1
    # Same text under a different scope is a different memory.
    other_scope_id = memory.remember(
        "Prefers concise answers.", scope="project:ultron"
    )
    assert other_scope_id != first_id
    assert memory.stats()["total"] == 2


def test_scope_and_project_filters(memory: UnifiedMemory) -> None:
    memory.remember(
        "Works on the Ultron weather dashboard project.",
        scope="user",
        project="weather",
    )
    memory.remember(
        "Works on the Ultron weather dashboard project.",
        scope="user",
        project="other",
    )
    memory.remember(
        "Note stored under a different scope about dashboards.",
        scope="team",
        project="weather",
    )
    weather = memory.recall("weather dashboard", project="weather")
    assert weather
    assert all(r["project"] == "weather" for r in weather)
    assert any("Works on the Ultron weather" in r["text"] for r in weather)

    user_weather = memory.recall(
        "weather dashboard", scope="user", project="weather"
    )
    assert len(user_weather) == 1

    listed = memory.list_memories(scope="team")
    assert len(listed) == 1
    assert listed[0]["scope"] == "team"


def test_forget_by_id_and_text(memory: UnifiedMemory) -> None:
    first_id = memory.remember("Memory one about chess openings.")
    second_id = memory.remember("Memory two about marathons.")
    assert memory.forget(first_id) is True
    assert memory.forget(first_id) is False
    remaining = memory.list_memories()
    assert [m["id"] for m in remaining] == [second_id]
    assert memory.forget(text="Memory two about marathons.") is True
    assert memory.stats()["total"] == 0
    with pytest.raises(ValueError):
        memory.forget()


def test_recall_empty_query_most_recent(memory: UnifiedMemory) -> None:
    memory.remember("Older memory about gardening.")
    newer_id = memory.remember("Newer memory about astronomy.")
    results = memory.recall("")
    assert results[0]["id"] == newer_id
    assert len(results) == 2


def test_list_memories_recent_first(memory: UnifiedMemory) -> None:
    memory.remember("First stored memory.")
    memory.remember("Second stored memory.")
    listed = memory.list_memories(limit=1)
    assert len(listed) == 1
    assert listed[0]["text"] == "Second stored memory."


def test_summarize_conversation_extracts_preferences(
    memory: UnifiedMemory,
) -> None:
    messages = [
        {"role": "user", "content": "Hello Ultron, good morning."},
        {"role": "assistant", "content": "Good morning! How can I help?"},
        {
            "role": "user",
            "content": "I prefer dark mode and concise answers.",
        },
        {
            "role": "user",
            "content": "I am building a weather dashboard for farmers.",
        },
        {"role": "user", "content": "Please remember that I live in Pune."},
        "The dashboard should refresh hourly and cache results.",
    ]
    result = memory.summarize_conversation(messages)
    assert "I prefer dark mode and concise answers." in result["facts"]
    assert any("weather dashboard" in fact for fact in result["facts"])
    assert result["facts_added"]
    assert all(isinstance(fid, int) for fid in result["facts_added"])

    original_text = " ".join(
        m["content"] if isinstance(m, dict) else m for m in messages
    )
    summary_sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+", result["summary"])
        if s.strip()
    ]
    assert summary_sentences
    assert len(summary_sentences) <= 5
    for sentence in summary_sentences:
        assert sentence in original_text

    # Facts were saved as summary_fact memories.
    saved = memory.recall("dark mode concise", kind="summary_fact")
    assert saved
    assert any("dark mode" in r["text"] for r in saved)


def test_summarize_conversation_save_false(memory: UnifiedMemory) -> None:
    messages = ["I prefer morning meetings over afternoon ones."]
    result = memory.summarize_conversation(messages, save=False)
    assert result["facts"] == ["I prefer morning meetings over afternoon ones."]
    assert result["facts_added"] == []
    assert memory.stats()["total"] == 0
    assert "I prefer morning meetings" in result["summary"]


def test_summarize_conversation_empty(memory: UnifiedMemory) -> None:
    result = memory.summarize_conversation([])
    assert result == {"summary": "", "facts_added": [], "facts": []}


def test_stats_groups(memory: UnifiedMemory) -> None:
    memory.remember("Fact alpha in user scope.", scope="user", project="pa")
    memory.remember(
        "Fact beta in user scope.", scope="user", project="pb", kind="preference"
    )
    memory.remember(
        "Fact gamma in team scope.", scope="team", project="pa", kind="note"
    )
    stats = memory.stats()
    assert stats["total"] == 3
    assert stats["by_scope"] == {"team": 1, "user": 2}
    assert stats["by_project"] == {"pa": 2, "pb": 1}
    assert stats["by_kind"] == {"fact": 1, "note": 1, "preference": 1}
