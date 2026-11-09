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
        meta = {**asdict(self.source), "revision": self.source.revision, "status": self.status,
                "extracted_total": self.extracted_total, "estimate_basis": ESTIMATE_BASIS}
        return {"metadata": meta, "coverage": self.coverage,
                "limitations": [asdict(l) for l in self.limitations], "apis": [asdict(r) for r in self.records]}

    def export(self, path: str) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")


class AmbiguousRepositoryError(RuntimeError):
    """No confirmed repository. The agent (or user) must pick one and pass repository=..."""
    def __init__(self, library: str, candidates: list[RepositoryCandidate], incomplete: bool = False):
        note = " (GitHub reported incomplete search results)" if incomplete else ""
        names = ", ".join(c.full_name for c in candidates) or "<no candidates>"
        super().__init__(f"Could not confirm the repository for {library!r}{note}. Candidates: {names}. "
                         "Pass repository='owner/name', or allow_search_match=True to trust the top search hit.")
        self.candidates, self.incomplete = candidates, incomplete
