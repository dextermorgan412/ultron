"""OSINT service tests — fake transports only, no live network."""

from __future__ import annotations

import socket

from ultron.osint import InvestigationStore, OsintService
from ultron.osint.service import confidence_for_source


class FakeResponse:
    def __init__(
        self,
        json_data=None,
        text="",
        status_code=200,
        headers=None,
        url=None,
    ):
        self._json = json_data
        self.text = text
        self.status_code = status_code
        self.headers = headers or {}
        if url is not None:
            self.url = url

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class FakeTransport:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(
        self,
        method,
        url,
        headers=None,
        params=None,
        json_body=None,
    ):
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": headers or {},
                "params": params or {},
                "json_body": json_body,
            }
        )
        result = self.handler(method, url, headers, params, json_body)
        if result is None:
            return FakeResponse(
                json_data={"message": "not found"}, status_code=404
            )
        return result


def _no_ssrf(monkeypatch):
    monkeypatch.setattr(
        "ultron.osint.service.check_ssrf", lambda url: None
    )


def test_confidence_mapping():
    assert confidence_for_source("cloudflare-doh") == "high"
    assert confidence_for_source("rdap") == "high"
    assert confidence_for_source("nvd") == "high"
    assert confidence_for_source("cisa-kev") == "high"
    assert confidence_for_source("crt.sh") == "medium"
    assert confidence_for_source("github") == "medium"
    assert confidence_for_source("website") == "low"
    assert confidence_for_source("unknown") == "low"


def test_dns_parse(monkeypatch):
    _no_ssrf(monkeypatch)

    def reverse(ip):
        return (f"host-{ip}", [], [ip])

    monkeypatch.setattr(socket, "gethostbyaddr", reverse)
    answers = {
        "A": [{"name": "example.com", "type": 1, "TTL": 300,
               "data": "93.184.216.34"}],
        "AAAA": [{"name": "example.com", "type": 28, "TTL": 300,
                  "data": "2606:2800:220:1:248:1893:25c8:1946"}],
        "MX": [{"name": "example.com", "type": 15, "TTL": 300,
                "data": "10 mail.example.com."}],
        "NS": [{"name": "example.com", "type": 2, "TTL": 300,
                "data": "ns1.example.net."}],
        "TXT": [{"name": "example.com", "type": 16, "TTL": 300,
                 "data": '"v=spf1 -all"'}],
        "CNAME": [],
    }

    def handler(method, url, headers, params, json_body):
        if "cloudflare-dns.com" in url:
            return FakeResponse(
                json_data={"Answer": answers.get(params.get("type"), [])}
            )
        return None

    svc = OsintService(transport=FakeTransport(handler))
    result = svc.dns_lookup("example.com")
    assert result["ok"] is True
    assert result["records"]["A"] == ["93.184.216.34"]
    assert "93.184.216.34" in result["addresses"]
    assert result["records"]["MX"] == ["10 mail.example.com."]
    assert result["confidence"] == "high"
    assert result["source"] == "cloudflare-doh"
    assert result["reverse"]["93.184.216.34"] == "host-93.184.216.34"
    assert any(
        "cloudflare-dns.com" in u for u in result["source_urls"]
    )


def test_domain_validation_rejects_localhost_and_ips():
    transport = FakeTransport(lambda *a: None)
    svc = OsintService(transport=transport)
    for bad in ("localhost", "127.0.0.1", "not a domain", ""):
        result = svc.dns_lookup(bad)
        assert result["ok"] is False
        assert result["kind"] == "validation"
        assert result["source"] == "cloudflare-doh"
    assert transport.calls == []


