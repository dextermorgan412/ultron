"""DeepResearchEngine tests — fake search/fetch/vault only."""

from __future__ import annotations

from ultron.research_engine import DeepResearchEngine, SourceDoc

SUPPORTED = (
    "The quantum telemetry market is expected to grow steadily "
    "through 2030 according to industry analysts worldwide."
)
UNIQUE = (
    "Quantum telemetry devices use low power sensors that extend "
    "battery life in remote monitoring deployments across regions."
)


class FakeVault:
    def __init__(self):
        self.calls = []

    def add_document(self, title=None, text=None, project=None,
                     doc_type=None):
        self.calls.append(
            {
                "title": title,
                "text": text,
                "project": project,
                "doc_type": doc_type,
            }
        )


def _docs_search(query, limit, kind="web"):
    return [
        SourceDoc(
            title="Alpha Report",
            url="https://example.com/a",
            snippet=SUPPORTED,
        ),
        SourceDoc(
            title="Beta Analysis",
            url="https://other.example.org/b",
            snippet=SUPPORTED,
        ),
        SourceDoc(
            title="Gamma Notes",
            url="https://third.example.net/c",
            snippet=UNIQUE,
        ),
    ][:limit]


def _per_url_fetch(url):
    mapping = {
        "https://example.com/a": SUPPORTED,
        "https://other.example.org/b": SUPPORTED,
        "https://third.example.net/c": UNIQUE,
    }
    return mapping.get(url, "")


def test_run_citations_and_support_levels():
    engine = DeepResearchEngine(
        search_fn=_docs_search, fetch_fn=_per_url_fetch
    )
    result = engine.run(
        "quantum telemetry", subqueries=["quantum telemetry"]
    )
    assert result["query"] == "quantum telemetry"
    assert result["subqueries"] == ["quantum telemetry"]
    assert result["generated_at"]
    assert len(result["sources"]) == 3
    refs = sorted(s["ref"] for s in result["sources"])
    assert refs == [1, 2, 3]
    urls = {s["url"] for s in result["sources"]}
    assert urls == {
        "https://example.com/a",
        "https://other.example.org/b",
        "https://third.example.net/c",
    }

    source_refs = {s["ref"] for s in result["sources"]}
    for claim in result["claims"]:
        assert set(claim["refs"]) <= source_refs
        assert claim["support"] in (
            "supported", "single-source", "unverified"
        )

    by_text = {c["text"]: c for c in result["claims"]}
    supported_claim = next(
        c for c in result["claims"] if SUPPORTED[:40] in c["text"]
    )
    assert supported_claim["support"] == "supported"
    assert supported_claim["confidence"] == "medium-high"
    assert len(supported_claim["refs"]) >= 2

    unique_claim = next(
        c for c in result["claims"] if UNIQUE[:40] in c["text"]
    )
    assert unique_claim["support"] == "single-source"
    assert len(unique_claim["refs"]) == 1
    assert by_text[unique_claim["text"]] is unique_claim

    report = result["report_markdown"]
    assert report.startswith("# ULTRON Deep Research Report")
    assert "[1]" in report
    assert "https://example.com/a" in report
    assert "## Sources" in report
    assert "## Contradictions" in report


def test_contradiction_flagged_with_antonyms():
    up = (
        "The quantum telemetry market will increase sharply over "
        "the next decade according to analysts in the sector."
    )
    down = (
        "The quantum telemetry market will decrease sharply over "
        "the next decade according to analysts in the sector."
    )

    def search_fn(query, limit, kind="web"):
        return [
            {"title": "Bullish", "url": "https://up.example/a",
             "snippet": up},
            {"title": "Bearish", "url": "https://down.example/b",
             "snippet": down},
        ]

    def fetch_fn(url):
        return up if "up.example" in url else down

    engine = DeepResearchEngine(search_fn=search_fn, fetch_fn=fetch_fn)
    result = engine.run(
        "quantum telemetry market", subqueries=["quantum telemetry market"]
    )
    assert result["contradictions"], result["claims"]
    contra = result["contradictions"][0]
    assert "increase" in contra["claim_a"].lower() or (
        "increase" in contra["claim_b"].lower()
    )
    assert "Potential contradiction" in contra["explanation"]
    assert contra["refs"]
    source_refs = {s["ref"] for s in result["sources"]}
    assert set(contra["refs"]) <= source_refs
    assert "Potential contradiction" in result["report_markdown"]


def test_default_decomposition_and_dedupe():
    seen_queries = []

    def search_fn(query, limit, kind="web"):
        seen_queries.append(query)
        return [
            SourceDoc(
                title="Only",
                url="https://example.com/only/",
                snippet=SUPPORTED,
            ),
            SourceDoc(
                title="Only dup",
                url="http://www.example.com/only#frag",
                snippet=SUPPORTED,
            ),
        ]

    engine = DeepResearchEngine(
        search_fn=search_fn, fetch_fn=lambda url: SUPPORTED
    )
    result = engine.run("quantum telemetry")
    assert result["subqueries"] == [
        "quantum telemetry",
        "quantum telemetry overview",
        "quantum telemetry latest developments",
        "quantum telemetry criticism limitations",
    ]
    assert seen_queries == result["subqueries"]
    assert len(result["sources"]) == 1


def test_no_sources_is_empty_and_honest():
    engine = DeepResearchEngine(
        search_fn=lambda q, limit, kind="web": [],
        fetch_fn=lambda url: (_ for _ in ()).throw(
            AssertionError("fetch must not be called")
        ),
    )
    result = engine.run("nothing known", subqueries=["nothing known"])
    assert result["sources"] == []
    assert result["claims"] == []
    assert result["contradictions"] == []
    assert "None detected by heuristic checks." in result[
        "report_markdown"
    ]
    assert "No verifiable claims" in result["report_markdown"]


def test_save_report_writes_file_and_calls_vault(tmp_path):
    engine = DeepResearchEngine(
        search_fn=_docs_search, fetch_fn=_per_url_fetch
    )
    result = engine.run(
        "Quantum Telemetry!", subqueries=["quantum telemetry"]
    )
    vault = FakeVault()
    out_dir = tmp_path / "research-out"
    path = engine.save_report(result, output_dir=out_dir, vault=vault)
    assert isinstance(path, str)
    assert path.endswith("quantum-telemetry.md")
    written = (out_dir / "quantum-telemetry.md").read_text(
        encoding="utf-8"
    )
    assert written == result["report_markdown"]
    assert "# ULTRON Deep Research Report" in written
    assert len(vault.calls) == 1
    assert vault.calls[0]["project"] == "research"
    assert vault.calls[0]["doc_type"] == "research"
    assert "Quantum Telemetry!" in vault.calls[0]["title"]
    assert vault.calls[0]["text"] == result["report_markdown"]


def test_search_fn_without_kind_kwarg_and_dict_results():
    def search_fn(query, limit=3):
        return [
            {
                "title": "Dict Source",
                "href": "https://dict.example/x",
                "body": SUPPORTED,
            }
        ]

    engine = DeepResearchEngine(
        search_fn=search_fn, fetch_fn=lambda url: SUPPORTED
    )
    result = engine.run("quantum", subqueries=["quantum"])
    assert result["sources"][0]["url"] == "https://dict.example/x"
    assert result["claims"]
