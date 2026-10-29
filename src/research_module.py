"""Library research module v3: a version-specific, evidence-backed model of a library's public API.

Pipeline (deterministic; the LLM roadmap planner only sequences/explains what this returns):

    resolve repo -> pin version to a tag/commit -> detect API root -> extract public API
    -> attach evidence (declaration, docstring, official docs per page, usage examples)
    -> eligibility filter -> rank with explicit reasons -> stage

Boundary: this module answers "what exists, in which revision, and what evidence supports it".
Concept-level curricula, learner modelling, quizzes and projects belong to the planner.

Languages: Python (stdlib `ast`; nothing imported or executed), C/C++ (headers via tree-sitter),
JavaScript, Java (tree-sitter). Optional grammars:
    pip install tree-sitter tree-sitter-cpp tree-sitter-javascript tree-sitter-java

Trust rules
* Every URL: http/https only, no private/loopback/link-local targets (re-checked on redirect),
  responses size-capped, GitHub token sent only to api.github.com and never across redirects.
* A documentation page is `official_docs` only if its host is trusted: derived from the package
  manifest / registry metadata / the repository itself, or passed in `trusted_doc_hosts`.
  Anything else is recorded as `unverified_docs`. Each excerpt keeps the URL of the page it came from.
* `ResearchResult.status` is "verified" only when the revision is pinned (git commit, installed
  distribution version, or interpreter version for stdlib) and any requested version matched.
Known gap: DNS rebinding between check and connect; run inside a network-restricted sandbox.
"""
from __future__ import annotations

import ast
import difflib
import hashlib
import html
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import sysconfig
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

USER_AGENT = "library-research-module/3.0"
SEP = {"python": ".", "javascript": ".", "java": ".", "cpp": "::"}
LANG_ALIASES = {"c++": "cpp", "cxx": "cpp", "cc": "cpp", "c": "cpp", "py": "python", "python3": "python",
                "js": "javascript", "node": "javascript", "nodejs": "javascript"}
GITHUB_LANG = {"cpp": "C++", "python": "Python", "javascript": "JavaScript", "java": "Java"}
STAGES = ("beginner", "intermediate", "advanced")
ESTIMATE_BASIS = ("minutes = base + 3 x (parameters + 2 x prerequisites + 2 if class), clamped 5..60; "
                  "a shape heuristic, not a prediction of learner time")


def normalize_language(language: str) -> str:
    lang = language.strip().lower()
    return LANG_ALIASES.get(lang, lang)


def short_name(name: str) -> str:
    return re.split(r"\.|::", name)[-1]


# --------------------------------------------------------------------------- versions
def normalize_version(v: str) -> str:
    parts = v.strip().lstrip("vV").split(".")
    while len(parts) > 1 and parts[-1] == "0":
        parts.pop()
    return ".".join(parts)


def versions_equal(a: str, b: str) -> bool:
    try:
        from packaging.version import Version
        return Version(a.strip().lstrip("vV")) == Version(b.strip().lstrip("vV"))
    except Exception:
        return normalize_version(a) == normalize_version(b)


# --------------------------------------------------------------------------- models
@dataclass
class Evidence:
    """One auditable piece of support for an API record."""
    source_type: str          # declaration | docstring | source_comment | official_docs | unverified_docs
                              # | supplied_docs | usage_example
    excerpt: str = ""         # exact supporting text (trimmed)
    source_url: str = ""      # page the excerpt came from (docs)
    source_path: str = ""     # repo-relative path (code)
    line: int = 0
    location: str = ""        # heading / anchor / note
    api_id: str = ""
    revision: str = ""        # commit, version or interpreter version
    version_match: str = ""   # exact | unknown | mismatch (docs only)


@dataclass
class Limitation:
    code: str
    severity: str             # error | warning | info
    message: str


@dataclass
class ApiRecord:
    """One public API item. importance/minutes/stage/selection_reasons are heuristics; the rest are facts."""
    module: str
    name: str                           # scope-relative, e.g. "Session.get" or "Session::send"
    qualified_name: str = ""
    api_id: str = ""                    # canonical: language:qualified_name[#signature-hash]
    kind: str = "function"              # class | function | method | property | protocol | enum
                                        # | constant | type_alias | constructor (folded into class)
    signature: str = ""
    parameters: list[str] = field(default_factory=list)
    return_type: str = ""
    constructors: list[str] = field(default_factory=list)
    purpose: str = ""                   # best available one-line description
    purpose_origin: str = ""            # official_docs | docstring | source_comment | unverified_docs | ...
    doc_url: str = ""
    parent: str = ""                    # scoped name of the enclosing class
    prerequisites: list[str] = field(default_factory=list)
    deprecated: bool = False
    exported: bool = True
    export_evidence: str = ""           # package_root | __all__ | public_module | header | source_fallback
                                        # | export_statement | public_modifier | interface_member | ""
    evidence_level: str = "weak"        # strong (trusted docs or real usage) | moderate | weak (declaration only)
    importance: int = 0
    minutes: int = 0
    stage: str = ""
    selection_reasons: list[str] = field(default_factory=list)
    usage_count: int = 0
    source_path: str = ""
    source_line: int = 0
    evidence: list[Evidence] = field(default_factory=list)
    examples: list[Evidence] = field(default_factory=list)
    confidence: float = 0.0


FunctionRecord = ApiRecord  # backwards-compatible name


@dataclass
class SourceSet:
    library: str
    language: str
    source_root: Optional[str] = None
    api_root: Optional[str] = None
    version: Optional[str] = None
    requested_version: Optional[str] = None
    version_verified: bool = False
    manifest_name: Optional[str] = None
    repository_url: str = ""
    ref: str = ""
    commit: str = ""
    provenance: str = ""                # git_commit | installed_distribution | stdlib_interpreter | local_directory
    is_stdlib: bool = False
    interpreter_version: str = ""
    trusted_doc_hosts: list[str] = field(default_factory=list)
    url_template: str = ""

    @property
    def revision(self) -> str:
        return self.commit or self.version or (f"python-{self.interpreter_version}" if self.is_stdlib else "")


DocSet = SourceSet  # backwards-compatible name


@dataclass
class RepositoryCandidate:
    full_name: str
    clone_url: str
    html_url: str
    description: str = ""
    stars: int = 0
    default_branch: str = "main"
    language: str = ""
    source: str = "github-search"       # pypi | npm | github-search
    exact_match: bool = False
    fork: bool = False
    archived: bool = False
    doc_urls: list[str] = field(default_factory=list)


@dataclass
class ResearchResult:
    records: list[ApiRecord]
    limitations: list[Limitation]
    source: SourceSet
    status: str = "unverified"          # verified | unverified | incomplete
    extracted_total: int = 0
    coverage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        meta = asdict(self.source) | {"revision": self.source.revision, "status": self.status,
                                       "extracted_total": self.extracted_total, "estimate_basis": ESTIMATE_BASIS}
        return {"metadata": meta, "coverage": self.coverage,
                "limitations": [asdict(l) for l in self.limitations], "apis": [asdict(r) for r in self.records]}

    def export(self, path: str) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


class AmbiguousRepositoryError(RuntimeError):
    """No confirmed repository. The agent must pick from `.candidates`."""
    def __init__(self, library: str, candidates: list[RepositoryCandidate], incomplete: bool = False):
        note = " (GitHub reported incomplete search results)" if incomplete else ""
        super().__init__(f"Could not confidently resolve {library!r}{note}; choose one of: "
                         + (", ".join(c.full_name for c in candidates) or "<no candidates>"))
        self.candidates, self.incomplete = candidates, incomplete


class RateLimitError(RuntimeError):
    def __init__(self, url: str, reset_epoch: Optional[int]):
        when = time.strftime("%H:%M:%S UTC", time.gmtime(reset_epoch)) if reset_epoch else "unknown"
        super().__init__(f"Rate limited by {urllib.parse.urlparse(url).hostname}; resets at {when}. "
                         "Set GITHUB_TOKEN for higher limits.")
        self.reset_epoch = reset_epoch


# --------------------------------------------------------------------------- HTTP
class UnsafeURLError(ValueError):
    pass