def test_rdap_parse():
    payload = {
        "ldhName": "EXAMPLE.COM",
        "handle": "2336799_DOMAIN_COM-VRSN",
        "status": ["client transfer prohibited"],
        "secureDNS": {"zoneSigned": True},
        "events": [
            {"eventAction": "registration",
             "eventDate": "1995-08-14T04:00:00Z"},
            {"eventAction": "expiration",
             "eventDate": "2026-08-13T04:00:00Z"},
        ],
        "entities": [
            {
                "roles": ["registrar"],
                "handle": "REG-1",
                "vcardArray": [
                    "vcard",
                    [["version", {}, "text", "4.0"],
                     ["fn", {}, "text", "Example Registrar Inc."]],
                ],
            }
        ],
        "nameservers": [
            {"ldhName": "NS1.EXAMPLE.NET"},
            {"ldhName": "ns2.example.net"},
        ],
    }

    def handler(method, url, headers, params, json_body):
        if url.startswith("https://rdap.org/domain/"):
            return FakeResponse(json_data=payload)
        return None

    svc = OsintService(transport=FakeTransport(handler))
    result = svc.rdap("example.com")
    assert result["ok"] is True
    assert result["registrar"] == "Example Registrar Inc."
    assert result["registration"] == "1995-08-14T04:00:00Z"
    assert result["expiration"] == "2026-08-13T04:00:00Z"
    assert result["nameservers"] == [
        "ns1.example.net", "ns2.example.net"
    ]
    assert result["status"] == ["client transfer prohibited"]
    assert result["secure_dns"]["zoneSigned"] is True
    assert result["confidence"] == "high"
    assert result["source_urls"] == ["https://rdap.org/domain/example.com"]


def test_certificates_dedupe_and_parse():
    rows = [
        {
            "common_name": "example.com",
            "name_value": "example.com\nwww.example.com",
            "issuer_name": "Let's Encrypt R3",
            "not_before": "2025-01-01T00:00:00",
            "not_after": "2026-01-01T00:00:00",
            "serial_number": "01",
        },
        {
            "common_name": "example.com",
            "name_value": "example.com\nwww.example.com",
            "issuer_name": "Let's Encrypt R3",
            "not_before": "2025-01-01T00:00:00",
            "not_after": "2026-01-01T00:00:00",
            "serial_number": "01",
        },
        {
            "common_name": "api.example.com",
            "name_value": "api.example.com",
            "issuer_name": "DigiCert Inc",
            "not_before": "2025-06-01T00:00:00",
            "not_after": "2027-06-01T00:00:00",
            "serial_number": "02",
        },
    ]

    def handler(method, url, headers, params, json_body):
        if "crt.sh" in url:
            assert params.get("q") == "%.example.com"
            return FakeResponse(json_data=rows)
        return None

    svc = OsintService(transport=FakeTransport(handler))
    result = svc.certificates("example.com")
    assert result["ok"] is True
    assert result["count"] == 2
    assert result["names"] == [
        "api.example.com", "example.com", "www.example.com"
    ]
    assert result["issuers"] == ["DigiCert Inc", "Let's Encrypt R3"]
    assert result["not_before"] == "2025-01-01T00:00:00"
    assert result["not_after"] == "2027-06-01T00:00:00"
    assert result["confidence"] == "medium"


def test_website_tech_and_security_headers(monkeypatch):
    _no_ssrf(monkeypatch)
    html = """<html><head><title> Example  Site </title>
    <meta name="generator" content="WordPress 6.5">
    </head><body>
    <img src="/wp-content/uploads/x.png">
    <script id="__NEXT_DATA__" type="application/json">{}</script>
    <div data-reactroot=""></div>
    </body></html>"""

    def handler(method, url, headers, params, json_body):
        if url.startswith("https://example.com"):
            return FakeResponse(
                text=html,
                headers={
                    "Server": "nginx/1.25",
                    "X-Powered-By": "PHP/8.2",
                    "Strict-Transport-Security": "max-age=63072000",
                    "cf-ray": "abc123",
                },
                url="https://example.com/",
            )
        return None

    svc = OsintService(transport=FakeTransport(handler))
    result = svc.website("https://example.com")
    assert result["ok"] is True
    assert result["title"] == "Example Site"
    assert result["meta_generator"] == "WordPress 6.5"
    assert result["server"] == "nginx/1.25"
    assert result["powered_by"] == "PHP/8.2"
    tech = {t["name"] for t in result["technologies"]}
    assert {"WordPress", "Next.js", "React", "nginx", "PHP",
            "Cloudflare"} <= tech
    assert "CSP" in result["missing_security_headers"]
    assert "X-Frame-Options" in result["missing_security_headers"]
    assert "Referrer-Policy" in result["missing_security_headers"]
    assert "HSTS" not in result["missing_security_headers"]
    assert result["fetched_via"] == "direct"
    assert result["confidence"] == "low"


