"""Which languages a library is written in, which of them have a public API, and which one users mostly write.

A repository can hold several languages, in several roles:
* main_api        the API most users write against (e.g. Python for pandas, even though parts are C/Cython);
* api             another public API: bindings or SDKs (polars: Rust crate + Python + Node packages);
* implementation  code users do not call directly (a C core under Python bindings, a Rust engine);
* tooling         build scripts, generators, examples infrastructure.

Signals, all read from the checked-out tree (tests, docs, examples and vendored code are excluded from code size):
1. publishing manifests: pyproject.toml / setup.py / setup.cfg (Python), package.json that is not private
   (JavaScript/TypeScript), pom.xml / build.gradle (Java/Kotlin), CMakeLists.txt / meson.build / include/ (C/C++),
   Cargo.toml (Rust), go.mod (Go), *.csproj (C#), *.gemspec (Ruby). Each one found (up to depth 3) marks a public
   API and its folder (a binding lives in its own folder: py-polars/, bindings/python/, java/ ...);
2. what the documentation teaches: code blocks in README and docs/ by language (```python, .. code-block:: cpp,
   >>> prompts) - what users are shown how to write;
3. package registries that list this repository (PyPI -> Python, npm -> JavaScript), passed in by the caller;
4. code size per language.

Interaction score of an API language, 0..1:
    0.45 x its share of documentation code blocks + 0.30 x registry confirmation
    + 0.15 x manifest at the repository root + 0.10 x its share of code among the API languages
(code size only breaks ties: a binding is small and its core is big, whatever learners write).
Without documentation code blocks the docs weight is dropped and the rest re-normalised.
The main API language has the highest score (ties go to a language LibLearn can run).
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Iterable, Optional

from ..models import LanguageInfo, LanguageProfile
from ..util import IGNORED_DIRS, safe_read_text

SANDBOX_LANGUAGES = {"python", "javascript", "typescript", "cpp", "java"}   # typescript runs as JavaScript
RESEARCHABLE = {"python": "python", "javascript": "javascript", "typescript": "javascript", "cpp": "cpp",
                "c": "cpp", "java": "java"}

EXT = {".py": "python", ".pyi": "python", ".pyx": "python", ".pxd": "python",
       ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
       ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
       ".h": "cpp", ".hh": "cpp", ".hpp": "cpp", ".hxx": "cpp", ".h++": "cpp", ".ipp": "cpp", ".inl": "cpp",
       ".c": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".c++": "cpp",
       ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".scala": "scala", ".rs": "rust", ".go": "go",
       ".cs": "csharp", ".rb": "ruby", ".swift": "swift", ".php": "php", ".dart": "dart", ".lua": "lua",
       ".r": "r", ".jl": "julia", ".zig": "zig", ".m": "objective-c", ".mm": "objective-c"}

FENCE = {"python": "python", "py": "python", "python3": "python", "pycon": "python", "ipython": "python",
         "ipython3": "python", "javascript": "javascript", "js": "javascript", "jsx": "javascript",
         "node": "javascript", "mjs": "javascript", "cjs": "javascript", "typescript": "typescript",
         "ts": "typescript", "tsx": "typescript", "cpp": "cpp", "c++": "cpp", "cxx": "cpp", "cc": "cpp",
         "c": "cpp", "h": "cpp", "hpp": "cpp", "java": "java", "kotlin": "kotlin", "kt": "kotlin",
         "rust": "rust", "rs": "rust", "go": "go", "golang": "go", "csharp": "csharp", "cs": "csharp",
         "c#": "csharp", "ruby": "ruby", "rb": "ruby", "swift": "swift", "scala": "scala", "php": "php",
         "dart": "dart", "r": "r", "julia": "julia", "lua": "lua"}

# extra folders that hold no library code (besides util.IGNORED_DIRS)
NOT_CODE = frozenset({"ci", ".ci", ".circleci", "_build", "site", "website", "assets", "static", "public", "img",
                      "images", "notebooks", "data", "datasets", "fixtures", "__fixtures__", "e2e", "integration",
                      "perf", "performance", "tutorials", "tutorial", "demo", "demos", "sample", "playground",
                      ".devcontainer", "_vendor", "vendored", "deps", "subprojects", "3rdparty", "contrib"})
SKIP = IGNORED_DIRS | NOT_CODE
DOC_DIRS = {"doc", "docs", "documentation", "guide", "guides", "user_guide", "user-guide", "book", "manual",
            "tutorial", "tutorials", "examples", "example"}

_FENCE_RE = re.compile(r"(?m)^[ \t]*(?:```|~~~)[ \t]*\{?\.?([\w+#\-]+)")
_RST_RE = re.compile(r"(?m)^\s*\.\.\s+(?:code-block|code|sourcecode|literalinclude)::\s*([\w+#\-]+)")
_DOCTEST_RE = re.compile(r"(?m)^\s*>>>\s")


def _walk(root: Path, max_files: int = 40_000) -> Iterable[tuple[Path, int]]:
    """(file, size) of every regular file outside skipped folders; symlinks never followed."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP and not d.startswith(".") and
                             not d.endswith(".egg-info") and not (here / d).is_symlink())
        for name in filenames:
            p = here / name
            if p.is_symlink():
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            n += 1
            if n > max_files:
                return
            yield p, size


