"""Orchestration: a ResearchRequest -> ResearchResult (the material lectures, quizzes and projects are built from).

    request -> standard library? (Python / Java JDK / Node.js) -> repository candidates (top 5, choose or ask)
    -> plan source -> [cache lookup] -> acquire -> language profile (main API language, bindings)
    -> manifest / version check -> extract -> docs -> usage -> materials (examples, changelog, project seeds)
    -> sandbox spec -> [cache store] -> delete the temporary checkout
    -> verify supplied documents -> rank (usage, docs, role, public-ness, centrality, goals, level, mentor's doc)
    -> facts, topics, examples, version notes -> status

Any clone or unpacked archive made here is deleted before run()/research() returns or raises, unless
keep_checkout=True (then a clone is kept as a reusable cache; standard-library archives are always deleted).
The analysis (everything before ranking) is cached on disk, keyed by the exact source revision and every
analysis input (see cache.py), so a second request for the same library revision skips the clone.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import re
import sys
import sysconfig
import zlib
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Union

from . import materials
from .cache import ResearchCache, tree_fingerprint
from .docfiles import DocVerifier, read_document
from .docfiles.verify import Runner, source_tokens
from .evidence.docs import DocEnricher, fetch_sphinx_inventory
from .evidence.trust import doc_version_match, is_trusted_doc, trusted_hosts_from_urls
from .evidence.usage import Usage, UsageMiner
from .extractors import SUPPORTED_LANGUAGES, extractor_for
from .extractors.doccomments import parse_doc
from .materials import changelog, codeblocks
from .models import (AmbiguousRepositoryError, ApiRecord, CodeExample, DocReport, LanguageInfo, LanguageProfile,
                     LibraryInfo, Limitation, RepositoryCandidate, ResearchResult, SandboxSpec, SourceSet)
from .net import HttpClient
from .ranking import Ranker, favour_from_request
from .request import ResearchRequest
from .sources import languages, packaging, stdlib
from .sources.candidates import CandidateFinder
from .sources.manifest import detect_api_root, read_manifest
from .sources.repository import Checkout, RepositoryResolver, _git, permalink
from .util import normalize_language, versions_equal

RunnerFactory = Callable[[SandboxSpec, SourceSet], Optional[Runner]]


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
    registry_languages: tuple[str, ...] = ()      # languages a package registry confirmed for the repository
    description: str = ""                          # from the chosen candidate (GitHub / registry)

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
    # 4.0: language profile, sandbox spec, library info, raw materials (examples, project seeds, headings,
    # changelog) and the source's identifiers (zlib+base64), so a cache hit needs no checkout
    extras: dict = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"source": asdict(self.src), "records": [asdict(r) for r in self.records],
                "usage": self.usage.to_dict(), "coverage": self.coverage, "doc_hits": self.doc_hits,
                "limitations": [asdict(l) for l in self.limitations], "extras": self.extras}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "_Analysis":
        return cls(SourceSet.from_dict(d["source"]), [ApiRecord.from_dict(r) for r in d["records"]],
                   Usage.from_dict(d["usage"]), dict(d["coverage"]), int(d["doc_hits"]),
                   [Limitation(**l) for l in d["limitations"]], dict(d.get("extras") or {}))

    @property
    def tokens(self) -> Optional[set[str]]:
        raw = self.extras.get("tokens_z")
        if not raw:
            return None
        try:
            return set(zlib.decompress(base64.b64decode(raw)).decode("utf-8").split("\n"))
        except (ValueError, zlib.error):
            return None


def _pack_tokens(tokens: set[str]) -> str:
    return base64.b64encode(zlib.compress("\n".join(sorted(tokens)).encode("utf-8"), 9)).decode("ascii")


_NOT_CACHEABLE_CODES = {"doc_fetch_failed", "tutorial_fetch_failed", "sphinx_inventory_failed",
                        "stdlib_doc_unavailable"}


def parser_versions(language: str) -> dict[str, str]:
    """Versions that change what extraction sees: the Python grammar (ast) or the tree-sitter runtime and grammar.
    Recorded in coverage and in the cache key, because e.g. tree-sitter 0.23 recovers from some C++ parse errors
    differently from 0.25 and returns a different inventory for the same headers."""
    if not language:                    # decided after the clone: every parser can matter
        return {lang: ",".join(f"{k}={v}" for k, v in parser_versions(lang).items()) for lang in SUPPORTED_LANGUAGES}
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


def _goal_list(goals: str) -> list[str]:
    return [g.strip() for g in re.split(r"[,;\n]+", goals or "") if g.strip()]


class LibraryResearcher:
    MAX_UNPARSED_SHARE = 0.15   # more unparseable source than this -> syntax_errors is an error (incomplete)

    def __init__(self, client: Optional[HttpClient] = None, workdir: Optional[str] = None,
                 resolver: Optional[RepositoryResolver] = None, ranker: Optional[Ranker] = None,
                 enricher: Optional[DocEnricher] = None, url_templates: Optional[dict[str, str]] = None,
                 keep_checkout: bool = False, cache: Union[ResearchCache, bool, str, None] = "auto",
                 finder: Optional[CandidateFinder] = None):
        """workdir: where temporary clones and unpacked archives go (default: the system temp dir).
        keep_checkout: keep clones as a reusable cache instead of deleting them.
        cache: "auto" (default) = on-disk analysis cache unless LIBRARY_RESEARCH_CACHE=0; True = always on;
               None/False = off; or a ResearchCache (e.g. ResearchCache("/path/to/dir")).
        finder: finds and chooses among same-name repositories (default: PyPI / npm / GitHub search)."""
        self.client = client or HttpClient()
        self.resolver = resolver or RepositoryResolver(self.client)
        self.finder = finder or CandidateFinder(self.client)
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
    def run(self, request: ResearchRequest, runner: Optional[Runner] = None,
            runner_factory: Optional[RunnerFactory] = None) -> ResearchResult:
        """Research one library for lecture writing. Never raises for "which one did you mean": the result has
        status "needs_choice" with up to 5 candidates (or the candidate languages) instead.

        runner: runs a program in the sandbox (`docfiles.RunOutcome`), used to run the examples of supplied
        documents; runner_factory: builds one from the SandboxSpec once the exact package is known.
        Raises ValueError (RequestError) for invalid input and definite version mismatches."""
        req = request.normalized()
        if req.language and req.language not in SUPPORTED_LANGUAGES:
            raise ValueError(f"Unsupported language {req.language!r}. "
                             "Supported: cpp (c/c++), python, javascript, java.")
        log = _Log()
        res = self._dispatch(req, runner, runner_factory, log)
        res.request = req.public()
        return res

    def research(self, library: str, language: Optional[str] = None, *, version: Optional[str] = None,
                 source_root: Optional[str] = None, repository: Optional[str] = None, ref: Optional[str] = None,
                 limit: int = 20, tutorial_urls: tuple[str, ...] = (), tutorial_text: str = "",
                 official_doc_urls: tuple[str, ...] = (), official_doc_text: str = "",
                 trusted_doc_hosts: tuple[str, ...] = (), docs_base_url: str = "",
                 include_deprecated: bool = False, min_evidence: str = "weak",
                 allow_search_match: bool = False, keep_checkout: Optional[bool] = None,
                 include: tuple[str, ...] = (), exclude: tuple[str, ...] = (),
                 use_cache: bool = True, refresh_cache: bool = False, author: Optional[str] = None,
                 doc_files: tuple[str, ...] = (), goals: str = "", level: str = "", run_examples: bool = True,
                 runner: Optional[Runner] = None, runner_factory: Optional[RunnerFactory] = None,
                 stdlib_docs: bool = False) -> ResearchResult:
        """Research one library (3.x keyword interface, kept for existing callers; see run()).

        Source, in priority order: `source_root` (a local directory, never modified or deleted), the standard
        library of Python / Java / Node.js, an installed Python package, or a clone of `repository` / the
        registry-confirmed repository. A GitHub-search hit is only cloned when it is unambiguous or
        allow_search_match=True; otherwise AmbiguousRepositoryError lists up to 5 candidates.
        include / exclude: API names (qualified, Class.method, or a unique short name) the learner wants
        first / never; unknown names are reported as `name_not_found` limitations.
        use_cache=False skips the analysis cache for this call; refresh_cache=True recomputes and overwrites.
        """
        req = ResearchRequest(
            library=library, language=language, version=version, repository=repository, author=author, ref=ref,
            source_root=source_root, doc_files=list(doc_files), doc_urls=list(official_doc_urls),
            tutorial_urls=list(tutorial_urls), tutorial_text=tutorial_text, official_doc_text=official_doc_text,
            trusted_doc_hosts=list(trusted_doc_hosts), docs_base_url=docs_base_url, goals=goals,
            include=list(include), exclude=list(exclude), level=level, limit=limit,
            include_deprecated=include_deprecated, min_evidence=min_evidence, allow_search_match=allow_search_match,
            keep_checkout=keep_checkout, use_cache=use_cache, refresh_cache=refresh_cache,
            run_examples=run_examples, stdlib_docs=stdlib_docs)
        res = self.run(req, runner, runner_factory)
        if res.status == "needs_choice" and res.candidates:
            raise AmbiguousRepositoryError(library, res.candidates, self.finder.last_search_incomplete)
        if res.status == "needs_choice":
            raise ValueError(next((l.message for l in res.limitations if l.severity == "error"),
                                  "The request is ambiguous."))
        return res

    @staticmethod
    def find_function(name: str, records: list[ApiRecord], n: int = 3) -> list[str]:
        return difflib.get_close_matches(name, [r.name for r in records], n=n, cutoff=0.6)

    # ===================================================================== dispatch
    def _dispatch(self, req: ResearchRequest, runner, runner_factory, log: _Log) -> ResearchResult:
        lib, lang = req.library, req.language
        installed: Optional[SourceSet] = None
        if not req.source_root and not req.repository:
            header = stdlib.cpp_std_header(lib)
            if header and lang in (None, "cpp"):
                return self._cpp_std_header(req, header, lang, log)
            kind = stdlib.kind(lib, lang)
            if lang is None:                     # the same name can be a standard module of several languages
                options = []
                if kind == "java":
                    options.append("java")
                if lib.removeprefix("node:") in stdlib.NODE_BUILTINS:
                    options.append("javascript")
                installed = self._find_installed_python(lib) if re.fullmatch(r"[\w.]+", lib) else None
                if installed is not None and installed.is_stdlib:
                    options.append("python")
                if len(options) > 1:
                    log("language_choice_required", "error",
                        f"{lib!r} is a standard module of {', '.join(options)}: pass language=... to choose.")
                    return ResearchResult([], log.items, SourceSet(lib, ""), "needs_choice",
                                          languages=LanguageProfile(api_languages=options, multi_language_api=True,
                                                                    choice_required=True,
                                                                    note="Standard module of several languages."))
                if options == ["java"]:
                    lang = "java"
                elif options == ["javascript"]:
                    lang, kind = "javascript", "node"
                elif options == ["python"]:
                    lang = "python"
            if kind == "java" and lang == "java":
                return self._java_stdlib(req, runner, runner_factory, log)
            if kind == "node" and lang == "javascript":
                return self._node_stdlib(req, runner, runner_factory, log)
        return self._library(req, lang, installed, runner, runner_factory, log)

    def _cpp_std_header(self, req: ResearchRequest, header: str, lang: Optional[str], log: _Log) -> ResearchResult:
        """`fstream` is the C++ header <fstream>, not a GitHub project of that name nor the npm package. C++'s
        standard library cannot be researched yet, so say so instead of studying something else."""
        if lang is None:
            log("language_choice_required", "error",
                f"{req.library!r} is the C++ standard header <{header}>, and may also be a package of another "
                "language. Pass language=cpp for the header, or language=... / repository=... for a package.")
            return ResearchResult([], log.items, SourceSet(req.library, ""), "needs_choice",
                                  languages=LanguageProfile(api_languages=["cpp"], choice_required=True,
                                                            note=f"C++ standard header <{header}>."))
        log("cpp_stdlib_unsupported", "error",
            f"<{header}> is part of the C++ standard library, which this module cannot research yet (it needs "
            "the compiler's own headers; planned). Nothing was studied and supplied documents were not checked. "
            "To research a project that happens to be called the same, pass repository=owner/name.")
        reports = [DocReport(str(p), Path(str(p)).suffix.lstrip("."), Path(str(p)).name, status="unverified",
                             problems=[f"Not checked: the C++ standard library (<{header}>) cannot be "
                                       "researched yet."]) for p in (req.doc_files or ())]
        res = ResearchResult([], log.items, SourceSet(req.library, "cpp"), "unverified")
        res.doc_reports = reports
        return res

    # ===================================================================== libraries (repository / local / installed)
    def _library(self, req: ResearchRequest, lang: Optional[str], installed: Optional[SourceSet], runner,
                 runner_factory, log: _Log) -> ResearchResult:
        opts = self._options(req)
        keep = self.keep_checkout if req.keep_checkout is None else req.keep_checkout
        cache = self.cache if req.use_cache else None
        candidates: list[RepositoryCandidate] = []
        repository, trusted, version = req.repository, (), req.version
        latest = ""

        plan: Optional[_Plan] = None
        if req.source_root:
            plan = _Plan("local", self._local_source(req.library, lang or "", req.source_root, repository, req.ref,
                                                     log))
        elif lang in ("python", None) and repository is None:
            installed = installed or (self._find_installed_python(req.library)
                                      if re.fullmatch(r"[\w.]+", req.library) else None)
            if installed is not None and (lang == "python" or installed.is_stdlib):
                plan = self._installed_plan(installed, req.version)
            elif lang == "python":
                log("not_installed", "info", "Library not found locally; resolving a repository instead.")
        if plan is None and repository is None:
            candidates = self.finder.find(req.library, lang, req.author, None)
            for note in self.finder.notes:
                log("candidate_search", "info", note)
            if self.finder.last_search_incomplete:
                log("search_incomplete", "warning", "GitHub reported incomplete search results.")
            chosen, why = self.finder.choose(candidates, req.library, lang, req.author, req.allow_search_match)
            if chosen is None:
                if installed is not None and not candidates:      # offline / nothing found: use what is here
                    log("installed_fallback", "warning", f"No repository found for {req.library!r}; using the "
                        "installed Python package (the language profile covers Python only).")
                    plan = self._installed_plan(installed, req.version)
                else:
                    log("repository_choice_required", "error",
                        f"Several projects are named {req.library!r} ({why}). Choose one of the candidates "
                        "(repository=...) or name its author (author=...).")
                    return ResearchResult([], log.items, SourceSet(req.library, lang or ""), "needs_choice",
                                          candidates=candidates)
            else:
                log("repository_resolved", "info", f"Repository chosen: {chosen.full_name} ({why}).")
                repository, trusted = chosen.html_url, tuple(trusted_hosts_from_urls(chosen.doc_urls))
                registry = {"pypi": "python", "npm": "javascript"}.get(chosen.source)
                opts.registry_languages = (registry,) if registry else ()
                opts.description = chosen.description
                latest = chosen.latest_version if registry else ""
        if plan is None:
            tag = None
            if not version and not req.ref:      # study a release (what `pip/npm install` gives), not the HEAD
                tag, version = self._latest_release(repository, req.library, latest, log)
            plan = self._git_plan(req.library, version, repository, req.ref, trusted, log, tag)
        language = lang or (plan.src.language if plan.src is not None else "")
        if plan.src is not None and plan.src.is_stdlib and req.stdlib_docs and not opts.official_doc_urls:
            opts.official_doc_urls = (stdlib.python_doc_url(req.library, plan.src.interpreter_version),)

        parts = None
        if cache is not None:          # the cache may only ever make research faster, never make it fail
            try:
                if plan.kind == "git" and hasattr(self.resolver, "remote_commit"):
                    plan.commit = self.resolver.remote_commit(plan.url, plan.ref)   # one ls-remote, no clone
                parts = self._cache_parts(plan, req.library, language, version, opts)
            except Exception as exc:   # noqa: BLE001
                log("cache_unavailable", "info", f"Research cache not used: {type(exc).__name__}: {exc}")
        analysis = self._cache_load(cache, parts, req.refresh_cache, log)
        if analysis is not None:
            return self._finish(analysis, req, opts, log, "hit", runner, runner_factory, candidates)

        checkout: Optional[Checkout] = None
        try:
            if plan.kind == "git":
                checkout = Checkout(self.resolver, plan.url, plan.ref, self.workdir, keep).open()
                if not checkout.created:
                    log("checkout_reused", "info", f"Reused cached checkout {checkout.path}")
                src = SourceSet(req.library, language, str(checkout.path),
                                version=version if plan.verified else None, version_verified=plan.verified,
                                repository_url=plan.url, ref=plan.ref or "", commit=checkout.commit,
                                provenance="git_commit", trusted_doc_hosts=list(plan.trusted), owned_checkout=True)
            else:
                src = plan.src
            n_before = len(log.items)
            analysis = self._analyse(src, version, opts, log, installed=plan.kind == "installed")
            analysis.limitations = log.items[n_before:]
            if cache is not None and plan.kind == "git" and parts is not None and checkout.commit != plan.commit:
                parts = {**parts, "source": {**parts["source"], "commit": checkout.commit}}   # ref moved meanwhile
            removing = checkout is not None and not keep
            cache_status = self._cache_store(cache, parts, analysis, opts, removing, log)
        finally:
            if checkout is not None:
                checkout.close()            # runs on success *and* on any exception
        if checkout is not None and checkout.removed:
            src.source_root = src.api_root = None
            src.checkout_removed = True
        return self._finish(analysis, req, opts, log, cache_status, runner, runner_factory, candidates)

    def _options(self, req: ResearchRequest) -> _Options:
        return _Options(req.limit, tuple(req.tutorial_urls), req.tutorial_text, tuple(req.doc_urls),
                        req.official_doc_text, tuple(req.trusted_doc_hosts), req.docs_base_url,
                        req.include_deprecated, req.min_evidence, tuple(req.include), tuple(req.exclude))

    def _cache_load(self, cache, parts, refresh: bool, log: _Log) -> Optional[_Analysis]:
        if cache is None or parts is None or refresh:
            return None
        try:
            stored = cache.load(parts)
        except Exception as exc:   # noqa: BLE001
            log("cache_unavailable", "info", f"Research cache not readable: {type(exc).__name__}: {exc}")
            return None
        if stored is None:
            return None
        try:
            analysis = _Analysis.from_dict(stored)
        except Exception as exc:   # noqa: BLE001 - any malformed entry is just a miss
            log("cache_unreadable", "info", f"Ignored a damaged research-cache entry: {exc}")
            return None
        log.items += analysis.limitations
        log("cache_hit", "info", "Analysis loaded from the research cache (same source revision and "
            "inputs, same module code); ranking was recomputed for this request.")
        return analysis

    def _cache_store(self, cache, parts, analysis: _Analysis, opts: _Options, removing: bool, log: _Log) -> str:
        if cache is None:
            return "disabled"
        if parts is None or ({l.code for l in analysis.limitations} & _NOT_CACHEABLE_CODES):
            return "not_cacheable"
        stored_src = asdict(analysis.src)
        if removing:                                  # the clone / unpacked archive is about to be deleted
            stored_src.update(source_root=None, api_root=None, checkout_removed=True)
        payload = {**analysis.to_dict(), "source": stored_src}
        try:
            ok = cache.store(parts, payload, opts.uses_urls)
        except Exception as exc:   # noqa: BLE001
            ok, cache.last_error = False, f"{type(exc).__name__}: {exc}"
        if not ok:
            log("cache_write_failed", "info", f"Could not write the research cache: {cache.last_error}")
        return "stored" if ok else "store_failed"

    # ===================================================================== analysis (needs the source)
    def _analyse(self, src: SourceSet, version: Optional[str], opts: _Options, log: _Log,
                 installed: bool = False) -> _Analysis:
        """installed: an installed Python package or standard module (source_root is a shared folder such as
        site-packages, so only the package itself is read)."""
        root = Path(src.source_root or "")
        prof = self._profile(src, opts, log, installed)
        if not installed and root.is_dir():
            src.package_dir = languages.api_root_for(prof, src.language)
        self._read_manifest(src, version, opts, log)
        records, coverage = self._extract(src, log)
        doc_hits = self._apply_docs(records, src, opts, log)
        spec, info, raw = self._package_material(src, opts, log, installed)
        readme = raw.pop("_readme", "")
        usage = self._mine_usage(src, opts, log, [(readme, "README (package description)")] if readme else [])
        if records and not any(r.exported for r in records):
            log("no_public_surface", "warning", "No API item could be traced to a public namespace; non-public "
                "items were ranked instead.")
        extras = {"profile": asdict(prof), "sandbox": asdict(spec), "library": asdict(info), "materials": raw,
                  "tokens_z": _pack_tokens(self._tokens(src, installed))}
        return _Analysis(src, records, usage, coverage, doc_hits, [], extras)

    def _profile(self, src: SourceSet, opts: _Options, log: _Log, installed: bool = False) -> LanguageProfile:
        root = Path(src.source_root or "")
        if installed or not root.is_dir():
            return _single_profile(src.language or "python", "installed Python package" if not src.is_stdlib
                                   else f"Python {src.interpreter_version} standard library")
        requested = src.language or None
        prof = languages.profile(root, src.library, requested, opts.registry_languages)
        if not src.language:
            src.language = prof.researched
            if src.language not in SUPPORTED_LANGUAGES:
                raise ValueError(f"{src.library}'s main API language is {prof.main or 'unknown'}, which this module "
                                 f"cannot research (supported: {', '.join(SUPPORTED_LANGUAGES)}).")
            log("language_detected", "info", f"Researched language: {src.language} "
                f"(main API language: {prof.main or 'unknown'}).")
        if prof.multi_language_api or prof.note:
            log("language_choice" if prof.choice_required else "languages", "warning" if prof.choice_required
                else "info", prof.note or "Public APIs in several languages.")
        return prof

    def _package_material(self, src: SourceSet, opts: _Options, log: _Log, installed: bool = False
                          ) -> tuple[SandboxSpec, LibraryInfo, dict]:
        """Sandbox spec, library card and raw lecture material, read while the source is still on disk."""
        root = Path(src.source_root or "")
        version = src.version or ""
        if src.is_stdlib:                                       # Python standard library
            spec = SandboxSpec("python", True, version=src.interpreter_version, imports=[src.library],
                               runtime={"python": src.interpreter_version}, is_stdlib=True,
                               install="(part of Python)")
            info = LibraryInfo(src.library, "python", src.interpreter_version, is_stdlib=True,
                               documentation=stdlib.python_doc_url(src.library, src.interpreter_version))
            return spec, info, {"examples": [], "project_ideas": [], "doc_headings": [], "changelog": []}
        if installed:
            spec, info, readme = _installed_package(src)
            raw = codeblocks.collect_from_text(readme[0], "README (package description)", "python", readme[1]) \
                if readme[0] else {"examples": [], "project_ideas": [], "doc_headings": []}
            raw["changelog"] = []
            raw["_readme"] = readme[0]          # usage evidence (not stored: the examples above are)
            return spec, info, raw
        spec, meta = packaging.sandbox_spec(root, src.package_dir, src.language, src.library, version)
        info = packaging.library_info(src.library, src.language, version, meta, src.repository_url,
                                      opts.description, root)
        parts = [codeblocks.collect(root, src.language, root)]
        if src.package_dir:
            parts.append(codeblocks.collect(root / src.package_dir, src.language, root))
        raw = codeblocks.merge(*parts)
        try:
            raw["changelog"] = changelog.collect(root / src.package_dir if src.package_dir else root, root) or \
                (changelog.collect(root, root) if src.package_dir else [])
        except Exception as exc:  # noqa: BLE001 - an odd changelog must never break research
            log("changelog_unreadable", "info", f"Changelog not read: {type(exc).__name__}: {exc}")
            raw["changelog"] = []
        for note in spec.notes:
            log("sandbox_note", "info", note)
        return spec, info, raw

    @staticmethod
    def _tokens(src: SourceSet, installed: bool = False) -> set[str]:
        """Identifiers of the library's code (its language folder; for an installed package, the package)."""
        if installed:
            base = Path(src.api_root or "")
        else:
            base = Path(src.source_root or "") / src.package_dir if src.package_dir else Path(src.source_root or "")
        if base.is_file():
            return set(re.findall(r"[A-Za-z_$][\w$]*", base.read_text(encoding="utf-8", errors="replace")))
        return source_tokens(base, src.language) if base.is_dir() else set()

    # ===================================================================== after analysis (cheap, every call)
    def _finish(self, a: _Analysis, req: ResearchRequest, opts: _Options, log: _Log, cache_status: str,
                runner, runner_factory, candidates: list[RepositoryCandidate]) -> ResearchResult:
        src, records, usage = a.src, a.records, a.usage
        prof = LanguageProfile.from_dict(a.extras["profile"]) if a.extras.get("profile") else None
        spec = SandboxSpec(**a.extras["sandbox"]) if a.extras.get("sandbox") else None
        info = LibraryInfo(**a.extras["library"]) if a.extras.get("library") else None
        raw = a.extras.get("materials") or {}
        if info is not None and src.version and not info.version:
            info.version = src.version

        reports, mentions, supplied = self._verify_documents(req, a, spec, runner, runner_factory, log)
        fav = favour_from_request(_goal_list(req.goals), req.level, mentions, req.centrality)
        core = self.ranker.select_core(records, opts.limit, usage, opts.include_deprecated, opts.min_evidence,
                                       include=opts.include, exclude=opts.exclude, favour=fav)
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
        if fav.goals and not any(r.score_breakdown.get("signals", {}).get("goals", 0) > 0 for r in core):
            log("goals_unmatched", "info", "No selected API matches the stated goals by name or description "
                "(goals are matched on English keywords).")
        self._add_permalinks(core, src)
        materials.refine_purposes(core)
        self._evidence_warnings(core, log)
        status = self._status(src, src.requested_version, records, log)

        version = src.version or src.interpreter_version or ""
        built = materials.build(core, records, raw, src.language, version, src.repository_url, src.commit,
                                permalink)
        examples = supplied + built["examples"]
        coverage = {**a.coverage, "records_matched_in_docs": a.doc_hits,
                    "usage_call_names": sum(1 for k in usage.counts if not k.startswith(("tok:", "ctok:"))),
                    "usage_files": dict(usage.files), "cache": cache_status, "ranking": fav.describe()}
        if prof is not None:
            prof.researched = src.language
        return ResearchResult(core, log.items, src, status, len(records), coverage, library=info,
                              candidates=candidates, languages=prof, sandbox=spec, topics=built["topics"],
                              examples=examples, version_notes=built["version_notes"],
                              project_ideas=built["project_ideas"], doc_reports=reports)

    def _verify_documents(self, req: ResearchRequest, a: _Analysis, spec: Optional[SandboxSpec], runner,
                          runner_factory, log: _Log) -> tuple[list[DocReport], dict[str, int], list[CodeExample]]:
        """Verify every supplied document against the analysed source before anything in it is used."""
        if not req.doc_files:
            return [], {}, []
        src = a.src
        docs = []
        for path in req.doc_files:
            doc = read_document(path)
            docs.append(doc)
            for p in doc.problems:
                log("doc_unreadable" if not doc.sections else "doc_note", "warning", f"{Path(path).name}: {p}")
        language = src.language
        has_code = any(c for d in docs for s in d.sections for c in s.code
                       if {"typescript": "javascript"}.get(c.language, c.language) in (language, ""))
        run = runner
        if run is None and runner_factory is not None and req.run_examples and has_code and spec is not None:
            try:
                run = runner_factory(spec, src)
            except Exception as exc:  # noqa: BLE001 - no sandbox: static checks only
                log("doc_examples_not_run", "warning", f"The sandbox could not be prepared, so the documents' "
                    f"examples were not run (static checks only): {type(exc).__name__}: {exc}")
        elif run is None and req.run_examples and has_code:
            log("doc_examples_not_run", "info", "No sandbox runner was given: the documents' examples were not "
                "run; their API names, signatures and version statements were still checked.")
        version = src.version or src.interpreter_version or ""
        tokens = a.tokens
        if tokens is None:
            log("doc_check_partial", "info", "The source's identifiers are not available (old cache entry): names "
                "that are missing from the API list are reported as unconfirmed, not as contradictions.")
        verifier = DocVerifier(a.records, language, src.library, version, spec.imports if spec else [], run,
                               req.run_examples, tokens)
        reports, mentions, supplied = [], Counter(), []
        for doc in docs:
            rep = verifier.verify(doc, source_available=bool(a.records))
            reports.append(rep)
            name = Path(doc.path).name
            n = rep.summary
            log("doc_verified" if rep.status == "verified" else "doc_contradicts_source" if rep.status ==
                "contradicted" else "doc_partially_verified", "warning" if rep.status == "contradicted" else "info",
                f"{name}: {rep.status} - {n.get('verified', 0)} section(s) verified, {n.get('contradicted', 0)} "
                f"contradicted, {n.get('unverified', 0)} unverified; examples: {n.get('examples_passed', 0)} passed, "
                f"{n.get('examples_failed', 0)} failed, {n.get('examples_skipped', 0)} skipped. Only verified "
                "sections are usable for lectures.")
            for sec in rep.sections:
                if not sec.usable_for_lectures:
                    continue
                for api in sec.apis:
                    mentions[api] += 1
                for ex in sec.examples:
                    if ex.status == "passed":
                        h = hashlib.sha1(ex.code.encode()).hexdigest()[:10]
                        supplied.append(CodeExample(f"sd-{h}", language, ex.code, sec.heading, "supplied_doc",
                                                    name, apis=list(sec.apis), complete_program=True))
        return reports, dict(mentions), supplied

    # ===================================================================== standard libraries (Java, Node.js)
    def _java_stdlib(self, req: ResearchRequest, runner, runner_factory, log: _Log) -> ResearchResult:
        home = stdlib.java_home()
        if home is None:
            raise ValueError("No JDK with sources found (set JAVA_HOME to a JDK that has lib/src.zip).")
        version = stdlib.java_version(home)
        stdlib.check_runtime_version("java", version, req.version)
        src_zip = home / "lib" / "src.zip"
        if not src_zip.is_file():
            raise ValueError(f"The JDK at {home} has no lib/src.zip (install the JDK source package).")
        opts = self._options(req)
        cache = self.cache if req.use_cache else None
        st = src_zip.stat()
        parts = self._std_parts(req, opts, "java", {"kind": "jdk", "version": version, "zip_size": st.st_size,
                                                    "zip_mtime": int(st.st_mtime)}) if cache is not None else None
        analysis = self._cache_load(cache, parts, req.refresh_cache, log)
        if analysis is not None:
            return self._finish(analysis, req, opts, log, "hit", runner, runner_factory, [])
        major = stdlib.java_major(version)
        with stdlib.TempDir(self.workdir) as tmp:
            n, module = stdlib.unpack_java_package(src_zip, req.library, tmp)
            if not n:
                raise ValueError(f"{req.library!r} is not a package of the JDK {version} (no sources in lib/src.zip).")
            pkg_dir = tmp / req.library.replace(".", "/")
            src = SourceSet(req.library, "java", str(tmp), str(pkg_dir), version=version, requested_version=req.version,
                            version_verified=True, provenance="stdlib_runtime", is_stdlib=True,
                            interpreter_version=version, trusted_doc_hosts=["docs.oracle.com"], owned_checkout=True)
            src.url_template = self.url_templates.get(req.library, "")
            n_before = len(log.items)
            records, coverage = self._extract(src, log)
            doc_hits = self._apply_docs(records, src, opts, log)
            usage, sampled = Usage(), 0
            for path, text in stdlib.java_usage_corpus(src_zip, req.library):
                usage.add_text(text, path, source="test")
                sampled += 1
            usage.files["jdk_sources_sampled"] = sampled
            self._doc_examples_as_usage(records, usage)
            self._supplied_usage(usage, opts, log)
            doc = f"https://docs.oracle.com/en/java/javase/{major}/docs/api/{module}/" \
                  f"{req.library.replace('.', '/')}/package-summary.html"
            spec = SandboxSpec("java", True, version=version, install="(part of the JDK)", imports=[req.library],
                               runtime={"java": major}, is_stdlib=True)
            info = LibraryInfo(req.library, "java", version, f"Java SE {major} package {req.library} "
                               f"(module {module}).", documentation=doc, registry="", is_stdlib=True)
            extras = {"profile": asdict(_single_profile("java", f"Java {version} standard library")),
                      "sandbox": asdict(spec), "library": asdict(info),
                      "materials": {"examples": [], "project_ideas": [], "doc_headings": [], "changelog": []},
                      "tokens_z": _pack_tokens(source_tokens(pkg_dir, "java"))}
            analysis = _Analysis(src, records, usage, coverage, doc_hits, log.items[n_before:], extras)
            cache_status = self._cache_store(cache, parts, analysis, opts, True, log)
        src.source_root = src.api_root = None
        src.checkout_removed = True
        log("stdlib_sources_removed", "info", f"Read {n} source file(s) of {req.library} from the JDK's src.zip; "
            "the unpacked copy has been deleted.")
        return self._finish(analysis, req, opts, log, cache_status, runner, runner_factory, [])

    def _node_stdlib(self, req: ResearchRequest, runner, runner_factory, log: _Log) -> ResearchResult:
        from .extractors.typescript import TypeScriptExtractor, jsdoc_examples
        name = req.library.removeprefix("node:")
        runtime = stdlib.node_version()
        if runtime:
            stdlib.check_runtime_version("node", runtime, req.version)
        elif not req.version:
            raise ValueError("Node.js was not found: install it, or pass version=<major> (e.g. 22) to research "
                             "that release's built-in modules without running them.")
        version = runtime or req.version
        major = version.split(".")[0]
        release = stdlib.latest_node_typings(self.client, major)
        opts = self._options(req)
        cache = self.cache if req.use_cache else None
        parts = self._std_parts(req, opts, "javascript", {"kind": "node", "version": version,
                                                          "types_node": release["version"]}) \
            if cache is not None else None
        analysis = self._cache_load(cache, parts, req.refresh_cache, log)
        if analysis is not None:
            return self._finish(analysis, req, opts, log, "hit", runner, runner_factory, [])
        with stdlib.TempDir(self.workdir) as tmp:
            stdlib.download_node_typings(self.client, release, tmp)
            tops = [d for d in tmp.iterdir() if d.is_dir() and (d / "package.json").is_file()]
            if len(tops) != 1:                       # "node" or "node v22.20", depending on the release
                raise ValueError(f"Unexpected layout of @types/node {release['version']}: {[d.name for d in tops]}")
            root = tops[0]
            src = SourceSet(name, "javascript", str(root), str(root), version=version, requested_version=req.version,
                            version_verified=bool(runtime), provenance="stdlib_runtime", is_stdlib=True,
                            interpreter_version=version, trusted_doc_hosts=["nodejs.org"], owned_checkout=True)
            src.url_template = self.url_templates.get(name, "")
            n_before = len(log.items)
            if not runtime:
                log("runtime_missing", "warning", f"Node.js is not installed: researched the typings of Node "
                    f"{major} (@types/node {release['version']}) without a runtime to check them against.")
            records, coverage = self._extract(src, log, TypeScriptExtractor(stdlib.node_module_names(name)))
            coverage["types_node"] = release["version"]
            doc_hits = self._apply_docs(records, src, opts, log)
            usage = Usage()
            for r in records:
                for i, ex in enumerate(jsdoc_examples(r.doc or "")):
                    usage.add_text(ex, f"{r.source_path}#example{i}", source="doc")
            log("stdlib_usage_basis", "info", "Usage evidence for Node.js built-ins is the examples in Node's own "
                "documentation (about one per function), so the order is only a rough guide: pass tutorial_urls "
                "or tutorial_text for a ranking based on real code.")
            self._supplied_usage(usage, opts, log)
            spec = SandboxSpec("javascript", True, version=version, install="(built into Node.js)",
                               imports=[f"node:{name}"], runtime={"node": major}, is_stdlib=True)
            info = LibraryInfo(name, "javascript", version, f"Node.js {major} built-in module {name!r}.",
                               documentation=f"https://nodejs.org/docs/latest-v{major}.x/api/{name.split('/')[0]}.html",
                               is_stdlib=True)
            extras = {"profile": asdict(_single_profile("javascript", f"Node.js {version} built-in modules")),
                      "sandbox": asdict(spec), "library": asdict(info),
                      "materials": {"examples": [], "project_ideas": [], "doc_headings": [], "changelog": []},
                      "tokens_z": _pack_tokens(source_tokens(root, "javascript"))}
            analysis = _Analysis(src, records, usage, coverage, doc_hits, log.items[n_before:], extras)
            cache_status = self._cache_store(cache, parts, analysis, opts, True, log)
        src.source_root = src.api_root = None
        src.checkout_removed = True
        return self._finish(analysis, req, opts, log, cache_status, runner, runner_factory, [])

    def _std_parts(self, req: ResearchRequest, opts: _Options, language: str, source: dict) -> dict:
        return self._key(req.library, language, req.version, source, opts)

    @staticmethod
    def _doc_examples_as_usage(records: list[ApiRecord], usage: Usage) -> None:
        """Examples inside the API's own documentation count as tutorial usage."""
        for r in records:
            if r.doc and ("{@code" in r.doc or "<pre>" in r.doc or "@example" in r.doc or ">>>" in r.doc):
                for i, ex in enumerate(parse_doc(r.doc, r.parameters, r.return_type).get("examples", [])):
                    usage.add_text(ex, f"{r.source_path}#example{i}", source="doc")

    # ===================================================================== pipeline steps
    def _read_manifest(self, src: SourceSet, version: Optional[str], opts: _Options, log: _Log) -> None:
        src.requested_version = version
        src.url_template = self.url_templates.get(src.library, "")
        repo = Path(src.source_root or "")
        root = repo / src.package_dir if src.package_dir else repo
        name, manifest_version, project_urls = read_manifest(root) if root.is_dir() else (None, None, [])
        src.manifest_name = name
        norm = (name or "").lower().replace("_", "-")
        for suffix in ("-parent", "-project", "-root"):     # Maven/Gradle aggregator: gson-parent
            norm = norm[: -len(suffix)] if norm.endswith(suffix) else norm
        if name and norm != src.library.lower().replace("_", "-"):
            log("manifest_name_mismatch", "warning",
                f"Manifest name {name!r} differs from requested {src.library!r}; confirm this is the right project.")
        self._verify_version(src, version, manifest_version)
        if src.version and not src.version_verified and re.fullmatch(
                r"(?i)0\.0\.0(?:[-+.].*)?|.*(?:development|semantic|placeholder).*", src.version):
            log("version_placeholder", "warning", f"The manifest's version {src.version!r} is a placeholder (the "
                "real number is set at release time): this is unreleased code, so the version is unknown.")
            src.version = None
        src.trusted_doc_hosts = sorted(set(src.trusted_doc_hosts)
                                       | set(trusted_hosts_from_urls(project_urls + [src.repository_url]))
                                       | {h.lower() for h in opts.trusted_doc_hosts}
                                       | ({"docs.python.org"} if src.is_stdlib else set()))
        src.api_root = src.api_root or str(detect_api_root(root, src.library, src.language))

    def _extract(self, src: SourceSet, log: _Log, extractor=None) -> tuple[list[ApiRecord], dict]:
        extractor = extractor or extractor_for(src.language)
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
                if src.is_stdlib and "docs.python.org" in url and url not in (opts.tutorial_urls or ()):
                    log("stdlib_doc_unavailable", "info", f"The official documentation page could not be read "
                        f"({exc}); descriptions come from the docstrings.")
                else:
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
            log("no_docs", "info", "No official documentation URL or text supplied: descriptions come from the "
                "source's docstrings/comments; the repository's own docs and examples were used for usage, examples "
                "and topics.")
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

    def _mine_usage(self, src: SourceSet, opts: _Options, log: _Log,
                    extra: list[tuple[str, str]] = ()) -> Usage:
        miner = UsageMiner()
        usage = miner.mine_for(src)
        for text, name in extra:                     # e.g. an installed package's README (its long description)
            usage.add_text(text, name, source="doc")
            usage.files["package_description"] = usage.files.get("package_description", 0) + 1
        if miner.symlinks_skipped:
            log("usage_symlinks_skipped", "info", f"Ignored {len(miner.symlinks_skipped)} symlink(s) among "
                "docs/tests so nothing outside the source tree is read")
        self._supplied_usage(usage, opts, log)
        return usage

    def _supplied_usage(self, usage: Usage, opts: _Options, log: _Log) -> None:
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
    def _installed_plan(self, installed: SourceSet, version: Optional[str]) -> _Plan:
        if version and installed.version and not installed.is_stdlib and not versions_equal(installed.version, version):
            raise ValueError(f"{installed.library} {installed.version} is installed but {version} was requested; "
                             "pass repository=... to fetch the requested version.")
        installed.version_verified = bool(version and installed.version and not installed.is_stdlib
                                          and versions_equal(installed.version, version))
        return _Plan("installed", installed)

    def _latest_release(self, repository: str, library: str, registry_latest: str,
                        log: _Log) -> tuple[Optional[str], Optional[str]]:
        """(tag, version) of the release to study when none was asked for: the registry's latest version when
        the repository tags it, else the newest final release tag; (None, None) = the default branch."""
        url = self.resolver.to_clone_url(repository)
        try:
            if registry_latest:
                tag = self.resolver.resolve_ref(url, registry_latest, library)
                if tag:
                    log("latest_release", "info", f"No version given: studied the latest release {registry_latest} "
                        "(the version the sandbox installs), not the unreleased default branch.")
                    return tag, registry_latest
            if hasattr(self.resolver, "latest_release"):
                found = self.resolver.latest_release(url, library)
                if found:
                    log("latest_release", "info", f"No version given: studied the newest release tag {found[0]} "
                        f"(version {found[1]}), not the unreleased default branch.")
                    return found
        except RuntimeError as exc:
            log("latest_release_unknown", "info", f"Could not list the repository's releases: {exc}")
        return None, None

    def _git_plan(self, library: str, version: Optional[str], repository: str, ref: Optional[str],
                  trusted: tuple[str, ...], log: _Log, known_tag: Optional[str] = None) -> _Plan:
        """Decide what to clone. Nothing is cloned here. known_tag: a tag already matched to `version`."""
        url = self.resolver.to_clone_url(repository)
        verified = False
        if known_tag and version and ref is None:
            ref, verified = known_tag, True
        elif ref is None and version:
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
                                      "verified": plan.verified, "trusted": sorted(plan.trusted),
                                      "registry_languages": sorted(opts.registry_languages)}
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
        return self._key(library, language, version, source, opts)

    def _key(self, library: str, language: str, version: Optional[str], source: dict, opts: _Options) -> dict:
        def digest(text: str) -> str:
            return hashlib.sha256(text.encode("utf-8")).hexdigest() if text.strip() else ""
        return ResearchCache.key_parts(
            library=library, language=language or "", requested_version=version or "", source=source,
            parser=parser_versions(language or ""),
            tutorial_urls=list(opts.tutorial_urls), tutorial_text=digest(opts.tutorial_text),
            official_doc_urls=list(opts.official_doc_urls), official_doc_text=digest(opts.official_doc_text),
            trusted_doc_hosts=sorted(h.lower() for h in opts.trusted_doc_hosts), docs_base_url=opts.docs_base_url,
            url_template=self.url_templates.get(library, ""), description=digest(opts.description))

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
        stdlib_dir = Path(sysconfig.get_paths()["stdlib"]).resolve()
        origin_s = str(spec.origin or "") if spec is not None else ""
        if spec is not None and origin_s == "frozen":       # 3.11+: os, codecs, ... are frozen; their source is here
            for cand in (stdlib_dir / f"{top}.py", stdlib_dir / top / "__init__.py"):
                if cand.is_file():
                    origin_s = str(cand)
                    break
        if spec is None or not origin_s.endswith(".py"):
            return None   # not installed, builtin, or C extension: no Python source to read
        origin = Path(origin_s).resolve()
        api = origin.parent if origin.name == "__init__.py" else origin
        for part in rest:
            if api.is_dir() and (api / part).is_dir():
                api = api / part
            elif api.is_dir() and (api / f"{part}.py").is_file():
                api = api / f"{part}.py"
            else:
                return None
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