def test_website_ssrf_refusals_never_call_transport():
    transport = FakeTransport(lambda *a: FakeResponse(text="hi"))
    svc = OsintService(transport=transport)
    for target in (
        "http://localhost:8080/admin",
        "https://127.0.0.1/secret",
        "http://[::1]/",
        "ftp://example.com/file",
        "http://192.168.1.10/",
        "http://169.254.169.254/latest/meta-data/",
    ):
        result = svc.website(target)
        assert result["ok"] is False, target
        assert result["kind"] in ("ssrf", "validation"), target
    assert transport.calls == []


def test_website_firecrawl_first_then_fallback(monkeypatch):
    _no_ssrf(monkeypatch)

    def handler(method, url, headers, params, json_body):
        if "api.firecrawl.dev" in url:
            assert method == "POST"
            assert headers["authorization"] == "Bearer fc-key"
            return FakeResponse(
                json_data={
                    "success": True,
                    "data": {
                        "markdown": "# Hi wp-content",
                        "metadata": {"title": "Via Firecrawl"},
                        "headers": {"Server": "Apache"},
                    },
                }
            )
        return FakeResponse(text="<title>Direct</title>", headers={})

    svc = OsintService(
        transport=FakeTransport(handler), firecrawl_api_key="fc-key"
    )
    result = svc.website("https://example.com")
    assert result["ok"] is True
    assert result["fetched_via"] == "firecrawl"
    assert result["source"] == "firecrawl"
    assert result["title"] == "Via Firecrawl"
    tech = {t["name"] for t in result["technologies"]}
    assert "WordPress" in tech
    assert "Apache" in tech


def test_github_entity_and_repo_parse():
    user = {
        "login": "octocat", "id": 1, "name": "The Octocat",
        "company": "@github", "blog": "https://github.blog",
        "html_url": "https://github.com/octocat",
        "avatar_url": "https://avatars.example/1",
        "public_repos": 8, "followers": 100, "following": 9,
        "public_gists": 2, "created_at": "2011-01-25T18:44:36Z",
        "type": "User",
    }
    repos = [{
        "name": "hello", "full_name": "octocat/hello",
        "html_url": "https://github.com/octocat/hello",
        "description": "demo", "stargazers_count": 42,
        "forks_count": 7, "language": "Python",
        "updated_at": "2025-01-01T00:00:00Z",
    }]
    repo_payload = {
        "name": "hello", "full_name": "octocat/hello",
        "owner": {"login": "octocat",
                  "html_url": "https://github.com/octocat",
                  "type": "User"},
        "description": "demo repo",
        "html_url": "https://github.com/octocat/hello",
        "homepage": "https://example.com/hello",
        "language": "Python", "stargazers_count": 42,
        "forks_count": 7, "watchers_count": 42,
        "open_issues_count": 3,
        "license": {"name": "MIT License", "spdx_id": "MIT"},
        "topics": ["demo"], "created_at": "2020-01-01T00:00:00Z",
        "default_branch": "main", "fork": False, "archived": False,
    }
    rate = {"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "59",
            "X-RateLimit-Reset": "1893456000"}

    def handler(method, url, headers, params, json_body):
        if url.endswith("/users/octocat"):
            return FakeResponse(json_data=user, headers=rate)
        if url.endswith("/users/octocat/repos"):
            return FakeResponse(json_data=repos, headers=rate)
        if url.endswith("/repos/octocat/hello"):
            return FakeResponse(json_data=repo_payload, headers=rate)
        return None

    transport = FakeTransport(handler)
    svc = OsintService(transport=transport)
    entity = svc.github_entity("octocat")
    assert entity["ok"] is True
    assert entity["login"] == "octocat"
    assert entity["followers"] == 100
    assert entity["counts"]["public_repos"] == 8
    assert entity["repos"][0]["full_name"] == "octocat/hello"
    assert entity["repos"][0]["stars"] == 42
    assert entity["rate_limit"]["remaining"] == 59
    assert entity["confidence"] == "medium"
    assert all(
        "authorization" not in c["headers"] for c in transport.calls
    )

    repo = svc.github_repo("octocat/hello")
    assert repo["ok"] is True
    assert repo["full_name"] == "octocat/hello"
    assert repo["owner"]["login"] == "octocat"
    assert repo["license"]["spdx_id"] == "MIT"
    assert repo["stars"] == 42
    assert repo["topics"] == ["demo"]

    authed = OsintService(
        transport=transport, github_token="gh-token"
    )
    authed.github_entity("octocat")
    assert transport.calls[-1]["headers"]["authorization"] == (
        "Bearer gh-token"
    )


