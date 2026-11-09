"""Orchestration: library name (+ language, optional version) -> ResearchResult.

    plan source -> [cache lookup] -> acquire -> read manifest / verify version -> extract -> docs -> usage
    -> [cache store] -> rank -> permalinks -> status -> delete temporary checkout

Any clone made here is deleted when research() returns or raises, unless keep_checkout=True.
The analysis (everything before ranking) is cached on disk, keyed by the exact source revision and every
analysis input (see cache.py), so a second research() of the same library revision skips the clone.
"""
from __future__ import annotations

import difflib
import hashlib
import sys
import sysconfig
import zlib
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Union

from .cache import ResearchCache, tree_fingerprint
from .docs import DocEnricher, fetch_sphinx_inventory
from .extractors import SUPPORTED_LANGUAGES, extractor_for
from .manifest import detect_api_root, read_manifest
from .models import AmbiguousRepositoryError, ApiRecord, Limitation, ResearchResult, SourceSet
from .net import HttpClient
from .ranking import Ranker
from .repository import Checkout, RepositoryResolver, _git, permalink
from .trust import doc_version_match, is_trusted_doc, trusted_hosts_from_urls
from .usage import Usage, UsageMiner
from .util import normalize_language, versions_equal


class _Log:
    """Collects structured limitations for the result."""
    def __init__(self) -> None:
        self.items: list[Limitation] = []

    def __call__(self, code: str, severity: str, message: str) -> None:
        self.items.append(Limitation(code, severity, message))

    def has_errors(self) -> bool:
        return any(l.severity == "error" for l in self.items)


@dataclass
class _Options:
    limit: int = 20
    tutorial_urls: tuple[str, ...] = ()
    tutorial_text: str = ""
    official_doc_urls: tuple[str, ...] = ()
    official_doc_text: str = ""
    trusted_doc_hosts: tuple[str, ...] = ()
    docs_base_url: str = ""
    include_deprecated: bool = False
    min_evidence: str = "weak"
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    @property
    def uses_urls(self) -> bool:
        return bool(self.tutorial_urls or self.official_doc_urls or self.docs_base_url)


@dataclass
class _Plan:
    """Where the source will come from, decided before anything is cloned."""
    kind: str                           # local | installed | git
    src: Optional[SourceSet] = None     # local / installed: ready to analyse
    url: str = ""                       # git
    ref: Optional[str] = None
    verified: bool = False
    trusted: tuple[str, ...] = ()
    commit: Optional[str] = None        # git: commit the ref points to on the remote (cache key)


