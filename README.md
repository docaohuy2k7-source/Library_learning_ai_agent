# library_research

Builds a version-specific, evidence-backed inventory of a library's public API for the roadmap agent.
It answers *what exists, in which revision, and what evidence supports it*. The planner decides what to teach.

```python
from library_research import LibraryResearcher

result = LibraryResearcher().research(
    "imgui", "C++", version="1.91.0", repository="ocornut/imgui", limit=20)

if result.status != "verified":
    raise RuntimeError([l.message for l in result.limitations])
result.export("imgui.json")
```

Command line: `python -m library_research imgui c++ --repository ocornut/imgui --version 1.91.0 -o imgui.json`

## Layout

| File | Responsibility |
|---|---|
| `models.py` | Data model: `ApiRecord`, `Evidence`, `SourceSet`, `ResearchResult`, `Limitation` |
| `util.py` | Language names, version comparison, symlink-safe file walking and reading |
| `net.py` | HTTP client: http/https only, no internal addresses, size cap, token only to `api.github.com` |
| `trust.py` | Which documentation hosts count as official, and doc/version matching |
| `repository.py` | Find and pin a repository; `Checkout`, a temporary clone that deletes itself |
| `manifest.py` | Package manifests (pyproject, package.json, CMake, vcpkg, pom, ...) and API-root detection |
| `extractors/` | `python.py` (ast), `cpp.py` (headers, export macros), `javascript.py`, `java.py`, plus shared `base.py` and `treesitter.py` |
| `docs.py` | Documentation excerpts, stored as evidence per page |
| `usage.py` | Real usage mined from the library's own tests, examples and tutorials |
| `ranking.py` | Evidence filter, scoring with written reasons, stages, lifecycle partners |
| `researcher.py` | `LibraryResearcher`: runs the pipeline and owns cleanup |

## Cloned repositories are temporary

* A clone made by `research()` lives in a fresh directory, under `workdir` or the system temp dir.
  It is **deleted when `research()` returns or raises**, including after a failed clone.
* Results stay usable afterwards. Every record and piece of code evidence carries a permalink pinned to
  the commit (`https://github.com/<owner>/<repo>/blob/<commit>/<path>#L<line>`).
  In the result, `source_root` is set to `None` and `checkout_removed` to `True`.
* `keep_checkout=True` keeps the clone as a cache keyed by repo@ref and reuses it on later runs.
* Directories you pass as `source_root`, and installed packages, are never modified or deleted.
* A repository found only by GitHub search is not cloned unless you pass `repository=` or `allow_search_match=True`.
* Clones use `core.symlinks=false`, and every file walk skips symlinks, so a repository cannot point the
  extractor at files outside itself.

## Tests

```
pip install -e ".[treesitter,test]"
pytest
```

The tests run offline: HTTP is mocked, and clones use a fake resolver or a local git origin.
Tree-sitter tests are skipped if a grammar package is not installed.