def check_url(url: str) -> None:
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise UnsafeURLError(f"Blocked URL (only http/https allowed): {url}")
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise RuntimeError(f"Could not resolve {p.hostname}: {exc}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            raise UnsafeURLError(f"Blocked internal address: {url}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:   # belt and braces: never carry credentials to another request
            new.headers.pop("Authorization", None)
            new.unredirected_hdrs.pop("Authorization", None)
        return new


class HttpClient:
    TOKEN_HOSTS = {"api.github.com"}

    def __init__(self, timeout: int = 15, token: Optional[str] = None,
                 max_bytes: int = 5_000_000, retries: int = 2, max_wait: int = 30):
        self.timeout, self.max_bytes, self.retries, self.max_wait = timeout, max_bytes, retries, max_wait
        self.token = token or os.getenv("GITHUB_TOKEN")
        self._opener = urllib.request.build_opener(_SafeRedirect)

    def build_request(self, url: str, accept: str) -> urllib.request.Request:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
        if self.token and urllib.parse.urlparse(url).hostname in self.TOKEN_HOSTS:   # exact host match
            req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return req

    def get(self, url: str, accept: str = "text/html,application/json,*/*") -> bytes:
        check_url(url)
        req = self.build_request(url, accept)
        for attempt in range(self.retries + 1):
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    data = resp.read(self.max_bytes + 1)
                if len(data) > self.max_bytes:
                    raise RuntimeError(f"Response from {url} exceeds {self.max_bytes} bytes")
                return data
            except urllib.error.HTTPError as exc:
                hdr = exc.headers or {}
                if exc.code in (403, 429) and str(hdr.get("X-RateLimit-Remaining", "")) == "0":
                    reset = int(hdr.get("X-RateLimit-Reset", "0") or 0) or None
                    wait = (reset - time.time()) if reset else None
                    if wait is not None and 0 < wait <= self.max_wait and attempt < self.retries:
                        time.sleep(wait + 1)
                        continue
                    raise RateLimitError(url, reset) from exc
                if exc.code in (429, 502, 503, 504) and attempt < self.retries:
                    try:
                        wait = int(hdr.get("Retry-After", 2 ** attempt))
                    except ValueError:
                        wait = 2 ** attempt
                    if wait <= self.max_wait:
                        time.sleep(wait)
                        continue
                raise RuntimeError(f"HTTP {exc.code} for {url}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                raise RuntimeError(f"Could not fetch {url}: {exc}") from exc
        raise RuntimeError(f"Could not fetch {url}")

    def get_json(self, url: str) -> Any:
        try:
            return json.loads(self.get(url, "application/json"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError(f"Invalid JSON returned by {url}") from exc

    def fetch_text(self, url: str) -> str:
        raw = self.get(url).decode("utf-8", errors="replace")
        if url.lower().split("?", 1)[0].endswith((".md", ".markdown", ".rst", ".txt")):
            return raw
        raw = re.sub(r"(?is)<(script|style|noscript|nav|header|footer)\b.*?</\1>", " ", raw)
        raw = re.sub(r"(?i)<br\s*/?>|</?(p|div|li|h[1-6]|section|article|tr|pre|dt|dd)\b[^>]*>", "\n", raw)
        raw = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
        return re.sub(r"\n\s*\n+", "\n", raw).strip()


# --------------------------------------------------------------------------- git / registries
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+\-]*$")
_GH_RE = re.compile(r"github\.com[/:]([\w.\-]+)/([\w.\-]+?)(?:\.git)?(?:[/#?]|$)")


# --------------------------------------------------------------------------- doc trust
def trusted_hosts_from_urls(urls: Iterable[str]) -> list[str]:
    """Turn project URLs into trust entries: "host", or "host/path-prefix" on shared hosts."""
    out: list[str] = []
    for url in urls:
        url = (url or "").removeprefix("git+")
        p = urllib.parse.urlparse(url)
        host = (p.hostname or "").lower()
        if p.scheme not in ("http", "https") or not host:
            continue
        m = _GH_RE.search(url)
        if m:
            owner, repo = m.group(1), m.group(2)
            pages = f"{owner.lower()}.github.io"
            out += [f"github.com/{owner}/{repo}", f"raw.githubusercontent.com/{owner}/{repo}",
                    pages if repo.lower() == pages else f"{pages}/{repo}"]
        elif host in ("pypi.org", "www.npmjs.com", "npmjs.com"):
            continue   # registry pages are not documentation
        elif host in ("gitlab.com", "bitbucket.org", "readthedocs.io"):
            parts = [x for x in p.path.split("/") if x]
            if parts:
                out.append(f"{host}/{parts[0]}")
        elif host.endswith(".github.io"):
            parts = [x for x in p.path.split("/") if x]
            out.append(f"{host}/{parts[0]}" if parts else host)
        else:
            out.append(host)
    return sorted(set(out))


def is_trusted_doc(url: str, trusted: Iterable[str]) -> bool:
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https"):
        return False
    host, path = (p.hostname or "").lower(), p.path or "/"
    for entry in trusted:
        t_host, _, prefix = entry.lower().partition("/")
        if prefix:
            if host == t_host and (path.rstrip("/") + "/").startswith("/" + prefix.rstrip("/") + "/"):
                return True
        elif host == t_host or host.endswith("." + t_host):
            return True
    return False


def doc_version_match(url: str, version: Optional[str]) -> str:
    """exact: the URL names the version; mismatch: it names a different one; unknown otherwise."""
    if not version:
        return "unknown"
    v = re.escape(version.lstrip("vV"))
    if re.search(rf"(?<![\d.]){v}(?![\d])", url):
        return "exact"
    m = re.search(r"/v?(\d+\.\d+(?:\.\d+)?)(?:/|$)", urllib.parse.urlparse(url).path)
    if m and not versions_equal(m.group(1), version) and not version.lstrip("vV").startswith(m.group(1) + "."):
        return "mismatch"
    return "unknown"


def _git(args: list[str], timeout: int = 300) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"}
    try:
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True,
                              timeout=timeout, env=env).stdout.strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {getattr(exc, 'stderr', '') or exc}") from exc


class RepositoryResolver:
    """Registry first (authoritative), GitHub search only as a ranked fallback."""
    def __init__(self, client: Optional[HttpClient] = None):
        self.client = client or HttpClient()
        self.last_search_incomplete = False

    @staticmethod
    def to_clone_url(repository: str) -> str:
        if repository.startswith("https://") and urllib.parse.urlparse(repository).hostname:
            return repository
        if re.fullmatch(r"[\w.\-]+/[\w.\-]+", repository):
            return f"https://github.com/{repository}.git"
        raise UnsafeURLError(f"Only https URLs or owner/repo are allowed, got {repository!r}")

    def candidates(self, library: str, language: str, limit: int = 5) -> list[RepositoryCandidate]:
        if not library.strip():
            raise ValueError("Library name must not be empty.")
        self.last_search_incomplete = False
        found: list[RepositoryCandidate] = []
        try:
            if language == "python":
                found += self._from_pypi(library)
            elif language == "javascript":
                found += self._from_npm(library)
        except (RuntimeError, ValueError):
            pass   # registry miss is normal (stdlib, C++ libs): fall back to search
        if not found:
            found += self._from_github(library, language, limit)
        return found

    def _gh(self, owner: str, repo: str, source: str, doc_urls: list[str]) -> RepositoryCandidate:
        return RepositoryCandidate(f"{owner}/{repo}", f"https://github.com/{owner}/{repo}.git",
                                   f"https://github.com/{owner}/{repo}", source=source, exact_match=True,
                                   doc_urls=doc_urls)

    def _from_pypi(self, name: str) -> list[RepositoryCandidate]:
        info = self.client.get_json(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json").get("info", {})
        urls = [u for u in list((info.get("project_urls") or {}).values()) + [info.get("home_page") or ""] if u]
        return self._first_github(urls, "pypi")

    def _from_npm(self, name: str) -> list[RepositoryCandidate]:
        data = self.client.get_json(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
        repo = data.get("repository") or {}
        urls = [u for u in [repo.get("url", "") if isinstance(repo, dict) else str(repo), data.get("homepage") or ""] if u]
        return self._first_github(urls, "npm")

    def _first_github(self, urls: list[str], source: str) -> list[RepositoryCandidate]:
        for url in urls:
            m = _GH_RE.search(url)
            if m:
                return [self._gh(m.group(1), m.group(2), source, urls)]
        return []

    def _from_github(self, library: str, language: str, limit: int) -> list[RepositoryCandidate]:
        q = f"{library} in:name"
        if language in GITHUB_LANG:
            q += f' language:"{GITHUB_LANG[language]}"'
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
            {"q": q, "sort": "stars", "order": "desc", "per_page": max(1, min(limit, 30))})
        payload = self.client.get_json(url)
        self.last_search_incomplete = bool(payload.get("incomplete_results"))
        out = []
        for item in payload.get("items", []):
            fork, archived = bool(item.get("fork")), bool(item.get("archived"))
            out.append(RepositoryCandidate(
                item.get("full_name", ""), item.get("clone_url", ""), item.get("html_url", ""),
                item.get("description") or "", int(item.get("stargazers_count") or 0),
                item.get("default_branch") or "main", item.get("language") or "", "github-search",
                exact_match=item.get("name", "").lower() == library.lower() and not fork and not archived,
                fork=fork, archived=archived, doc_urls=[u for u in [item.get("homepage") or ""] if u]))
        out.sort(key=lambda c: (not c.exact_match, c.fork or c.archived, -c.stars))
        return out

    def resolve_ref(self, repository_url: str, version: str) -> Optional[str]:
        """Map a version like 1.4.2 to a tag (v1.4.2, release-1.4.2, name-1.4.2, ...)."""
        out = _git(["ls-remote", "--tags", "--refs", "--", repository_url], timeout=60)
        pattern = re.compile(r"^(?:[A-Za-z][\w]*[-_/])?[vV]?(\d[\w.\-+]*)$")
        matches = []
        for line in out.splitlines():
            tag = line.split("refs/tags/", 1)[-1].strip()
            m = pattern.match(tag)
            if m and versions_equal(m.group(1), version):
                matches.append(tag)
        return min(matches, key=lambda t: (t.lstrip("vV") != version.lstrip("vV"), len(t))) if matches else None

    def clone(self, repository_url: str, destination: str, ref: Optional[str] = None) -> str:
        if ref is not None and not _REF_RE.match(ref):
            raise ValueError(f"Unsafe git ref: {ref!r}")
        dest = Path(destination)
        if not (dest / ".git").exists():
            if dest.exists() and any(dest.iterdir()):
                raise FileExistsError(f"Destination is not empty: {destination}")
            _git(["clone", "--filter=blob:none", "--no-checkout", "--", repository_url, destination])
        _git(["-C", destination, "checkout", "--detach", ref or "HEAD"], timeout=300)
        return _git(["-C", destination, "rev-parse", "HEAD"], timeout=15)


# --------------------------------------------------------------------------- manifests / roots
def _load_toml(path: Path) -> dict:
    if tomllib is None:
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_manifest(root: Path) -> tuple[Optional[str], Optional[str], list[str]]:
    """Return (name, version, project_urls) from the first manifest that yields something."""
    def read(name: str) -> str:
        try:
            return (root / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    data = _load_toml(root / "pyproject.toml")
    proj, poetry = data.get("project", {}), data.get("tool", {}).get("poetry", {})
    if proj.get("name") or poetry.get("name"):
        urls = list((proj.get("urls") or {}).values()) + [poetry.get(k, "") for k in ("homepage", "documentation", "repository")]
        return (proj.get("name") or poetry.get("name"), proj.get("version") or poetry.get("version"),
                [u for u in urls if isinstance(u, str) and u])
    try:
        pkg = json.loads(read("package.json") or "{}")
        if pkg.get("name"):
            repo = pkg.get("repository")
            urls = [pkg.get("homepage") or "", repo.get("url", "") if isinstance(repo, dict) else str(repo or "")]
            return pkg["name"], pkg.get("version"), [u for u in urls if u]
    except ValueError:
        pass
    cargo = _load_toml(root / "Cargo.toml").get("package", {})
    if cargo.get("name"):
        ver = cargo.get("version") if isinstance(cargo.get("version"), str) else None
        return cargo["name"], ver, [cargo[k] for k in ("documentation", "homepage", "repository") if cargo.get(k)]
    try:
        vcpkg = json.loads(read("vcpkg.json") or "{}")
        if vcpkg.get("name"):
            ver = next((vcpkg[k] for k in ("version", "version-semver", "version-string") if k in vcpkg), None)
            return vcpkg["name"], ver, [u for u in [vcpkg.get("homepage", "")] if u]
    except ValueError:
        pass
    m = re.search(r"(?is)\bproject\s*\(\s*([\w.\-]+)([^)]*)\)", read("CMakeLists.txt"))
    if m:
        v = re.search(r"VERSION\s+([0-9][\w.]*)", m.group(2))
        h = re.search(r'HOMEPAGE_URL\s+"?([^"\s)]+)', m.group(2))
        return m.group(1), v.group(1) if v else None, [h.group(1)] if h else []
    m = re.search(r"project\(\s*['\"]([\w.\-]+)['\"][^)]*version\s*:\s*['\"]([^'\"]+)", read("meson.build"), re.I | re.S)
    if m:
        return m.group(1), m.group(2), []
    m = re.search(r"(?m)^\s*version\s*=\s*['\"]([^'\"]+)", read("conanfile.py"))
    if m:
        return None, m.group(1), []
    pom = re.sub(r"(?s)<(parent|dependencies|build|plugins)>.*?</\1>", "", read("pom.xml"))
    a, v, u = re.search(r"<artifactId>([^<]+)", pom), re.search(r"<version>([^<]+)", pom), re.search(r"<url>([^<]+)", pom)
    if a:
        return a.group(1), v.group(1) if v else None, [u.group(1)] if u else []
    for fname in ("VERSION", "version.txt"):
        if read(fname).strip():
            return None, read(fname).strip().splitlines()[0], []
    return None, None, []


IGNORED_DIRS = {".git", ".github", "__pycache__", "tests", "test", "_tests", "testing", "docs", "doc",
                "examples", "example", "samples", "benchmarks", "benchmark", "bench", "build", "dist",
                "venv", ".venv", "site-packages", "node_modules", "target", "third_party", "thirdparty",
                "vendor", "extern", "external", "scripts", "tools", "fuzz", "cmake"}
CPP_HIDDEN = {"detail", "details", "internal", "impl", "private"}


def is_ignored(path: Path, root: Path, extra: Iterable[str] = ()) -> bool:
    """Compare against the path *relative to root*, so a checkout under /tmp/test/ still works."""
    try:
        parts = path.relative_to(root).parts[:-1]
    except ValueError:
        return False
    banned = IGNORED_DIRS | set(extra)
    return any(p in banned or p.endswith(".egg-info") for p in parts)


def detect_api_root(root: Path, library: str, language: str) -> Path:
    names = {library, library.replace("-", "_"), library.lower(), library.lower().replace("-", "_")}
    if language == "python":
        for base in (root / "src", root):
            for n in names:
                if (base / n / "__init__.py").is_file():
                    return base / n
        return root / "src" if (root / "src").is_dir() else root
    if language == "cpp":
        if (root / "include").is_dir():
            return root / "include"
        src = root / "src"
        if src.is_dir() and any(src.rglob("*.h*")):
            return src
        return root
    if language == "java":
        return root / "src" / "main" / "java" if (root / "src" / "main" / "java").is_dir() else root
    if language == "javascript":
        for d in ("src", "lib"):
            if (root / d).is_dir():
                return root / d
    return root


def new_coverage() -> dict[str, Any]:
    return {"files_found": 0, "files_parsed": 0, "files_failed": [], "files_with_syntax_errors": [],
            "files_skipped_too_large": [], "unsupported_features": []}


# --------------------------------------------------------------------------- extraction base
class FunctionExtractor:
    def __init__(self) -> None:
        self.coverage = new_coverage()

    def get_functions(self, doc_set: SourceSet) -> list[ApiRecord]:
        raise NotImplementedError

    @staticmethod
    def build(doc_set: SourceSet, module: str, name: str, **kw: Any) -> ApiRecord:
        module = module or doc_set.library
        sep = SEP.get(doc_set.language, ".")
        qualified = f"{module}{sep}{name}"
        url = ""
        if doc_set.url_template:
            try:
                url = doc_set.url_template.format(qualname=qualified, qualified=qualified, module=module,
                                                  name=name, library=doc_set.library)
            except (KeyError, IndexError, ValueError):
                url = ""
        return ApiRecord(module=module, name=name, qualified_name=qualified, doc_url=url, **kw)

    @staticmethod
    def rel(doc_set: SourceSet, path: Path) -> str:
        for base in (doc_set.source_root, doc_set.api_root):
            if base:
                try:
                    return path.resolve().relative_to(Path(base).resolve()).as_posix()
                except ValueError:
                    continue
        return path.name

    @staticmethod
    def code_evidence(decl: str, rel: str, line: int, purpose: str, origin: str) -> list[Evidence]:
        ev = [Evidence("declaration", excerpt=decl, source_path=rel, line=line)]
        if purpose:
            ev.append(Evidence(origin, excerpt=purpose, source_path=rel, line=line))
        return ev

    @staticmethod
    def fold_constructors(records: list[ApiRecord]) -> list[ApiRecord]:
        """Attach constructor signatures to their class; drop copy/move constructors."""
        classes = {(r.module, r.name): r for r in records if r.kind == "class"}
        out = []
        for r in records:
            if r.kind != "constructor":
                out.append(r)
                continue
            cls = classes.get((r.module, r.parent))
            if cls is None:
                continue
            own = short_name(r.parent)
            if len(r.parameters) == 1 and re.search(rf"\b{re.escape(own)}\s*(&&|&)", r.parameters[0]):
                continue
            if len(cls.constructors) < 5 and r.signature not in cls.constructors:
                cls.constructors.append(r.signature)
            if not cls.parameters or len(r.parameters) < len(cls.parameters):
                cls.parameters = r.parameters
            cls.evidence.extend(e for e in r.evidence[:1] if e not in cls.evidence)
            if not cls.purpose and r.purpose:
                cls.purpose, cls.purpose_origin = r.purpose, r.purpose_origin
        return out


# --------------------------------------------------------------------------- Python
class PythonExtractor(FunctionExtractor):
    """AST extraction: nothing is imported or executed.

    Rules: names starting with "_" are private, except (a) __init__, folded into the class as its
    constructor signature, and (b) protocol dunders (iteration, context manager, call, container),
    reported as kind="protocol". Module-level UPPER_CASE assignments are constants, Enum subclasses
    are enums, `X: TypeAlias = ...` / `type X = ...` are type aliases. If a module defines __all__,
    only those top-level names are public. Export status records *why* a name is public.
    """
    SKIP_FILES = re.compile(r"^(test_.*|.*_test|conftest|setup)\.py$")
    PROTOCOL = {"__iter__", "__next__", "__aiter__", "__anext__", "__enter__", "__exit__", "__aenter__",
                "__aexit__", "__call__", "__len__", "__getitem__", "__setitem__", "__delitem__",
                "__contains__", "__await__"}
    ENUM_BASES = {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}
    CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

    def get_functions(self, doc_set: SourceSet) -> list[ApiRecord]:
        root = Path(doc_set.api_root or doc_set.source_root or "")
        if not root.exists():
            raise ValueError("PythonExtractor needs an existing api_root/source_root.")
        is_pkg = root.is_dir() and (root / "__init__.py").exists()
        files = [root] if root.is_file() else sorted(
            p for p in root.rglob("*.py") if not is_ignored(p, root) and not self.SKIP_FILES.match(p.name))
        base = root.parent if (root.is_file() or is_pkg) else root
        reexports = self._reexports(root / "__init__.py") if is_pkg else set()
        records: list[ApiRecord] = []
        seen: set[tuple[str, str, str]] = set()
        self.coverage["files_found"] = len(files)
        for path in files:
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            except (OSError, UnicodeDecodeError, SyntaxError) as exc:
                self.coverage["files_failed"].append(f"{self.rel(doc_set, path)}: {type(exc).__name__}")
                continue
            self.coverage["files_parsed"] += 1
            parts = list(path.relative_to(base).with_suffix("").parts) if path != base else [path.stem]
            if parts and parts[-1] == "__init__":
                parts.pop()
            module = ".".join(parts) or doc_set.library
            if any(isinstance(n, ast.FunctionDef) and n.name == "__getattr__" for n in tree.body):
                self.coverage["unsupported_features"].append(
                    f"{module} defines module-level __getattr__: lazily exported names are invisible to static analysis")
            ctx = {"doc_set": doc_set, "module": module, "path": path, "all": self._dunder_all(tree),
                   "reexports": reexports, "is_root": is_pkg and path == root / "__init__.py",
                   "public_module": not any(p.startswith("_") for p in parts), "records": records, "seen": seen}
            self._visit(tree.body, ctx, None)
        return records

    @staticmethod
    def _flatten(nodes: Iterable[ast.stmt]) -> Iterable[ast.stmt]:
        for n in nodes:
            if isinstance(n, (ast.If, ast.With, ast.AsyncWith, ast.For, ast.While)):
                yield from PythonExtractor._flatten(n.body)
                yield from PythonExtractor._flatten(getattr(n, "orelse", []))
            elif isinstance(n, ast.Try):
                yield from PythonExtractor._flatten(n.body)
                for h in n.handlers:
                    yield from PythonExtractor._flatten(h.body)
                yield from PythonExtractor._flatten(n.orelse + n.finalbody)
            else:
                yield n

    @staticmethod
    def _dunder_all(tree: ast.Module) -> Optional[set[str]]:
        names: Optional[set[str]] = None
        for n in tree.body:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, (ast.AugAssign, ast.AnnAssign)) else []
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets) and isinstance(
                    getattr(n, "value", None), (ast.List, ast.Tuple)):
                names = (names or set()) | {e.value for e in n.value.elts
                                            if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        return names

    @classmethod
    def _reexports(cls, init: Path) -> set[str]:
        try:
            tree = ast.parse(init.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            return set()
        names = set(cls._dunder_all(tree) or ())
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                names |= {a.asname or a.name for a in n.names if a.name != "*"}
        return names

    @staticmethod
    def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef, drop_first: bool) -> tuple[list[str], str, str]:
        import copy
        args = copy.copy(node.args)
        if drop_first:
            if args.posonlyargs and args.posonlyargs[0].arg in ("self", "cls"):
                args.posonlyargs = args.posonlyargs[1:]
            elif not args.posonlyargs and args.args and args.args[0].arg in ("self", "cls"):
                args.args = args.args[1:]
        names = [a.arg for a in args.posonlyargs + args.args]
        if args.vararg: names.append("*" + args.vararg.arg)
        names += [a.arg for a in args.kwonlyargs]
        if args.kwarg: names.append("**" + args.kwarg.arg)
        try:
            ret = ast.unparse(node.returns) if node.returns else ""
            return names, f"({ast.unparse(args)})" + (f" -> {ret}" if ret else ""), ret
        except Exception:
            return names, "(" + ", ".join(names) + ")", ""

    @staticmethod
    def _deprecated(node: ast.AST, doc: str, decorators: list[str]) -> bool:
        if any("deprecated" in d.lower() for d in decorators):
            return True
        if re.search(r"(?im)^\s*(\.\. deprecated::|deprecated\b)", doc):
            return True
        if isinstance(node, ast.ClassDef):   # a warning inside one method must not deprecate the class
            return False
        return any(isinstance(n, ast.Name) and n.id in {"DeprecationWarning", "PendingDeprecationWarning"}
                   for n in ast.walk(node))

    @staticmethod
    def _export_status(ctx: dict, name: str) -> tuple[bool, str]:
        if name in ctx["reexports"] or ctx["is_root"]:
            return True, "package_root"
        if ctx["all"] is not None and name in ctx["all"]:
            return True, "__all__"
        if ctx["public_module"]:
            return True, "public_module"
        return False, ""

    def _visit(self, nodes: Iterable[ast.stmt], ctx: dict, enclosing: Optional[tuple[str, bool, str]]) -> None:
        ds: SourceSet = ctx["doc_set"]
        rel = self.rel(ds, ctx["path"])
        for node in self._flatten(nodes):
            if enclosing is None and (isinstance(node, (ast.Assign, ast.AnnAssign)) or type(node).__name__ == "TypeAlias"):
                self._visit_assignment(node, ctx, rel)
                continue
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            is_protocol = enclosing is not None and node.name in self.PROTOCOL
            if node.name.startswith("_") and not is_protocol:
                continue
            if enclosing is None and ctx["all"] is not None and node.name not in ctx["all"]:
                continue
            decos = [ast.unparse(d) for d in node.decorator_list]
            doc = ast.get_docstring(node) or ""
            purpose = self._first_line(doc)
            scoped = f"{enclosing[0]}.{node.name}" if enclosing else node.name
            exported, export_ev = (enclosing[1], enclosing[2]) if enclosing else self._export_status(ctx, node.name)
            common = dict(parent=enclosing[0] if enclosing else "", source_path=rel, source_line=node.lineno,
                          purpose=purpose, purpose_origin="docstring" if doc else "", exported=exported,
                          export_evidence=export_ev, deprecated=self._deprecated(node, doc, decos),
                          confidence=round(0.45 + (0.3 if doc else 0) + (0.1 if exported else 0), 2))
            if isinstance(node, ast.ClassDef):
                bases = {ast.unparse(b).split(".")[-1] for b in node.bases}
                kind = "enum" if bases & self.ENUM_BASES else "class"
                params, sig = self._class_ctor(node) if kind == "class" else ([], "")
                self._add(ctx, self.build(ds, ctx["module"], scoped, kind=kind, signature=sig, parameters=params,
                                          constructors=[sig] if sig else [],
                                          evidence=self.code_evidence(f"class {node.name}{sig}", rel, node.lineno,
                                                                      purpose, "docstring"), **common))
                if kind == "class":
                    self._visit(node.body, ctx, (scoped, exported, export_ev))
                continue
            last = [d.split(".")[-1] for d in decos]
            if any(x in ("setter", "deleter") for x in last):
                continue
            is_prop = any(x in ("property", "cached_property") for x in last)
            params, sig, ret = self._signature(node, bool(enclosing) and "staticmethod" not in last)
            kind = "protocol" if is_protocol else "property" if is_prop else "method" if enclosing else "function"
            self._add(ctx, self.build(ds, ctx["module"], scoped, kind=kind, signature=sig, parameters=params,
                                      return_type=ret, prerequisites=[enclosing[0]] if enclosing else [],
                                      evidence=self.code_evidence(f"def {node.name}{sig}", rel, node.lineno,
                                                                  purpose, "docstring"), **common))

    def _visit_assignment(self, node: ast.stmt, ctx: dict, rel: str) -> None:
        ds: SourceSet = ctx["doc_set"]
        if type(node).__name__ == "TypeAlias":          # Python 3.12 `type X = ...`
            name, kind, value = node.name.id, "type_alias", node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, value = node.target.id, node.value
            kind = "type_alias" if ast.unparse(node.annotation).split(".")[-1] == "TypeAlias" else "constant"
            if kind == "constant" and not self.CONST_RE.match(name):
                return
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name, kind, value = node.targets[0].id, "constant", node.value
            if not self.CONST_RE.match(name):
                return
        else:
            return
        if name.startswith("_") or (ctx["all"] is not None and name not in ctx["all"]):
            return
        exported, export_ev = self._export_status(ctx, name)
        try:
            text = ast.unparse(value) if value is not None else ""
        except Exception:
            text = ""
        sig = f"= {text[:80]}" if text else ""
        self._add(ctx, self.build(ds, ctx["module"], name, kind=kind, signature=sig, source_path=rel,
                                  source_line=node.lineno, exported=exported, export_evidence=export_ev,
                                  evidence=self.code_evidence(f"{name} {sig}".strip(), rel, node.lineno, "", ""),
                                  confidence=0.5 if exported else 0.4))

    def _class_ctor(self, node: ast.ClassDef) -> tuple[list[str], str]:
        init = next((n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
        if init is not None:
            params, sig, _ = self._signature(init, True)
            return params, sig.split(" -> ")[0]
        if any("dataclass" in ast.unparse(d) for d in node.decorator_list):
            names = [n.target.id for n in node.body if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)]
            return names, "(" + ", ".join(names) + ")"
        return [], ""

    @staticmethod
    def _add(ctx: dict, rec: ApiRecord) -> None:
        key = (rec.module, rec.name, rec.signature)
        if key not in ctx["seen"]:
            ctx["seen"].add(key)
            ctx["records"].append(rec)

    @staticmethod
    def _first_line(doc: str) -> str:
        return next((l.strip()[:240] for l in doc.splitlines() if l.strip()), "")


# --------------------------------------------------------------------------- tree-sitter helpers
_DEPRECATED_RE = re.compile(
    r"\[\[\s*(?:\w+\s*::\s*)?deprecated|__attribute__\s*\(\(\s*deprecated|__declspec\s*\(\s*deprecated"
    r"|\b[A-Z][A-Z0-9_]*DEPRECATED\w*\b|[@\\]deprecated\b|@Deprecated\b")


def _t(node: Any) -> str:
    return node.text.decode("utf-8", "replace") if node is not None else ""


def _ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _leading_comment(anchor: Any) -> tuple[str, str]:
    block, cur, prev = [], anchor, anchor.prev_sibling
    while prev is not None and prev.type in ("comment", "line_comment", "block_comment") \
            and cur.start_point[0] - prev.end_point[0] <= 1:
        block.insert(0, _t(prev))
        cur, prev = prev, prev.prev_sibling
    raw = "\n".join(block)
    cleaned = re.sub(r"(?m)^\s*(/\*+!?|\*+/|\*|///?!?|//+)\s?|\*+/\s*$", "", raw)
    for line in cleaned.splitlines():
        line = re.sub(r"^[@\\]brief\s*", "", line.strip())
        if line and not line.startswith(("@", "\\")):
            return line[:240], raw
    return "", raw


class _State:
    def __init__(self, doc_set: SourceSet, path: Path, records: list[ApiRecord], seen: set,
                 export_evidence: str, extra: Optional[dict] = None):
        self.doc_set, self.path, self.records, self.seen = doc_set, path, records, seen
        self.export_evidence = export_evidence
        self.extra = extra or {}


# --------------------------------------------------------------------------- tree-sitter extractor
class TreeSitterExtractor(FunctionExtractor):
    """C/C++ (public = declared in headers, public access, outside detail namespaces),
    JavaScript (public = exported, including `export ... from` re-exports across files),
    Java (public = `public` modifier or interface member). Inherited members are not expanded."""
    LANGS = {
        "cpp": {"grammar": "tree_sitter_cpp", "ext": (".h", ".hpp", ".hh", ".hxx", ".h++"),
                "fallback": (".cpp", ".cc", ".cxx", ".c++"), "extra_ignored": {"detail", "internal", "impl"}},
        "javascript": {"grammar": "tree_sitter_javascript", "ext": (".js", ".mjs", ".cjs"), "fallback": ()},
        "java": {"grammar": "tree_sitter_java", "ext": (".java",), "fallback": ()},
    }
    SKIP_FILE = re.compile(r"(_impl|-inl|_internal|_detail|\.min|\.test|\.spec)\.\w+$")
    MAX_FILE_BYTES = 2_000_000

    def get_functions(self, doc_set: SourceSet) -> list[ApiRecord]:
        lang = (doc_set.language or "").lower()
        cfg = self.LANGS.get(lang)
        if not cfg:
            raise ValueError(f"Unsupported language {lang!r}; supported: {sorted(self.LANGS) + ['python']}")
        root = Path(doc_set.api_root or doc_set.source_root or "")
        if not root.is_dir():
            raise ValueError("TreeSitterExtractor needs an existing api_root/source_root directory.")
        parser = self._make_parser(cfg["grammar"])
        files, used_fallback = self._files(root, cfg)
        if used_fallback:
            self.coverage["unsupported_features"].append(
                "no headers found; extracted from implementation files, so the public surface is approximate")
        self.coverage["files_found"] = len(files)
        trees: list[tuple[Path, Any]] = []
        for path in files:
            try:
                data = path.read_bytes()
            except OSError as exc:
                self.coverage["files_failed"].append(f"{self.rel(doc_set, path)}: {type(exc).__name__}")
                continue
            if len(data) > self.MAX_FILE_BYTES:
                self.coverage["files_skipped_too_large"].append(self.rel(doc_set, path))
                continue
            tree = parser.parse(data)
            self.coverage["files_parsed"] += 1
            if tree.root_node.has_error:
                self.coverage["files_with_syntax_errors"].append(self.rel(doc_set, path))
            trees.append((path, tree))
        records: list[ApiRecord] = []
        seen: set = set()
        extra = self._js_global_exports(trees) if lang == "javascript" else {}
        for path, tree in trees:
            ev = ("source_fallback" if used_fallback else "header") if lang == "cpp" else ""
            getattr(self, f"_{lang}_file")(tree.root_node, _State(doc_set, path, records, seen, ev, extra))
        return self.fold_constructors(records)

    def _files(self, root: Path, cfg: dict) -> tuple[list[Path], bool]:
        def collect(exts: tuple[str, ...]) -> list[Path]:
            return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in exts
                          and not is_ignored(p, root, cfg.get("extra_ignored", ())) and not self.SKIP_FILE.search(p.name))
        primary = collect(cfg["ext"])
        if primary or not cfg["fallback"]:
            return primary, False
        return collect(cfg["fallback"]), True

    @staticmethod
    def _make_parser(grammar_module: str):
        try:
            import importlib
            from tree_sitter import Language, Parser
            language = Language(importlib.import_module(grammar_module).language())
            try:
                return Parser(language)
            except TypeError:
                parser = Parser()
                parser.language = language
                return parser
        except (ImportError, AttributeError, TypeError) as exc:
            raise RuntimeError(f"Tree-sitter support missing. Install: pip install tree-sitter "
                               f"{grammar_module.replace('_', '-')}") from exc

    def _add(self, st: _State, module: str, name: str, kind: str, node: Any, anchor: Any, *, signature: str = "",
             params: Optional[list[str]] = None, ret: str = "", parent: str = "", header: str = "",
             export_evidence: Optional[str] = None) -> None:
        key = (module, name, signature)
        if key in st.seen:
            return
        st.seen.add(key)
        comment, raw = _leading_comment(anchor)
        ev = st.export_evidence if export_evidence is None else export_evidence
        rel = self.rel(st.doc_set, st.path)
        line = node.start_point[0] + 1
        exported = bool(ev)
        st.records.append(self.build(
            st.doc_set, module, name, kind=kind, signature=signature, parameters=params or [], return_type=ret,
            purpose=comment, purpose_origin="source_comment" if comment else "", parent=parent,
            prerequisites=[parent] if parent and kind != "constructor" else [],
            deprecated=bool(_DEPRECATED_RE.search(header + "\n" + raw)), exported=exported, export_evidence=ev,
            source_path=rel, source_line=line,
            evidence=self.code_evidence(_ws(signature or name)[:200], rel, line, comment, "source_comment"),
            confidence=round(0.4 + (0.15 if comment else 0) + (0.1 if exported else 0), 2)))

    # ---- C / C++ ---------------------------------------------------------------
    def _cpp_file(self, root: Any, st: _State) -> None:
        self._cpp_block(root, [], [], "public", st)

    def _cpp_block(self, block: Any, ns: list[str], classes: list[str], access: str, st: _State) -> None:
        for child in block.named_children:
            if child.type == "access_specifier":
                access = _t(child).strip().rstrip(":").strip()
                continue
            self._cpp_item(child, child, ns, classes, access, "", st)

    @staticmethod
    def _cpp_header(anchor: Any, body: Any) -> str:
        data = anchor.text[: max(0, body.start_byte - anchor.start_byte)] if body is not None else anchor.text[:400]
        return _ws(data.decode("utf-8", "replace"))

    def _cpp_item(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str,
                  tmpl: str, st: _State) -> None:
        t = node.type
        if t == "template_declaration":
            params = next((c for c in node.named_children if c.type == "template_parameter_list"), None)
            inner = [c for c in node.named_children if c.type not in ("template_parameter_list", "requires_clause")]
            if inner:
                self._cpp_item(inner[-1], node, ns, classes, access, _ws("template" + _t(params)), st)
        elif t == "namespace_definition":
            name, body = _t(node.child_by_field_name("name")), node.child_by_field_name("body")
            parts = name.split("::") if name else []
            if body is not None and parts and not any(p in CPP_HIDDEN or p.startswith("_") for p in parts):
                self._cpp_block(body, ns + parts, classes, "public", st)
        elif t == "linkage_specification":
            body = node.child_by_field_name("body")
            if body is not None and body.type == "declaration_list":
                self._cpp_block(body, ns, classes, access, st)
            elif body is not None:
                self._cpp_item(body, body, ns, classes, access, tmpl, st)
        elif t in ("class_specifier", "struct_specifier", "union_specifier"):
            self._cpp_class(node, anchor, ns, classes, access, tmpl, st)
        elif t == "enum_specifier":
            self._cpp_enum(node, anchor, ns, classes, access, st)
        elif t in ("function_definition", "declaration", "field_declaration"):
            self._cpp_function(node, anchor, ns, classes, access, tmpl, st)

    def _cpp_class(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str,
                   tmpl: str, st: _State) -> None:
        name_node, body = node.child_by_field_name("name"), node.child_by_field_name("body")
        if name_node is None or body is None or (classes and access != "public"):
            return
        name = _ws(_t(name_node))
        if "<" in name or name.startswith("_") or name in CPP_HIDDEN:
            return
        bases = next((_ws(_t(c)) for c in node.named_children if c.type == "base_class_clause"), "")
        kw = node.type.split("_")[0]
        self._add(st, "::".join(ns), "::".join(classes + [name]), "class", node, anchor,
                  signature=_ws(f"{tmpl} {kw} {name} {bases}"), parent="::".join(classes),
                  header=self._cpp_header(anchor, body))
        self._cpp_block(body, ns, classes + [name], "private" if node.type == "class_specifier" else "public", st)

    def _cpp_enum(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str, st: _State) -> None:
        name_node, body = node.child_by_field_name("name"), node.child_by_field_name("body")
        if name_node is None or body is None or (classes and access != "public"):
            return
        header = self._cpp_header(anchor, body)
        self._add(st, "::".join(ns), "::".join(classes + [_ws(_t(name_node))]), "enum", node, anchor,
                  signature=header[:200], parent="::".join(classes), header=header)

    def _cpp_function(self, node: Any, anchor: Any, ns: list[str], classes: list[str], access: str,
                      tmpl: str, st: _State) -> None:
        typ = node.child_by_field_name("type")
        if typ is not None and typ.type in ("class_specifier", "struct_specifier", "union_specifier", "enum_specifier") \
                and typ.child_by_field_name("body") is not None:
            self._cpp_item(typ, typ, ns, classes, access, tmpl, st)
        if classes and access != "public":
            return
        if re.match(r"\s*(friend|using|typedef|static_assert)\b", _t(node)):
            return
        body = node.child_by_field_name("body")
        if body is not None and body.type == "delete_method_clause":
            return
        header = self._cpp_header(anchor, body)
        if re.search(r"=\s*delete\s*;?\s*$", header):
            return
        for d in node.children_by_field_name("declarator"):
            fd = self._cpp_func_declarator(d)
            inner = fd.child_by_field_name("declarator") if fd is not None else None
            if inner is None or inner.type not in ("identifier", "field_identifier"):
                continue
            name = _t(inner)
            if name.startswith("_") or name in CPP_HIDDEN:
                continue
            is_ctor = bool(classes) and typ is None and name == classes[-1]
            kind = "constructor" if is_ctor else "method" if classes else "function"
            ret = _t(typ) if typ is not None else ""
            trailing = next((c for c in fd.named_children if c.type == "trailing_return_type"), None)
            if trailing is not None and ret == "auto":
                ret = _ws(_t(trailing)).lstrip("-> ")
            dtext = _ws(_t(d))
            lead = re.match(r"[*&\s]+", dtext)
            if lead and ret:
                ret += lead.group().replace(" ", "")
            self._add(st, "::".join(ns), "::".join(classes + [name]), kind, node, anchor,
                      signature=_ws(f"{tmpl} {ret} {dtext}")[:300], params=self._cpp_params(fd), ret=ret,
                      parent="::".join(classes), header=header)

    @staticmethod
    def _cpp_func_declarator(d: Any) -> Any:
        while d is not None:
            if d.type == "function_declarator":
                return d
            if d.type in ("pointer_declarator", "reference_declarator", "parenthesized_declarator",
                          "attributed_declarator"):
                d = d.child_by_field_name("declarator") or next(
                    (c for c in d.named_children if c.type.endswith("declarator")), None)
            else:
                return None
        return None

    @staticmethod
    def _cpp_params(fd: Any) -> list[str]:
        plist = fd.child_by_field_name("parameters")
        out = []
        for c in (plist.named_children if plist is not None else []):
            if c.type in ("parameter_declaration", "optional_parameter_declaration", "variadic_parameter_declaration"):
                s = _ws(_t(c))
                if s != "void":
                    out.append(s)
        return out

    # ---- JavaScript ----------------------------------------------------------------
    _JS_FUNCS = {"arrow_function", "function_expression", "function", "generator_function"}

    @staticmethod
    def _js_resolve(base: Path, spec: str) -> Optional[Path]:
        if not spec.startswith("."):
            return None
        target = (base.parent / spec).resolve()
        for cand in (target, *(Path(str(target) + e) for e in (".js", ".mjs", ".cjs")),
                     target / "index.js", target / "index.mjs"):
            if cand.is_file():
                return cand
        return None

    def _js_global_exports(self, trees: list[tuple[Path, Any]]) -> dict:
        """Pass 1: `export { a } from './b'` and `export * from './c'` across files."""
        named: dict[Path, set[str]] = defaultdict(set)
        star: set[Path] = set()
        for path, tree in trees:
            for child in tree.root_node.named_children:
                if child.type != "export_statement":
                    continue
                src = child.child_by_field_name("source")
                if src is None:
                    continue
                target = self._js_resolve(path, _t(src).strip("'\"`"))
                if target is None:
                    self.coverage["unsupported_features"].append(
                        f"{path.name}: re-export from {_t(src)} not resolved (external package or unknown path)")
                    continue
                clause = next((c for c in child.named_children if c.type == "export_clause"), None)
                if clause is None:
                    star.add(target)
                else:
                    named[target] |= {_t(s.child_by_field_name("name")) for s in clause.named_children
                                      if s.child_by_field_name("name") is not None}
        return {"named": named, "star": star}

    def _js_decls(self, node: Any) -> Iterable[tuple[str, str, Any]]:
        if node is None:
            return
        if node.type in ("function_declaration", "generator_function_declaration"):
            yield _t(node.child_by_field_name("name")), "function", node
        elif node.type == "class_declaration":
            yield _t(node.child_by_field_name("name")), "class", node
        elif node.type in ("lexical_declaration", "variable_declaration"):
            for d in node.named_children:
                val = d.child_by_field_name("value") if d.type == "variable_declarator" else None
                if val is not None and val.type in self._JS_FUNCS:
                    yield _t(d.child_by_field_name("name")), "function", val
                elif val is not None and val.type == "class":
                    yield _t(d.child_by_field_name("name")), "class", val

    @staticmethod
    def _js_params(item: Any) -> list[str]:
        plist = item.child_by_field_name("parameters")
        if plist is None:
            single = item.child_by_field_name("parameter")
            return [_ws(_t(single))] if single is not None else []
        return [_ws(_t(c)) for c in plist.named_children]

    def _javascript_file(self, root: Any, st: _State) -> None:
        top: dict[str, tuple[str, Any, Any]] = {}
        exported: dict[str, str] = {}
        resolved = st.path.resolve()
        for name in st.extra.get("named", {}).get(resolved, ()):
            exported[name] = "export_statement"
        star = resolved in st.extra.get("star", set())
        for child in root.named_children:
            node, is_exp = child, False
            if child.type == "export_statement":
                is_exp, node = True, child.child_by_field_name("declaration")
                if node is None:
                    if child.child_by_field_name("source") is None:
                        for c in child.named_children:
                            if c.type == "export_clause":
                                for s in c.named_children:
                                    if s.child_by_field_name("name") is not None:
                                        exported[_t(s.child_by_field_name("name"))] = "export_statement"
                    continue
            for name, kind, item in self._js_decls(node):
                top.setdefault(name, (kind, item, child))
                if is_exp:
                    exported[name] = "export_statement"
            if node.type == "expression_statement" and node.named_children and \
                    node.named_children[0].type == "assignment_expression":
                e = node.named_children[0]
                left, right = _t(e.child_by_field_name("left")), e.child_by_field_name("right")
                m = re.fullmatch(r"(?:module\.)?exports\.(\w+)", left)
                if m and right is not None and right.type in self._JS_FUNCS:
                    top.setdefault(m.group(1), ("function", right, child))
                    exported[m.group(1)] = "export_statement"
                elif left == "module.exports" and right is not None:
                    if right.type == "identifier":
                        exported[_t(right)] = "export_statement"
                    for p in right.named_children if right.type == "object" else []:
                        val = p.child_by_field_name("value") if p.type == "pair" else p
                        if val is not None and val.type in ("identifier", "shorthand_property_identifier"):
                            exported[_t(val)] = "export_statement"
        for name, (kind, item, anchor) in top.items():
            if star and name not in exported:
                exported[name] = "export_statement"
            if name not in exported or name.startswith(("_", "#")):
                continue
            params = self._js_params(item) if kind == "function" else []
            self._add(st, "", name, kind, item, anchor,
                      signature=f"({', '.join(params)})" if kind == "function" else f"class {name}",
                      params=params, header=_t(anchor)[:300], export_evidence=exported[name])
            body = item.child_by_field_name("body")
            for m in (body.named_children if kind == "class" and body is not None else []):
                mname = _t(m.child_by_field_name("name"))
                if m.type != "method_definition" or not mname or mname.startswith(("_", "#")):
                    continue
                mp = self._js_params(m)
                self._add(st, "", f"{name}.{mname}", "constructor" if mname == "constructor" else "method", m, m,
                          signature=f"{mname}({', '.join(mp)})", params=mp, parent=name, header=_t(m)[:200],
                          export_evidence=exported[name])

    # ---- Java ---------------------------------------------------------------------
    _JAVA_TYPES = {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
                   "annotation_type_declaration"}

    def _java_file(self, root: Any, st: _State) -> None:
        pkg = next((_ws(_t(c)).removeprefix("package").rstrip(";").strip()
                    for c in root.named_children if c.type == "package_declaration"), "")
        for c in root.named_children:
            self._java_type(c, pkg, [], False, st)

    def _java_type(self, node: Any, pkg: str, classes: list[str], in_interface: bool, st: _State) -> None:
        if node.type not in self._JAVA_TYPES:
            return
        mods = _t(next((c for c in node.named_children if c.type == "modifiers"), None))
        if "public" not in mods and not in_interface:
            return   # package-private and private types are not public API
        name, body = _t(node.child_by_field_name("name")), node.child_by_field_name("body")
        scoped = ".".join(classes + [name])
        header = self._cpp_header(node, body)    # text before the body only: never a method's parentheses
        self._add(st, pkg, scoped, "enum" if node.type == "enum_declaration" else "class", node, node,
                  signature=header[:200], parent=".".join(classes), header=header,
                  export_evidence="interface_member" if in_interface else "public_modifier")
        is_iface = node.type == "interface_declaration"
        for m in (body.named_children if body is not None else []):
            if m.type in self._JAVA_TYPES:
                self._java_type(m, pkg, classes + [name], is_iface, st)
            elif m.type in ("method_declaration", "constructor_declaration"):
                mm = _t(next((c for c in m.named_children if c.type == "modifiers"), None))
                if "public" not in mm and not (is_iface and "private" not in mm):
                    continue
                mname = _t(m.child_by_field_name("name"))
                plist = m.child_by_field_name("parameters")
                params = [_ws(_t(c)) for c in (plist.named_children if plist is not None else [])]
                ret = _t(m.child_by_field_name("type"))
                self._add(st, pkg, f"{scoped}.{mname}",
                          "constructor" if m.type == "constructor_declaration" else "method", m, m,
                          signature=_ws(f"{ret} {mname}({', '.join(params)})"), params=params, ret=ret,
                          parent=scoped, header=mm,
                          export_evidence="public_modifier" if "public" in mm else "interface_member")


# --------------------------------------------------------------------------- docs
class DocEnricher:
    """Attach documentation excerpts as evidence, one page at a time.

    Matching: qualified name (module.Class.method / ns::fn) or scoped name (Class.method) always;
    bare call syntax `name(` or a CamelCase class name only when the short name is unique among the
    extracted records and is not a generic verb. Sentences that mention many APIs are rejected.
    A description is never overwritten: docs only fill an empty purpose, and every excerpt is kept
    as Evidence carrying the exact page URL it came from.
    """
    GENERIC = {"get", "set", "run", "open", "close", "read", "write", "add", "remove", "update", "create",
               "delete", "find", "load", "save", "start", "stop", "init", "new", "make", "call", "apply",
               "check", "parse", "list", "put", "send", "main", "test", "size", "data", "value", "name",
               "reset", "clear", "next", "connect", "execute", "process", "handle", "build", "format"}

    def __init__(self, min_length: int = 20, max_length: int = 240, max_names: int = 2, max_per_record: int = 3):
        self.min_length, self.max_length = min_length, max_length
        self.max_names, self.max_per_record = max_names, max_per_record

    def _patterns(self, r: ApiRecord, unique_short: bool) -> list[re.Pattern]:
        scoped = re.escape(r.name).replace(r"\.", r"(?:\.|::)").replace("::", r"(?:\.|::)")
        pats = [re.compile(rf"(?<![\w.:]){re.escape(r.module)}(?:\.|::){scoped}\b")] if r.module else []
        if r.parent or "." in r.name or "::" in r.name:
            pats.append(re.compile(rf"(?<![\w.:]){scoped}\b"))
        short = short_name(r.name)
        if unique_short and short.lower() not in self.GENERIC and len(short) >= 4:
            if r.kind in ("class", "enum") and short[0].isupper():
                pats.append(re.compile(rf"(?<![\w.:]){re.escape(short)}\b"))
            elif not r.parent:
                pats.append(re.compile(rf"(?<![\w.:]){re.escape(short)}\s*\("))
        return pats

    def enrich_page(self, records: list[ApiRecord], text: str, source_type: str, url: str = "",
                    version_match: str = "unknown", revision: str = "") -> int:
        sentences: list[tuple[str, str]] = []           # (sentence, nearest heading)
        heading = ""
        for line in text.splitlines():
            line = line.strip().lstrip("#").strip()
            if not line:
                continue
            if len(line) < 80 and not line.endswith((".", ":", ";", "!", "?")):
                heading = line[:120]
            for s in re.split(r"(?<=[.!?])\s+", line):
                s = s.strip()
                if self.min_length <= len(s) <= self.max_length:
                    sentences.append((s, heading))
        shorts = Counter(short_name(r.name).lower() for r in records)
        crowd = [(s, h, len(set(re.findall(r"[A-Za-z_]\w*", s.lower())) & set(shorts))) for s, h in sentences]
        hits = 0
        for r in records:
            pats = self._patterns(r, shorts[short_name(r.name).lower()] == 1)
            if not pats:
                continue
            matches = sorted((c, len(s), s, h) for s, h, c in crowd
                             if c <= self.max_names and any(p.search(s) for p in pats))
            for _, _, s, h in matches[: self.max_per_record]:
                r.evidence.append(Evidence(source_type, excerpt=s, source_url=url, location=h,
                                           api_id=r.api_id, revision=revision, version_match=version_match))
            if matches:
                hits += 1
                if not r.purpose:
                    r.purpose, r.purpose_origin = matches[0][2], source_type
                if source_type == "official_docs":
                    r.confidence = max(r.confidence, 0.85 if version_match != "mismatch" else 0.6)
                    if url and not r.doc_url:
                        r.doc_url = url
        return hits

    def enrich(self, records: list[ApiRecord], official_doc_text: str, official_doc_url: str = "") -> list[ApiRecord]:
        """Backwards-compatible single-page call; the caller vouches that the URL is official."""
        self.enrich_page(records, official_doc_text, "official_docs" if official_doc_url else "supplied_docs",
                         official_doc_url)
        return records


def fetch_sphinx_inventory(client: HttpClient, base_url: str) -> dict[str, str]:
    """Parse Sphinx objects.inv -> {qualified python name: url}."""
    base = base_url.rstrip("/") + "/"
    raw = client.get(base + "objects.inv", "application/octet-stream")
    pos = 0
    for _ in range(4):
        pos = raw.index(b"\n", pos) + 1
    out = {}
    for line in zlib.decompress(raw[pos:]).decode("utf-8", "replace").splitlines():
        m = re.match(r"^(.+?)\s+py:(\S+)\s+-?\d+\s+(\S+)\s+", line)
        if m:
            out[m.group(1)] = base + m.group(3).replace("$", m.group(1))
    return out


# --------------------------------------------------------------------------- usage mining
_CALL_RE = re.compile(r"([A-Za-z_]\w*)\s*(?:<[^<>;(){}]*>)?\s*\(")
_TOKEN_RE = re.compile(r"[A-Za-z_]\w*")
_KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "catch", "function", "def", "print", "assert",
             "super", "this", "self", "typeof", "new", "delete", "static_cast", "dynamic_cast", "const_cast",
             "reinterpret_cast", "decltype", "alignof", "with", "elif", "except", "lambda", "class",
             "main", "__init__"}   # entry-point names: present in nearly every test file, never evidence


@dataclass
class Usage:
    counts: Counter = field(default_factory=Counter)        # "name": call count; "tok:name": identifier count
    sites: dict = field(default_factory=lambda: defaultdict(list))

    def add_text(self, text: str, path: str = "", keep_sites: bool = True) -> None:
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in _CALL_RE.finditer(line):
                n = m.group(1).lower()
                if n in _KEYWORDS:
                    continue
                self.counts[n] += 1
                if keep_sites and path and len(self.sites[n]) < 3:
                    self.sites[n].append((path, lineno, line.strip()[:160]))
            for tok in _TOKEN_RE.findall(line):
                key = "tok:" + tok.lower()
                self.counts[key] += 1
                if keep_sites and path and tok[:1].isupper() and len(self.sites[key]) < 3:
                    self.sites[key].append((path, lineno, line.strip()[:160]))

    def has_calls(self) -> bool:
        return any(not k.startswith("tok:") for k in self.counts)


def count_usage(text: str, counter: Counter) -> Counter:   # backwards-compatible helper
    Usage(counts=counter).add_text(text, keep_sites=False)
    return counter


class UsageMiner:
    """tests/ and examples/ are excluded from extraction but are the best evidence of real usage."""
    DIRS = {"tests", "test", "_tests", "examples", "example", "samples", "demo", "demos", "docs"}
    EXTS = {"python": (".py", ".rst", ".md"), "cpp": (".cpp", ".cc", ".cxx", ".h", ".hpp", ".md", ".rst"),
            "javascript": (".js", ".mjs", ".ts", ".md"), "java": (".java", ".md")}

    def mine(self, root: Path, language: str, max_files: int = 400, max_bytes: int = 400_000) -> Usage:
        dirs = sorted(p for p in root.rglob("*") if p.is_dir() and p.name in self.DIRS
                      and not {".git", "node_modules"} & set(p.relative_to(root).parts))
        return self.mine_paths(dirs, root, language, max_files, max_bytes)

    def mine_paths(self, paths: Iterable[Path], root: Path, language: str, max_files: int = 400,
                   max_bytes: int = 400_000) -> Usage:
        usage = Usage()
        exts, n = self.EXTS.get(language, ()), 0
        for d in paths:
            for f in ([d] if d.is_file() else sorted(d.rglob("*"))):
                if n >= max_files:
                    return usage
                if f.is_file() and f.suffix in exts and f.stat().st_size <= max_bytes:
                    try:
                        usage.add_text(f.read_text(encoding="utf-8", errors="replace"), f.relative_to(root).as_posix())
                        n += 1
                    except (OSError, ValueError):
                        continue
        return usage

    def mine_for(self, src: "SourceSet") -> Usage:
        """Scope usage mining to the library's own tests/examples, never a shared parent directory."""
        root = Path(src.source_root or "")
        if not root.is_dir():
            return Usage()
        if src.is_stdlib:   # CPython keeps a module's tests in Lib/test/test_<name>[.py|/]
            top = src.library.split(".")[0]
            return self.mine_paths(sorted((root / "test").glob(f"test_{top}*")), root, src.language)
        installed = src.provenance == "installed_distribution" or \
            bool({"site-packages", "dist-packages"} & set(root.parts))
        if installed and src.api_root and Path(src.api_root).resolve() != root.resolve():
            api = Path(src.api_root)   # site-packages: look only inside the package itself
            return self.mine(api, src.language) if api.is_dir() else Usage()
        return self.mine(root, src.language)


# --------------------------------------------------------------------------- ranking
LIFECYCLE = {"open": ("close",), "connect": ("disconnect", "close"), "start": ("stop", "shutdown"),
             "begin": ("end", "commit", "rollback"), "acquire": ("release",), "lock": ("unlock",),
             "init": ("cleanup", "shutdown", "deinit", "free", "destroy", "terminate"),
             "initialize": ("finalize", "shutdown", "cleanup", "terminate"), "create": ("destroy", "free", "release"),
             "alloc": ("free",), "subscribe": ("unsubscribe",), "attach": ("detach",), "login": ("logout",),
             "__enter__": ("__exit__",), "__aenter__": ("__aexit__",)}


def lifecycle_counterparts(name: str) -> list[str]:
    """open_file -> close_file, openFile -> closeFile, curl_easy_init -> curl_easy_cleanup."""
    out = []
    for verb, cps in LIFECYCLE.items():
        if name == verb:
            out += list(cps)
            continue
        if verb.startswith("_"):
            continue
        for v, case in ((verb, str.lower), (verb.capitalize(), str.capitalize)):
            pat = re.compile(rf"(^|_){re.escape(v)}(?=_|$|[A-Z0-9])")
            if pat.search(name):
                out += [pat.sub(lambda m, c=cp: m.group(1) + case(c), name, count=1) for cp in cps]
    return out


class Ranker:
    """Two stages: (1) eligibility by evidence level, (2) transparent scoring with written reasons.

    Signals: real usage (tests/examples/tutorials), documentation source quality (not length),
    structural role, and *why* the item is public (package root / __all__ / header beats "lives in a
    public-looking module"). Weights are re-normalised over the signals that exist. Importance and
    stage are relative to the selected set. Parents and lifecycle partners (open -> close) are added
    with an explicit reason. The planner owns the real curriculum; these are proposals.
    """
    LEVELS = {"weak": 0, "moderate": 1, "strong": 2}
    FOUND = {"class": 1.0, "enum": 0.7, "function": 0.75, "method": 0.45, "protocol": 0.4,
             "property": 0.3, "type_alias": 0.3, "constant": 0.2}
    PUB = {"package_root": 1.0, "__all__": 1.0, "header": 1.0, "export_statement": 1.0,
           "public_modifier": 1.0, "interface_member": 1.0, "public_module": 0.7, "source_fallback": 0.5}

    def __init__(self, minutes_per_item: int = 15, freq_weight: float = 0.45, doc_weight: float = 0.25,
                 foundational_weight: float = 0.20, public_api_weight: float = 0.10):
        self.minutes_per_item = max(5, int(minutes_per_item))
        self.w = {"freq": freq_weight, "doc": doc_weight, "found": foundational_weight, "pub": public_api_weight}

    @staticmethod
    def evidence_level(r: ApiRecord) -> str:
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types or r.usage_count > 0 or r.examples:
            return "strong"
        if types & {"docstring", "source_comment", "unverified_docs", "supplied_docs"}:
            return "moderate"
        return "weak"

    @staticmethod
    def doc_score(r: ApiRecord) -> float:
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types:
            return 1.0
        if types & {"docstring", "source_comment"}:
            return 0.6
        return 0.4 if types & {"unverified_docs", "supplied_docs"} else 0.0

    def select_core(self, records: list[ApiRecord], limit: int = 20, usage: Optional[Any] = None,
                    include_deprecated: bool = False, min_evidence: str = "weak") -> list[ApiRecord]:
        if limit <= 0 or not records:
            return []
        if isinstance(usage, Counter):
            usage = Usage(counts=usage)
        usage = usage or Usage()
        share = Counter(short_name(r.name).lower() for r in records)

        def use(r: ApiRecord) -> float:
            n = short_name(r.name).lower()
            calls, toks = usage.counts.get(n, 0), usage.counts.get("tok:" + n, 0)
            return (max(calls, 0.5 * toks) if r.kind in ("class", "enum") else calls) / share[n]

        # stage 1: evidence. Usage is only attributed exactly when the short name is unique.
        for r in records:
            n = short_name(r.name).lower()
            r.usage_count = int(round(use(r)))
            if share[n] == 1 and not r.examples:
                key = ("tok:" + n) if r.kind in ("class", "enum") else n
                r.examples = [Evidence("usage_example", excerpt=line, source_path=p, line=ln, api_id=r.api_id,
                                       location="matched by name")
                              for p, ln, line in usage.sites.get(key, [])[:2]]
            r.evidence_level = self.evidence_level(r)
        floor = self.LEVELS.get(min_evidence, 0)
        pool = [r for r in records if (include_deprecated or not r.deprecated)
                and self.LEVELS[r.evidence_level] >= floor]

        # stage 2: scoring
        raw = {id(r): use(r) for r in pool}
        max_use = max(raw.values(), default=0)
        weights = dict(self.w)
        if max_use == 0:
            weights["freq"] = 0.0
        total = sum(weights.values()) or 1.0
        scored = []
        for r in pool:
            parts = {"freq": raw[id(r)] / max_use if max_use else 0.0, "doc": self.doc_score(r),
                     "found": self.FOUND.get(r.kind, 0.5) / (1.0 + 0.25 * len(r.prerequisites)),
                     "pub": self.PUB.get(r.export_evidence, 0.2)}
            scored.append((sum(weights[k] * parts[k] for k in parts) / total, r))
        scored.sort(key=lambda p: (-p[0], p[1].qualified_name, p[1].signature))
        chosen = [r for _, r in scored[:limit]]

        by_key = {(r.module, r.name): r for r in records}
        picked = {(r.module, r.name) for r in chosen}
        stage_idx: dict[tuple[str, str], int] = {}
        n_sel = len(chosen)
        for rank, r in enumerate(chosen):
            r.importance = max(1, 5 - (5 * rank) // max(n_sel, 1))
            stage_idx[(r.module, r.name)] = 0 if rank < n_sel * 0.4 else 1 if rank < n_sel * 0.75 else 2
            r.selection_reasons = self._reasons(r, rank + 1)
        for r in chosen:
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None and (p.module, p.name) in stage_idx:
                stage_idx[(r.module, r.name)] = max(stage_idx[(r.module, r.name)], stage_idx[(p.module, p.name)])

        result = list(chosen)

        def add_extra(extra: ApiRecord, stage: int, reason: str, importance: int) -> None:
            k = (extra.module, extra.name)
            if k in picked:
                return
            picked.add(k)
            extra.importance = importance
            extra.selection_reasons = [reason] + self._reasons(extra, None)
            stage_idx[k] = stage
            result.append(extra)

        for r in list(chosen):                   # enclosing classes of selected members
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None:
                kids = [stage_idx[(c.module, c.name)] for c in chosen if c.parent == p.name and c.module == p.module]
                add_extra(p, min(kids), f"prerequisite: enclosing class of {r.name}", r.importance)
        for r in list(result):                   # lifecycle partners
            sep = "::" if "::" in r.name or "::" in r.parent else "."
            for cp in lifecycle_counterparts(short_name(r.name)):
                cand = by_key.get((r.module, f"{r.parent}{sep}{cp}" if r.parent else cp))
                if cand is not None and (include_deprecated or not cand.deprecated):
                    add_extra(cand, stage_idx[(r.module, r.name)],
                              f"lifecycle partner of {r.name}: teaches correct cleanup", r.importance)
                    break
        for r in result:
            r.stage = STAGES[stage_idx[(r.module, r.name)]]
            r.minutes = self._estimate_minutes(r)

        rank_of = {id(r): i for i, r in enumerate(result)}
        ordered, emitted = [], set()

        def emit(r: ApiRecord) -> None:
            if (r.module, r.name) in emitted:
                return
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None and (p.module, p.name) in picked:
                emit(p)
            emitted.add((r.module, r.name))
            ordered.append(r)
        for r in sorted(result, key=lambda r: (stage_idx[(r.module, r.name)], rank_of[id(r)])):
            emit(r)
        return ordered

    @staticmethod
    def _reasons(r: ApiRecord, rank: Optional[int]) -> list[str]:
        out = [f"ranked #{rank} of the scored candidates"] if rank else []
        if r.usage_count:
            out.append(f"called {r.usage_count}x in tests/examples/tutorials")
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types:
            out.append("described in trusted official documentation")
        elif types & {"docstring", "source_comment"}:
            out.append("documented in source")
        elif types & {"unverified_docs", "supplied_docs"}:
            out.append("mentioned in documentation from an unverified source")
        if r.export_evidence in ("package_root", "__all__", "export_statement", "header", "public_modifier"):
            out.append(f"declared public ({r.export_evidence})")
        if r.kind == "class" and r.constructors:
            out.append("entry point: users construct it directly")
        if r.evidence_level == "weak":
            out.append("WEAK EVIDENCE: declaration only, no docs or usage found")
        return out

    def _estimate_minutes(self, r: ApiRecord) -> int:
        complexity = len(r.parameters) + 2 * len(r.prerequisites) + (2 if r.kind == "class" else 0)
        return max(5, min(60, self.minutes_per_item + 3 * complexity))


# --------------------------------------------------------------------------- orchestration
class LibraryResearcher:
    """One call: library name (+ language, optional version) -> ResearchResult."""
    def __init__(self, client: Optional[HttpClient] = None, workdir: Optional[str] = None,
                 resolver: Optional[RepositoryResolver] = None, ranker: Optional[Ranker] = None,
                 enricher: Optional[DocEnricher] = None, url_templates: Optional[dict[str, str]] = None):
        self.client = client or HttpClient()
        self.resolver = resolver or RepositoryResolver(self.client)
        self.ranker, self.enricher = ranker or Ranker(), enricher or DocEnricher()
        self.workdir = workdir
        self.url_templates = url_templates or {}

    def research(self, library: str, language: str, *, version: Optional[str] = None,
                 source_root: Optional[str] = None, repository: Optional[str] = None, ref: Optional[str] = None,
                 limit: int = 20, tutorial_urls: tuple[str, ...] = (), tutorial_text: str = "",
                 official_doc_urls: tuple[str, ...] = (), official_doc_text: str = "",
                 trusted_doc_hosts: tuple[str, ...] = (), docs_base_url: str = "",
                 include_deprecated: bool = False, min_evidence: str = "weak") -> ResearchResult:
        language = normalize_language(language)
        if language not in TreeSitterExtractor.LANGS and language != "python":
            raise ValueError(f"Unsupported language {language!r}. Supported: cpp (c/c++), python, javascript, java.")
        lims: list[Limitation] = []

        def L(code: str, severity: str, message: str) -> None:
            lims.append(Limitation(code, severity, message))

        src = self._acquire(library, language, version, source_root, repository, ref, L)
        src.requested_version = version
        src.url_template = self.url_templates.get(library, "")
        root = Path(src.source_root)
        name, manifest_version, project_urls = read_manifest(root) if root.is_dir() else (None, None, [])
        src.manifest_name = name
        if name and name.lower().replace("_", "-") != library.lower().replace("_", "-"):
            L("manifest_name_mismatch", "warning",
              f"Manifest name {name!r} differs from requested {library!r}; confirm this is the right project.")
        self._verify_version(src, version, manifest_version)
        src.trusted_doc_hosts = sorted(set(src.trusted_doc_hosts)
                                       | set(trusted_hosts_from_urls(project_urls + [src.repository_url]))
                                       | {h.lower() for h in trusted_doc_hosts}
                                       | ({"docs.python.org"} if src.is_stdlib else set()))
        src.api_root = src.api_root or str(detect_api_root(root, library, language))

        extractor: FunctionExtractor = PythonExtractor() if language == "python" else TreeSitterExtractor()
        records = extractor.get_functions(src)
        coverage = dict(extractor.coverage)
        extracted_total = len(records)
        self._assign_ids(records, src)
        if not records:
            L("no_declarations", "error", f"No API declarations extracted from {src.api_root}; check language/api root.")
        for f in coverage["files_failed"][:10]:
            L("parse_failed", "warning", f"Could not parse {f}")
        if coverage["files_with_syntax_errors"]:
            L("syntax_errors", "warning", f"{len(coverage['files_with_syntax_errors'])} file(s) parsed with syntax "
              "errors; declarations near the errors may be missing")
        if coverage["files_skipped_too_large"]:
            L("files_too_large", "warning", f"Skipped {len(coverage['files_skipped_too_large'])} oversized file(s)")
        for feat in coverage["unsupported_features"][:10]:
            L("unsupported_feature", "warning", feat)

        # documentation: one page at a time so every excerpt keeps the URL it came from
        doc_hits = 0
        if official_doc_text.strip():
            doc_hits += self.enricher.enrich_page(records, official_doc_text, "supplied_docs", revision=src.revision)
            L("supplied_docs", "info", "official_doc_text has no URL, so its excerpts are labelled 'supplied_docs', "
              "not 'official_docs'.")
        for url in official_doc_urls:
            try:
                text = self.client.fetch_text(url)
            except (RuntimeError, ValueError) as exc:
                L("doc_fetch_failed", "warning", str(exc))
                continue
            trusted = is_trusted_doc(url, src.trusted_doc_hosts)
            vmatch = doc_version_match(url, src.version if not src.is_stdlib else
                                       ".".join(src.interpreter_version.split(".")[:2]))
            if not trusted:
                L("doc_untrusted", "warning", f"{url} is not on a trusted documentation host "
                  f"({', '.join(src.trusted_doc_hosts) or 'none known'}); excerpts are labelled 'unverified_docs'. "
                  "Pass trusted_doc_hosts to confirm it.")
            if vmatch == "mismatch":
                L("doc_version_mismatch", "warning", f"{url} appears to document a different version than {src.version}.")
            elif vmatch == "unknown" and src.version:
                L("doc_version_unknown", "info", f"Could not confirm that {url} documents version {src.version}.")
            doc_hits += self.enricher.enrich_page(records, text, "official_docs" if trusted else "unverified_docs",
                                                  url, vmatch, src.revision)
        if not official_doc_urls and not official_doc_text.strip():
            L("no_docs", "info", "No documentation supplied; descriptions come from docstrings/comments only.")
        if docs_base_url and language == "python":
            if is_trusted_doc(docs_base_url, src.trusted_doc_hosts):
                try:
                    inv = fetch_sphinx_inventory(self.client, docs_base_url)
                    for r in records:
                        r.doc_url = inv.get(r.qualified_name, r.doc_url)
                except (RuntimeError, ValueError, zlib.error) as exc:
                    L("sphinx_inventory_failed", "warning", f"Sphinx inventory unavailable: {exc}")
            else:
                L("doc_untrusted", "warning", f"docs_base_url {docs_base_url} is not trusted; inventory not used.")

        usage = UsageMiner().mine_for(src)
        if tutorial_text.strip():
            usage.add_text(tutorial_text, "tutorial_text")
        for url in tutorial_urls:
            try:
                usage.add_text(self.client.fetch_text(url), url)
            except (RuntimeError, ValueError) as exc:
                L("tutorial_fetch_failed", "warning", str(exc))
        if not usage.has_calls():
            L("no_usage_evidence", "warning", "No usage found in tests/examples/tutorials: ranking uses structure "
              "and documentation only, so importance is not evidence-based.")

        core = self.ranker.select_core(records, limit, usage, include_deprecated, min_evidence)
        weak = sum(r.evidence_level == "weak" for r in core)
        if core and weak == len(core):
            L("all_weak_evidence", "warning", "Every selected API has declaration-only evidence; treat the order as "
              "a structural guess.")
        elif weak:
            L("some_weak_evidence", "info", f"{weak} of {len(core)} selected APIs have declaration-only evidence.")
        missing = sum(not r.purpose for r in core)
        if missing:
            L("missing_descriptions", "info", f"{missing} of {len(core)} selected API items have no description.")

        status = self._status(src, version, records, lims, L)
        coverage |= {"records_matched_in_docs": doc_hits,
                     "usage_call_names": sum(1 for k in usage.counts if not k.startswith("tok:"))}
        return ResearchResult(core, lims, src, status, extracted_total, coverage)

    # -- helpers -----------------------------------------------------------------
    @staticmethod
    def _assign_ids(records: list[ApiRecord], src: SourceSet) -> None:
        dup = Counter(r.qualified_name for r in records)
        for r in records:
            r.api_id = f"{src.language}:{r.qualified_name}"
            if dup[r.qualified_name] > 1:
                r.api_id += "#" + hashlib.sha1(r.signature.encode()).hexdigest()[:8]
            for e in r.evidence:
                e.api_id, e.revision = r.api_id, src.revision

    @staticmethod
    def _status(src: SourceSet, version: Optional[str], records: list[ApiRecord],
                lims: list[Limitation], L: Any) -> str:
        if not records or any(l.severity == "error" for l in lims):
            return "incomplete"
        pinned = bool(src.commit) or (src.provenance == "installed_distribution" and bool(src.version)) or \
            (src.is_stdlib and bool(src.interpreter_version))
        if not pinned:
            L("unpinned_revision", "warning", "No commit, distribution version or interpreter version recorded; "
              "results are not reproducible.")
        if version and not src.version_verified:
            L("version_unverified", "error", f"Requested version {version} could not be verified from the source.")
            return "unverified"
        return "verified" if pinned else "unverified"

    def _acquire(self, library: str, language: str, version: Optional[str], source_root: Optional[str],
                 repository: Optional[str], ref: Optional[str], L: Any) -> SourceSet:
        if source_root:
            root = Path(source_root).resolve()
            if not root.is_dir():
                raise FileNotFoundError(f"Source directory does not exist: {root}")
            commit = ""
            if (root / ".git").exists():
                try:
                    commit = _git(["-C", str(root), "rev-parse", "HEAD"], timeout=15)
                    if _git(["-C", str(root), "status", "--porcelain", "--untracked-files=no"], timeout=15):
                        L("dirty_worktree", "warning", "Local checkout has uncommitted changes; the commit hash does "
                          "not fully describe the analysed source.")
                except RuntimeError:
                    pass
            return SourceSet(library, language, str(root), repository_url=repository or "", ref=ref or "",
                             commit=commit, provenance="git_commit" if commit else "local_directory")
        if language == "python" and repository is None:
            installed = self._find_installed_python(library)
            if installed is not None:
                if version and installed.version and not installed.is_stdlib and \
                        not versions_equal(installed.version, version):
                    raise ValueError(f"{library} {installed.version} is installed but {version} was requested; "
                                     "pass repository=... to fetch the requested version.")
                installed.version_verified = bool(version and installed.version and not installed.is_stdlib
                                                  and versions_equal(installed.version, version))
                return installed
            L("not_installed", "info", "Library not found locally; resolving a repository instead.")
        trusted: list[str] = []
        if repository is None:
            cands = self.resolver.candidates(library, language)
            if self.resolver.last_search_incomplete:
                L("search_incomplete", "warning", "GitHub reported incomplete search results.")
            if not cands or not cands[0].exact_match:
                raise AmbiguousRepositoryError(library, cands, self.resolver.last_search_incomplete)
            repository = cands[0].html_url
            trusted = trusted_hosts_from_urls(cands[0].doc_urls)
            L("repository_resolved", "info", f"Repository resolved via {cands[0].source}: {cands[0].full_name}")
        url = self.resolver.to_clone_url(repository)
        verified = False
        if ref is None and version:
            ref = self.resolver.resolve_ref(url, version)
            if ref is None:
                raise ValueError(f"No tag matching version {version!r} in {url}; pass ref=... explicitly.")
            verified = True
        if ref is None:
            L("unpinned_ref", "warning", "No version/ref given: analysed the default branch HEAD.")
        base = Path(self.workdir or tempfile.mkdtemp(prefix="libresearch_"))
        base.mkdir(parents=True, exist_ok=True)
        dest = base / hashlib.sha1(f"{url}@{ref or 'HEAD'}".encode()).hexdigest()[:12]
        commit = self.resolver.clone(url, str(dest), ref)
        return SourceSet(library, language, str(dest), version=version if verified else None,
                         version_verified=verified, repository_url=url, ref=ref or "", commit=commit,
                         provenance="git_commit", trusted_doc_hosts=trusted)

    @staticmethod
    def _find_installed_python(library: str) -> Optional[SourceSet]:
        """Locate source WITHOUT importing it. Only the top-level name goes to find_spec, which consults
        finders and metadata but executes no package code; submodules are found by path."""
        import importlib.util
        from importlib import metadata
        top, *rest = library.split(".")
        try:
            spec = importlib.util.find_spec(top)
        except (ImportError, ValueError):
            spec = None
        if spec is None or not spec.origin or not str(spec.origin).endswith(".py"):
            return None   # not installed, builtin, or C extension: no Python source to read
        origin = Path(spec.origin).resolve()
        api = origin.parent if origin.name == "__init__.py" else origin
        for part in rest:
            if api.is_dir() and (api / part).is_dir():
                api = api / part
            elif api.is_dir() and (api / f"{part}.py").is_file():
                api = api / f"{part}.py"
            else:
                return None
        stdlib_dir = Path(sysconfig.get_paths()["stdlib"]).resolve()
        is_stdlib = stdlib_dir in origin.parents and not {"site-packages", "dist-packages"} & set(origin.parts)
        interp = ".".join(map(str, sys.version_info[:3]))
        dist_version = None
        if not is_stdlib:
            names = []
            try:
                names += metadata.packages_distributions().get(top) or []
            except Exception:
                pass
            for cand in names + [top, top.replace("_", "-")]:
                try:
                    dist_version = metadata.version(cand)
                    break
                except metadata.PackageNotFoundError:
                    continue
        return SourceSet(library, "python", str(api.parent), str(api),
                         version=interp if is_stdlib else dist_version,
                         provenance="stdlib_interpreter" if is_stdlib else
                         ("installed_distribution" if dist_version else "local_directory"),
                         is_stdlib=is_stdlib, interpreter_version=interp)

    @staticmethod
    def _verify_version(src: SourceSet, wanted: Optional[str], manifest_version: Optional[str]) -> None:
        """Raise on a definite mismatch; leave version_verified False when it cannot be checked."""
        if src.is_stdlib:
            if wanted:
                ok = versions_equal(src.interpreter_version, wanted) or \
                    src.interpreter_version.startswith(wanted.rstrip(".") + ".")
                if not ok:
                    raise ValueError(f"The standard library here comes from Python {src.interpreter_version}, "
                                     f"but {wanted} was requested; run under that interpreter.")
                src.version_verified = True
            return
        if src.version is None:
            src.version = manifest_version
        if not wanted or src.version_verified:
            return
        found = src.version if src.provenance == "installed_distribution" else manifest_version
        if found is None:
            return   # cannot verify -> _status() records an error and marks the result unverified
        if not versions_equal(found, wanted):
            raise ValueError(f"Source is version {found!r}, but {wanted!r} was requested.")
        src.version_verified = True

    @staticmethod
    def find_function(name: str, records: list[ApiRecord], n: int = 3) -> list[str]:
        return difflib.get_close_matches(name, [r.name for r in records], n=n, cutoff=0.6)


def discover(query: str, language: str, limit: int = 5) -> tuple[list[RepositoryCandidate], bool]:
    """Agent-facing helper: list candidates (nothing is cloned). Returns (candidates, search_incomplete)."""
    resolver = RepositoryResolver()
    return resolver.candidates(query, normalize_language(language), limit), resolver.last_search_incomplete


if __name__ == "__main__":  # python library_research.py fmt cpp --repository fmtlib/fmt --version 10.2.1 -o fmt.json
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("library"); ap.add_argument("language")
    ap.add_argument("--version"); ap.add_argument("--repository"); ap.add_argument("--ref")
    ap.add_argument("--source-root"); ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--doc-url", action="append", default=[])
    ap.add_argument("--trusted-host", action="append", default=[])
    ap.add_argument("--min-evidence", default="weak", choices=["weak", "moderate", "strong"])
    ap.add_argument("-o", "--out", default="research.json")
    a = ap.parse_args()
    res = LibraryResearcher().research(a.library, a.language, version=a.version, repository=a.repository,
                                       ref=a.ref, source_root=a.source_root, limit=a.limit,
                                       official_doc_urls=tuple(a.doc_url), trusted_doc_hosts=tuple(a.trusted_host),
                                       min_evidence=a.min_evidence)
    res.export(a.out)
    print(f"[{res.status}] {len(res.records)} APIs -> {a.out}")
    for lim in res.limitations:
        print(f"  {lim.severity:7} {lim.code}: {lim.message}")

researcher = LibraryResearcher(workdir="./repos")   # clones are cached in ./repos