def _kev_payload():
    return {
        "vulnerabilities": [
            {
                "cveID": "CVE-2021-44228", "vendorProject": "Apache",
                "product": "Log4j2", "dateAdded": "2021-12-10",
                "dueDate": "2021-12-24",
                "knownRansomwareCampaignUse": "Known",
                "shortDescription": "Log4Shell RCE",
                "vulnerabilityName": "Apache Log4j2 RCE",
            },
            {
                "cveID": "CVE-2023-4966", "vendorProject": "Citrix",
                "product": "NetScaler", "dateAdded": "2023-10-18",
                "dueDate": "2023-11-08",
                "knownRansomwareCampaignUse": "Unknown",
                "shortDescription": "Citrix bleed",
            },
            {
                "cveID": "CVE-2021-45046", "vendorProject": "Apache",
                "product": "Log4j2", "dateAdded": "2021-12-13",
                "dueDate": "2021-12-28",
                "knownRansomwareCampaignUse": "Unknown",
                "shortDescription": "Log4j2 refusal of service",
            },
        ]
    }


def test_kev_filter_and_cache(tmp_path):
    transport = FakeTransport(
        lambda m, u, h, p, j: FakeResponse(json_data=_kev_payload())
        if "cisa.gov" in u
        else None
    )
    svc = OsintService(transport=transport, cache_dir=tmp_path)
    result = svc.cisa_kev(vendor="apache", product="log4")
    assert result["ok"] is True
    assert result["count"] == 2
    assert result["total_filtered"] == 2
    first = result["vulnerabilities"][0]
    assert first["cve_id"] == "CVE-2021-44228"
    assert first["vendor"] == "Apache"
    assert first["date_added"] == "2021-12-10"
    assert first["known_ransomware"] == "Known"
    assert first["url"].endswith("CVE-2021-44228")
    assert result["confidence"] == "high"
    assert (tmp_path / "kev.json").is_file()

    calls_after_first = len(transport.calls)
    cached = svc.cisa_kev(cve_id="cve-2023")  # case-insensitive, cached
    assert cached["count"] == 1
    assert cached["from_cache"] is True
    assert len(transport.calls) == calls_after_first


