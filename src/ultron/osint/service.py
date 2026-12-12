"""Public-source OSINT service for ULTRON.

Lawful, public-source-only research: DNS (Cloudflare DoH), RDAP,
certificate transparency (crt.sh), website fingerprinting, GitHub
public profiles/repos, CISA KEV, NVD CVE data, and news search.
No doxxing, no private-person surveillance, and no intrusion.

Every public method returns a ``dict`` and never raises for remote
failures; failures look like::

    {"ok": False, "error": ..., "kind": ..., "source": ...}

Confidence mapping (see :func:`confidence_for_source`):

* ``high``   -- official registries/APIs: Cloudflare DoH, RDAP,
  NVD, CISA KEV.
* ``medium`` -- crt.sh (CT-log aggregator) and the GitHub API.
* ``low``    -- website self-claimed content (incl. Firecrawl
  scrapes of a site), and generic search/news results.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

try:
    from ultron.core.paths import get_config_dir
except Exception:  # pragma: no cover - stripped installs
    get_config_dir = None  # type: ignore[assignment]

try:
    from ultron.security.ssrf import check_ssrf, is_private_ip
except Exception:  # pragma: no cover - stripped installs
    check_ssrf = None  # type: ignore[assignment]
    is_private_ip = None  # type: ignore[assignment]

_USER_AGENT = "Mozilla/5.0 (compatible; ULTRON OSINT; public research)"
_MAX_BODY = 512 * 1024
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}\.?$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,63}\.?$",
    re.IGNORECASE,
)
_CVE_RE = re.compile(r"^CVE-\d{4}-\d{4,}$", re.IGNORECASE)
_CVE_SEARCH_RE = re.compile(r"CVE-\d{4}-\d{4,}", re.IGNORECASE)
_GITHUB_USER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_GITHUB_PART_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")
_SECURITY_HEADERS = (
    ("Content-Security-Policy", "CSP"),
    ("Strict-Transport-Security", "HSTS"),
    ("X-Frame-Options", "X-Frame-Options"),
    ("X-Content-Type-Options", "X-Content-Type-Options"),
    ("Referrer-Policy", "Referrer-Policy"),
)
_CONFIDENCE_MAP = {
    "cloudflare-doh": "high",
    "doh": "high",
    "rdap": "high",
    "rdap.org": "high",
    "nvd": "high",
    "cisa-kev": "high",
    "cisa": "high",
    "crt.sh": "medium",
    "github": "medium",
    "website": "low",
    "firecrawl": "low",
    "search": "low",
    "ddgs": "low",
    "hackernews": "low",
    "news": "low",
}


def confidence_for_source(source: str | None) -> str:
    """Map a source label to ``high`` / ``medium`` / ``low``.

    Official registries and authoritative APIs (DoH, RDAP, NVD,
    CISA) are ``high``; crt.sh and GitHub are ``medium``; website
    self-claimed content and search results are ``low``.
    """
    key = str(source or "").strip().lower()
    if key in _CONFIDENCE_MAP:
        return _CONFIDENCE_MAP[key]
    if any(token in key for token in ("cisa", "nvd", "rdap", "doh")):
        return "high"
    if "crt" in key or "github" in key:
        return "medium"
    return "low"


def _validate_domain(value: Any) -> tuple[str | None, str | None]:
    """Return ``(domain, None)`` or ``(None, error)``."""
    text = str(value or "").strip()
    if not text:
        return None, "no domain given"
    host = _extract_host(text) or ""
    host = host.lower().rstrip(".")
    if not host or any(ch.isspace() for ch in host):
        return None, f"invalid domain: {value!r}"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return None, "IP addresses are not valid domain targets"
    if host == "localhost" or host.endswith((".localhost", ".local")):
        return None, "localhost is not a valid domain target"
    if not _DOMAIN_RE.match(host):
        return None, f"invalid domain: {value!r}"
    return host, None


def _extract_host(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if "://" in text:
        host = urlparse(text).hostname
        return host.lower().rstrip(".") if host else None
    host = text.split("/")[0].split("\\")[0]
    host = host.split("@")[-1]
    if host.startswith("[") and "]" in host:
        return host[1 : host.index("]")].lower()
    host = host.split(":")[0]
    return host.lower().rstrip(".") or None


def _looks_like_domain(value: Any) -> bool:
    text = str(value or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    host = _extract_host(text)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    return bool(_DOMAIN_RE.match(host))


def _is_private_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if host in ("localhost", "") or host.endswith(
        (".localhost", ".local", ".internal")
    ):
        return True
    if host in (
        "metadata.google.internal",
        "metadata.google.com",
        "169.254.169.254",
        "100.100.100.200",
    ):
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


def _header_get(headers: Any, name: str) -> str:
    if not isinstance(headers, dict):
        try:
            headers = dict(headers or {})
        except Exception:
            return ""
    wanted = name.lower()
    for key, val in headers.items():
        if str(key).lower() == wanted:
            return str(val or "")
    return ""


def _headers_dict(resp: Any) -> dict[str, Any]:
    raw = getattr(resp, "headers", None) or {}
    try:
        return {str(k): v for k, v in dict(raw).items()}
    except Exception:
        return {}


def _rate_limit(headers: dict[str, Any]) -> dict[str, Any] | None:
    lowered = {str(k).lower(): v for k, v in headers.items()}
    found: dict[str, Any] = {}
    for field, key in (
        ("x-ratelimit-limit", "limit"),
        ("x-ratelimit-remaining", "remaining"),
        ("x-ratelimit-reset", "reset"),
        ("x-ratelimit-resource", "resource"),
    ):
        if field in lowered:
            val = lowered[field]
            try:
                found[key] = int(val)
            except (TypeError, ValueError):
                found[key] = str(val)
    return found or None


def _find_vcard_fn(node: Any) -> str | None:
    if isinstance(node, list):
        if len(node) >= 4 and node[0] == "fn" and isinstance(node[3], str):
            return node[3]
        for item in node:
            found = _find_vcard_fn(item)
            if found:
                return found
    elif isinstance(node, dict):
        for item in node.values():
            found = _find_vcard_fn(item)
            if found:
                return found
    return None


def _meta_generator(body: str) -> str | None:
    for tag in re.findall(r"<meta\b[^>]*>", body, flags=re.I):
        attrs = dict(
            (m.group(1).lower(), m.group(2))
            for m in re.finditer(r"""([\w-]+)\s*=\s*["']([^"']*)["']""", tag)
        )
        if attrs.get("name", "").lower() == "generator" and attrs.get("content"):
            return html.unescape(attrs["content"]).strip()[:200]
    return None


def _page_title(body: str) -> str | None:
    match = re.search(r"<title[^>]*>(.*?)</title>", body[:20000], re.I | re.S)
    if not match:
        return None
    text = re.sub(r"\s+", " ", html.unescape(match.group(1))).strip()
    return text[:200] or None


def _tech_fingerprints(
    body: str, headers_lower: dict[str, str], generator: str | None
) -> list[dict[str, str]]:
    low = body.lower()
    server = headers_lower.get("server", "")
    server_lower = server.lower()
    powered = headers_lower.get("x-powered-by", "")
    gen = (generator or "").lower()
    out: list[dict[str, str]] = []

    def add(name: str, conf: str, evidence: str) -> None:
        if all(item["name"] != name for item in out):
            out.append({"name": name, "confidence": conf, "evidence": evidence})

    if "wp-content" in low or "wp-includes" in low or "wordpress" in gen:
        add("WordPress", "high", "wp-content / wp-includes marker")
    if "__next_data__" in low:
        add("Next.js", "high", "__NEXT_DATA__ marker")
    if any(
        token in low
        for token in ("reactroot", "react-dom", "__react", "react.production")
    ):
        add("React", "medium", "React DOM marker")
    if any(token in low for token in ("__vue__", "data-v-app", "vue-router")):
        add("Vue.js", "medium", "Vue marker")
    if "ng-version" in low or "angular" in low:
        add("Angular", "medium", "Angular marker")
    if "cf-ray" in headers_lower or "cloudflare" in server_lower:
        add("Cloudflare", "high", "cf-ray header / Server: cloudflare")
    elif "cloudflare" in low:
        add("Cloudflare", "medium", "Cloudflare marker in body")
    if "nginx" in server_lower:
        add("nginx", "high", f"Server: {server}")
    if "apache" in server_lower:
        add("Apache", "high", f"Server: {server}")
    if "iis" in server_lower:
        add("Microsoft IIS", "high", f"Server: {server}")
    if "php" in powered.lower():
        add("PHP", "high", f"X-Powered-By: {powered}")
    if "shopify" in low:
        add("Shopify", "medium", "Shopify marker")
    if "jquery" in low:
        add("jQuery", "low", "jQuery marker")
    return out


def _first_present(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if item.get(key) not in (None, ""):
            return item.get(key)
    return None


def _default_transport(timeout: float):
    def transport(
        method: str,
        url: str,
        headers: dict | None = None,
        params: dict | None = None,
        json_body: Any = None,
    ) -> Any:
        import httpx

        with httpx.Client(follow_redirects=True, timeout=timeout) as client:
            return client.request(
                method, url, headers=headers, params=params, json=json_body
            )

    return transport


class OsintService:
    """Public-source OSINT investigations. Methods never raise."""

    def __init__(
        self,
        transport: Any = None,
        timeout: float = 8.0,
        firecrawl_api_key: str | None = None,
        github_token: str | None = None,
        nvd_api_key: str | None = None,
        cache_dir: Any = None,
        search_fn: Any = None,
        store: Any = None,
    ) -> None:
        self._transport_injected = transport is not None
        self.transport = (
            transport if transport is not None else _default_transport(timeout)
        )
        self._transport = self.transport
        self.timeout = timeout
        self.firecrawl_api_key = firecrawl_api_key
        self.github_token = github_token
        self.nvd_api_key = nvd_api_key
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.search_fn = search_fn
        self.store = store
        self._store = store

    confidence_for_source = staticmethod(confidence_for_source)

    # -- plumbing ------------------------------------------------------

    @staticmethod
    def _error(
        source: str,
        kind: str,
        error: Any,
        *,
        source_urls: list[str] | None = None,
        status_code: int | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error": str(error or "request failed"),
            "kind": kind,
            "source": source,
            "confidence": confidence_for_source(source),
            "source_urls": list(source_urls or []),
        }
        if status_code is not None:
            out["status_code"] = status_code
        out.update(extra)
        return out

    def _call(
        self,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        params: dict | None = None,
        json_body: Any = None,
    ) -> tuple[Any, str | None]:
        try:
            return (
                self._transport(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    json_body=json_body,
                ),
                None,
            )
        except TypeError:
            try:
                return (
                    self._transport(method, url, headers, params, json_body),
                    None,
                )
            except TypeError:
                try:
                    return self._transport(method, url), None
                except Exception as exc:  # noqa: BLE001 - guarded below
                    return None, str(exc) or exc.__class__.__name__
            except Exception as exc:
                return None, str(exc) or exc.__class__.__name__
        except Exception as exc:
            return None, str(exc) or exc.__class__.__name__

    @staticmethod
    def _status(resp: Any) -> int:
        try:
            return int(getattr(resp, "status_code", 200) or 200)
        except Exception:
            return 200

    @staticmethod
    def _resp_text(resp: Any) -> str:
        text = getattr(resp, "text", "") or ""
        if isinstance(text, bytes):
            return text.decode("utf-8", "ignore")
        return str(text)

    def _json_from(
        self, resp: Any, source: str, source_urls: list[str]
    ) -> tuple[Any, dict[str, Any] | None]:
        status = self._status(resp)
        if status >= 400:
            return None, self._error(
                source,
                "http",
                f"HTTP {status}",
                source_urls=source_urls,
                status_code=status,
            )
        try:
            return resp.json(), None
        except Exception:
            try:
                return json.loads(self._resp_text(resp)), None
            except Exception as exc:
                return None, self._error(
                    source,
                    "parse",
                    f"invalid JSON response: {exc}",
                    source_urls=source_urls,
                    status_code=status,
                )

    # -- DNS -----------------------------------------------------------

    def dns_lookup(self, domain: Any) -> dict[str, Any]:
        source = "cloudflare-doh"
        valid, err = _validate_domain(domain)
        if valid is None:
            return self._error(source, "validation", err)
        domain = valid
        record_types = ("A", "AAAA", "MX", "NS", "TXT", "CNAME")
        records: dict[str, list[str]] = {}
        details: list[dict[str, Any]] = []
        source_urls: list[str] = []
        errors: list[str] = []
        for rtype in record_types:
            query_url = (
                f"https://cloudflare-dns.com/dns-query?name={domain}&type={rtype}"
            )
            source_urls.append(query_url)
            try:
                resp, call_err = self._call(
                    "GET",
                    query_url,
                    headers={"accept": "application/dns-json"},
                    params={"name": domain, "type": rtype},
                )
                if call_err:
                    errors.append(f"{rtype}: {call_err}")
                    continue
                payload, parse_err = self._json_from(resp, source, [query_url])
                if parse_err is not None:
                    errors.append(f"{rtype}: {parse_err['error']}")
                    continue
                values: list[str] = []
                answers = []
                if isinstance(payload, dict):
                    answers = payload.get("Answer") or payload.get("answers") or []
                elif isinstance(payload, list):
                    answers = payload
                for ans in answers:
                    if not isinstance(ans, dict):
                        continue
                    value = str(ans.get("data") or ans.get("value") or "").strip()
                    if not value:
                        continue
                    values.append(value)
                    details.append(
                        {
                            "name": ans.get("name"),
                            "type": rtype,
                            "ttl": ans.get("TTL"),
                            "value": value,
                        }
                    )
                records[rtype] = values
            except Exception as exc:  # never raise for remote failures
                errors.append(f"{rtype}: {exc}")
        if not any(records.values()):
            return self._error(
                source,
                "remote",
                "; ".join(errors) or "no DNS records returned",
                source_urls=source_urls,
            )
        addresses = list(records.get("A") or []) + list(records.get("AAAA") or [])
        reverse: dict[str, str] = {}
        for ip in addresses[:4]:
            try:
                host = socket.gethostbyaddr(ip)[0]
            except Exception:
                continue
            if host:
                reverse[ip] = str(host)
        return {
            "ok": True,
            "domain": domain,
            "records": records,
            "record_details": details,
            "answers": details,
            "addresses": addresses,
            "reverse": reverse,
            "confidence": "high",
            "source": source,
            "source_urls": source_urls,
            "errors": errors,
        }

    # -- RDAP ----------------------------------------------------------

    def rdap(self, domain: Any) -> dict[str, Any]:
        source = "rdap"
        valid, err = _validate_domain(domain)
        if valid is None:
            return self._error(source, "validation", err)
        domain = valid
        url = f"https://rdap.org/domain/{domain}"
        try:
            resp, call_err = self._call(
                "GET",
                url,
                headers={
                    "accept": "application/rdap+json",
                    "User-Agent": _USER_AGENT,
                },
            )
            if call_err:
                return self._error(source, "remote", call_err, source_urls=[url])
            payload, parse_err = self._json_from(resp, source, [url])
            if parse_err is not None:
                return parse_err
        except Exception as exc:
            return self._error(source, "remote", exc, source_urls=[url])
        if not isinstance(payload, dict):
            return self._error(
                source,
                "parse",
                "RDAP payload is not an object",
                source_urls=[url],
            )
        events: dict[str, Any] = {}
        for event in payload.get("events") or []:
            if isinstance(event, dict) and event.get("eventAction"):
                events[str(event["eventAction"])] = event.get("eventDate")
        registrar: str | None = None
        for entity in payload.get("entities") or []:
            if not isinstance(entity, dict):
                continue
            roles = entity.get("roles") or []
            if "registrar" in roles:
                registrar = _find_vcard_fn(entity.get("vcardArray"))
                if not registrar:
                    registrar = (
                        entity.get("name") or entity.get("fn") or entity.get("handle")
                    )
                break
        nameservers = []
        for ns in payload.get("nameservers") or []:
            if isinstance(ns, dict) and ns.get("ldhName"):
                nameservers.append(str(ns["ldhName"]).lower().rstrip("."))
            elif isinstance(ns, str):
                nameservers.append(ns.lower().rstrip("."))
        return {
            "ok": True,
            "domain": str(payload.get("ldhName") or domain).lower(),
            "handle": payload.get("handle"),
            "country": payload.get("country"),
            "status": payload.get("status") or [],
            "secure_dns": payload.get("secureDNS") or {},
            "secureDNS": payload.get("secureDNS") or {},
            "events": events,
            "registration": events.get("registration"),
            "expiration": events.get("expiration"),
            "registrar": registrar,
            "nameservers": nameservers,
            "confidence": "high",
            "source": source,
            "source_urls": [url],
        }

    # -- Certificates --------------------------------------------------

    def certificates(self, domain: Any) -> dict[str, Any]:
        source = "crt.sh"
        valid, err = _validate_domain(domain)
        if valid is None:
            return self._error(source, "validation", err)
        domain = valid
        url = f"https://crt.sh/?q=%25.{domain}&output=json"
        try:
            resp, call_err = self._call(
                "GET",
                url,
                headers={"accept": "application/json"},
                params={"q": f"%.{domain}", "output": "json"},
            )
            if call_err:
                return self._error(source, "remote", call_err, source_urls=[url])
            payload, parse_err = self._json_from(resp, source, [url])
            if parse_err is not None:
                return parse_err
        except Exception as exc:
            return self._error(source, "remote", exc, source_urls=[url])
        rows = payload if isinstance(payload, list) else []
        names_set: set[str] = set()
        issuers_set: set[str] = set()
        entries: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        not_befores: list[str] = []
        not_afters: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            row_names = []
            name_value = row.get("name_value") or ""
            if not name_value and isinstance(row.get("names"), list):
                name_value = "\n".join(str(n) for n in row["names"])
            for part in str(name_value).splitlines():
                name = part.strip().lower().rstrip(".")
                if name.startswith("*."):
                    name = name[2:]
                if name and "@" not in name:
                    row_names.append(name)
                    names_set.add(name)
            common = str(row.get("common_name") or "").strip().lower()
            if common:
                common = common[2:] if common.startswith("*.") else common
                names_set.add(common)
                if common not in row_names:
                    row_names.append(common)
            issuer = str(row.get("issuer_name") or row.get("issuer") or "").strip()
            if issuer:
                issuers_set.add(issuer)
            not_before = row.get("not_before") or row.get("notBefore")
            not_after = row.get("not_after") or row.get("notAfter")
            if not_before:
                not_befores.append(str(not_before))
            if not_after:
                not_afters.append(str(not_after))
            key = (
                common,
                issuer,
                str(not_before or ""),
                str(not_after or ""),
                tuple(sorted(set(row_names))),
            )
            if key in seen:
                continue
            seen.add(key)
            entries.append(
                {
                    "common_name": row.get("common_name"),
                    "names": sorted(set(row_names)),
                    "issuer": issuer or None,
                    "issuer_name": issuer or None,
                    "not_before": not_before,
                    "not_after": not_after,
                    "serial_number": row.get("serial_number"),
                }
            )
        return {
            "ok": True,
            "domain": domain,
            "count": len(entries),
            "names": sorted(names_set),
            "issuers": sorted(issuers_set),
            "not_before": min(not_befores) if not_befores else None,
            "not_after": max(not_afters) if not_afters else None,
            "earliest_not_before": min(not_befores) if not_befores else None,
            "latest_not_after": max(not_afters) if not_afters else None,
            "not_before_values": sorted(set(not_befores)),
            "not_after_values": sorted(set(not_afters)),
            "certificates": entries,
            "entries": entries,
            "confidence": "medium",
            "source": source,
            "source_urls": [url],
        }

    # -- Website -------------------------------------------------------

    def _ssrf_refusal(self, url: str, hostname: str) -> str | None:
        if _is_private_host(hostname):
            return f"SSRF refusal: private/loopback host {hostname}"
        if check_ssrf is None:
            return None
        try:
            err = check_ssrf(url)
        except Exception:
            return None
        if not err:
            return None
        text = str(err)
        if "could not resolve" in text.lower() and self._transport_injected:
            return None
        return text

    def _via_firecrawl(self, url: str) -> dict[str, Any] | None:
        if not self.firecrawl_api_key:
            return None
        try:
            resp, call_err = self._call(
                "POST",
                "https://api.firecrawl.dev/v2/scrape",
                headers={
                    "accept": "application/json",
                    "content-type": "application/json",
                    "authorization": (f"Bearer {self.firecrawl_api_key}"),
                },
                json_body={"url": url, "formats": ["html", "markdown"]},
            )
            if call_err or resp is None:
                return None
            if self._status(resp) >= 400:
                return None
            payload = resp.json()
        except Exception:
            return None
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            data = payload if isinstance(payload, dict) else {}
        body = (
            data.get("html")
            or data.get("rawHtml")
            or data.get("markdown")
            or data.get("content")
            or ""
        )
        if not body:
            return None
        metadata = (
            data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        )
        headers = data.get("headers") or metadata.get("headers") or {}
        if not isinstance(headers, dict):
            headers = {}
        return {
            "body": str(body)[:_MAX_BODY],
            "headers": headers,
            "title_hint": metadata.get("title"),
            "status_code": int(data.get("statusCode") or self._status(resp)),
            "final_url": str(metadata.get("sourceURL") or metadata.get("url") or url),
        }

    def website(self, target: Any) -> dict[str, Any]:
        text = str(target or "").strip()
        if not text:
            return self._error("website", "validation", "no target given")
        url = text if "://" in text else f"https://{text}"
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https"):
            return self._error(
                "website",
                "ssrf",
                f"refusing non-http(s) scheme: {parsed.scheme}",
                source_urls=[],
            )
        hostname = (parsed.hostname or "").lower().rstrip(".")
        if not hostname:
            return self._error("website", "validation", "no hostname in target")
        refusal = self._ssrf_refusal(url, hostname)
        if refusal:
            return self._error("website", "ssrf", refusal, source_urls=[url])
        fetched_via = "direct"
        source = "website"
        body = ""
        headers: dict[str, Any] = {}
        status = 0
        final_url = url
        title_hint = None
        headers_available = True
        fire_result = None
        if self.firecrawl_api_key:
            fire_result = self._via_firecrawl(url)
        if fire_result is not None:
            fetched_via = "firecrawl"
            source = "firecrawl"
            body = fire_result["body"]
            headers = fire_result["headers"]
            status = fire_result["status_code"]
            final_url = fire_result["final_url"] or url
            title_hint = fire_result.get("title_hint")
            headers_available = bool(headers)
        else:
            try:
                resp, call_err = self._call(
                    "GET",
                    url,
                    headers={
                        "accept": "text/html,application/xhtml+xml",
                        "user-agent": _USER_AGENT,
                    },
                )
            except Exception as exc:
                return self._error(
                    "website",
                    "remote",
                    str(exc),
                    source_urls=[url],
                    fetched_via=fetched_via,
                )
            if call_err:
                return self._error(
                    "website",
                    "remote",
                    call_err,
                    source_urls=[url],
                    fetched_via=fetched_via,
                )
            status = self._status(resp)
            if status >= 400:
                return self._error(
                    "website",
                    "http",
                    f"HTTP {status}",
                    source_urls=[url],
                    status_code=status,
                    fetched_via=fetched_via,
                )
            headers = _headers_dict(resp)
            body = self._resp_text(resp)[:_MAX_BODY]
            resp_url = getattr(resp, "url", None)
            if resp_url:
                final_url = str(resp_url)
        headers_lower = {str(k).lower(): str(v) for k, v in headers.items()}
        present: dict[str, str | None] = {}
        gaps: list[str] = []
        for header_name, label in _SECURITY_HEADERS:
            value = headers_lower.get(header_name.lower())
            present[header_name] = value
            if value is None:
                gaps.append(label)
        generator = _meta_generator(body)
        title = _page_title(body) or (
            str(title_hint).strip()[:200] if title_hint else None
        )
        technologies = _tech_fingerprints(body, headers_lower, generator)
        return {
            "ok": True,
            "url": url,
            "final_url": final_url,
            "status_code": status,
            "headers": headers,
            "server": headers_lower.get("server") or None,
            "powered_by": headers_lower.get("x-powered-by") or None,
            "x_powered_by": headers_lower.get("x-powered-by") or None,
            "security_headers": present,
            "missing_security_headers": gaps,
            "security_header_gaps": gaps,
            "headers_available": headers_available,
            "title": title,
            "meta_generator": generator,
            "generator": generator,
            "technologies": technologies,
            "tech_fingerprints": technologies,
            "fingerprints": technologies,
            "fetched_via": fetched_via,
            "confidence": confidence_for_source(source),
            "source": source,
            "source_urls": [final_url or url],
        }

    # -- GitHub --------------------------------------------------------

    def _github_headers(self) -> dict[str, str]:
        headers = {
            "accept": "application/vnd.github+json",
            "user-agent": _USER_AGENT,
        }
        if self.github_token:
            headers["authorization"] = f"Bearer {self.github_token}"
        return headers

    def _github_get(
        self, url: str, params: dict | None = None
    ) -> tuple[Any, dict[str, Any] | None, dict[str, Any]]:
        resp, call_err = self._call(
            "GET", url, headers=self._github_headers(), params=params
        )
        if call_err:
            return (
                None,
                self._error("github", "remote", call_err, source_urls=[url]),
                {},
            )
        headers = _headers_dict(resp)
        payload, parse_err = self._json_from(resp, "github", [url])
        if parse_err is not None:
            return None, parse_err, headers
        return payload, None, headers

    def github_entity(self, name: Any) -> dict[str, Any]:
        source = "github"
        text = str(name or "").strip()
        if "github.com" in text.lower():
            parsed = urlparse(text if "://" in text else f"https://{text}")
            parts = [p for p in parsed.path.split("/") if p]
            text = parts[0] if parts else ""
        elif "/" in text:
            text = text.split("/")[0]
        text = text.lstrip("@").strip()
        if not _GITHUB_USER_RE.match(text):
            return self._error(source, "validation", f"invalid GitHub user: {name!r}")
        url = f"https://api.github.com/users/{text}"
        payload, err, headers = self._github_get(url)
        if err is not None:
            return err
        if not isinstance(payload, dict):
            return self._error(
                source,
                "parse",
                "GitHub user payload is not an object",
                source_urls=[url],
            )
        repos_url = f"{url}/repos"
        repos_payload, repos_err, repos_headers = self._github_get(
            repos_url, params={"per_page": 10, "page": 1}
        )
        repos: list[dict[str, Any]] = []
        repos_error = None
        if repos_err is not None:
            repos_error = repos_err.get("error")
        elif isinstance(repos_payload, list):
            for repo in repos_payload:
                if not isinstance(repo, dict):
                    continue
                repos.append(
                    {
                        "name": repo.get("name"),
                        "full_name": repo.get("full_name"),
                        "html_url": repo.get("html_url"),
                        "description": repo.get("description"),
                        "language": repo.get("language"),
                        "stars": repo.get("stargazers_count"),
                        "stargazers_count": repo.get("stargazers_count"),
                        "forks": repo.get("forks_count"),
                        "forks_count": repo.get("forks_count"),
                        "updated_at": repo.get("updated_at"),
                    }
                )
        rate_limit = _rate_limit(headers) or _rate_limit(repos_headers)
        result: dict[str, Any] = {
            "ok": True,
            "login": payload.get("login"),
            "id": payload.get("id"),
            "name": payload.get("name"),
            "company": payload.get("company"),
            "location": payload.get("location"),
            "email": payload.get("email"),
            "bio": payload.get("bio"),
            "blog": payload.get("blog"),
            "website": payload.get("blog") or None,
            "html_url": payload.get("html_url"),
            "profile_url": payload.get("html_url"),
            "avatar_url": payload.get("avatar_url"),
            "type": payload.get("type"),
            "site_admin": payload.get("site_admin"),
            "public_repos": payload.get("public_repos"),
            "public_gists": payload.get("public_gists"),
            "followers": payload.get("followers"),
            "following": payload.get("following"),
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
            "url": payload.get("url"),
            "counts": {
                "public_repos": payload.get("public_repos"),
                "followers": payload.get("followers"),
                "following": payload.get("following"),
                "public_gists": payload.get("public_gists"),
            },
            "repos": repos,
            "rate_limit": rate_limit,
            "confidence": "medium",
            "source": source,
            "source_urls": [url]
            + ([payload["html_url"]] if payload.get("html_url") else []),
        }
        if repos_error:
            result["repos_error"] = repos_error
        return result

    def github_repo(self, owner_repo: Any) -> dict[str, Any]:
        source = "github"
        text = str(owner_repo or "").strip()
        if text.lower().startswith("github:"):
            text = text.split(":", 1)[1].strip()
        if "github.com" in text.lower():
            parsed = urlparse(text if "://" in text else f"https://{text}")
            parts = [p for p in parsed.path.split("/") if p]
            text = "/".join(parts[:2]) if len(parts) >= 2 else text
        parts = [p for p in text.split("/") if p]
        if len(parts) != 2 or not all(_GITHUB_PART_RE.match(p) for p in parts):
            return self._error(
                source,
                "validation",
                f"invalid GitHub repo (expected owner/repo): {owner_repo!r}",
            )
        owner, repo = parts
        url = f"https://api.github.com/repos/{owner}/{repo}"
        payload, err, headers = self._github_get(url)
        if err is not None:
            return err
        if not isinstance(payload, dict):
            return self._error(
                source,
                "parse",
                "GitHub repo payload is not an object",
                source_urls=[url],
            )
        owner_obj = payload.get("owner") or {}
        if not isinstance(owner_obj, dict):
            owner_obj = {}
        license_obj = payload.get("license") or {}
        if not isinstance(license_obj, dict):
            license_obj = {}
        result: dict[str, Any] = {
            "ok": True,
            "name": payload.get("name"),
            "full_name": payload.get("full_name") or f"{owner}/{repo}",
            "owner": {
                "login": owner_obj.get("login"),
                "html_url": owner_obj.get("html_url"),
                "type": owner_obj.get("type"),
                "avatar_url": owner_obj.get("avatar_url"),
            },
            "owner_login": owner_obj.get("login") or owner,
            "description": payload.get("description"),
            "html_url": payload.get("html_url"),
            "homepage": payload.get("homepage") or None,
            "language": payload.get("language"),
            "stars": payload.get("stargazers_count"),
            "stargazers_count": payload.get("stargazers_count"),
            "forks": payload.get("forks_count"),
            "forks_count": payload.get("forks_count"),
            "watchers": payload.get("watchers_count"),
            "watchers_count": payload.get("watchers_count"),
            "open_issues": payload.get("open_issues_count"),
            "open_issues_count": payload.get("open_issues_count"),
            "license": {
                "name": license_obj.get("name"),
                "spdx_id": license_obj.get("spdx_id"),
            }
            if license_obj
            else None,
            "topics": payload.get("topics") or [],
            "created_at": payload.get("created_at"),
            "updated_at": payload.get("updated_at"),
            "pushed_at": payload.get("pushed_at"),
            "default_branch": payload.get("default_branch"),
            "size": payload.get("size"),
            "archived": payload.get("archived"),
            "fork": payload.get("fork"),
            "clone_url": payload.get("clone_url"),
            "ssh_url": payload.get("ssh_url"),
            "counts": {
                "stars": payload.get("stargazers_count"),
                "forks": payload.get("forks_count"),
                "watchers": payload.get("watchers_count"),
                "open_issues": payload.get("open_issues_count"),
            },
            "rate_limit": _rate_limit(headers),
            "confidence": "medium",
            "source": source,
            "source_urls": [url]
            + ([payload["html_url"]] if payload.get("html_url") else []),
        }
        return result

    def _github_search_users(self, name: str) -> dict[str, Any]:
        url = "https://api.github.com/search/users"
        full_url = f"{url}?{urlencode({'q': name})}"
        payload, err, headers = self._github_get(full_url, params={"q": name})
        if err is not None:
            return err
        if not isinstance(payload, dict):
            return self._error(
                "github",
                "parse",
                "GitHub search payload is not an object",
                source_urls=[url],
            )
        users = []
        for item in payload.get("items") or []:
            if not isinstance(item, dict):
                continue
            users.append(
                {
                    "login": item.get("login"),
                    "id": item.get("id"),
                    "html_url": item.get("html_url"),
                    "avatar_url": item.get("avatar_url"),
                    "type": item.get("type"),
                    "score": item.get("score"),
                }
            )
        return {
            "ok": True,
            "query": name,
            "total_count": payload.get("total_count"),
            "users": users,
            "rate_limit": _rate_limit(headers),
            "confidence": "medium",
            "source": "github",
            "source_urls": [url],
        }

    # -- CISA KEV ------------------------------------------------------

    def _kev_cache_path(self) -> Path:
        if self.cache_dir:
            return self.cache_dir / "kev.json"
        if get_config_dir is not None:
            try:
                return get_config_dir() / "osint-cache" / "kev.json"
            except Exception:
                pass
        return Path.home() / ".openjarvis" / "osint-cache" / "kev.json"

    def cisa_kev(
        self,
        cve_id: str | None = None,
        vendor: str | None = None,
        product: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        source = "cisa-kev"
        url = (
            "https://www.cisa.gov/sites/default/files/feeds/"
            "known_exploited_vulnerabilities.json"
        )
        cache_path = self._kev_cache_path()
        payload: Any = None
        from_cache = False
        cache_stale = False
        cached: Any = None
        fresh = False
        try:
            if cache_path.is_file():
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                age = time.time() - cache_path.stat().st_mtime
                fresh = age < 86400
        except Exception:
            cached = None
            fresh = False
        if cached is not None and fresh:
            payload = cached
            from_cache = True
        else:
            if cached is not None:
                cache_stale = True
            try:
                resp, call_err = self._call(
                    "GET",
                    url,
                    headers={
                        "accept": "application/json",
                        "user-agent": _USER_AGENT,
                    },
                )
                if call_err:
                    raise RuntimeError(call_err)
                fetched, parse_err = self._json_from(resp, source, [url])
                if parse_err is not None:
                    raise RuntimeError(parse_err["error"])
                payload = fetched
                try:
                    cache_path.parent.mkdir(parents=True, exist_ok=True)
                    cache_path.write_text(
                        self._resp_text(resp)
                        if self._resp_text(resp).strip().startswith("{")
                        else json.dumps(payload, ensure_ascii=False),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
            except Exception as exc:
                if cached is not None:
                    payload = cached
                    from_cache = True
                else:
                    return self._error(source, "remote", exc, source_urls=[url])
        raw_items: list[Any] = []
        if isinstance(payload, dict):
            raw_items = (
                payload.get("vulnerabilities")
                or payload.get("data")
                or payload.get("items")
                or []
            )
        elif isinstance(payload, list):
            raw_items = payload
        filters = (
            ("cve", cve_id, ("cveID", "cve_id", "cveId")),
            ("vendor", vendor, ("vendorProject", "vendor", "project")),
            ("product", product, ("product",)),
        )
        normalised: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            entry = {
                "cve_id": _first_present(item, ("cveID", "cve_id", "cveId")),
                "vendor": _first_present(item, ("vendorProject", "vendor", "project")),
                "product": item.get("product"),
                "vulnerability_name": _first_present(
                    item, ("vulnerabilityName", "name")
                ),
                "date_added": _first_present(item, ("dateAdded", "date_added")),
                "due_date": _first_present(item, ("dueDate", "due_date")),
                "known_ransomware": _first_present(
                    item,
                    (
                        "knownRansomwareCampaignUse",
                        "known_ransomware",
                    ),
                ),
                "short_description": _first_present(
                    item, ("shortDescription", "short_description")
                ),
                "url": item.get("url"),
            }
            if not entry["url"] and entry["cve_id"]:
                entry["url"] = f"https://nvd.nist.gov/vuln/detail/{entry['cve_id']}"
            normalised.append(entry)
        filtered = normalised
        for _label, wanted, _keys in filters:
            if wanted:
                needle = str(wanted).lower()
                idx = {"cve": "cve_id", "vendor": "vendor"}.get(_label, "product")
                filtered = [
                    e for e in filtered if needle in str(e.get(idx) or "").lower()
                ]
        safe_limit = limit
        if safe_limit is None:
            shown = filtered
        else:
            shown = filtered[: max(0, int(safe_limit))]
        return {
            "ok": True,
            "count": len(shown),
            "total_filtered": len(filtered),
            "limit": safe_limit,
            "vulnerabilities": shown,
            "from_cache": from_cache,
            "cache_stale": cache_stale,
            "confidence": "high",
            "source": source,
            "source_urls": [url],
        }

    # -- NVD CVE -------------------------------------------------------

    def cve(self, id_or_keyword: Any) -> dict[str, Any]:
        source = "nvd"
        query = str(id_or_keyword or "").strip()
        if not query:
            return self._error(source, "validation", "no CVE id or keyword")
        is_id = bool(_CVE_RE.match(query))
        if is_id:
            params: dict[str, Any] = {"cveId": query.upper()}
        else:
            params = {"keywordSearch": query}
        url = "https://services.nvd.nist.gov/rest/json/cves/2.0"
        source_url = f"{url}?{urlencode(params)}"
        headers = {"accept": "application/json"}
        if self.nvd_api_key:
            headers["apiKey"] = self.nvd_api_key
        try:
            resp, call_err = self._call(
                "GET", source_url, headers=headers, params=params
            )
            if call_err:
                return self._error(source, "remote", call_err, source_urls=[source_url])
            payload, parse_err = self._json_from(resp, source, [source_url])
            if parse_err is not None:
                return parse_err
        except Exception as exc:
            return self._error(source, "remote", exc, source_urls=[source_url])
        vulns_raw = []
        if isinstance(payload, dict):
            vulns_raw = payload.get("vulnerabilities") or []
        entries: list[dict[str, Any]] = []
        for item in vulns_raw:
            if not isinstance(item, dict):
                continue
            vuln = item.get("cve") if isinstance(item.get("cve"), dict) else item
            desc = ""
            for desc_obj in vuln.get("descriptions") or []:
                if isinstance(desc_obj, dict):
                    if desc_obj.get("lang") == "en":
                        desc = str(desc_obj.get("value") or "")
                        break
                    if not desc:
                        desc = str(desc_obj.get("value") or "")
            if not desc:
                desc = str(
                    _first_present(vuln, ("description", "summary", "desc")) or ""
                )
            cvss: dict[str, Any] = {
                "score": None,
                "severity": None,
                "vector": None,
                "vectorString": None,
            }
            metrics = vuln.get("metrics") or {}
            chosen: dict[str, Any] = {}
            if isinstance(metrics, dict):
                for key in (
                    "cvssMetricV31",
                    "cvssMetricV30",
                    "cvssMetricV40",
                    "cvssMetricV2",
                ):
                    arr = metrics.get(key) or []
                    if arr and isinstance(arr[0], dict):
                        chosen = arr[0]
                        break
            if chosen:
                cvss_data = chosen.get("cvssData") or {}
                if isinstance(cvss_data, dict):
                    cvss["score"] = cvss_data.get("baseScore")
                    cvss["severity"] = cvss_data.get("baseSeverity")
                    cvss["vector"] = cvss_data.get("vectorString")
                    cvss["vectorString"] = cvss_data.get("vectorString")
                cvss["severity"] = cvss["severity"] or chosen.get("baseSeverity")
            if cvss.get("score") is None:
                cvss["score"] = _first_present(
                    vuln, ("cvss_score", "baseScore", "score", "cvss")
                )
            if not cvss.get("severity"):
                cvss["severity"] = _first_present(vuln, ("severity", "baseSeverity"))
            refs_raw = vuln.get("references") or []
            ref_urls: list[str] = []
            ref_details: list[dict[str, Any]] = []
            for ref in refs_raw:
                if isinstance(ref, dict) and ref.get("url"):
                    ref_urls.append(str(ref["url"]))
                    ref_details.append(
                        {
                            "url": ref.get("url"),
                            "source": ref.get("source"),
                            "tags": ref.get("tags") or [],
                        }
                    )
                elif isinstance(ref, str):
                    ref_urls.append(ref)
                    ref_details.append({"url": ref})
            cve_id_value = _first_present(vuln, ("id", "cve_id", "cveID")) or item.get(
                "id"
            )
            entries.append(
                {
                    "id": cve_id_value,
                    "cve_id": cve_id_value,
                    "description": desc,
                    "cvss": cvss,
                    "cvss_score": cvss.get("score"),
                    "severity": cvss.get("severity"),
                    "published": _first_present(vuln, ("published", "publishedDate")),
                    "published_at": _first_present(
                        vuln, ("published", "publishedDate")
                    ),
                    "last_modified": _first_present(
                        vuln, ("lastModified", "last_modified")
                    ),
                    "references": ref_urls[:5],
                    "reference_details": ref_details[:5],
                    "url": (
                        f"https://nvd.nist.gov/vuln/detail/{cve_id_value}"
                        if cve_id_value
                        else None
                    ),
                }
            )
        first = entries[0] if entries else None
        return {
            "ok": True,
            "query": query,
            "is_cve_id": is_id,
            "count": len(entries),
            "cve": first,
            "cves": entries,
            "vulnerabilities": entries,
            "id": first.get("id") if first else None,
            "description": first.get("description") if first else None,
            "cvss": first.get("cvss") if first else None,
            "severity": first.get("severity") if first else None,
            "references": first.get("references") if first else [],
            "published": first.get("published") if first else None,
            "last_modified": first.get("last_modified") if first else None,
            "confidence": "high",
            "source": source,
            "source_urls": [source_url],
        }

    # -- News ----------------------------------------------------------

    @staticmethod
    def _normalise_news_items(
        raw: Any, source_label: str, limit: int
    ) -> list[dict[str, Any]]:
        items_raw: Any = raw
        if isinstance(raw, dict):
            for key in ("items", "results", "news", "articles", "hits"):
                if isinstance(raw.get(key), list):
                    items_raw = raw[key]
                    break
            else:
                items_raw = []
        if not isinstance(items_raw, list):
            return []
        out: list[dict[str, Any]] = []
        for item in items_raw:
            if isinstance(item, str):
                out.append(
                    {
                        "title": item[:200],
                        "url": "",
                        "source": source_label,
                        "date": None,
                        "snippet": "",
                    }
                )
                continue
            if hasattr(item, "title") and hasattr(item, "url"):
                out.append(
                    {
                        "title": str(getattr(item, "title", "") or "Untitled"),
                        "url": str(getattr(item, "url", "") or ""),
                        "source": source_label,
                        "date": getattr(item, "date", None),
                        "snippet": str(getattr(item, "snippet", "") or ""),
                    }
                )
                continue
            if not isinstance(item, dict):
                continue
            src = item.get("source") or item.get("publisher") or ""
            if isinstance(src, dict):
                src = src.get("name") or ""
            url = _first_present(item, ("url", "link", "href")) or ""
            out.append(
                {
                    "title": str(_first_present(item, ("title", "name")) or "Untitled"),
                    "url": str(url or ""),
                    "source": str(src or source_label),
                    "date": _first_present(
                        item,
                        (
                            "date",
                            "published",
                            "published_at",
                            "created_at",
                            "pubDate",
                        ),
                    ),
                    "snippet": str(
                        _first_present(
                            item,
                            (
                                "snippet",
                                "body",
                                "excerpt",
                                "description",
                                "content",
                                "story_text",
                            ),
                        )
                        or ""
                    ),
                }
            )
        return out[: max(0, int(limit))]

    def _call_search(self, query: str, limit: int, kind: str) -> Any:
        fn = self.search_fn
        try:
            return fn(query, limit, kind=kind)
        except TypeError:
            pass
        try:
            return fn(query, limit)
        except TypeError:
            return fn(query)

    def news(self, query: Any, limit: int = 10) -> dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            return self._error("news", "validation", "no news query")
        safe_limit = max(1, int(limit)) if limit else 10
        errors: list[str] = []
        if self.search_fn is not None:
            try:
                raw = self._call_search(q, safe_limit, "news")
                items = self._normalise_news_items(raw, "search", safe_limit)
                # HN-style dicts pass through with their own source.
                return {
                    "ok": True,
                    "query": q,
                    "count": len(items),
                    "items": items,
                    "confidence": "low",
                    "source": "search",
                    "source_urls": [],
                }
            except Exception as exc:
                errors.append(f"search_fn: {exc}")
        # Guarded ddgs fallback.
        try:
            from ddgs import DDGS

            raw = DDGS().news(q, max_results=safe_limit)
            items = self._normalise_news_items(raw, "ddgs", safe_limit)
            if items:
                return {
                    "ok": True,
                    "query": q,
                    "count": len(items),
                    "items": items,
                    "confidence": "low",
                    "source": "ddgs",
                    "source_urls": [],
                }
            errors.append("ddgs: no results")
        except Exception as exc:
            errors.append(f"ddgs: {exc}")
        # Hacker News Algolia public API fallback.
        url = "https://hn.algolia.com/api/v1/search"
        params = {"query": q, "tags": "story", "hitsPerPage": safe_limit}
        source_url = f"{url}?{urlencode(params)}"
        try:
            resp, call_err = self._call(
                "GET",
                source_url,
                headers={"accept": "application/json"},
                params=params,
            )
            if call_err:
                raise RuntimeError(call_err)
            payload, parse_err = self._json_from(resp, "hackernews", [source_url])
            if parse_err is not None:
                raise RuntimeError(parse_err["error"])
            hits = []
            if isinstance(payload, dict):
                hits = payload.get("hits") or []
            items = []
            for hit in hits:
                if not isinstance(hit, dict):
                    continue
                hit_url = hit.get("url")
                if not hit_url and hit.get("objectID"):
                    hit_url = f"https://news.ycombinator.com/item?id={hit['objectID']}"
                snippet = re.sub(r"<[^>]+>", " ", str(hit.get("story_text") or ""))
                items.append(
                    {
                        "title": str(hit.get("title") or "Untitled"),
                        "url": str(hit_url or ""),
                        "source": "Hacker News",
                        "date": hit.get("created_at"),
                        "snippet": re.sub(r"\s+", " ", snippet).strip(),
                    }
                )
            return {
                "ok": True,
                "query": q,
                "count": len(items),
                "items": items[:safe_limit],
                "confidence": "low",
                "source": "hackernews",
                "source_urls": [source_url],
            }
        except Exception as exc:
            errors.append(f"hackernews: {exc}")
        return self._error(
            "news",
            "remote",
            "; ".join(errors) or "news search failed",
            source_urls=[source_url],
        )

    # -- Company / investigate -----------------------------------------

    @staticmethod
    def _collect_sources(
        sections: dict[str, Any],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        def walk(name: str, data: Any, depth: int = 0) -> None:
            if depth > 3 or not isinstance(data, dict):
                return
            source_label = str(data.get("source") or name)
            conf = str(data.get("confidence") or confidence_for_source(source_label))
            for url in data.get("source_urls") or []:
                key = (name, str(url))
                if key in seen or not url:
                    continue
                seen.add(key)
                out.append({"label": name, "url": str(url), "confidence": conf})
            nested = data.get("sections")
            if isinstance(nested, dict):
                for sub_name, sub_data in nested.items():
                    walk(str(sub_name), sub_data, depth + 1)

        for sec_name, sec_data in sections.items():
            walk(str(sec_name), sec_data)
        return out

    @staticmethod
    def _overall_confidence(sections: dict[str, Any]) -> str:
        rank = {"low": 0, "medium": 1, "high": 2}
        best = "low"
        for value in sections.values():
            if isinstance(value, dict):
                conf = str(value.get("confidence") or "low").lower()
                if rank.get(conf, 0) > rank.get(best, 0):
                    best = conf
                nested = value.get("sections")
                if isinstance(nested, dict):
                    inner = OsintService._overall_confidence(nested)
                    if rank.get(inner, 0) > rank.get(best, 0):
                        best = inner
        return best

    def company_research(self, name: Any, domain: Any = None) -> dict[str, Any]:
        company = str(name or "").strip()
        if not company:
            return self._error("company", "validation", "no company name")
        sections: dict[str, Any] = {}
        if domain:
            for label, fn in (
                ("website", self.website),
                ("rdap", self.rdap),
                ("dns", self.dns_lookup),
            ):
                try:
                    sections[label] = fn(domain)
                except Exception as exc:  # methods should not raise
                    sections[label] = self._error(label, "remote", exc)
        try:
            sections["github_search"] = self._github_search_users(company)
        except Exception as exc:
            sections["github_search"] = self._error("github", "remote", exc)
        try:
            sections["news"] = self.news(company)
        except Exception as exc:
            sections["news"] = self._error("news", "remote", exc)
        sources = self._collect_sources(sections)
        ok = any(isinstance(v, dict) and v.get("ok") for v in sections.values())
        overall = self._overall_confidence(sections)
        out: dict[str, Any] = {
            "ok": ok,
            "name": company,
            "domain": str(domain) if domain else None,
            "sections": sections,
            "sources": sources,
            "source_urls": [s["url"] for s in sources],
            "confidence": overall,
            "overall_confidence": overall,
            "source": "company",
        }
        if not ok:
            out["error"] = "no company section succeeded"
            out["kind"] = "remote"
        return out

    @staticmethod
    def _parse_github_target(
        target: str,
    ) -> tuple[str, str, str | None]:
        text = target.strip()
        if text.lower().startswith("github:"):
            rest = text.split(":", 1)[1].strip()
            parts = [p for p in rest.split("/") if p]
            if len(parts) >= 2:
                return "repo", parts[0], parts[1]
            return "entity", (parts[0] if parts else ""), None
        if "github.com" in text.lower():
            parsed = urlparse(text if "://" in text else f"https://{text}")
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) >= 2:
                return "repo", parts[0], parts[1]
            return "entity", (parts[0] if parts else ""), None
        parts = [p for p in text.split("/") if p]
        if len(parts) == 2 and not any(ch.isspace() for ch in text):
            return "repo", parts[0], parts[1]
        return "entity", (parts[0] if parts else text), None

    def investigate(self, target: Any, kind: str = "auto") -> dict[str, Any]:
        started_at = datetime.now(timezone.utc).isoformat()
        raw_target = str(target or "").strip()
        requested = str(kind or "auto").strip().lower()
        sections: dict[str, Any] = {}
        resolved = "company"

        def safe(section: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:  # public methods never raise
                result = self._error(section, "remote", exc)
            sections[section] = result
            return result

        if requested in ("domain", "website", "dns"):
            resolved = "domain"
        elif requested in ("cve", "cisa", "vulnerability"):
            resolved = "cve"
        elif requested in ("github_repo", "repo"):
            resolved = "github_repo"
        elif requested in ("github_entity", "entity", "user"):
            resolved = "github_entity"
        elif requested == "github":
            mode, _o, _r = self._parse_github_target(raw_target)
            resolved = "github_repo" if mode == "repo" else "github_entity"
        elif requested == "company":
            resolved = "company"
        elif requested == "auto":
            if _CVE_SEARCH_RE.search(raw_target) and (
                _CVE_RE.match(raw_target) or len(raw_target.split()) == 1
            ):
                resolved = "cve"
            elif "github.com" in raw_target.lower() or (
                raw_target.lower().startswith("github:")
            ):
                mode, _o, _r = self._parse_github_target(raw_target)
                resolved = "github_repo" if mode == "repo" else "github_entity"
            elif (
                "/" in raw_target
                and "://" not in raw_target
                and len([p for p in raw_target.split("/") if p]) == 2
                and _GITHUB_USER_RE.match(raw_target.split("/")[0])
                and "." not in raw_target.split("/")[0]
            ):
                resolved = "github_repo"
            elif _looks_like_domain(raw_target):
                resolved = "domain"
            else:
                resolved = "company"
        else:
            resolved = "company"

        if resolved == "domain":
            host = _extract_host(raw_target) or raw_target
            safe("dns", self.dns_lookup, host)
            safe("rdap", self.rdap, host)
            safe("certificates", self.certificates, host)
            safe("website", self.website, host)
        elif resolved == "github_repo":
            mode, owner, repo = self._parse_github_target(raw_target)
            if mode == "repo" and repo:
                safe("github", self.github_repo, f"{owner}/{repo}")
            else:
                safe("github", self.github_entity, owner)
        elif resolved == "github_entity":
            _mode, owner, _repo = self._parse_github_target(raw_target)
            safe("github", self.github_entity, owner)
        elif resolved == "cve":
            safe("cve", self.cve, raw_target)
            if _CVE_RE.match(raw_target):
                safe(
                    "kev",
                    self.cisa_kev,
                    cve_id=raw_target.upper(),
                )
        else:
            company_result = None
            try:
                company_result = self.company_research(raw_target)
            except Exception as exc:
                company_result = self._error("company", "remote", exc)
            sections["company"] = company_result
            if isinstance(company_result, dict):
                nested = company_result.get("sections")
                if isinstance(nested, dict):
                    for key, value in nested.items():
                        sections.setdefault(str(key), value)
        sources = self._collect_sources(sections)
        overall = self._overall_confidence(sections)
        investigation: dict[str, Any] = {
            "kind": resolved,
            "target": raw_target,
            "started_at": started_at,
            "sections": sections,
            "sources": sources,
            "source_urls": [s["url"] for s in sources],
            "overall_confidence": overall,
            "confidence": overall,
            "ok": any(isinstance(v, dict) and v.get("ok") for v in sections.values()),
        }
        store = self._store if self._store is not None else self.store
        if store is not None:
            try:
                investigation["id"] = int(store.save(investigation))
            except Exception:
                pass
        return investigation


__all__ = ["OsintService", "confidence_for_source"]
