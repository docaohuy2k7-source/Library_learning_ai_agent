"""Library research module: what a library offers, in which exact version, verified against its source, and
the material an AI agent needs to write a roadmap, study plan, lectures, quizzes, tests and mini projects.

    from library_research import LibraryResearcher, ResearchRequest
    result = LibraryResearcher().run(ResearchRequest("polars", version="1.9.0", goals="read csv, group by",
                                                     doc_files=["mentor_notes.pdf"]))
    result.status            # verified | unverified | incomplete | needs_choice (pick one of result.candidates)
    result.to_dict()         # schema liblearn.research/4 (3.x keys kept)

    # 3.x interface, unchanged:
    LibraryResearcher().research("imgui", "C++", version="1.91.0", repository="ocornut/imgui")

Package layout:
    request.py      ResearchRequest: one validated input for the CLI, the agent and tests
    models.py       data model: ApiRecord, SourceSet, LanguageProfile, SandboxSpec, Topic, DocReport, ResearchResult
    sources/        candidates.py (top-5 same-name projects), repository.py (pin + temporary Checkout),
                    languages.py (main API language, bindings), packaging.py (sandbox spec, library card),
                    manifest.py, stdlib.py (Python / Java JDK / Node.js standard libraries)
    extractors/     python, cpp, javascript, java, typescript (.d.ts) + doccomments (structured doc facts)
    evidence/       docs.py (documentation excerpts), trust.py (official hosts), usage.py (real usage)
    docfiles/       readers.py (.md .rst .txt .html .pdf .docx .ipynb), verify.py (check a document against the
                    source and run its examples in the sandbox before it is taught)
    ranking/        ranker.py (evidence, usage, docs, role, public-ness), favour.py (goals, level, mentor's
                    document, centrality)
    materials/      examples, topics, version notes (changelog), project seeds, per-API facts
    cache.py        on-disk analysis cache keyed by exact source revision + inputs
    localrun.py     run supplied documents' examples on this machine when LibLearn's sandbox is absent
    researcher.py   orchestration (LibraryResearcher.run / .research)

Boundary: this package answers "what exists, in which revision, what evidence supports it, and what the
library's own material says about it". Curricula, learner modelling and generated text belong to the agent.
"""
from .cache import ResearchCache
from .evidence.docs import DocEnricher, fetch_sphinx_inventory
from .extractors import (SUPPORTED_LANGUAGES, CppExtractor, FunctionExtractor, JavaExtractor, JavaScriptExtractor,
                         PythonExtractor, TreeSitterExtractor, extractor_for)
from .sources.manifest import detect_api_root, read_manifest
from .models import (AmbiguousRepositoryError, ApiRecord, DocSet, Evidence, FunctionRecord, Limitation,
                     RepositoryCandidate, ResearchResult, SourceSet)
from .net import HttpClient, RateLimitError, UnsafeURLError, check_url
from .ranking import Ranker, lifecycle_counterparts, match_names
from .sources.repository import Checkout, RepositoryResolver, permalink, remove_tree
from .researcher import LibraryResearcher, discover
from .request import RequestError, ResearchRequest
from .docfiles import DocVerifier, RunOutcome, read_document
from .ranking import Favour
from .sources.candidates import CandidateFinder
from .sources import stdlib
from .localrun import LocalRunner, LocalRunError
from .models import (CodeExample, DocReport, DocSection, LanguageInfo, LanguageProfile, LibraryInfo, ProjectIdea,
                     SandboxSpec, Topic, VersionNote)
from .evidence.trust import doc_version_match, is_trusted_doc, trusted_hosts_from_urls
from .evidence.usage import Usage, UsageMiner, count_usage
from .util import is_ignored, normalize_language, short_name, versions_equal

__version__ = "4.0.0"

__all__ = [
    "CandidateFinder", "CodeExample", "DocReport", "DocSection", "DocVerifier", "Favour", "LanguageInfo",
    "LanguageProfile", "LibraryInfo", "ProjectIdea", "RequestError", "ResearchRequest", "RunOutcome", "SandboxSpec",
    "Topic", "VersionNote", "read_document", "stdlib", "LocalRunner", "LocalRunError",
    "AmbiguousRepositoryError", "ApiRecord", "Checkout", "CppExtractor", "DocEnricher", "DocSet", "Evidence",
    "FunctionExtractor", "FunctionRecord", "HttpClient", "JavaExtractor", "JavaScriptExtractor", "LibraryResearcher",
    "Limitation", "PythonExtractor", "Ranker", "RateLimitError", "RepositoryCandidate", "RepositoryResolver",
    "ResearchCache", "ResearchResult", "SUPPORTED_LANGUAGES", "SourceSet", "TreeSitterExtractor", "UnsafeURLError", "Usage",
    "UsageMiner", "check_url", "count_usage", "detect_api_root", "discover", "doc_version_match", "extractor_for",
    "fetch_sphinx_inventory", "is_ignored", "is_trusted_doc", "lifecycle_counterparts", "match_names", "normalize_language",
    "permalink", "read_manifest", "remove_tree", "short_name", "trusted_hosts_from_urls", "versions_equal",
]