def test_cve_parse_and_keyword_params():
    refs = [
        {"url": f"https://example.com/ref-{i}", "source": "cna"}
        for i in range(7)
    ]
    payload = {
        "vulnerabilities": [{
            "cve": {
                "id": "CVE-2021-44228",
                "descriptions": [
                    {"lang": "en", "value": "Log4Shell allows RCE."},
                    {"lang": "es", "value": "fracaso"},
                ],
                "metrics": {
                    "cvssMetricV31": [{
                        "cvssData": {
                            "baseScore": 10.0, "baseSeverity": "CRITICAL",
                            "vectorString": "CVSS:3.1/AV:N",
                        }
                    }]
                },
                "published": "2021-12-10T10:15:00.000",
                "lastModified": "2024-01-02T00:00:00.000",
                "references": refs,
            }
        }]
    }

    def handler(method, url, headers, params, json_body):
        if "nvd.nist.gov" in url:
            return FakeResponse(json_data=payload)
        return None

    transport = FakeTransport(handler)
    svc = OsintService(transport=transport, nvd_api_key="nvd-key")
    result = svc.cve("CVE-2021-44228")
    assert result["ok"] is True
    assert result["id"] == "CVE-2021-44228"
    assert result["cve"]["id"] == "CVE-2021-44228"
    assert result["cvss"]["score"] == 10.0
    assert result["cvss"]["severity"] == "CRITICAL"
    assert result["description"] == "Log4Shell allows RCE."
    assert len(result["references"]) == 5
    assert result["references"][0] == "https://example.com/ref-0"
    assert transport.calls[0]["params"] == {"cveId": "CVE-2021-44228"}
    assert transport.calls[0]["headers"]["apiKey"] == "nvd-key"

    svc.cve("log4shell")
    assert transport.calls[-1]["params"] == {
        "keywordSearch": "log4shell"
    }


def test_news_via_injected_search_fn():
    def search_fn(query, limit, kind="web"):
        assert kind == "news"
        return [
            {"title": "Big Story", "url": "https://news.example/1",
             "source": "Example News", "date": "2026-01-01",
             "body": "Something happened."},
            {"title": "Second", "href": "https://news.example/2",
             "excerpt": "Another thing."},
        ][:limit]

    svc = OsintService(search_fn=search_fn)
    result = svc.news("example", limit=2)
    assert result["ok"] is True
    assert result["count"] == 2
    assert result["items"][0]["title"] == "Big Story"
    assert result["items"][0]["snippet"] == "Something happened."
    assert result["items"][1]["url"] == "https://news.example/2"


def test_remote_failure_returns_error_dict():
    def boom(*args):
        raise RuntimeError("connection exploded")

    svc = OsintService(transport=boom)
    for method in (svc.rdap, svc.certificates, svc.github_entity):
        arg = "octocat" if method.__name__ == "github_entity" else (
            "example.com"
        )
        result = method(arg)
        assert result["ok"] is False
        assert result["error"]
        assert result["source"]


def _domain_investigation_transport():
    def handler(method, url, headers, params, json_body):
        if "cloudflare-dns.com" in url:
            rtype = (params or {}).get("type", "A")
            data = "93.184.216.34" if rtype == "A" else f"{rtype}-value"
            return FakeResponse(json_data={
                "Answer": [{"name": "example.com", "TTL": 300,
                            "data": data}]
            })
        if "rdap.org" in url:
            return FakeResponse(json_data={
                "ldhName": "example.com", "handle": "H1",
                "status": ["active"],
                "events": [{"eventAction": "registration",
                            "eventDate": "1995-08-14T04:00:00Z"}],
                "entities": [], "nameservers": [],
                "secureDNS": {},
            })
        if "crt.sh" in url:
            return FakeResponse(json_data=[{
                "common_name": "example.com",
                "name_value": "example.com\nwww.example.com",
                "issuer_name": "Let's Encrypt",
                "not_before": "2025-01-01T00:00:00",
                "not_after": "2026-01-01T00:00:00",
            }])
        if url.startswith("https://example.com"):
            return FakeResponse(
                text="<title>Example</title> wp-content",
                headers={"Server": "nginx"},
                url="https://example.com/",
            )
        return None

    return FakeTransport(handler)