def code_sizes(root: Path) -> tuple[Counter, dict[str, Counter]]:
    """Bytes of source per language, overall and per top-level folder."""
    total: Counter = Counter()
    per_dir: dict[str, Counter] = {}
    for p, size in _walk(root):
        name = p.name.lower()
        lang = "typescript" if name.endswith(".d.ts") else EXT.get(p.suffix.lower())
        if lang is None or name.endswith((".min.js", ".bundle.js")) or size > 2_000_000:
            continue
        total[lang] += size
        rel = p.relative_to(root).parts
        top = rel[0] if len(rel) > 1 else ""
        per_dir.setdefault(top, Counter())[lang] += size
    return total, per_dir


def doc_snippets(root: Path, max_files: int = 300) -> Counter:
    """Code blocks per language in README and documentation pages (what users are taught to write)."""
    out: Counter = Counter()
    files = [p for p in sorted(root.iterdir()) if p.is_file() and p.name.lower().startswith("readme")] \
        if root.is_dir() else []
    for d in sorted(DOC_DIRS):
        base = root / d
        if base.is_dir() and not base.is_symlink():
            for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                dirnames[:] = sorted(x for x in dirnames if not (Path(dirpath) / x).is_symlink())
                files += [Path(dirpath) / f for f in sorted(filenames)
                          if f.lower().endswith((".md", ".rst", ".mdx", ".txt", ".ipynb", ".markdown"))]
    for p in files[:max_files]:
        text = safe_read_text(p, root, limit=1_000_000)
        if p.suffix.lower() == ".ipynb":
            out["python"] += min(10, text.count('"cell_type": "code"'))
            continue
        for tag in _FENCE_RE.findall(text) + _RST_RE.findall(text):
            lang = FENCE.get(tag.lower())
            if lang:
                out[lang] += 1
        out["python"] += min(20, len(_DOCTEST_RE.findall(text)) // 3)
    return out


def _manifests(root: Path, max_depth: int = 3) -> list[tuple[str, Path]]:
    """(language, manifest path) of publishing manifests, shallowest first."""
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        depth = len(here.relative_to(root).parts)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP and not d.startswith(".") and
                             not (here / d).is_symlink()) if depth < max_depth else []
        names = set(filenames)
        if names & {"pyproject.toml", "setup.py", "setup.cfg"}:
            m = next(n for n in ("pyproject.toml", "setup.py", "setup.cfg") if n in names)
            if m != "pyproject.toml" or _pyproject_is_package(safe_read_text(here / m, root)):
                found.append(("python", here / m))
        if "package.json" in names:
            pkg = _json(safe_read_text(here / "package.json", root))
            if pkg.get("name") and not pkg.get("private"):
                ts = bool(pkg.get("types") or pkg.get("typings")) and (here / "tsconfig.json").is_file()
                found.append(("typescript" if ts else "javascript", here / "package.json"))
        for m, lang in (("pom.xml", "java"), ("build.gradle", "java"), ("build.gradle.kts", "java"),
                        ("Cargo.toml", "rust"), ("go.mod", "go"), ("meson.build", "cpp")):
            if m in names:
                found.append((lang, here / m))
        if "CMakeLists.txt" in names and depth <= 1:
            text = safe_read_text(here / "CMakeLists.txt", root)
            if re.search(r"(?i)\b(add_library|install)\s*\(", text) or (here / "include").is_dir():
                found.append(("cpp", here / "CMakeLists.txt"))
        found += [("csharp", here / n) for n in sorted(names) if n.endswith(".csproj")][:1]
        found += [("ruby", here / n) for n in sorted(names) if n.endswith(".gemspec")][:1]
    if (root / "include").is_dir() and not any(lang == "cpp" for lang, _ in found):
        found.append(("cpp", root / "include"))
    return found


def _pyproject_is_package(text: str) -> bool:
    """A pyproject.toml that only configures tools (black, ruff ...) does not publish a package."""
    return bool(re.search(r"(?m)^\s*\[(project|tool\.poetry|tool\.flit\.metadata)\]", text)) or "name =" in text