def _single_profile(language: str, why: str) -> LanguageProfile:
    return LanguageProfile(main=language, researched=language, api_languages=[language],
                           items=[LanguageInfo(language, "main_api", language in languages.SANDBOX_LANGUAGES,
                                               score=1.0, evidence=[why])])


def _installed_package(src: SourceSet) -> tuple[SandboxSpec, LibraryInfo, tuple[str, str]]:
    """Sandbox spec and library card of an installed distribution, from its metadata (no import)."""
    from importlib import metadata
    top = src.library.split(".")[0]
    dist_name, meta = top, None
    try:
        names = metadata.packages_distributions().get(top) or []
    except Exception:  # noqa: BLE001
        names = []
    for cand in names + [top, top.replace("_", "-")]:
        try:
            meta = metadata.metadata(cand)
            dist_name = meta.get("Name") or cand
            break
        except metadata.PackageNotFoundError:
            continue
    version = src.version or ""
    spec = SandboxSpec("python", True, package=dist_name, version=version,
                       install=f"pip install {dist_name}=={version}" if version else f"pip install {dist_name}",
                       imports=[top])
    if meta is None:
        return spec, LibraryInfo(src.library, "python", version), ("", "")
    if meta.get("Requires-Python"):
        spec.runtime["python"] = meta["Requires-Python"]
    urls = {}
    for line in meta.get_all("Project-URL") or []:
        k, _, v = line.partition(",")
        urls[k.strip().lower()] = v.strip()
    repo = next((v for k, v in urls.items() if k in ("source", "source code", "repository", "code", "github")), "")
    info = LibraryInfo(src.library, "python", version, (meta.get("Summary") or "")[:500],
                       homepage=meta.get("Home-page") or urls.get("homepage", ""),
                       documentation=urls.get("documentation", "") or urls.get("docs", ""), repository=repo,
                       license=(meta.get("License-Expression") or meta.get("License") or "").split("\n")[0][:80],
                       keywords=[k for k in re.split(r"[,\s]+", meta.get("Keywords") or "") if k][:12],
                       registry="pypi")
    body = meta.get_payload() if hasattr(meta, "get_payload") else ""
    body = body or meta.get("Description") or ""
    ctype = (meta.get("Description-Content-Type") or "").lower()
    fmt = "markdown" if "markdown" in ctype else "rst" if "rst" in ctype or "x-rst" in ctype else \
        ("markdown" if re.search(r"(?m)^#{1,3} |```", body) else "rst")
    skip = ("#", "[!", "<", "..", "|")                    # headings, badges, HTML, directives, tables
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip() and not p.lstrip().startswith(skip)]
    info.readme_intro = "\n\n".join(paras[:2])[:900]
    return spec, info, (body, fmt)


def discover(query: str, language: Optional[str] = None, limit: int = 5, author: Optional[str] = None
             ) -> tuple[list, bool]:
    """Agent-facing helper: up to `limit` same-name candidates, most popular first (nothing is cloned).
    Returns (candidates, search_incomplete)."""
    finder = CandidateFinder()
    cands = finder.find(query, normalize_language(language) if language else None, author, None, limit)
    return cands, finder.last_search_incomplete
