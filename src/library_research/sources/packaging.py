"""What a learner (and the sandbox) needs to install and import the library: read from its own manifests.

    sandbox_spec(root, api_root, "python", "requests", "2.32.3")
      -> SandboxSpec(package="requests", install="pip install requests==2.32.3", imports=["requests"],
                     runtime={"python": ">=3.8"}, ...)

Plus `library_info`: description, homepage, documentation, license and keywords, from the same manifests and
the README (its first paragraphs say what the library is for).
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from ..models import LibraryInfo, SandboxSpec
from ..util import iter_files, load_toml, safe_read_text
from .languages import RESEARCHABLE, SANDBOX_LANGUAGES


_EXT_BACKENDS = ("maturin", "setuptools_rust", "setuptools-rust", "scikit_build", "scikit-build", "mesonpy",
                 "meson-python", "pybind11", "cython", "py_build_cmake")


def _toml(text: str) -> dict:
    return load_toml(text)


def _json(text: str) -> dict:
    try:
        d = json.loads(text or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _setup_kw(text: str, key: str) -> str:
    m = re.search(rf"\b{key}\s*=\s*['\"]([^'\"]+)['\"]", text)
    return m.group(1) if m else ""


def _cfg(text: str, key: str) -> str:
    m = re.search(rf"(?m)^\s*{key}\s*=\s*(.+)$", text)
    return m.group(1).strip() if m else ""


# ---------------------------------------------------------------------------------------------- per language
def _python(base: Path, root: Path, library: str, version: str) -> tuple[SandboxSpec, dict]:
    pyproject = _toml(safe_read_text(base / "pyproject.toml", root))
    proj, poetry = pyproject.get("project", {}), pyproject.get("tool", {}).get("poetry", {})
    setup_py, setup_cfg = safe_read_text(base / "setup.py", root), safe_read_text(base / "setup.cfg", root)
    name = proj.get("name") or poetry.get("name") or _cfg(setup_cfg, "name") or _setup_kw(setup_py, "name") or library
    requires = proj.get("requires-python") or _cfg(setup_cfg, "python_requires") or \
        _setup_kw(setup_py, "python_requires") or (poetry.get("dependencies", {}) or {}).get("python", "")
    spec = SandboxSpec("python", supported=True, package=name, version=version,
                       install=f"pip install {name}=={version}" if version else f"pip install {name}")
    if isinstance(requires, str) and requires:
        spec.runtime["python"] = requires
    imports = []
    for d in (base / "src", base):
        if d.is_dir():
            imports += [p.name for p in sorted(d.iterdir()) if p.is_dir() and not p.is_symlink() and
                        (p / "__init__.py").is_file() and not p.name.startswith(("_", "test"))]
            imports += [p.stem for p in sorted(d.glob("*.py")) if p.stem not in ("setup", "conftest", "noxfile",
                                                                                "tasks", "manage", "__init__")
                        and not p.stem.startswith(("_", "test"))] if not imports and d != base / "src" else []
        if imports:
            break
    spec.imports = imports[:5] or [name.replace("-", "_")]
    backend = str((pyproject.get("build-system") or {}).get("build-backend", "")) + " " + \
        " ".join((pyproject.get("build-system") or {}).get("requires", []))
    if any(b in backend.lower() for b in _EXT_BACKENDS) or re.search(r"\bExtension\s*\(", setup_py):
        spec.notes.append("Has a compiled extension: the sandbox needs a binary wheel for its Python version "
                          "(old versions may have none for a new Python).")
    urls = proj.get("urls") or {}
    meta = {"description": proj.get("description") or poetry.get("description") or _cfg(setup_cfg, "description"),
            "license": _license(proj.get("license") or poetry.get("license") or _cfg(setup_cfg, "license")),
            "homepage": _first(urls, ("homepage", "home", "source")) or poetry.get("homepage", ""),
            "documentation": _first(urls, ("documentation", "docs")) or poetry.get("documentation", ""),
            "keywords": list(proj.get("keywords") or poetry.get("keywords") or [])[:12], "registry": "pypi"}
    return spec, meta


def _javascript(base: Path, root: Path, library: str, version: str) -> tuple[SandboxSpec, dict]:
    pkg = _json(safe_read_text(base / "package.json", root))
    name = pkg.get("name") or library
    spec = SandboxSpec("javascript", supported=True, package=name, version=version,
                       install=f"npm install {name}@{version}" if version else f"npm install {name}",
                       imports=[name])
    engines = (pkg.get("engines") or {}).get("node")
    if engines:
        spec.runtime["node"] = engines
    esm = pkg.get("type") == "module"
    exports = pkg.get("exports")
    has_require = "require" in json.dumps(exports) if exports else bool(pkg.get("main"))
    if esm and not has_require:
        spec.notes.append("ESM only: use `import ... from '" + name + "'` (require() does not work).")
    if pkg.get("types") or pkg.get("typings") or (base / "tsconfig.json").is_file():
        spec.notes.append("Written in / typed with TypeScript; the sandbox runs the published JavaScript.")
    repo = pkg.get("repository")
    meta = {"description": pkg.get("description", ""), "license": _license(pkg.get("license")),
            "homepage": pkg.get("homepage", ""), "documentation": "",
            "keywords": list(pkg.get("keywords") or [])[:12], "registry": "npm",
            "repository": repo.get("url", "") if isinstance(repo, dict) else str(repo or "")}
    return spec, meta


def _java(base: Path, root: Path, library: str, version: str) -> tuple[SandboxSpec, dict]:
    pom = safe_read_text(base / "pom.xml", root)
    group = artifact = release = ""
    desc = url = lic = ""
    if pom:
        parent = re.search(r"(?s)<parent>(.*?)</parent>", pom)
        own = re.sub(r"(?s)<parent>.*?</parent>|<dependencies>.*|<build>.*|<profiles>.*|<modules>.*?</modules>",
                     "", pom)
        tag = lambda t, x=own: (re.search(rf"<{t}>\s*([^<\s][^<]*?)\s*</{t}>", x) or [None, ""])[1]   # noqa: E731
        group = tag("groupId") or (tag("groupId", parent.group(1)) if parent else "")
        artifact, desc, url = tag("artifactId"), tag("description"), tag("url")
        block = (re.search(r"(?s)<licenses>(.*?)</licenses>", pom) or [None, ""])[1]
        lic = tag("name", block) if "<licenses>" in pom else ""
        release = tag("maven.compiler.release", pom) or tag("maven.compiler.source", pom) or \
            tag("java.version", pom) or tag("release", pom)
        if "<modules>" in pom and base == root:           # aggregator: the module named after the library
            for mod in re.findall(r"<module>([^<]+)</module>", pom):
                if mod.strip().lower() in (library.lower(), library.lower() + "-core"):
                    return _java(base / mod.strip(), root, library, version)
    else:
        gradle = safe_read_text(base / "build.gradle", root) or safe_read_text(base / "build.gradle.kts", root)
        group = (re.search(r"(?m)^\s*group\s*=\s*['\"]([^'\"]+)", gradle) or [None, ""])[1]
        artifact = (re.search(r"(?m)archivesBaseName\s*=\s*['\"]([^'\"]+)", gradle) or [None, ""])[1] or base.name
        m = re.search(r"JavaVersion\.VERSION_(\d+)|JavaLanguageVersion\.of\((\d+)\)", gradle)
        release = next((g for g in m.groups() if g), "") if m else ""
    coords = f"{group}:{artifact}" if group and artifact else ""
    spec = SandboxSpec("java", supported=True, package=artifact or library, version=version, coordinates=coords,
                       install=(f"Maven: <dependency><groupId>{group}</groupId><artifactId>{artifact}</artifactId>"
                                f"<version>{version}</version></dependency>") if coords else "")
    if release:
        spec.runtime["java"] = release.replace("1.", "", 1) if release.startswith("1.") else release
    src = base / "src" / "main" / "java"
    if src.is_dir():
        pkgs = sorted({p.parent.relative_to(src).as_posix().replace("/", ".")
                       for p in iter_files(src, (".java",))}, key=lambda x: (x.count("."), x))
        spec.imports = [p for p in pkgs if p][:5]
    if not coords:
        spec.notes.append("Maven coordinates not found in pom.xml/build.gradle: ask for groupId:artifactId.")
    return spec, {"description": desc, "license": lic, "homepage": url, "documentation": "", "keywords": [],
                  "registry": "maven" if coords else ""}


def _doc_includes(root: Path) -> "Counter[str]":
    """How often README/docs `#include` each header (what users are told to include)."""
    names: Counter = Counter()
    files = [root / n for n in ("README.md", "README.rst", "README")] + \
        [p for d in ("doc", "docs") if (root / d).is_dir() for p in sorted((root / d).glob("*.md"))[:30]]
    for f in files:
        text = safe_read_text(f, root, limit=400_000) if f.is_file() else ""
        names.update(m.rsplit("/", 1)[-1] for m in re.findall(r'#include\s*[<"]([^>"]+)[>"]', text))
    return names


_ADDON_DIRS = {"backends", "backend", "contrib", "extras", "extra", "misc", "examples", "example", "samples", "test",
               "tests", "testing", "benchmark", "benchmarks", "bench", "bindings", "platform", "platforms", "tools",
               "docs", "doc", "third_party", "thirdparty", "3rdparty", "external", "vendor", "fuzz", "fuzzing"}
_CPP_SRC = (".c", ".cc", ".cpp", ".cxx")


def _cpp(base: Path, root: Path, library: str, version: str) -> tuple[SandboxSpec, dict]:
    include = base / "single_include" if (base / "single_include").is_dir() else \
        base / "include" if (base / "include").is_dir() else base
    all_headers = [p.relative_to(include).as_posix() for p in iter_files(include, (".h", ".hpp", ".hh", ".hxx"))][:600]
    addon = [h for h in all_headers if h.split("/")[0].lower() in _ADDON_DIRS]      # backends/, examples/ ...
    hidden = re.compile(r"(?i)(^|[/_\-.])(detail|details|impl|internal|private|priv)([/_\-.]|$)")
    headers = [h for h in all_headers if h not in addon and not hidden.search(h)]
    lib = re.sub(r"[^a-z0-9]", "", library.split("/")[-1].lower())
    taught = _doc_includes(root)                          # what the README/docs tell users to #include, how often
    headers.sort(key=lambda h: (-taught.get(h.rsplit("/", 1)[-1], 0),
                                lib not in re.sub(r"[^a-z0-9]", "", h.lower()), h.count("/") > 1, len(h)))
    named = [h for h in headers if taught.get(h.rsplit("/", 1)[-1]) or lib in re.sub(r"[^a-z0-9]", "", h.lower())]
    headers = named or headers                            # the library's own headers, not bundled helpers
    # the library's own sources: next to its headers or in src/, source/, lib/ (never examples/, tests/, backends/)
    sources = [p for p in sorted(base.iterdir()) if p.is_file() and p.suffix in _CPP_SRC] if base.is_dir() else []
    sources += [p for d in ("src", "source", "lib") if (base / d).is_dir()
                for p in iter_files(base / d, _CPP_SRC)][:200]
    cmake = safe_read_text(base / "CMakeLists.txt", root)
    std = (re.search(r"cxx_std_(\d+)", cmake) or re.search(r"CMAKE_CXX_STANDARD\s+(\d+)", cmake) or [None, ""])[1]
    header_only = not sources
    rel_inc = include.relative_to(root).as_posix() if include != root else "."
    if header_only:
        install = f"header-only: add {rel_inc}/ to the include path"
    elif re.search(r"\badd_library\s*\(", cmake):
        install = "build once with CMake (cmake -S . -B build && cmake --build build), then link the library"
    else:
        names = [p.relative_to(root).as_posix() for p in sources]
        shown = ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")
        install = f"no build script: compile {shown} together with your program (include path {rel_inc}/)"
    spec = SandboxSpec("cpp", supported=True, package=library.split("/")[-1], version=version, header_only=header_only,
                       imports=headers[:6], install=install)
    if std:
        spec.runtime["cxx_std"] = f"c++{std}"
    groups = sorted({h.split("/")[0] for h in addon})
    if groups:
        spec.notes.append("Optional parts not included by default: " + ", ".join(f"{g}/" for g in groups) +
                          " (e.g. platform/renderer backends): pick the ones your program needs.")
    headless = [h for h in addon if re.search(r"(?i)impl_null|null_backend|headless", h)]
    if headless:          # a sandbox has no window: without this a GUI library's program builds but runs nothing
        h = headless[0]
        spec.runtime["headless_backend"] = h
        spec.notes.append(f"No window in the sandbox: add {h} and its .cpp (a null platform/renderer backend) to run "
                          "programs headless, as the library's own null example does.")
    vcpkg = _json(safe_read_text(base / "vcpkg.json", root))
    if vcpkg.get("name"):
        spec.notes.append(f"vcpkg port: {vcpkg['name']}")
    return spec, {"description": vcpkg.get("description", "") if isinstance(vcpkg.get("description"), str) else "",
                  "license": vcpkg.get("license", ""), "homepage": vcpkg.get("homepage", ""), "documentation": "",
                  "keywords": [], "registry": ""}


_BUILDERS = {"python": _python, "javascript": _javascript, "java": _java, "cpp": _cpp}


def _first(urls: dict, keys: tuple[str, ...]) -> str:
    for k, v in (urls or {}).items():
        if isinstance(v, str) and k.strip().lower() in keys:
            return v
    return ""


def _license(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("text") or value.get("file") or value.get("type") or "")[:80]
    return str(value or "")[:80]


def readme_intro(root: Path, max_chars: int = 900, name: str = "") -> str:
    """The first prose paragraphs of the README (badges, images, headings, code and sponsor blurbs skipped); the
    README may live in docs/ (imgui keeps it in docs/README.md). With `name`, the introduction starts at the
    first paragraph that names the library (sponsor tables come first in some READMEs)."""
    cands = []
    for folder in (root, root / "docs", root / "doc"):
        if folder.is_dir():
            cands += [p for p in sorted(folder.iterdir()) if p.is_file() and p.name.lower().startswith("readme")]
        if cands:
            break
    for p in cands:
        text = safe_read_text(p, root, limit=500_000)
        text = re.sub(r"(?s)```.*?```|~~~.*?~~~|<!--.*?-->|<[^>]+>", "\n", text)
        paras, out = re.split(r"\n\s*\n", text), []
        for para in paras:
            line = " ".join(l.strip() for l in para.splitlines())
            if not line or line.startswith(("#", "[!", "![", "|", "=", "..", ">", "[![")) or \
                    re.match(r"[-*+]\s|\d+\.\s", line) or \
                    re.search(r"(?i)\b(donat\w*|sponsor\w*|patreon|financial support|funding|open ?collective|"
                              r"buy me a coffee|give (it|us) a "
                              r"star|star this|support (this|the) project)", line) or \
                    len(re.sub(r"\[[^\]]*\]\([^)]*\)", "", line)) < 40:
                continue
            line = re.sub(r"\*\*([^*]+)\*\*|__([^_]+)__", lambda m: m.group(1) or m.group(2), line)
            line = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", line)
            if name and not out and not re.search(rf"(?i)\b{re.escape(name.split('/')[-1])}\b", line):
                if any(re.search(rf"(?i)\b{re.escape(name.split('/')[-1])}\b", " ".join(x.split()))
                       for x in paras):
                    continue                             # not about the library yet
            out.append(line)
            if sum(len(x) for x in out) > max_chars or len(out) >= 2:
                break
        return " ".join(out)[:max_chars]
    return ""


def sandbox_spec(root: Path, api_root: str, language: str, library: str, version: str = "") \
        -> tuple[SandboxSpec, dict]:
    """(SandboxSpec, manifest metadata) for `language`, read from the folder that publishes it."""
    lang = RESEARCHABLE.get(language, language)
    base = (Path(root) / api_root) if api_root else Path(root)
    builder = _BUILDERS.get(lang)
    if builder is None:
        return SandboxSpec(language, supported=False,
                           notes=[f"LibLearn cannot run {language} code yet."]), {}
    spec, meta = builder(base, Path(root), library, version or "")
    spec.supported = language in SANDBOX_LANGUAGES
    return spec, meta


_LICENSES = [("Apache-2.0", r"Apache License,?\s+Version 2\.0"), ("MIT", r"\bMIT License\b|Permission is hereby "
              r"granted, free of charge"), ("BSD-3-Clause", r"Neither the name of"), ("BSD-2-Clause", r"Redistribution "
              r"and use in source and binary forms"), ("GPL-3.0", r"GNU GENERAL PUBLIC LICENSE\s+Version 3"),
             ("GPL-2.0", r"GNU GENERAL PUBLIC LICENSE\s+Version 2"), ("LGPL", r"GNU LESSER GENERAL PUBLIC"),
             ("MPL-2.0", r"Mozilla Public License,?\s+v(?:ersion)?\.?\s*2\.0"), ("BSL-1.0", r"Boost Software License"),
             ("Zlib", r"This software is provided 'as-is'"), ("Unlicense", r"This is free and unencumbered software")]


def license_of(root: Optional[Path]) -> str:
    """SPDX-style name from the repository's LICENSE / COPYING file (first match of well-known texts)."""
    if root is None or not Path(root).is_dir():
        return ""
    for p in sorted(Path(root).iterdir()):
        if p.is_file() and re.match(r"(?i)(licen[sc]e|copying)(\.\w+)?$", p.name):
            text = safe_read_text(p, root, limit=200_000)
            for spdx, rx in _LICENSES:
                if re.search(rx, text, re.I):
                    return spdx
    return ""


def library_info(name: str, language: str, version: str, meta: dict, repo_url: str = "",
                 description: str = "", root: Optional[Path] = None, is_stdlib: bool = False) -> LibraryInfo:
    return LibraryInfo(name=name, language=language, version=version or "",
                       description=(meta.get("description") or description or "")[:500],
                       homepage=meta.get("homepage", ""), documentation=meta.get("documentation", ""),
                       repository=repo_url or meta.get("repository", ""),
                       license=meta.get("license", "") or license_of(root),
                       keywords=list(meta.get("keywords", [])), registry=meta.get("registry", ""),
                       is_stdlib=is_stdlib, readme_intro=readme_intro(root, name=name) if root else "")