def _json(text: str) -> dict:
    try:
        d = json.loads(text or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _kotlin_or_java(dir_sizes: Counter) -> str:
    return "kotlin" if dir_sizes.get("kotlin", 0) > dir_sizes.get("java", 0) else "java"


def profile(root: Path, library: str, requested: Optional[str] = None,
            registry_languages: Iterable[str] = ()) -> LanguageProfile:
    root = Path(root)
    total, per_dir = code_sizes(root)
    docs = doc_snippets(root)
    manifests = _manifests(root)
    registry = set(registry_languages)

    api: dict[str, LanguageInfo] = {}
    for lang, path in manifests:
        rel_dir = path.parent.relative_to(root).as_posix() if path.parent != root else ""
        if path.name in ("pom.xml", "build.gradle", "build.gradle.kts"):
            lang = _kotlin_or_java(per_dir.get(rel_dir.split("/")[0] if rel_dir else "", total))
        if lang in api:                       # keep the shallowest manifest of a language
            api[lang].evidence.append(f"also published from {path.relative_to(root).as_posix()}")
            continue
        info = LanguageInfo(lang, role="api", sandbox_supported=lang in SANDBOX_LANGUAGES, api_root=rel_dir,
                            manifest=path.relative_to(root).as_posix() if path.is_file() else rel_dir + "/")
        info.evidence.append(f"publishing manifest {info.manifest}" if path.is_file() else "public headers in include/")
        api[lang] = info
    for lang in registry:
        if lang in api:
            api[lang].evidence.append("a package registry lists this repository")
        elif total.get(lang):
            api[lang] = LanguageInfo(lang, role="api", sandbox_supported=lang in SANDBOX_LANGUAGES,
                                     evidence=["a package registry lists this repository"])
    if not api and total:                     # no manifest at all: the biggest language is the API
        lang = total.most_common(1)[0][0]
        api[lang] = LanguageInfo(lang, role="api", sandbox_supported=lang in SANDBOX_LANGUAGES,
                                 evidence=["no publishing manifest: the language with the most code"])

    code_all = sum(total.values()) or 1
    api_code = sum(total.get(l, 0) for l in api) or 1
    doc_all = sum(docs.values())
    for lang, info in api.items():
        info.code_bytes = total.get(lang, 0)
        info.code_share = round(info.code_bytes / code_all, 3)
        info.doc_snippets = docs.get(lang, 0)
        doc_share = info.doc_snippets / doc_all if doc_all else 0.0
        # what learners touch: the docs' examples and the registry they install from; the size of the code
        # behind an API says little (a binding is small, its core is big), so it only breaks ties
        weights = {"docs": 0.45 if doc_all else 0.0, "registry": 0.30, "root": 0.15, "code": 0.10}
        parts = {"docs": doc_share, "registry": 1.0 if lang in registry else 0.0,
                 "root": 1.0 if info.api_root == "" else 0.0, "code": info.code_bytes / api_code}
        info.score = round(sum(weights[k] * parts[k] for k in parts) / sum(weights.values()), 3)
        if info.doc_snippets:
            info.evidence.append(f"{info.doc_snippets} code block(s) in README/docs")

    ranked = sorted(api.values(), key=lambda i: (-i.score, not i.sandbox_supported, i.language))
    main = ranked[0].language if ranked else ""
    for i in ranked:
        i.role = "main_api" if i.language == main else "api"

    others = []
    for lang, size in total.most_common():
        if lang in api or size / code_all < 0.01:
            continue
        share = round(size / code_all, 3)
        role = "implementation" if share >= 0.05 else "tooling"
        ev = [f"{share:.0%} of the library's code, no public package for it"]
        if lang in ("cpp", "rust", "c") and any(l in api for l in ("python", "javascript", "java")):
            ev.append("native core behind the bindings")
        others.append(LanguageInfo(lang, role=role, sandbox_supported=lang in SANDBOX_LANGUAGES, code_bytes=size,
                                   code_share=share, doc_snippets=docs.get(lang, 0), evidence=ev))
    items = ranked + others[:6]

    runnable_api = [i for i in ranked if i.sandbox_supported and RESEARCHABLE.get(i.language)]
    researched = requested or RESEARCHABLE.get(main) or \
        (RESEARCHABLE[runnable_api[0].language] if runnable_api else main)
    strong = [i for i in runnable_api if i.score >= 0.25 * (ranked[0].score if ranked else 1)]
    prof = LanguageProfile(main=main, researched=researched, api_languages=[i.language for i in ranked],
                           multi_language_api=len(ranked) >= 2, items=items,
                           choice_required=requested is None and len({RESEARCHABLE[i.language] for i in strong}) >= 2)
    notes = []
    if prof.multi_language_api:
        notes.append("Public APIs in several languages: " + ", ".join(
            f"{i.language}{' (main)' if i.role == 'main_api' else ''}" for i in ranked) + ".")
    if prof.choice_required:
        notes.append("Several of them can run in the sandbox: let the learner choose (research again with "
                     "language=...). This result describes " + researched + ".")
    if main and not RESEARCHABLE.get(main):
        notes.append(f"The main API is {main}, which LibLearn cannot research or run yet"
                     + (f"; using {researched} instead." if researched != main else "."))
    if requested and requested not in [i.language for i in ranked] and \
            RESEARCHABLE.get(requested) not in {RESEARCHABLE.get(i.language) for i in ranked}:
        notes.append(f"{requested} has no public API in this repository (it is implementation code at most); "
                     f"learners use: {', '.join(prof.api_languages) or 'unknown'}.")
    prof.note = " ".join(notes)
    return prof


def api_root_for(prof: LanguageProfile, language: str) -> str:
    """Repo-relative folder holding `language`'s public API ("" = repository root)."""
    target = RESEARCHABLE.get(language, language)
    for i in prof.items:
        if i.role in ("main_api", "api") and RESEARCHABLE.get(i.language, i.language) == target:
            return i.api_root
    return ""
