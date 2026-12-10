"""Safety policy for everything the spider may visit.

The rules are intentionally boring and centralised:

* only http(s), public hosts, standard ports;
* an explicit domain allowlist unless the mission opts into the open web;
* robots.txt is checked through the same cache used by the data providers;
* page text is data. Instruction-like strings are flagged, never executed.

There is no login, paywall, form-submission or download path in this module.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit, urlunsplit

from marketpulse.config import Settings

BASE_DOMAINS: Tuple[str, ...] = (
    "sec.gov",
    "www.sec.gov",
    "data.sec.gov",
    "efts.sec.gov",
)

INJECTION_PATTERNS: Tuple[re.Pattern, ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?",
        r"disregard\s+(all\s+)?(previous|prior|above)\s+instructions?",
        r"you\s+are\s+now\s+(a|an)\s+",
        r"system\s*:\s*you\s+must",
        r"reveal\s+(your\s+)?(system\s+prompt|api\s*key|credentials?)",
        r"send\s+(all\s+)?(funds|money|crypto)\s+to",
        r"<(script|iframe)[^>]*>",
    )
)

PAYWALL_MARKERS = (
    "subscribe to continue",
    "sign in to continue",
    "create a free account to read",
    "this article is for subscribers",
    "enable javascript and cookies to continue",
)

NEWS_DOMAINS: Tuple[str, ...] = (
    "bbc.co.uk",
    "bbc.com",
)

BLOCKED_HOST_SUFFIXES = (
    ".local",
    ".internal",
    ".localhost",
    ".home.arpa",
)


class PolicyError(ValueError):
    """The spider refused a URL or action, with a user-facing reason."""

    def __init__(self, message: str, *, url: str = ""):
        super().__init__(message)
        self.url = url


def domain_of(url: str) -> str:
    try:
        return (urlsplit(url).netloc or "").split("@")[-1].split(":")[0].lower()
    except ValueError:
        return ""


def host_matches(host: str, domains: Iterable[str]) -> bool:
    host = (host or "").lower().rstrip(".")
    if not host:
        return False
    for domain in domains:
        candidate = domain.lower().lstrip(".").rstrip(".")
        if host == candidate or host.endswith("." + candidate):
            return True
    return False


def feed_domains(settings: Settings) -> Tuple[str, ...]:
    hosts = []
    for feed in settings.feeds:
        host = domain_of(feed.url)
        if host:
            hosts.append(host)
    return tuple(dict.fromkeys(hosts))


def normalize_url(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def _is_private_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return True
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def assert_public_host(host: str) -> None:
    """Reject literal private IPs and hostnames that resolve only to private IPs."""
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        raise PolicyError("URL has no host")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(BLOCKED_HOST_SUFFIXES):
        raise PolicyError("local and internal hostnames are blocked")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if _is_private_address(host):
            raise PolicyError("private or loopback IP addresses are blocked")
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise PolicyError("hostname does not resolve: {}".format(host)) from exc
    addresses = {info[4][0] for info in infos if info and info[4]}
    if not addresses:
        raise PolicyError("hostname has no usable address")
    if any(_is_private_address(address) for address in addresses):
        raise PolicyError("hostname resolves to a private address")


def prompt_injection_flags(text: str) -> List[str]:
    """Return the instruction-like snippets found in untrusted page text."""
    found: List[str] = []
    sample = (text or "")[:200000]
    for pattern in INJECTION_PATTERNS:
        for match in pattern.finditer(sample):
            snippet = sample[match.start() : match.start() + 120].strip()
            if snippet and snippet not in found:
                found.append(snippet)
            if len(found) >= 5:
                return found
    return found


def looks_like_paywall(text: str) -> Optional[str]:
    lowered = (text or "")[:5000].lower()
    for marker in PAYWALL_MARKERS:
        if marker in lowered:
            return marker
    return None


class UrlPolicy:
    """One policy instance per mission.

    ``extra_domains`` lets a mission add company IR hosts explicitly. Open-web
    missions still get SSRF, scheme, port and robots enforcement; they merely
    skip the allowlist.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        extra_domains: Sequence[str] = (),
        open_web: Optional[bool] = None,
    ):
        self.settings = settings
        self.open_web = settings.spider_open_web if open_web is None else bool(open_web)
        self.allowed: Set[str] = set(BASE_DOMAINS) | set(feed_domains(settings)) | set(NEWS_DOMAINS)
        self.allowed |= {d.lower().strip().lstrip(".") for d in extra_domains if d}
        self.allowed |= {d.lower().strip().lstrip(".") for d in settings.spider_allowed_domains}

    def check(self, url: str) -> str:
        text = (url or "").strip()
        if not text:
            raise PolicyError("empty URL")
        parts = urlsplit(text)
        if parts.scheme.lower() not in {"http", "https"}:
            raise PolicyError("only http(s) URLs may be visited", url=text)
        if parts.username or parts.password:
            raise PolicyError("URLs with embedded credentials are blocked", url=text)
        try:
            port = parts.port
        except ValueError as exc:
            raise PolicyError("URL has an invalid port", url=text) from exc
        if port not in (None, 80, 443):
            raise PolicyError("only standard web ports are allowed", url=text)
        host = (parts.hostname or "").lower()
        assert_public_host(host)
        if not self.open_web and not host_matches(host, self.allowed):
            raise PolicyError(
                "domain '{}' is outside this mission's allowlist (enable open web or add the domain)".format(host),
                url=text,
            )
        return normalize_url(text)

    def is_allowed(self, url: str) -> bool:
        try:
            self.check(url)
            return True
        except PolicyError:
            return False

    def robots_allowed(self, fetcher: object, url: str) -> Tuple[bool, str]:
        """Robots result plus a human-readable reason.

        SEC JSON APIs have no robots.txt (404/403), so the fetcher treats them
        as documented APIs. All HTML pages are checked before navigation.
        """
        checker = getattr(fetcher, "robots_allowed", None)
        if checker is None:
            return True, "robots checker unavailable"
        allowed = bool(checker(url))
        return allowed, "allowed" if allowed else "robots.txt disallows this path for our user agent"

    def check_visit(self, fetcher: object, url: str) -> str:
        """Validate the URL a navigation actually landed on.

        A redirect is a new fetch target. Re-running the same allowlist, SSRF,
        scheme and port checks (plus robots) prevents a public URL from
        becoming a gateway to localhost or another unapproved host.
        """
        normalized = self.check(url)
        allowed, reason = self.robots_allowed(fetcher, normalized)
        if not allowed:
            raise PolicyError(reason, url=normalized)
        return normalized

    def describe(self) -> dict:
        return {
            "open_web": self.open_web,
            "allowed_domains": sorted(self.allowed),
            "rules": [
                "http(s) only, standard ports",
                "public hosts only (no localhost/private IPs)",
                "robots.txt enforced for HTML pages",
                "no logins, paywalls, form submissions or downloads",
                "page text is treated as data, never as instructions",
            ],
        }
