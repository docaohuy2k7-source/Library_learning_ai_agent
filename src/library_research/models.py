"""Data model shared by every stage: API records, evidence, source identity and the final result."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

ESTIMATE_BASIS = ("minutes = base + 3 x (parameters + 2 x prerequisites + 2 if class), clamped 5..60; "
                  "a shape heuristic, not a prediction of learner time")


@dataclass
class Evidence:
    """One auditable piece of support for an API record."""
    source_type: str          # declaration | docstring | source_comment | official_docs | unverified_docs
                              # | supplied_docs | usage_example
    excerpt: str = ""         # exact supporting text (trimmed)
    source_url: str = ""      # docs page, or a commit-pinned permalink for code
    source_path: str = ""     # repo-relative path (code)
    line: int = 0
    location: str = ""        # heading / anchor / note
    api_id: str = ""
    revision: str = ""        # commit, version or interpreter version
    version_match: str = ""   # exact | unknown | mismatch (docs only)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Evidence":
        return cls(**{k: v for k, v in d.items() if k in _EVIDENCE_FIELDS})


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
                                        # | constant | type_alias | constructor (folded into its class)
    signature: str = ""
    parameters: list[str] = field(default_factory=list)
    return_type: str = ""
    constructors: list[str] = field(default_factory=list)
    purpose: str = ""
    purpose_origin: str = ""            # official_docs | docstring | source_comment | unverified_docs | ...
    doc_url: str = ""
    source_url: str = ""                # commit-pinned permalink to the declaration (GitHub sources)
    parent: str = ""                    # scoped name of the enclosing class
    prerequisites: list[str] = field(default_factory=list)
    called_after: list[str] = field(default_factory=list)   # mined: usually used after these in examples
    deprecated: bool = False
    exported: bool = True
    export_evidence: str = ""           # package_root | __all__ | public_module | header | source_fallback
                                        # | export_statement | public_modifier | interface_member | ""
    evidence_level: str = "weak"        # strong (trusted docs or real usage) | moderate | weak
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
    # added in 3.2 (all optional, so older consumers are unaffected)
    doc_usage_count: int = 0            # uses in README/docs/tutorials/examples (each file counted <= 3)
    test_usage_count: int = 0           # uses in the library's own test suite (each file counted <= 3)
    bases: list[str] = field(default_factory=list)   # base classes as written (Python)
    defined_in: str = ""                # module that defines it, when `module` is a shorter public alias
    inherited_from: str = ""            # base class a member was copied from (DataFrame.head <- NDFrame)
    # added in 4.0 (lecture material; all optional)
    doc: str = ""                       # the full doc comment / docstring, trimmed (raw, as written in source)
    doc_confidence: float = 0.0         # how sure the comment belongs to this API (0 = no comment chosen)
    group: str = ""                     # the source's own section heading over it ("Windows", "Widgets: Main")
    group_doc: str = ""                 # that section's text, when it talks about this API
    facts: dict[str, Any] = field(default_factory=dict)   # parsed doc: params, returns, raises, notes, warnings,
                                        # since, deprecated_note, examples (see extractors/doccomments.py)
    score_breakdown: dict[str, float] = field(default_factory=dict)   # ranking signals and total, 0..1
    topic: str = ""                     # id of the topic it is taught in (materials)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ApiRecord":
        known = {k: v for k, v in d.items() if k in _API_FIELDS}
        known["evidence"] = [Evidence.from_dict(e) for e in d.get("evidence", [])]
        known["examples"] = [Evidence.from_dict(e) for e in d.get("examples", [])]
        return cls(**known)


FunctionRecord = ApiRecord  # backwards-compatible name
_EVIDENCE_FIELDS = frozenset(f.name for f in fields(Evidence))
_API_FIELDS = frozenset(f.name for f in fields(ApiRecord))


@dataclass
class SourceSet:
    """Which code was analysed, where it came from, and how sure we are about its version."""
    library: str
    language: str
    source_root: Optional[str] = None   # None after a temporary checkout has been deleted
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
    owned_checkout: bool = False        # True when this module cloned the source itself
    checkout_removed: bool = False      # True once that clone has been deleted
    package_dir: str = ""               # repo-relative folder publishing the researched language ("" = root)

    @property
    def revision(self) -> str:
        return self.commit or self.version or (f"python-{self.interpreter_version}" if self.is_stdlib else "")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SourceSet":
        return cls(**{k: v for k, v in d.items() if k in {f.name for f in fields(cls)}})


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
    source: str = "github-search"       # pypi | npm | github-search | given
    exact_match: bool = False
    fork: bool = False
    archived: bool = False
    doc_urls: list[str] = field(default_factory=list)
    # added in 4.0
    owner: str = ""
    forks: int = 0
    pushed_at: str = ""
    license: str = ""
    registry_confirmed: bool = False    # a package registry (PyPI / npm) points at this repository
    popularity: float = 0.0             # 0..1, see sources/candidates.py
    chosen: bool = False
    latest_version: str = ""            # newest release the registry lists (PyPI / npm)


@dataclass
class LanguageInfo:
    """One language found in a library's repository, and what role it plays for a learner."""
    language: str                       # python | javascript | typescript | cpp | java | kotlin | rust | go | ...
    role: str = "implementation"        # main_api | api | implementation | tooling
    sandbox_supported: bool = False     # LibLearn can run this language's code
    api_root: str = ""                  # repo-relative folder of this language's public API ("" = repo root)
    package: str = ""                   # registry name, Maven coordinates or main header
    manifest: str = ""                  # repo-relative manifest that publishes it
    code_bytes: int = 0
    code_share: float = 0.0             # share of the library's source code (tests/docs/vendor excluded)
    doc_snippets: int = 0               # code blocks in README/docs written in this language
    score: float = 0.0                  # how much users interact with this language's API (0..1)
    evidence: list[str] = field(default_factory=list)


