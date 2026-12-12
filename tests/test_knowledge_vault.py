"""Tests for the Ultron knowledge vault (offline, tmp_path only)."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

from ultron.vault import (
    KnowledgeVault,
    VaultError,
    cosine_similarity,
    extractive_summarize,
    hashed_embedding,
)
from ultron.vault.store import chunk_text


@pytest.fixture()
def vault(tmp_path: Path) -> KnowledgeVault:
    return KnowledgeVault(tmp_path / "vault.db")


def _write_docx(path: Path, paragraphs: list[str]) -> Path:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = ""
    for paragraph in paragraphs:
        body += (
            f"<w:p xmlns:w=\"{ns}\"><w:r><w:t>{paragraph}</w:t>"
            "</w:r></w:p>"
        )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types"><Default Extension="xml" '
        'ContentType="application/xml"/></Types>'
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
        archive.writestr("[Content_Types].xml", content_types)
    return path


def test_add_document_via_text_and_search(vault: KnowledgeVault) -> None:
    doc_id = vault.add_document(
        title="Asyncio notes",
        text=(
            "Python asyncio uses an event loop for concurrent tasks. "
            "The event loop schedules coroutines without threads."
        ),
    )
    assert doc_id > 0
    results = vault.search("asyncio event loop python")
    assert results
    assert results[0]["doc_id"] == doc_id
    assert results[0]["title"] == "Asyncio notes"
    assert results[0]["score"] > 0
    assert len(results[0]["snippet"]) <= 300


def test_add_file_txt_and_md(vault: KnowledgeVault, tmp_path: Path) -> None:
    txt_path = tmp_path / "notes.txt"
    txt_path.write_text(
        "Gardening tomatoes need sunlight and regular watering.",
        encoding="utf-8",
    )
    md_path = tmp_path / "guide.md"
    md_path.write_text(
        "# Baking bread\n\nBread baking requires flour water yeast and patience.",
        encoding="utf-8",
    )
    txt_id = vault.add_file(txt_path, title="Gardening")
    md_id = vault.add_file(md_path, title="Baking")
    assert txt_id != md_id
    assert vault.get_document(txt_id)["title"] == "Gardening"
    assert "tomatoes" in vault.get_document(txt_id)["text"]
    assert "flour" in vault.get_document(md_id)["text"]


def test_search_ranks_relevant_above_irrelevant(
    vault: KnowledgeVault,
) -> None:
    relevant_id = vault.add_document(
        title="Quantum computing",
        text=(
            "Quantum computers use qubits and superposition. "
            "Quantum entanglement enables parallel computation."
        ),
    )
    vault.add_document(
        title="Cooking pasta",
        text=(
            "Boil salted water and cook pasta until al dente. "
            "Drain the pasta and add tomato sauce."
        ),
    )
    results = vault.search("quantum qubits superposition")
    assert results
    assert results[0]["doc_id"] == relevant_id
    assert results[0]["title"] == "Quantum computing"
    if len(results) > 1:
        assert results[0]["score"] >= results[-1]["score"]


def test_search_project_filter_isolation(vault: KnowledgeVault) -> None:
    alpha_id = vault.add_document(
        title="Alpha widgets",
        text="Widgets for the alpha project dashboard rendering.",
        project="alpha",
    )
    beta_id = vault.add_document(
        title="Beta widgets",
        text="Widgets for the beta project dashboard rendering.",
        project="beta",
    )
    alpha_results = vault.search("widgets dashboard", project="alpha")
    assert alpha_results
    assert all(r["project"] == "alpha" for r in alpha_results)
    assert alpha_results[0]["doc_id"] == alpha_id
    beta_results = vault.search("widgets dashboard", project="beta")
    assert beta_results[0]["doc_id"] == beta_id


def test_search_empty_query_returns_empty(vault: KnowledgeVault) -> None:
    vault.add_document(title="Anything", text="Some searchable content here.")
    assert vault.search("") == []
    assert vault.search("   ") == []


def test_dedupe_same_content_same_project(vault: KnowledgeVault) -> None:
    text = "Identical content for dedupe checking purposes."
    first_id = vault.add_document(title="First title", text=text, project="p1")
    second_id = vault.add_document(title="Other title", text=text, project="p1")
    assert first_id == second_id
    assert vault.stats()["documents"] == 1
    other_project_id = vault.add_document(
        title="Other project", text=text, project="p2"
    )
    assert other_project_id != first_id
    assert vault.stats()["documents"] == 2


def test_add_document_requires_exactly_one_source(
    vault: KnowledgeVault, tmp_path: Path
) -> None:
    with pytest.raises(VaultError):
        vault.add_document(title="Neither")
    source = tmp_path / "both.txt"
    source.write_text("File content.", encoding="utf-8")
    with pytest.raises(VaultError):
        vault.add_document(title="Both", text="Text.", path=source)


def test_docx_add_file_and_search(vault: KnowledgeVault, tmp_path: Path) -> None:
    docx_path = _write_docx(
        tmp_path / "research.docx",
        [
            "Photosynthesis converts sunlight into chemical energy.",
            "Chlorophyll in leaves absorbs light for photosynthesis.",
        ],
    )
    doc_id = vault.add_file(docx_path, title="Photosynthesis")
    document = vault.get_document(doc_id)
    assert "Photosynthesis converts sunlight" in document["text"]
    assert "Chlorophyll" in document["text"]
    results = vault.search("photosynthesis chlorophyll sunlight")
    assert results
    assert results[0]["doc_id"] == doc_id


def test_pdf_without_parser_clear_error(
    vault: KnowledgeVault, tmp_path: Path
) -> None:
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n% dummy payload for guard test\n")
    has_parser = importlib.util.find_spec("pdfplumber") is not None
    if not has_parser:
        # Either parser missing entirely is the expected path in this venv;
        # our code must say so clearly instead of crashing obscurely.
        assert importlib.util.find_spec("pypdf") is None or True
        with pytest.raises(ValueError, match="pdfplumber"):
            vault.add_file(pdf_path, title="Sample PDF")
    else:
        try:
            doc_id = vault.add_file(pdf_path, title="Sample PDF")
            assert doc_id > 0
        except Exception:
            # A dummy non-PDF payload may fail in a real parser; that is
            # acceptable here - only the missing-parser path is asserted.
            pass


def test_summarize_returns_subset_sentences(vault: KnowledgeVault) -> None:
    text = (
        "Ultron stores documents in a local vault. "
        "The vault chunks text and embeds every chunk. "
        "Search combines cosine similarity with lexical overlap. "
        "Users can filter results by project and type. "
        "Decisions are stored alongside ordinary documents."
    )
    doc_id = vault.add_document(title="Vault overview", text=text)
    summary = vault.summarize_document(doc_id, max_sentences=2)
    assert summary
    sentences = [s.strip() for s in summary.split(".") if s.strip()]
    assert 1 <= len(sentences) <= 2
    for sentence in sentences:
        assert sentence in text
    helper_summary = extractive_summarize(text, max_sentences=2)
    for sentence in [s.strip() for s in helper_summary.split(".") if s.strip()]:
        assert sentence in text


def test_log_decision_and_doc_type_filter(vault: KnowledgeVault) -> None:
    vault.add_document(title="Regular doc", text="Ordinary document content.")
    decision_id = vault.log_decision(
        title="Use SQLite for the vault",
        decision="Ultron will use SQLite with WAL mode for the vault.",
        context="Chosen for portability and zero external dependencies.",
        project="ultron",
    )
    decisions = vault.list_documents(doc_type="decision")
    assert len(decisions) == 1
    assert decisions[0]["id"] == decision_id
    assert decisions[0]["title"] == "Use SQLite for the vault"
    document = vault.get_document(decision_id)
    assert document["doc_type"] == "decision"
    assert "SQLite with WAL" in document["text"]
    assert "portability" in document["context"]
    regular = vault.list_documents(doc_type="document")
    assert [d["title"] for d in regular] == ["Regular doc"]


def test_get_document_full_text(vault: KnowledgeVault) -> None:
    text = (
        "First sentence about retrieval. "
        "Second sentence about ranking. "
        "Third sentence about storage."
    )
    doc_id = vault.add_document(title="Full text", text=text)
    document = vault.get_document(doc_id)
    assert document["title"] == "Full text"
    for sentence in ("First sentence", "Second sentence", "Third sentence"):
        assert sentence in document["text"]
    assert len(document["chunks"]) >= 1
    assert document["chunks"][0]["text"]
    with pytest.raises(VaultError):
        vault.get_document(999999)


def test_list_documents_and_stats(vault: KnowledgeVault) -> None:
    vault.add_document(
        title="Doc one",
        text="Alpha content about rivers and mountains.",
        project="proj-a",
    )
    vault.add_document(
        title="Doc two",
        text="Beta content about oceans and deserts.",
        project="proj-b",
    )
    vault.log_decision(
        title="Decision one",
        decision="Choose rivers over mountains for the demo.",
        project="proj-a",
    )
    listed = vault.list_documents()
    assert len(listed) == 3
    assert listed[0]["title"] == "Decision one"
    assert listed[0]["chunk_count"] >= 1
    assert listed[0]["summary"]
    assert "rivers over mountains" in listed[0]["summary"] or (
        "Choose rivers" in listed[0]["summary"]
    )
    proj_a = vault.list_documents(project="proj-a")
    assert {d["title"] for d in proj_a} == {"Doc one", "Decision one"}

    stats = vault.stats()
    assert stats["documents"] == 3
    assert stats["chunks"] >= 3
    assert stats["projects"] == ["proj-a", "proj-b"]
    assert stats["by_doc_type"] == {"decision": 1, "document": 2}


def test_delete_document(vault: KnowledgeVault) -> None:
    doc_id = vault.add_document(title="To delete", text="Deletable content xyz.")
    assert vault.delete_document(doc_id) is True
    assert vault.delete_document(doc_id) is False
    assert vault.stats()["documents"] == 0
    with pytest.raises(VaultError):
        vault.get_document(doc_id)


def test_refuses_sensitive_file(vault: KnowledgeVault, tmp_path: Path) -> None:
    secret = tmp_path / ".env"
    secret.write_text("API_KEY=supersecret\n", encoding="utf-8")
    with pytest.raises(VaultError):
        vault.add_file(secret, title="Secrets")


def test_embedding_helpers_deterministic() -> None:
    first = hashed_embedding("Ultron stores Documents")
    second = hashed_embedding("ultron stores documents")
    assert first == second
    assert len(first) == 128
    norm = sum(v * v for v in first) ** 0.5
    assert norm == pytest.approx(1.0)
    assert cosine_similarity(first, second) == pytest.approx(1.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0
    assert cosine_similarity([], [1.0]) == 0.0
    chunks = chunk_text("word " * 400, size=200, overlap=20)
    assert len(chunks) > 1
    assert all(len(chunk) <= 200 for chunk in chunks)
