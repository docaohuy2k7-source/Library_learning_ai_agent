"""Library research module: a version-specific, evidence-backed model of a library's public API.

    from library_research import LibraryResearcher
    result = LibraryResearcher().research("imgui", "C++", version="1.91.0", repository="ocornut/imgui")

Package layout (one file per pipeline stage):
    models.py       data model: ApiRecord, Evidence, SourceSet, ResearchResult, ...
    util.py         names, versions, symlink-safe file walking/reading
    net.py          HTTP client with URL/redirect/token safety rules
    trust.py        which documentation hosts count as official
    repository.py   find + pin a repository; temporary Checkout that deletes itself
    manifest.py     package manifests, API root detection
    extractors/     python.py, cpp.py, javascript.py, java.py (+ shared base / treesitter)
    docs.py         documentation excerpts as per-page evidence
    usage.py        real usage mined from docs/examples/tutorials and (weighted lower) tests
    ranking.py      evidence filter, scoring with reasons, staging
    cache.py        on-disk analysis cache keyed by exact source revision + inputs
    researcher.py   orchestration (LibraryResearcher)

Boundary: this package answers "what exists, in which revision, and what evidence supports it".
Curricula, learner modelling, quizzes and projects belong to the roadmap planner.
"""
from .cache import ResearchCache
from .docs import DocEnricher, fetch_sphinx_inventory
from .extractors import (SUPPORTED_LANGUAGES, CppExtractor, FunctionExtractor, JavaExtractor, JavaScriptExtractor,
                         PythonExtractor, TreeSitterExtractor, extractor_for)
from .manifest import detect_api_root, read_manifest
from .models import (AmbiguousRepositoryError, ApiRecord, DocSet, Evidence, FunctionRecord, Limitation,
                     RepositoryCandidate, ResearchResult, SourceSet)
from .net import HttpClient, RateLimitError, UnsafeURLError, check_url
from .ranking import Ranker, lifecycle_counterparts, match_names
from .repository import Checkout, RepositoryResolver, permalink, remove_tree
from .researcher import LibraryResearcher, discover
from .trust import doc_version_match, is_trusted_doc, trusted_hosts_from_urls
from .usage import Usage, UsageMiner, count_usage
from .util import is_ignored, normalize_language, short_name, versions_equal

__version__ = "3.2.0"

__all__ = [
    "AmbiguousRepositoryError", "ApiRecord", "Checkout", "CppExtractor", "DocEnricher", "DocSet", "Evidence",
    "FunctionExtractor", "FunctionRecord", "HttpClient", "JavaExtractor", "JavaScriptExtractor", "LibraryResearcher",
    "Limitation", "PythonExtractor", "Ranker", "RateLimitError", "RepositoryCandidate", "RepositoryResolver",
    "ResearchCache", "ResearchResult", "SUPPORTED_LANGUAGES", "SourceSet", "TreeSitterExtractor", "UnsafeURLError", "Usage",
    "UsageMiner", "check_url", "count_usage", "detect_api_root", "discover", "doc_version_match", "extractor_for",
    "fetch_sphinx_inventory", "is_ignored", "is_trusted_doc", "lifecycle_counterparts", "match_names", "normalize_language",
    "permalink", "read_manifest", "remove_tree", "short_name", "trusted_hosts_from_urls", "versions_equal",
]