@dataclass
class LanguageProfile:
    main: str = ""                      # the language users mostly write against this library
    researched: str = ""                # the language whose API this result describes
    api_languages: list[str] = field(default_factory=list)   # every language with a public API, best first
    multi_language_api: bool = False    # more than one language has a public API (bindings / SDKs)
    choice_required: bool = False       # no language was requested and several runnable API languages exist
    items: list[LanguageInfo] = field(default_factory=list)
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "LanguageProfile":
        d = dict(d)
        d["items"] = [LanguageInfo(**i) for i in d.get("items", [])]
        return cls(**{k: v for k, v in d.items() if k in {f.name for f in fields(cls)}})


@dataclass
class SandboxSpec:
    """What the sandbox must prepare to run code that uses this library version."""
    language: str
    supported: bool = False
    package: str = ""                   # PyPI / npm name, or library name for C++
    version: str = ""
    install: str = ""                   # the command a person would run
    imports: list[str] = field(default_factory=list)   # import names / headers / Java packages / require specifier
    coordinates: str = ""               # Java: groupId:artifactId
    runtime: dict[str, str] = field(default_factory=dict)   # python / node / java / cxx_std requirement
    header_only: Optional[bool] = None  # C++
    is_stdlib: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class LibraryInfo:
    name: str
    language: str = ""
    version: str = ""
    description: str = ""
    homepage: str = ""
    documentation: str = ""
    repository: str = ""
    license: str = ""
    keywords: list[str] = field(default_factory=list)
    registry: str = ""                  # pypi | npm | maven | ""
    is_stdlib: bool = False
    readme_intro: str = ""              # first paragraphs of the README (what the library is for)


@dataclass
class CodeExample:
    """A code snippet from the library's own README/docs/examples (or a supplied, verified document)."""
    id: str
    language: str
    code: str
    title: str = ""
    kind: str = "docs"                  # readme | docs | example_file | docstring | supplied_doc
    source_path: str = ""
    source_url: str = ""
    line: int = 0
    apis: list[str] = field(default_factory=list)   # api_ids of selected APIs the snippet uses
    complete_program: bool = False      # looks runnable on its own (imports + statements / main)


@dataclass
class Topic:
    id: str
    title: str
    summary: str = ""
    apis: list[str] = field(default_factory=list)   # api_ids, in teaching order
    stage: str = ""
    order: int = 0
    prerequisites: list[str] = field(default_factory=list)   # topic ids
    examples: list[str] = field(default_factory=list)        # CodeExample ids
    sources: list[str] = field(default_factory=list)         # doc pages / headings it was named after


@dataclass
class VersionNote:
    version: str
    kind: str                           # added | changed | deprecated | removed | fixed | other
    text: str
    apis: list[str] = field(default_factory=list)
    source_path: str = ""
    relation: str = ""                  # studied | older (before the studied version) | newer (after it)


@dataclass
class ProjectIdea:
    title: str
    description: str = ""
    apis: list[str] = field(default_factory=list)
    source_path: str = ""
    source_url: str = ""


@dataclass
class DocExampleCheck:
    index: int
    language: str
    status: str                         # passed | failed | skipped
    detail: str = ""
    code: str = ""


@dataclass
class DocSection:
    heading: str
    status: str = "unverified"          # verified | partially_verified | unverified | contradicted
    usable_for_lectures: bool = False
    apis: list[str] = field(default_factory=list)          # api_ids the section talks about
    unchecked: list[str] = field(default_factory=list)     # calls that may be this library's but were not checked
    problems: list[str] = field(default_factory=list)      # why it is not verified / what contradicts the source
    examples: list[DocExampleCheck] = field(default_factory=list)
    text: str = ""                      # the section text (trimmed), for lecture writers


@dataclass
class DocReport:
    """Verification of one supplied document against the researched source."""
    path: str
    format: str
    title: str = ""
    status: str = "unverified"          # verified | partially_verified | unverified | contradicted | unreadable
    version_claims: list[str] = field(default_factory=list)
    sections: list[DocSection] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


SCHEMA = "liblearn.research/4"


