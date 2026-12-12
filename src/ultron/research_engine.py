"""ULTRON deep-research engine.

Decomposes a query into subqueries, gathers web sources, extracts
sentences as candidate claims, assigns citations/support by
cross-source corroboration, flags *potential* contradictions with a
deterministic heuristic, and renders a cited markdown report.

Claims are only ever cited to sources in the result's ``sources``
list; reference numbers are assigned by first appearance in claim
order. The engine never invents citations.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

try:
    from ultron.core.paths import get_config_dir
except Exception:  # pragma: no cover - stripped installs
    get_config_dir = None  # type: ignore[assignment]

try:
    from ultron.security.ssrf import check_ssrf, is_private_ip
except Exception:  # pragma: no cover - stripped installs
    check_ssrf = None  # type: ignore[assignment]
    is_private_ip = None  # type: ignore[assignment]

_MAX_BODY = 512 * 1024
_STOPWORDS = {
    "about",
    "after",
    "also",
    "been",
    "before",
    "could",
    "from",
    "have",
    "should",
    "that",
    "their",
    "there",
    "these",
    "this",
    "those",
    "under",
    "were",
    "which",
    "while",
    "will",
    "with",
    "would",
}
# Note: "before"/"after" stay in _STOPWORDS for shared-key-term
# counting (they are not evidence of agreement), but antonym checks
# scan raw claim text, so they still work as contradiction signals.
_ANTONYM_PAIRS = (
    ("increas", "decreas"),
    ("rise", "fall"),
    ("rising", "falling"),
    ("growth", "decline"),
    ("expand", "contract"),
    ("before", "after"),
    ("more", "less"),
    ("positive", "negative"),
    ("support", "oppose"),
    ("improv", "worsen"),
    ("gain", "lost"),
    ("higher", "lower"),
    ("benefit", "harm"),
    ("success", "fail"),
)


@dataclass
class SourceDoc:
    """A gathered source document."""

    title: str
    url: str
    snippet: str
    text: str = ""
    kind: str = "web"


class _TextExtractor(HTMLParser):
    """Stdlib HTML text extraction, skipping script/style content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in ("script", "style", "noscript"):
            self._skip_depth = max(0, self._skip_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data.strip():
            self._parts.append(data)

    def get_text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self._parts)).strip()


def _default_search(query: str, limit: int = 5, kind: str = "web") -> list[SourceDoc]:
    """Guarded DuckDuckGo text search (ddgs); errors return []."""
    try:
        from ddgs import DDGS
    except Exception:
        return []
    try:
        if kind == "news":
            raw = DDGS().news(query, max_results=limit)
        else:
            raw = DDGS().text(query, max_results=limit)
    except Exception:
        return []
    docs: list[SourceDoc] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("href") or item.get("link") or ""
        if not url:
            continue
        docs.append(
            SourceDoc(
                title=str(item.get("title") or "Untitled"),
                url=str(url),
                snippet=str(
                    item.get("body") or item.get("excerpt") or item.get("snippet") or ""
                ),
                kind=kind,
            )
        )
    return docs


def _is_private_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if is_private_ip is not None:
        try:
            return bool(is_private_ip(host))
        except Exception:
            pass
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def _default_fetch(url: str) -> str:
    """Fetch ``url`` -> extracted text; any failure returns ``""``."""
    try:
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https"):
            return ""
        hostname = (parsed.hostname or "").lower()
        if not hostname or _is_private_host(hostname):
            return ""
        if check_ssrf is not None:
            try:
                if check_ssrf(url):
                    return ""
            except Exception:
                return ""
        import httpx

        with httpx.Client(
            follow_redirects=True,
            timeout=8.0,
            headers={"user-agent": ("Mozilla/5.0 (compatible; ULTRON Research)")},
        ) as client:
            resp = client.get(url)
        if resp.status_code >= 400:
            return ""
        text = resp.text or ""
        if isinstance(text, bytes):
            text = text.decode("utf-8", "ignore")
        text = text[:_MAX_BODY]
        if "<" not in text[:2000]:
            return re.sub(r"\s+", " ", text).strip()[:50000]
        parser = _TextExtractor()
        try:
            parser.feed(text)
        except Exception:
            return ""
        return parser.get_text()[:50000]
    except Exception:
        return ""