@dataclass
class _Analysis:
    """Everything computed before ranking; what the cache stores."""
    src: SourceSet
    records: list[ApiRecord]
    usage: Usage
    coverage: dict
    doc_hits: int
    limitations: list[Limitation]

    def to_dict(self) -> dict[str, Any]:
        return {"source": asdict(self.src), "records": [asdict(r) for r in self.records],
                "usage": self.usage.to_dict(), "coverage": self.coverage, "doc_hits": self.doc_hits,
                "limitations": [asdict(l) for l in self.limitations]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "_Analysis":
        return cls(SourceSet.from_dict(d["source"]), [ApiRecord.from_dict(r) for r in d["records"]],
                   Usage.from_dict(d["usage"]), dict(d["coverage"]), int(d["doc_hits"]),
                   [Limitation(**l) for l in d["limitations"]])


_NOT_CACHEABLE_CODES = {"doc_fetch_failed", "tutorial_fetch_failed", "sphinx_inventory_failed"}


def parser_versions(language: str) -> dict[str, str]:
    """Versions that change what extraction sees: the Python grammar (ast) or the tree-sitter runtime and grammar.
    Recorded in coverage and in the cache key, because e.g. tree-sitter 0.23 recovers from some C++ parse errors
    differently from 0.25 and returns a different inventory for the same headers."""
    if language == "python":
        return {"python": ".".join(map(str, sys.version_info[:2]))}
    from importlib import metadata
    from .extractors import EXTRACTORS
    out = {}
    for dist in ("tree-sitter", EXTRACTORS[language].grammar.replace("_", "-")):
        try:
            out[dist] = metadata.version(dist)
        except metadata.PackageNotFoundError:
            out[dist] = "missing"
    return out


class LibraryResearcher:
    MAX_UNPARSED_SHARE = 0.15   # more unparseable source than this -> syntax_errors is an error (incomplete)

    def __init__(self, client: Optional[HttpClient] = None, workdir: Optional[str] = None,
                 resolver: Optional[RepositoryResolver] = None, ranker: Optional[Ranker] = None,
                 enricher: Optional[DocEnricher] = None, url_templates: Optional[dict[str, str]] = None,
                 keep_checkout: bool = False, cache: Union[ResearchCache, bool, str, None] = "auto"):
        """workdir: where temporary clones go (default: the system temp dir).
        keep_checkout: keep clones as a reusable cache instead of deleting them.
        cache: "auto" (default) = on-disk analysis cache unless LIBRARY_RESEARCH_CACHE=0; True = always on;
               None/False = off; or a ResearchCache (e.g. ResearchCache("/path/to/dir"))."""
        self.client = client or HttpClient()
        self.resolver = resolver or RepositoryResolver(self.client)
        self.ranker, self.enricher = ranker or Ranker(), enricher or DocEnricher()
        self.workdir = workdir
        self.url_templates = url_templates or {}
        self.keep_checkout = keep_checkout
        if isinstance(cache, ResearchCache):
            self.cache: Optional[ResearchCache] = cache
        elif cache == "auto":
            self.cache = ResearchCache.from_env()
        else:
            self.cache = ResearchCache() if cache is True else None

    # ===================================================================== public API
    def research(self, library: str, language: str, *, version: Optional[str] = None,
                 source_root: Optional[str] = None, repository: Optional[str] = None, ref: Optional[str] = None,
                 limit: int = 20, tutorial_urls: tuple[str, ...] = (), tutorial_text: str = "",
                 official_doc_urls: tuple[str, ...] = (), official_doc_text: str = "",
                 trusted_doc_hosts: tuple[str, ...] = (), docs_base_url: str = "",
                 include_deprecated: bool = False, min_evidence: str = "weak",
                 allow_search_match: bool = False, keep_checkout: Optional[bool] = None,
                 include: tuple[str, ...] = (), exclude: tuple[str, ...] = (),
                 use_cache: bool = True, refresh_cache: bool = False) -> ResearchResult:
        """Research one library.

        Source, in priority order: `source_root` (a local directory, never modified or deleted),
        an installed Python package, or a clone of `repository` / the registry-confirmed repo.
        A GitHub-search hit is only cloned when allow_search_match=True.
        include / exclude: API names (qualified, Class.method, or a unique short name) the learner wants
        first / never; unknown names are reported as `name_not_found` limitations.
        use_cache=False skips the analysis cache for this call; refresh_cache=True recomputes and overwrites.
        """
        language = normalize_language(language)
        if language not in SUPPORTED_LANGUAGES:
            raise ValueError(f"Unsupported language {language!r}. Supported: cpp (c/c++), python, javascript, java.")
        if min_evidence not in Ranker.LEVELS:
            raise ValueError(f"min_evidence must be one of {', '.join(Ranker.LEVELS)}, got {min_evidence!r}")
        opts = _Options(limit, tuple(tutorial_urls), tutorial_text, tuple(official_doc_urls), official_doc_text,
                        tuple(trusted_doc_hosts), docs_base_url, include_deprecated, min_evidence,
                        tuple(include), tuple(exclude))
        keep = self.keep_checkout if keep_checkout is None else keep_checkout
        cache = self.cache if use_cache else None
        log = _Log()
        plan = self._plan(library, language, version, source_root, repository, ref, allow_search_match, log)
        parts = None
        if cache is not None:          # the cache may only ever make research faster, never make it fail
            try:
                if plan.kind == "git" and hasattr(self.resolver, "remote_commit"):
                    plan.commit = self.resolver.remote_commit(plan.url, plan.ref)   # one ls-remote, no clone
                parts = self._cache_parts(plan, library, language, version, opts)
            except Exception as exc:   # noqa: BLE001
                log("cache_unavailable", "info", f"Research cache not used: {type(exc).__name__}: {exc}")

        if parts is not None and not refresh_cache:
            try:
                stored = cache.load(parts)
            except Exception as exc:   # noqa: BLE001
                stored = None
                log("cache_unavailable", "info", f"Research cache not readable: {type(exc).__name__}: {exc}")
            if stored is not None:
                try:
                    analysis = _Analysis.from_dict(stored)
                except Exception as exc:   # noqa: BLE001 - any malformed entry is just a miss
                    log("cache_unreadable", "info", f"Ignored a damaged research-cache entry: {exc}")
                else:
                    log.items += analysis.limitations
                    log("cache_hit", "info", "Analysis loaded from the research cache (same source revision and "
                        "inputs, same module code); ranking was recomputed for this request.")
                    return self._finish(analysis, version, opts, log, "hit")

        checkout: Optional[Checkout] = None
        try:
            if plan.kind == "git":
                checkout = Checkout(self.resolver, plan.url, plan.ref, self.workdir, keep).open()
                if not checkout.created:
                    log("checkout_reused", "info", f"Reused cached checkout {checkout.path}")
                src = SourceSet(library, language, str(checkout.path),
                                version=version if plan.verified else None, version_verified=plan.verified,
                                repository_url=plan.url, ref=plan.ref or "", commit=checkout.commit,
                                provenance="git_commit", trusted_doc_hosts=list(plan.trusted), owned_checkout=True)
            else:
                src = plan.src
            n_before = len(log.items)
            analysis = self._analyse(src, version, opts, log)
            analysis.limitations = log.items[n_before:]
            cache_status = "disabled" if cache is None else "not_cacheable"
            if cache is not None and plan.kind == "git" and parts is not None and checkout.commit != plan.commit:
                parts = {**parts, "source": {**parts["source"], "commit": checkout.commit}}   # ref moved meanwhile
            if parts is not None and not ({l.code for l in analysis.limitations} & _NOT_CACHEABLE_CODES):
                stored_src = asdict(analysis.src)
                if checkout is not None and not keep:     # the clone is about to be deleted
                    stored_src.update(source_root=None, api_root=None, checkout_removed=True)
                payload = {**analysis.to_dict(), "source": stored_src}
                try:
                    ok = cache.store(parts, payload, opts.uses_urls)
                except Exception as exc:   # noqa: BLE001
                    ok, cache.last_error = False, f"{type(exc).__name__}: {exc}"
                cache_status = "stored" if ok else "store_failed"
                if not ok:
                    log("cache_write_failed", "info", f"Could not write the research cache: {cache.last_error}")
            result = self._finish(analysis, version, opts, log, cache_status)
        finally:
            if checkout is not None:
                checkout.close()            # runs on success *and* on any exception
        if checkout is not None and checkout.removed:
            src.source_root = src.api_root = None
            src.checkout_removed = True
        return result

    @staticmethod
    def find_function(name: str, records: list[ApiRecord], n: int = 3) -> list[str]:
        import difflib
        return difflib.get_close_matches(name, [r.name for r in records], n=n, cutoff=0.6)

    # ===================================================================== pipeline
    def _analyse(self, src: SourceSet, version: Optional[str], opts: _Options, log: _Log) -> _Analysis:
        self._read_manifest(src, version, opts, log)
        records, coverage = self._extract(src, log)
        doc_hits = self._apply_docs(records, src, opts, log)
        usage = self._mine_usage(src, opts, log)
        if records and not any(r.exported for r in records):
            log("no_public_surface", "warning", "No API item could be traced to a public namespace; non-public "
                "items were ranked instead.")
        return _Analysis(src, records, usage, coverage, doc_hits, [])

    def _finish(self, a: _Analysis, version: Optional[str], opts: _Options, log: _Log,
                cache_status: str) -> ResearchResult:
        """Ranking and everything after it: cheap, so it runs on every call (cache hit or not)."""
        src, records, usage = a.src, a.records, a.usage
        core = self.ranker.select_core(records, opts.limit, usage, opts.include_deprecated, opts.min_evidence,
                                       include=opts.include, exclude=opts.exclude)
        unmatched = getattr(self.ranker, "last_unmatched", [])
        names = sorted({r.qualified_name for r in records} | {r.name for r in records}) if unmatched else []
        for name in unmatched:
            close = difflib.get_close_matches(name, names, n=3, cutoff=0.5)
            log("name_not_found", "warning", f"{name!r} is not an API of {src.library}"
                + (f"; did you mean {', '.join(close)}?" if close else "."))
        for ex in getattr(self.ranker, "last_excluded", []):
            needs = [r.name for r in core if r.module == ex.module and (r.parent == ex.name or ex.name in r.prerequisites)]
            if needs:
                log("excluded_prerequisite", "warning", f"You excluded {ex.qualified_name}, but {len(needs)} selected "
                    f"API(s) depend on it: {', '.join(needs[:5])}.")
        self._add_permalinks(core, src)
        self._evidence_warnings(core, log)
        status = self._status(src, version, records, log)
        coverage = {**a.coverage, "records_matched_in_docs": a.doc_hits,
                    "usage_call_names": sum(1 for k in usage.counts if not k.startswith(("tok:", "ctok:"))),
                    "usage_files": dict(usage.files), "cache": cache_status}
        return ResearchResult(core, log.items, src, status, len(records), coverage)

    def _read_manifest(self, src: SourceSet, version: Optional[str], opts: _Options, log: _Log) -> None:
        src.requested_version = version
        src.url_template = self.url_templates.get(src.library, "")
        root = Path(src.source_root)
        name, manifest_version, project_urls = read_manifest(root) if root.is_dir() else (None, None, [])
        src.manifest_name = name
        norm = (name or "").lower().replace("_", "-")
        for suffix in ("-parent", "-project", "-root"):     # Maven/Gradle aggregator: gson-parent
            norm = norm[: -len(suffix)] if norm.endswith(suffix) else norm
        if name and norm != src.library.lower().replace("_", "-"):
            log("manifest_name_mismatch", "warning",
                f"Manifest name {name!r} differs from requested {src.library!r}; confirm this is the right project.")
        self._verify_version(src, version, manifest_version)
        src.trusted_doc_hosts = sorted(set(src.trusted_doc_hosts)
                                       | set(trusted_hosts_from_urls(project_urls + [src.repository_url]))
                                       | {h.lower() for h in opts.trusted_doc_hosts}
                                       | ({"docs.python.org"} if src.is_stdlib else set()))
        src.api_root = src.api_root or str(detect_api_root(root, src.library, src.language))

    def _extract(self, src: SourceSet, log: _Log) -> tuple[list[ApiRecord], dict]:
        extractor = extractor_for(src.language)
        records = extractor.get_functions(src)
        coverage = dict(extractor.coverage)
        coverage["parser"] = parser_versions(src.language)
        self._assign_ids(records, src)
        if not records:
            log("no_declarations", "error", f"No API declarations extracted from {src.api_root}; check language/api root.")
        for f in coverage["files_failed"][:10]:
            log("parse_failed", "warning", f"Could not parse {f}")
        errors, parsed = len(coverage["files_with_syntax_errors"]), max(coverage["files_parsed"], 1)
        if errors:
            if coverage.get("bytes_parsed"):   # tree-sitter: judge by how much code was lost, not by file count
                lost = coverage.get("bytes_unparsed", 0) / coverage["bytes_parsed"]
                severe = lost > self.MAX_UNPARSED_SHARE
                detail = f" ({lost:.1%} of the source could not be parsed)"
            else:
                severe, detail = errors / parsed > 0.5, ""
            log("syntax_errors", "error" if severe else "warning",
                f"{errors} of {coverage['files_parsed']} file(s) parsed with syntax errors{detail}; declarations "
                "near the errors may be missing" + ("; too many to trust the inventory" if severe else ""))
        if coverage["files_skipped_too_large"]:
            log("files_too_large", "warning", f"Skipped {len(coverage['files_skipped_too_large'])} oversized file(s)")
        if coverage["symlinks_skipped"]:
            log("symlinks_skipped", "warning", f"Ignored {len(coverage['symlinks_skipped'])} symlink(s) so nothing "
                "outside the source tree is read")
        for feat in coverage["unsupported_features"][:10]:
            log("unsupported_feature", "warning", feat)
        return records, coverage

    def _apply_docs(self, records: list[ApiRecord], src: SourceSet, opts: _Options, log: _Log) -> int:
        """One page at a time, so every excerpt keeps the URL it came from."""
        hits = 0
        if opts.official_doc_text.strip():
            hits += self.enricher.enrich_page(records, opts.official_doc_text, "supplied_docs", revision=src.revision)
            log("supplied_docs", "info", "official_doc_text has no URL, so its excerpts are labelled 'supplied_docs', "
                "not 'official_docs'.")
        for url in opts.official_doc_urls:
            try:
                text = self.client.fetch_text(url)
            except (RuntimeError, ValueError) as exc:
                log("doc_fetch_failed", "warning", str(exc))
                continue
            trusted = is_trusted_doc(url, src.trusted_doc_hosts)
            doc_ver = ".".join(src.interpreter_version.split(".")[:2]) if src.is_stdlib else src.version
            vmatch = doc_version_match(url, doc_ver)
            if not trusted:
                log("doc_untrusted", "warning", f"{url} is not on a trusted documentation host "
                    f"({', '.join(src.trusted_doc_hosts) or 'none known'}); excerpts are labelled 'unverified_docs'. "
                    "Pass trusted_doc_hosts to confirm it.")
            if vmatch == "mismatch":
                log("doc_version_mismatch", "warning", f"{url} appears to document a different version than {src.version}.")
            elif vmatch == "unknown" and src.version:
                log("doc_version_unknown", "info", f"Could not confirm that {url} documents version {src.version}.")
            hits += self.enricher.enrich_page(records, text, "official_docs" if trusted else "unverified_docs",
                                              url, vmatch, src.revision)
        if not opts.official_doc_urls and not opts.official_doc_text.strip():
            log("no_docs", "info", "No documentation supplied; descriptions come from docstrings/comments only.")
        if opts.docs_base_url and src.language == "python":
            if is_trusted_doc(opts.docs_base_url, src.trusted_doc_hosts):
                try:
                    inv = fetch_sphinx_inventory(self.client, opts.docs_base_url)
                    for r in records:
                        r.doc_url = inv.get(r.qualified_name, r.doc_url)
                except (RuntimeError, ValueError, zlib.error) as exc:
                    log("sphinx_inventory_failed", "warning", f"Sphinx inventory unavailable: {exc}")
            else:
                log("doc_untrusted", "warning", f"docs_base_url {opts.docs_base_url} is not trusted; inventory not used.")
        return hits

    def _mine_usage(self, src: SourceSet, opts: _Options, log: _Log) -> Usage:
        miner = UsageMiner()
        usage = miner.mine_for(src)
        if miner.symlinks_skipped:
            log("usage_symlinks_skipped", "info", f"Ignored {len(miner.symlinks_skipped)} symlink(s) among "
                "docs/tests so nothing outside the source tree is read")
        supplied = 0
        if opts.tutorial_text.strip():
            usage.add_text(opts.tutorial_text, "tutorial_text", source="doc")
            supplied += 1
        for url in opts.tutorial_urls:
            try:
                usage.add_text(self.client.fetch_text(url), url, source="doc")
                supplied += 1
            except (RuntimeError, ValueError) as exc:
                log("tutorial_fetch_failed", "warning", str(exc))
        if supplied:
            usage.files["tutorials_supplied"] = supplied
        if not usage.has_calls():
            log("no_usage_evidence", "warning", "No usage found in docs/examples/tests/tutorials: ranking uses "
                "structure and documentation only, so importance is not evidence-based.")
        elif not usage.has_doc_usage():
            log("no_tutorial_usage", "warning", "Usage was found only in the test suite, not in docs/examples/README: "
                "tests over-represent internals, so pass tutorial_urls or tutorial_text if you can.")
        return usage

    @staticmethod
    def _add_permalinks(core: list[ApiRecord], src: SourceSet) -> None:
        """Commit-pinned links, so results stay checkable after the checkout is deleted."""
        if not (src.repository_url and src.commit):
            return
        for r in core:
            r.source_url = permalink(src.repository_url, src.commit, r.source_path, r.source_line)
            for e in r.evidence + r.examples:
                if e.source_path and not e.source_url:
                    e.source_url = permalink(src.repository_url, src.commit, e.source_path, e.line)

    @staticmethod
    def _evidence_warnings(core: list[ApiRecord], log: _Log) -> None:
        weak = sum(r.evidence_level == "weak" for r in core)
        if core and weak == len(core):
            log("all_weak_evidence", "warning", "Every selected API has declaration-only evidence; treat the order as "
                "a structural guess.")
        elif weak:
            log("some_weak_evidence", "info", f"{weak} of {len(core)} selected APIs have declaration-only evidence.")
        missing = sum(not r.purpose for r in core)
        if missing:
            log("missing_descriptions", "info", f"{missing} of {len(core)} selected API items have no description.")

    # ===================================================================== helpers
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
    def _status(src: SourceSet, version: Optional[str], records: list[ApiRecord], log: _Log) -> str:
        if not records or log.has_errors():
            return "incomplete"
        pinned = bool(src.commit) or (src.provenance == "installed_distribution" and bool(src.version)) or \
            (src.is_stdlib and bool(src.interpreter_version))
        if not pinned:
            log("unpinned_revision", "warning", "No commit, distribution version or interpreter version recorded; "
                "results are not reproducible.")
        if version and not src.version_verified:
            log("version_unverified", "error", f"Requested version {version} could not be verified from the source.")
            return "unverified"
        return "verified" if pinned else "unverified"

    # ---- source acquisition ------------------------------------------------------------
    def _plan(self, library: str, language: str, version: Optional[str], source_root: Optional[str],
              repository: Optional[str], ref: Optional[str], allow_search_match: bool, log: _Log) -> _Plan:
        """Decide where the source comes from. Nothing is cloned here."""
        if source_root:
            return _Plan("local", self._local_source(library, language, source_root, repository, ref, log))
        if language == "python" and repository is None:
            installed = self._find_installed_python(library)
            if installed is not None:
                if version and installed.version and not installed.is_stdlib and \
                        not versions_equal(installed.version, version):
                    raise ValueError(f"{library} {installed.version} is installed but {version} was requested; "
                                     "pass repository=... to fetch the requested version.")
                installed.version_verified = bool(version and installed.version and not installed.is_stdlib
                                                  and versions_equal(installed.version, version))
                return _Plan("installed", installed)
            log("not_installed", "info", "Library not found locally; resolving a repository instead.")
        trusted: list[str] = []
        if repository is None:
            repository, trusted = self._confirm_repository(library, language, allow_search_match, log)
        url = self.resolver.to_clone_url(repository)
        verified = False
        if ref is None and version:
            ref = self.resolver.resolve_ref(url, version, library)
            if ref is None:
                raise ValueError(f"No tag matching version {version!r} in {url}; pass ref=... explicitly.")
            verified = True
        if ref is None:
            log("unpinned_ref", "warning", "No version/ref given: analysed the default branch HEAD.")
        return _Plan("git", url=url, ref=ref, verified=verified, trusted=tuple(trusted))

    def _cache_parts(self, plan: _Plan, library: str, language: str, version: Optional[str],
                     opts: _Options) -> Optional[dict[str, Any]]:
        """Cache key parts, or None when this source cannot be identified exactly (then nothing is cached)."""
        if plan.kind == "git":
            if not plan.commit:
                return None
            source: dict[str, Any] = {"kind": "git", "url": plan.url, "commit": plan.commit,
                                      "verified": plan.verified, "trusted": sorted(plan.trusted)}
        else:
            src = plan.src
            root = Path(src.api_root or src.source_root or "") if plan.kind == "installed" else Path(src.source_root)
            fp = tree_fingerprint(root)
            if fp is None:
                return None
            source = {"kind": plan.kind, "root": str(root), "fingerprint": fp, "commit": src.commit,
                      "version": src.version, "version_verified": src.version_verified,
                      "provenance": src.provenance, "interpreter": src.interpreter_version if src.is_stdlib else "",
                      "repository_url": src.repository_url, "ref": src.ref}

        def digest(text: str) -> str:
            return hashlib.sha256(text.encode("utf-8")).hexdigest() if text.strip() else ""
        return ResearchCache.key_parts(
            library=library, language=language, requested_version=version or "", source=source,
            parser=parser_versions(language),
            tutorial_urls=list(opts.tutorial_urls), tutorial_text=digest(opts.tutorial_text),
            official_doc_urls=list(opts.official_doc_urls), official_doc_text=digest(opts.official_doc_text),
            trusted_doc_hosts=sorted(h.lower() for h in opts.trusted_doc_hosts), docs_base_url=opts.docs_base_url,
            url_template=self.url_templates.get(library, ""))

    def _confirm_repository(self, library: str, language: str, allow_search_match: bool,
                            log: _Log) -> tuple[str, list[str]]:
        cands = self.resolver.candidates(library, language)
        incomplete = self.resolver.last_search_incomplete
        if incomplete:
            log("search_incomplete", "warning", "GitHub reported incomplete search results.")
        top = cands[0] if cands else None
        confirmed = top is not None and top.exact_match and (top.source != "github-search" or allow_search_match)
        if not confirmed:
            raise AmbiguousRepositoryError(library, cands, incomplete)
        log("repository_resolved", "info", f"Repository resolved via {top.source}: {top.full_name}")
        return top.html_url, trusted_hosts_from_urls(top.doc_urls)

    @staticmethod
    def _local_source(library: str, language: str, source_root: str, repository: Optional[str],
                      ref: Optional[str], log: _Log) -> SourceSet:
        root = Path(source_root).resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Source directory does not exist: {root}")
        commit = ""
        if (root / ".git").exists():
            try:
                commit = _git(["-C", str(root), "rev-parse", "HEAD"], timeout=15)
                if _git(["-C", str(root), "status", "--porcelain", "--untracked-files=no"], timeout=15):
                    log("dirty_worktree", "warning", "Local checkout has uncommitted changes; the commit hash does "
                        "not fully describe the analysed source.")
            except RuntimeError:
                pass
        return SourceSet(library, language, str(root), repository_url=repository or "", ref=ref or "",
                         commit=commit, provenance="git_commit" if commit else "local_directory")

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


def discover(query: str, language: str, limit: int = 5) -> tuple[list, bool]:
    """Agent-facing helper: list candidates (nothing is cloned). Returns (candidates, search_incomplete)."""
    resolver = RepositoryResolver()
    return resolver.candidates(query, normalize_language(language), limit), resolver.last_search_incomplete
