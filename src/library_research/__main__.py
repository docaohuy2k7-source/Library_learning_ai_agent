"""Command line:  python -m library_research imgui c++ --repository ocornut/imgui --version 1.91.0 -o imgui.json"""
from __future__ import annotations

import argparse

from .cache import ResearchCache
from .researcher import LibraryResearcher


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m library_research",
                                 description="Extract an evidence-backed public API inventory for a library.")
    ap.add_argument("library")
    ap.add_argument("language", help="python | c++ (cpp, c) | javascript (js) | java")
    ap.add_argument("--version")
    ap.add_argument("--repository", help="owner/name or https URL")
    ap.add_argument("--ref", help="tag/branch/commit to analyse (overrides --version tag lookup)")
    ap.add_argument("--source-root", help="analyse a local directory instead of cloning (never deleted)")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--doc-url", action="append", default=[])
    ap.add_argument("--trusted-host", action="append", default=[])
    ap.add_argument("--min-evidence", default="weak", choices=["weak", "moderate", "strong"])
    ap.add_argument("--allow-search-match", action="store_true", help="clone the top GitHub search hit")
    ap.add_argument("--workdir", help="where temporary clones are created")
    ap.add_argument("--keep-checkout", action="store_true", help="keep the clone as a reusable cache")
    ap.add_argument("--include", action="append", default=[], help="API the learner wants first (repeatable)")
    ap.add_argument("--exclude", action="append", default=[], help="API never to select (repeatable)")
    ap.add_argument("--no-cache", action="store_true", help="do not read or write the analysis cache")
    ap.add_argument("--refresh-cache", action="store_true", help="recompute and overwrite the cache entry")
    ap.add_argument("--cache-dir", help="analysis cache directory (default: $LIBRARY_RESEARCH_CACHE_DIR or the "
                                        "user cache dir)")
    ap.add_argument("--clear-cache", action="store_true", help="delete every cache entry and exit")
    ap.add_argument("-o", "--out", default="research.json")
    a = ap.parse_args(argv)
    cache = ResearchCache(a.cache_dir) if a.cache_dir else "auto"
    if a.clear_cache:
        c = cache if isinstance(cache, ResearchCache) else (ResearchCache.from_env() or ResearchCache())
        print(f"removed {c.clear()} cache entries from {c.directory}")
        return 0
    res = LibraryResearcher(workdir=a.workdir, cache=None if a.no_cache else cache).research(
        a.library, a.language, version=a.version, repository=a.repository, ref=a.ref, source_root=a.source_root,
        limit=a.limit, official_doc_urls=tuple(a.doc_url), trusted_doc_hosts=tuple(a.trusted_host),
        min_evidence=a.min_evidence, allow_search_match=a.allow_search_match, keep_checkout=a.keep_checkout,
        include=tuple(a.include), exclude=tuple(a.exclude), refresh_cache=a.refresh_cache)
    res.export(a.out)
    print(f"[{res.status}] {len(res.records)} APIs -> {a.out}"
          + (" (temporary checkout deleted)" if res.source.checkout_removed else "")
          + f" [cache: {res.coverage.get('cache', 'n/a')}]")
    for lim in res.limitations:
        print(f"  {lim.severity:7} {lim.code}: {lim.message}")
    return 0 if res.status == "verified" else 1


if __name__ == "__main__":
    raise SystemExit(main())