def test_investigate_domain_saves_and_reports(
    tmp_path, monkeypatch
):
    _no_ssrf(monkeypatch)
    monkeypatch.setattr(
        socket,
        "gethostbyaddr",
        lambda ip: (_ for _ in ()).throw(OSError("no reverse")),
    )
    store = InvestigationStore(tmp_path / "osint.db")
    svc = OsintService(
        transport=_domain_investigation_transport(), store=store
    )
    inv = svc.investigate("example.com")
    assert inv["kind"] == "domain"
    assert inv["target"] == "example.com"
    assert set(inv["sections"]) == {
        "dns", "rdap", "certificates", "website"
    }
    assert all(s["ok"] for s in inv["sections"].values()), inv["sections"]
    assert isinstance(inv["id"], int)
    assert inv["overall_confidence"] == "high"
    urls = {s["url"] for s in inv["sources"]}
    assert any("cloudflare-dns.com" in u for u in urls)
    assert "https://rdap.org/domain/example.com" in urls

    listed = store.list()
    assert listed[0]["id"] == inv["id"]
    assert listed[0]["kind"] == "domain"
    fetched = store.get(inv["id"])
    assert fetched["target"] == "example.com"

    report = store.report_markdown(inv["id"])
    assert "# ULTRON OSINT Report" in report
    assert "https://rdap.org/domain/example.com" in report
    assert "cloudflare-dns.com" in report
    assert "crt.sh" in report
    assert "Public sources only" in report
    assert "## Sources" in report


def test_investigate_github_and_cve_dispatch(monkeypatch):
    _no_ssrf(monkeypatch)

    def handler(method, url, headers, params, json_body):
        if "/repos/octocat/hello" in url:
            return FakeResponse(json_data={
                "name": "hello", "full_name": "octocat/hello",
                "owner": {"login": "octocat"}, "html_url": "https://x",
                "stargazers_count": 1, "forks_count": 0,
            })
        if "nvd.nist.gov" in url:
            return FakeResponse(json_data={"vulnerabilities": []})
        if "cisa.gov" in url:
            return FakeResponse(json_data=_kev_payload())
        return None

    svc = OsintService(
        transport=FakeTransport(handler), cache_dir=None
    )
    gh = svc.investigate("https://github.com/octocat/hello")
    assert gh["kind"] == "github_repo"
    assert gh["sections"]["github"]["ok"] is True

    bare = svc.investigate("octocat/hello")
    assert bare["kind"] == "github_repo"
    assert bare["sections"]["github"]["full_name"] == "octocat/hello"

    cve_inv = svc.investigate("CVE-2021-44228")
    assert cve_inv["kind"] == "cve"
    assert "cve" in cve_inv["sections"]
    assert "kev" in cve_inv["sections"]


def test_company_research_best_effort_sections(monkeypatch, tmp_path):
    _no_ssrf(monkeypatch)

    def handler(method, url, headers, params, json_body):
        if "api.github.com/search/users" in url:
            return FakeResponse(json_data={
                "total_count": 1,
                "items": [{"login": "acme",
                           "html_url": "https://github.com/acme",
                           "type": "Organization", "score": 12.5}],
            })
        return None

    def search_fn(query, limit, kind="web"):
        return [{"title": "Acme news",
                 "url": "https://news.example/acme",
                 "snippet": "Acme grows."}]

    svc = OsintService(
        transport=FakeTransport(handler),
        search_fn=search_fn,
        cache_dir=tmp_path,
    )
    result = svc.company_research("Acme", domain="acme.example.com")
    assert "news" in result["sections"]
    assert result["sections"]["news"]["ok"] is True
    assert result["sections"]["github_search"]["ok"] is True
    assert result["sections"]["github_search"]["users"][0]["login"] == (
        "acme"
    )
    # rdap/dns/website fail against the fake (404) but stay best-effort.
    assert result["sections"]["rdap"]["ok"] is False
    assert result["ok"] is True