def _normalised_url_key(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "").rstrip("/") or "/"
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query or "", keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    query = urlencode(sorted(kept))
    return f"{host}{path}?{query}" if query else f"{host}{path}"


def _domain_of(url: str) -> str:
    host = (urlparse(str(url or "")).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _sentences(text: str) -> list[str]:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?])\s+", cleaned)
    return [p.strip() for p in parts if p.strip()]


def _key_terms(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z\-]*", str(text or "").lower())
    return {w.strip("-") for w in words if len(w.strip("-")) > 4} - _STOPWORDS


def _numbers(text: str) -> set[str]:
    found = set(re.findall(r"\b(?:19|20)\d{2}\b", text))
    found.update(n.replace(",", "") for n in re.findall(r"\b\d[\d,]*(?:\.\d+)?", text))
    return {n for n in found if n}


def _contains_term(lower_text: str, term: str) -> bool:
    return re.search(rf"\b{re.escape(term)}", lower_text) is not None


@dataclass
class _Doc:
    title: str
    url: str
    snippet: str = ""
    text: str = ""
    kind: str = "web"
    terms: set[str] = field(default_factory=set)


class DeepResearchEngine:
    """Deep research: search, extract claims, cite, flag conflicts."""

    def __init__(
        self,
        search_fn: Any = None,
        fetch_fn: Any = None,
        vault_search_fn: Any = None,
    ) -> None:
        self.search_fn = search_fn if search_fn is not None else _default_search
        self.fetch_fn = fetch_fn if fetch_fn is not None else _default_fetch
        self.vault_search_fn = vault_search_fn

    # -- decomposition -------------------------------------------------

    @staticmethod
    def _decompose(query: str, subqueries: list[str] | None) -> list[str]:
        if subqueries:
            seen: set[str] = set()
            out: list[str] = []
            for item in subqueries:
                text = str(item or "").strip()
                key = text.lower()
                if text and key not in seen:
                    seen.add(key)
                    out.append(text)
            return out[:4]
        heuristic = [
            query,
            f"{query} overview",
            f"{query} latest developments",
            f"{query} criticism limitations",
        ]
        seen = set()
        deduped: list[str] = []
        for item in heuristic:
            key = item.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(item)
        return deduped[:4]

    # -- gathering ------------------------------------------------------

    @staticmethod
    def _coerce_list(raw: Any) -> list[Any]:
        if raw is None:
            return []
        if isinstance(raw, dict):
            for key in ("results", "items", "documents", "sources", "web"):
                if isinstance(raw.get(key), list):
                    return list(raw[key])
            return []
        if isinstance(raw, (list, tuple)):
            return list(raw)
        return [raw]

    @staticmethod
    def _normalise_doc(item: Any) -> _Doc | None:
        if isinstance(item, SourceDoc):
            return _Doc(
                title=str(item.title or "Untitled"),
                url=str(item.url or ""),
                snippet=str(item.snippet or ""),
                text=str(item.text or ""),
                kind=str(item.kind or "web"),
            )
        if isinstance(item, dict):
            url = item.get("url") or item.get("link") or item.get("href") or ""
            if not url:
                return None
            text_value = str(item.get("text") or "")
            snippet = str(
                item.get("snippet")
                or item.get("body")
                or item.get("excerpt")
                or item.get("description")
                or ""
            )
            if not snippet and text_value:
                snippet = text_value[:300]
            return _Doc(
                title=str(item.get("title") or item.get("name") or "Untitled"),
                url=str(url),
                snippet=snippet,
                text=text_value,
                kind=str(item.get("kind") or "web"),
            )
        if hasattr(item, "url"):
            return _Doc(
                title=str(getattr(item, "title", "") or "Untitled"),
                url=str(getattr(item, "url", "") or ""),
                snippet=str(getattr(item, "snippet", "") or ""),
                text=str(getattr(item, "text", "") or ""),
                kind=str(getattr(item, "kind", "web") or "web"),
            )
        if isinstance(item, str) and item.startswith(("http://", "https://")):
            return _Doc(title=item, url=item)
        return None

    @staticmethod
    def _call_search_fn(fn: Any, query: str, limit: int) -> Any:
        try:
            return fn(query, limit, kind="web")
        except TypeError:
            pass
        try:
            return fn(query, limit)
        except TypeError:
            return fn(query)

    def _fetch_text(self, url: str) -> str:
        try:
            fetched = self.fetch_fn(url)
        except TypeError:
            try:
                fetched = self.fetch_fn(url, 8.0)  # type: ignore[call-arg]
            except Exception:
                return ""
        except Exception:
            return ""
        if fetched is None:
            return ""
        if isinstance(fetched, dict):
            return str(
                fetched.get("text")
                or fetched.get("content")
                or fetched.get("markdown")
                or ""
            )
        if hasattr(fetched, "text"):
            return str(getattr(fetched, "text") or "")
        return str(fetched)

    # -- claims ----------------------------------------------------------

    @staticmethod
    def _score_sentence(sentence: str, query_terms: set[str]) -> float:
        score = min(len(sentence), 200) / 200.0 * 0.4
        if re.search(r"\d", sentence):
            score += 0.2
        if re.search(r"\b(?:19|20)\d{2}\b", sentence):
            score += 0.15
        named = {
            w
            for w in re.findall(r"\b[A-Z][a-zA-Z]+\b", sentence)
            if w.lower() not in ("the", "a", "an")
        }
        score += 0.1 * min(len(named), 3) / 3.0
        terms = _key_terms(sentence)
        if query_terms and terms:
            overlap = len(terms & query_terms) / len(terms)
            score += 0.25 * min(overlap, 1.0)
        return score

    def run(
        self,
        query: str,
        *,
        max_sources: int = 8,
        subqueries: list[str] | None = None,
    ) -> dict[str, Any]:
        q = str(query or "").strip()
        generated_at = datetime.now(timezone.utc).isoformat()
        subs = self._decompose(q, subqueries) if q else []
        cap = max(0, int(max_sources)) if max_sources is not None else 8
        docs: list[_Doc] = []
        by_key: dict[str, _Doc] = {}

        def ingest(raw: Any) -> None:
            for item in self._coerce_list(raw):
                doc = self._normalise_doc(item)
                if doc is None or not doc.url:
                    continue
                key = _normalised_url_key(doc.url)
                existing = by_key.get(key)
                if existing is None:
                    by_key[key] = doc
                    docs.append(doc)
                else:
                    if not existing.snippet and doc.snippet:
                        existing.snippet = doc.snippet
                    if len(doc.text) > len(existing.text):
                        existing.text = doc.text
                    if existing.title == "Untitled" and doc.title:
                        existing.title = doc.title

        for sub in subs:
            try:
                ingest(self._call_search_fn(self.search_fn, sub, cap or 1))
            except Exception:
                continue
        if not docs and self.vault_search_fn is not None and q:
            try:
                ingest(self._call_search_fn(self.vault_search_fn, q, cap or 1))
            except Exception:
                pass
        docs = docs[:cap] if cap else []
        for doc in docs:
            if not doc.text.strip():
                doc.text = self._fetch_text(doc.url)
            if not doc.snippet and doc.text:
                doc.snippet = doc.text[:300]
            doc.terms = _key_terms(f"{doc.text} {doc.snippet}")

        query_terms = _key_terms(q)
        candidates: dict[str, dict[str, Any]] = {}
        order = 0
        for idx, doc in enumerate(docs):
            seen_texts: list[str] = []
            for chunk in (doc.text, doc.snippet):
                if chunk and chunk not in seen_texts:
                    seen_texts.append(chunk)
            for chunk in seen_texts:
                for sentence in _sentences(chunk):
                    text = sentence.strip()
                    if len(text) < 40:
                        continue
                    key = re.sub(r"\s+", " ", text.lower())
                    score = self._score_sentence(text, query_terms)
                    if key in candidates:
                        candidates[key]["origins"].add(idx)
                        candidates[key]["score"] = max(candidates[key]["score"], score)
                    else:
                        candidates[key] = {
                            "text": text,
                            "origins": {idx},
                            "score": score,
                            "order": order,
                        }
                        order += 1
        ranked = sorted(
            candidates.values(),
            key=lambda c: (-c["score"], c["order"], c["text"]),
        )[:12]

        prelim_claims: list[dict[str, Any]] = []
        for cand in ranked:
            refs = set(cand["origins"])
            claim_terms = _key_terms(cand["text"])
            if len(claim_terms) >= 3:
                for idx, doc in enumerate(docs):
                    if idx in refs or not claim_terms:
                        continue
                    shared = claim_terms & doc.terms
                    if len(shared) / len(claim_terms) >= 0.7 and len(shared) >= 3:
                        refs.add(idx)
            prelim_claims.append({"text": cand["text"], "prelim_refs": sorted(refs)})

        # Renumber refs by first appearance in claims order.
        ref_map: dict[int, int] = {}

        def assign(prelim_idx: int) -> int:
            if prelim_idx not in ref_map:
                ref_map[prelim_idx] = len(ref_map) + 1
            return ref_map[prelim_idx]

        for claim in prelim_claims:
            for prelim_idx in claim["prelim_refs"]:
                assign(prelim_idx)
        for idx in range(len(docs)):
            assign(idx)

        claims: list[dict[str, Any]] = []
        for claim in prelim_claims:
            new_refs = sorted({ref_map[i] for i in claim["prelim_refs"]})
            domains = {
                _domain_of(docs[i].url)
                for i in claim["prelim_refs"]
                if _domain_of(docs[i].url)
            }
            if len(domains) >= 2:
                support, confidence = "supported", "medium-high"
            elif claim["prelim_refs"]:
                support, confidence = "single-source", "low"
            else:
                support, confidence = "unverified", "low"
            claims.append(
                {
                    "text": claim["text"],
                    "refs": new_refs,
                    "support": support,
                    "confidence": confidence,
                }
            )

        contradictions = self._contradictions(claims)

        final_docs = sorted(enumerate(docs), key=lambda pair: ref_map[pair[0]])
        sources: list[dict[str, Any]] = []
        for idx, doc in final_docs:
            conf = (
                "medium"
                if doc.kind.lower() in ("news", "academic", "official", "documentation")
                else "low"
            )
            sources.append(
                {
                    "ref": ref_map[idx],
                    "title": doc.title,
                    "url": doc.url,
                    "kind": doc.kind,
                    "snippet": doc.snippet,
                    "confidence": conf,
                }
            )

        report = self._build_report(q, generated_at, claims, contradictions, sources)
        return {
            "query": q,
            "generated_at": generated_at,
            "subqueries": subs,
            "sources": sources,
            "claims": claims,
            "contradictions": contradictions,
            "report_markdown": report,
        }

    @staticmethod
    def _contradictions(
        claims: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(len(claims)):
            for j in range(i + 1, len(claims)):
                a_text = str(claims[i].get("text") or "")
                b_text = str(claims[j].get("text") or "")
                shared = _key_terms(a_text) & _key_terms(b_text)
                if len(shared) < 2:
                    continue
                a_low, b_low = a_text.lower(), b_text.lower()
                antonym: tuple[str, str] | None = None
                for first, second in _ANTONYM_PAIRS:
                    if (
                        _contains_term(a_low, first) and _contains_term(b_low, second)
                    ) or (
                        _contains_term(a_low, second) and _contains_term(b_low, first)
                    ):
                        antonym = (first, second)
                        break
                nums_a, nums_b = _numbers(a_text), _numbers(b_text)
                numbers_differ = bool(nums_a and nums_b and nums_a != nums_b)
                if antonym is None and not numbers_differ:
                    continue
                shared_text = ", ".join(sorted(shared)[:6])
                if antonym is not None:
                    explanation = (
                        f"Potential contradiction: claims share key "
                        f"terms ({shared_text}) but use opposing terms "
                        f"'{antonym[0]}' / '{antonym[1]}'."
                    )
                else:
                    explanation = (
                        f"Potential contradiction: claims share key "
                        f"terms ({shared_text}) but assert different "
                        f"numbers/years ({', '.join(sorted(nums_a))} "
                        f"vs {', '.join(sorted(nums_b))})."
                    )
                refs = sorted(
                    set(claims[i].get("refs") or []) | set(claims[j].get("refs") or [])
                )
                out.append(
                    {
                        "claim_a": a_text,
                        "claim_b": b_text,
                        "refs": refs,
                        "explanation": explanation,
                    }
                )
        return out

    @staticmethod
    def _cite(refs: list[int]) -> str:
        return "".join(f"[{r}]" for r in refs)

    def _build_report(
        self,
        query: str,
        generated_at: str,
        claims: list[dict[str, Any]],
        contradictions: list[dict[str, Any]],
        sources: list[dict[str, Any]],
    ) -> str:
        lines: list[str] = [
            "# ULTRON Deep Research Report",
            "",
            f"**Query:** {query}",
            "",
            f"**Generated:** {generated_at}",
            "",
            "## Executive Summary",
            "",
        ]
        supported = [c for c in claims if c.get("support") == "supported"]
        summary_claims = (supported or claims)[:3]
        if summary_claims:
            for claim in summary_claims:
                cite = self._cite(list(claim.get("refs") or []))
                lines.append(f"- {claim['text']} {cite}".rstrip())
        else:
            lines.append(
                "No verifiable claims were extracted from the gathered sources."
            )
        lines.extend(["", "## Findings", ""])
        if claims:
            for idx, claim in enumerate(claims, start=1):
                cite = self._cite(list(claim.get("refs") or []))
                lines.append(
                    f"{idx}. {claim['text']} {cite} "
                    f"({claim.get('support', 'unverified')}, "
                    f"confidence: {claim.get('confidence', 'low')})"
                )
        else:
            lines.append("No claims could be extracted from the sources.")
        lines.extend(["", "## Contradictions", ""])
        if contradictions:
            for item in contradictions:
                refs = item.get("refs") or []
                cite = self._cite(list(refs))
                lines.append(
                    f"- Potential contradiction {cite}: "
                    f'"{item.get("claim_a", "")}" vs '
                    f'"{item.get("claim_b", "")}" — '
                    f"{item.get('explanation', '')}"
                )
        else:
            lines.append("None detected by heuristic checks.")
        lines.extend(["", "## Sources", ""])
        if sources:
            for src in sources:
                lines.append(
                    f"{src['ref']}. [{src['title'] or src['url']}]"
                    f"({src['url']}) ({src.get('kind', 'web')})"
                )
        else:
            lines.append("No sources were gathered.")
        lines.extend(
            [
                "",
                "## Confidence and Method",
                "",
                "Claims are extracted sentences from gathered public "
                "sources. A claim is 'supported' when at least two "
                "distinct domains corroborate it, 'single-source' when "
                "only one source does, and 'unverified' when no source "
                "could be matched. Contradictions are potential, "
                "heuristic flags only (shared key terms with opposing "
                "terms or different numbers/years) and require human "
                "review. Citations refer only to the sources listed "
                "above.",
                "",
            ]
        )
        return "\n".join(lines)

    # -- persistence ------------------------------------------------------

    def save_report(
        self,
        result: dict[str, Any],
        *,
        output_dir: Any = None,
        vault: Any = None,
    ) -> str:
        query = str((result or {}).get("query") or "")
        markdown = str((result or {}).get("report_markdown") or "")
        slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")
        slug = slug[:60].strip("-") or "research"
        if output_dir:
            out_dir = Path(output_dir)
        elif get_config_dir is not None:
            try:
                out_dir = get_config_dir() / "research"
            except Exception:
                out_dir = Path.home() / ".openjarvis" / "research"
        else:
            out_dir = Path.home() / ".openjarvis" / "research"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{slug}.md"
        path.write_text(markdown, encoding="utf-8")
        if vault is not None and hasattr(vault, "add_document"):
            title = (
                f"ULTRON Deep Research: {query}"
                if query
                else ("ULTRON Deep Research Report")
            )
            try:
                vault.add_document(
                    title=title,
                    text=markdown,
                    project="research",
                    doc_type="research",
                )
            except TypeError:
                try:
                    vault.add_document(title, markdown, "research", "research")
                except Exception:
                    try:
                        vault.add_document(title, markdown)
                    except Exception:
                        pass
            except Exception:
                pass
        return str(path)


def save_report(
    result: dict[str, Any],
    *,
    output_dir: Any = None,
    vault: Any = None,
) -> str:
    """Module-level convenience wrapper for ``DeepResearchEngine``.

    Writes the report markdown to ``<slug>.md`` (see the engine
    method for the full contract) and returns the path as a string.
    """
    return DeepResearchEngine().save_report(result, output_dir=output_dir, vault=vault)


__all__ = ["DeepResearchEngine", "SourceDoc", "save_report"]
