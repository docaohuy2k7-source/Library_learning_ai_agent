"""What the caller asks the research module for (one validated object for the CLI, the agent and tests).

    ResearchRequest(library="polars", version="1.9.0",            # name; version optional
                    repository=None, author="pola-rs",            # optional: repo link or author/organisation
                    language=None,                                # optional: detected (main API language)
                    doc_files=["mentor_notes.pdf"],               # optional: documents to verify and teach from
                    goals="read csv, filter rows, group and aggregate",   # what the learner wants (English words)
                    include=["DataFrame.join"], exclude=["DataFrame.pipe"], level="beginner", limit=20)
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .util import GH_REPO_RE, normalize_language

LEVELS = ("beginner", "intermediate", "advanced")
_NAME_RE = re.compile(r"^@?[\w.\-/:+]{1,100}$")
_AUTHOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-_.]{0,38}$")
MAX_DOC_FILES = 10


@dataclass
class ResearchRequest:
    library: str
    language: Optional[str] = None
    version: Optional[str] = None
    repository: Optional[str] = None        # "owner/repo" or an https URL
    author: Optional[str] = None            # GitHub owner / organisation, to pick among same-name projects
    ref: Optional[str] = None               # explicit git tag/branch/commit (instead of the version's tag)
    source_root: Optional[str] = None       # a local checkout or unpacked source (never modified or deleted)
    doc_files: list[str] = field(default_factory=list)       # .md .rst .txt .html .pdf .docx
    doc_urls: list[str] = field(default_factory=list)        # official documentation pages
    tutorial_urls: list[str] = field(default_factory=list)   # pages that show real usage
    tutorial_text: str = ""
    official_doc_text: str = ""
    trusted_doc_hosts: list[str] = field(default_factory=list)
    docs_base_url: str = ""                 # Sphinx site with objects.inv (Python)
    goals: str = ""                         # the learner's interests: boosts matching APIs in the ranking
    include: list[str] = field(default_factory=list)          # APIs the learner wants (always selected)
    exclude: list[str] = field(default_factory=list)          # APIs never selected
    level: str = "beginner"
    limit: int = 20
    include_deprecated: bool = False
    min_evidence: str = "weak"
    allow_search_match: bool = False        # trust the most popular GitHub hit when nothing confirms it
    keep_checkout: Optional[bool] = None
    use_cache: bool = True
    refresh_cache: bool = False
    run_examples: bool = True               # run supplied documents' examples when a runner is given
    stdlib_docs: bool = True                # standard library: also read the official documentation page
    centrality: bool = True                 # rank the classes other APIs take/return a little higher

    def normalized(self) -> "ResearchRequest":
        errors: dict[str, str] = {}
        self.library = (self.library or "").strip()
        if re.fullmatch(r"<[\w./+\-]+>", self.library):          # C++ learners write headers as <vector>
            self.library = self.library[1:-1]
        repo_like = GH_REPO_RE.search(self.library) if "github.com" in self.library else \
            re.fullmatch(r"([A-Za-z0-9][\w.\-]*)/([\w.\-]+)", self.library)
        from .sources.stdlib import NODE_BUILTINS
        if repo_like and not (self.repository or "").strip() and \
                self.library.removeprefix("node:") not in NODE_BUILTINS:
            # "ocornut/imgui": a repository, named imgui ("fs/promises" stays a Node built-in)
            self.repository = f"{repo_like.group(1)}/{repo_like.group(2).removesuffix('.git')}"
            self.library = repo_like.group(2).removesuffix(".git")
        if not self.library or not _NAME_RE.match(self.library):
            errors["library"] = "A library name is required (letters, digits, . - _ / : @)."
        self.language = normalize_language(self.language) if self.language and self.language.strip() else None
        self.version = (self.version or "").strip() or None
        self.repository = (self.repository or "").strip() or None
        if self.repository and not (self.repository.startswith("https://") or
                                    re.fullmatch(r"[\w.\-]+/[\w.\-]+", self.repository)):
            errors["repository"] = "Repository must be owner/name or an https URL."
        self.author = (self.author or "").strip().lstrip("@") or None
        if self.author:
            m = GH_REPO_RE.search(self.author)
            if m:                                   # a profile/repo link was pasted: keep the owner
                self.author = m.group(1)
            elif not _AUTHOR_RE.match(self.author):
                errors["author"] = "Author must be a GitHub user or organisation name."
        self.level = (self.level or "").strip().lower()
        if self.level and self.level not in LEVELS:
            errors["level"] = f"Level must be one of {', '.join(LEVELS)} (or empty)."
        if self.min_evidence not in ("weak", "moderate", "strong"):
            errors["min_evidence"] = f"min_evidence must be one of weak, moderate, strong, got {self.min_evidence!r}"
        try:
            self.limit = int(self.limit)
        except (TypeError, ValueError):
            self.limit = 0
        if not 1 <= self.limit <= 200:
            errors["limit"] = "limit must be between 1 and 200."
        self.limit = int(self.limit)
        self.doc_files = [str(p) for p in self.doc_files if str(p).strip()]
        if len(self.doc_files) > MAX_DOC_FILES:
            errors["doc_files"] = f"At most {MAX_DOC_FILES} documents per request."
        for p in self.doc_files:
            if not Path(p).is_file():
                errors["doc_files"] = f"Document not found: {p}"
        for key in ("doc_urls", "tutorial_urls"):
            bad = [u for u in getattr(self, key) if not str(u).startswith(("https://", "http://"))]
            if bad:
                errors[key] = f"Not a web address: {bad[0]}"
        if len(self.goals) > 2000:
            errors["goals"] = "goals: at most 2000 characters."
        if errors:
            raise RequestError(errors)
        return self

    def public(self) -> dict[str, Any]:
        """What is echoed in the result (no long texts)."""
        d = asdict(self)
        for key in ("tutorial_text", "official_doc_text"):
            d[key] = f"<{len(d[key])} characters>" if d[key] else ""
        return d


class RequestError(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors
