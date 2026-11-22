"""Command line:

    python -m library_research polars --goals "read csv, group and aggregate" -o polars.json
    python -m library_research imgui c++ --repository ocornut/imgui --version 1.91.0
    python -m library_research requests --doc-file notes.md --run-examples      # verify a mentor's document
    python -m library_research java.nio.file java                               # JDK standard library
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Optional

from .cache import ResearchCache, default_cache_dir
from .docfiles.verify import runner_from_sandbox
from .request import RequestError, ResearchRequest
from .researcher import LibraryResearcher


def example_runner_factory(folder: Path):
    """What runs the documents' examples: LibLearn's sandbox when this package runs inside LibLearn, else
    LocalRunner (this machine, not isolated; see localrun.py). Both install the exact package version once."""
    try:
        from sandbox import Sandbox             # LibLearn's sandbox, if this copy lives inside LibLearn
        if not hasattr(Sandbox, "environment"):
            raise ImportError("not LibLearn's sandbox")
    except ImportError:
        from .localrun import LocalRunner
        print("note: examples run on this machine (LibLearn's sandbox is not available); "
              "run only documents you trust.")
        return LocalRunner().factory          # its own folder: venvs / npm folders, not LibLearn's format
    box: dict = {}

    def factory(spec, src):
        sb = box.setdefault("sb", Sandbox(folder))
        if spec.is_stdlib:
            env = sb.environment(spec.language, None, None)
        elif spec.language in ("python", "javascript"):
            env = sb.environment(spec.language, spec.package, spec.version)
        else:
            env = sb.environment(spec.language, spec.package or src.library, spec.version or src.version,
                                 {"repository_url": src.repository_url, "commit": src.commit, "ref": src.ref,
                                  "maven": spec.coordinates})
        return runner_from_sandbox(sb, env)
    return factory


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m library_research",
                                 description="Research a library for lecture writing: its public API (ranked), "
                                             "language profile, sandbox spec, examples, topics, version notes, and "
                                             "verification of supplied documents.")
    ap.add_argument("library")
    ap.add_argument("language", nargs="?", default=None,
                    help="python | c++ (cpp, c) | javascript (js) | java; omitted = the library's main API language")
    ap.add_argument("--version")
    ap.add_argument("--repository", help="owner/name or https URL")
    ap.add_argument("--author", help="GitHub owner/organisation, to pick among projects with the same name")
    ap.add_argument("--ref", help="tag/branch/commit to analyse (overrides --version tag lookup)")
    ap.add_argument("--source-root", help="analyse a local directory instead of cloning (never deleted)")
    ap.add_argument("--doc-file", action="append", default=[],
                    help="a document to verify against the source (.md .rst .txt .html .pdf .docx .ipynb; repeatable)")
    ap.add_argument("--run-examples", action="store_true",
                    help="also run the documents' examples (LibLearn's sandbox when available, else this machine: "
                         "the exact package version is installed once into a private venv / npm folder)")
    ap.add_argument("--goals", default="", help='what the learner wants, e.g. "read csv, group by, plot"')
    ap.add_argument("--level", default="beginner", choices=["beginner", "intermediate", "advanced", ""])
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
    ap.add_argument("--compact", action="store_true", help="smaller JSON for an agent: empty and repeated fields "
                                                           "dropped, long example programs cut (see source_url)")
    a = ap.parse_args(argv)
    cache = ResearchCache(a.cache_dir) if a.cache_dir else "auto"
    if a.clear_cache:
        c = cache if isinstance(cache, ResearchCache) else (ResearchCache.from_env() or ResearchCache())
        print(f"removed {c.clear()} cache entries from {c.directory}")
        return 0
    req = ResearchRequest(
        library=a.library, language=a.language, version=a.version, repository=a.repository, author=a.author,
        ref=a.ref, source_root=a.source_root, doc_files=a.doc_file, doc_urls=a.doc_url,
        trusted_doc_hosts=a.trusted_host, goals=a.goals, include=a.include, exclude=a.exclude, level=a.level,
        limit=a.limit, min_evidence=a.min_evidence, allow_search_match=a.allow_search_match,
        keep_checkout=a.keep_checkout, use_cache=not a.no_cache, refresh_cache=a.refresh_cache,
        run_examples=a.run_examples)
    factory = example_runner_factory(default_cache_dir().parent / "library_research_sandbox") \
        if a.run_examples else None
    try:
        res = LibraryResearcher(workdir=a.workdir, cache=None if a.no_cache else cache).run(req,
                                                                                           runner_factory=factory)
    except RequestError as exc:
        print(json.dumps({"errors": exc.errors}, ensure_ascii=False))
        return 2
    res.export(a.out, compact=a.compact)
    print(f"[{res.status}] {len(res.records)} APIs -> {a.out}"
          + (" (temporary checkout deleted)" if res.source.checkout_removed else "")
          + f" [cache: {res.coverage.get('cache', 'n/a')}]")
    if res.status == "needs_choice":
        for c in res.candidates:
            print(f"  candidate {c.full_name:40} {c.stars:>7} stars  {c.source:13} {c.description[:60]}")
    if res.languages and res.languages.note:
        print(f"  languages: {res.languages.note}")
    for rep in res.doc_reports:
        print(f"  document {Path(rep.path).name}: {rep.status} {rep.summary}")
    for lim in res.limitations:
        print(f"  {lim.severity:7} {lim.code}: {lim.message}")
    return 0 if res.status == "verified" else 3 if res.status == "needs_choice" else 1


if __name__ == "__main__":
    raise SystemExit(main())