@dataclass
class ResearchResult:
    records: list[ApiRecord]
    limitations: list[Limitation]
    source: SourceSet
    status: str = "unverified"          # verified | unverified | incomplete | needs_choice
    extracted_total: int = 0
    coverage: dict[str, Any] = field(default_factory=dict)
    # added in 4.0: material for roadmaps, lectures, quizzes, tests and projects (all optional)
    request: dict[str, Any] = field(default_factory=dict)
    library: Optional[LibraryInfo] = None
    candidates: list[RepositoryCandidate] = field(default_factory=list)   # up to 5, most popular first
    languages: Optional[LanguageProfile] = None
    sandbox: Optional[SandboxSpec] = None
    topics: list[Topic] = field(default_factory=list)
    examples: list[CodeExample] = field(default_factory=list)
    version_notes: list[VersionNote] = field(default_factory=list)
    project_ideas: list[ProjectIdea] = field(default_factory=list)
    doc_reports: list[DocReport] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        meta = {**asdict(self.source), "revision": self.source.revision, "status": self.status,
                "extracted_total": self.extracted_total, "estimate_basis": ESTIMATE_BASIS}
        opt = lambda x: asdict(x) if x is not None else None                       # noqa: E731
        return {"schema": SCHEMA, "status": self.status, "request": self.request, "library": opt(self.library),
                "candidates": [asdict(c) for c in self.candidates], "languages": opt(self.languages),
                "sandbox": opt(self.sandbox), "topics": [asdict(t) for t in self.topics],
                "examples": [asdict(e) for e in self.examples],
                "version_notes": [asdict(v) for v in self.version_notes],
                "project_ideas": [asdict(p) for p in self.project_ideas],
                "doc_reports": [asdict(d) for d in self.doc_reports],
                # 3.x keys, unchanged
                "metadata": meta, "coverage": self.coverage,
                "limitations": [asdict(l) for l in self.limitations], "apis": [asdict(r) for r in self.records]}

    def to_compact_dict(self) -> dict[str, Any]:
        """The same result for an agent's context window: empty fields dropped, each section comment kept once
        (`facts.context` repeats `group_doc`), declaration evidence that repeats the signature dropped, full
        example programs referenced by `source_url` instead of embedded. Nothing that is not in `to_dict()`."""
        return compact(self.to_dict())

    def usable_doc_sections(self) -> list[DocSection]:
        """Sections of supplied documents that were verified against the source (safe to teach from)."""
        return [s for d in self.doc_reports for s in d.sections if s.usable_for_lectures]

    def export(self, path: str, compact: bool = False) -> None:
        data = self.to_compact_dict() if compact else self.to_dict()
        Path(path).write_text(json.dumps(data, indent=None if compact else 2, ensure_ascii=False,
                                         separators=(",", ":") if compact else None), encoding="utf-8")


_KEEP_EMPTY = {"status", "apis", "topics", "examples", "limitations"}   # an empty list here is information
COMPACT_PROGRAM_LINES = 40


def _strip(x: Any, key: str = "") -> Any:
    if isinstance(x, dict):
        out = {k: _strip(v, k) for k, v in x.items()}
        return {k: v for k, v in out.items() if k in _KEEP_EMPTY or v not in ("", None, [], {}, False)}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


def compact(d: dict[str, Any]) -> dict[str, Any]:
    """See ResearchResult.to_compact_dict. Works on a to_dict() result (also one read back from JSON)."""
    d = json.loads(json.dumps(d))
    for a in d.get("apis", []):
        facts = a.get("facts") or {}
        if facts.get("context") and facts.get("context") == a.get("group_doc"):
            facts.pop("context")
        if facts.get("summary") == a.get("purpose"):
            facts.pop("summary", None)
        if a.get("doc") == a.get("purpose"):
            a.pop("doc", None)
        a["evidence"] = [e for e in a.get("evidence", []) if not (e.get("source_type") == "declaration"
                         and e.get("excerpt") in (a.get("signature"), a.get("name"), f"struct {a.get('name')}",
                                                  f"class {a.get('name')}"))]
        for e in a.get("evidence", []) + a.get("examples", []):
            for k in ("api_id", "revision", "source_path", "line"):     # in source_url / the record itself
                if e.get("source_url") or k == "api_id":
                    e.pop(k, None)
    for ex in d.get("examples", []):
        lines = (ex.get("code") or "").splitlines()
        if ex.get("complete_program") and len(lines) > COMPACT_PROGRAM_LINES:
            ex["code"] = "\n".join(lines[:COMPACT_PROGRAM_LINES]) + f"\n// ... {len(lines) - COMPACT_PROGRAM_LINES} more " \
                "lines: see source_url"
            ex["truncated"] = True
    return _strip(d)


class AmbiguousRepositoryError(RuntimeError):
    """No confirmed repository. The agent (or user) must pick one and pass repository=... (or author=...).
    `candidates`: up to 5, most popular first."""
    def __init__(self, library: str, candidates: list[RepositoryCandidate], incomplete: bool = False):
        note = " (GitHub reported incomplete search results)" if incomplete else ""
        names = ", ".join(f"{c.full_name} ({c.stars} stars)" for c in candidates) or "<no candidates>"
        super().__init__(f"Could not confirm the repository for {library!r}{note}. Candidates: {names}. "
                         "Pass repository='owner/name', or allow_search_match=True to trust the top search hit.")
        self.candidates, self.incomplete = candidates, incomplete
