"""Read name/version/URLs from package manifests and find the directory that holds the public API."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from .util import iter_files, safe_read_text

try:  # Python 3.11+
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None


def _toml(text: str) -> dict:
    if tomllib is None or not text:
        return {}
    try:
        return tomllib.loads(text)
    except ValueError:
        return {}


def _json(text: str) -> dict:
    try:
        data = json.loads(text or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def read_manifest(root: Path) -> tuple[Optional[str], Optional[str], list[str]]:
    """Return (name, version, project_urls) from the first manifest that yields something.

    Manifests are read with safe_read_text, so a symlinked manifest is ignored.
    """
    root = Path(root)

    def read(name: str) -> str:
        return safe_read_text(root / name, root)

    data = _toml(read("pyproject.toml"))
    proj, poetry = data.get("project", {}), data.get("tool", {}).get("poetry", {})
    if proj.get("name") or poetry.get("name"):
        urls = list((proj.get("urls") or {}).values()) + [poetry.get(k, "") for k in ("homepage", "documentation", "repository")]
        return (proj.get("name") or poetry.get("name"), proj.get("version") or poetry.get("version"),
                [u for u in urls if isinstance(u, str) and u])
    pkg = _json(read("package.json"))
    if pkg.get("name"):
        repo = pkg.get("repository")
        urls = [pkg.get("homepage") or "", repo.get("url", "") if isinstance(repo, dict) else str(repo or "")]
        return pkg["name"], pkg.get("version"), [u for u in urls if u]
    cargo = _toml(read("Cargo.toml")).get("package", {})
    if cargo.get("name"):
        ver = cargo.get("version") if isinstance(cargo.get("version"), str) else None
        return cargo["name"], ver, [cargo[k] for k in ("documentation", "homepage", "repository") if cargo.get(k)]
    vcpkg = _json(read("vcpkg.json"))
    if vcpkg.get("name"):
        ver = next((vcpkg[k] for k in ("version", "version-semver", "version-string") if k in vcpkg), None)
        return vcpkg["name"], ver, [u for u in [vcpkg.get("homepage", "")] if u]
    m = re.search(r"(?is)\bproject\s*\(\s*([\w.\-]+)([^)]*)\)", read("CMakeLists.txt"))
    if m:
        v = re.search(r"VERSION\s+([0-9][\w.]*)", m.group(2))
        h = re.search(r'HOMEPAGE_URL\s+"?([^"\s)]+)', m.group(2))
        return m.group(1), v.group(1) if v else None, [h.group(1)] if h else []
    m = re.search(r"project\(\s*['\"]([\w.\-]+)['\"][^)]*version\s*:\s*['\"]([^'\"]+)", read("meson.build"), re.I | re.S)
    if m:
        return m.group(1), m.group(2), []
    m = re.search(r"(?m)^\s*version\s*=\s*['\"]([^'\"]+)", read("conanfile.py"))
    if m:
        return None, m.group(1), []
    pom = re.sub(r"(?s)<(parent|dependencies|build|plugins)>.*?</\1>", "", read("pom.xml"))
    a, v, u = re.search(r"<artifactId>([^<]+)", pom), re.search(r"<version>([^<]+)", pom), re.search(r"<url>([^<]+)", pom)
    if a:
        return a.group(1), v.group(1) if v else None, [u.group(1)] if u else []
    for fname in ("VERSION", "version.txt"):
        text = read(fname).strip()
        if text:
            return None, text.splitlines()[0], []
    return None, None, []


def _real_dir(p: Path) -> bool:
    return p.is_dir() and not p.is_symlink()


def detect_api_root(root: Path, library: str, language: str) -> Path:
    """Pick the directory that holds the public API (package dir, include/, src/main/java, ...)."""
    root = Path(root)
    names = {library, library.replace("-", "_"), library.lower(), library.lower().replace("-", "_")}
    if language == "python":
        for base in (root / "src", root):
            for n in names:
                if _real_dir(base / n) and (base / n / "__init__.py").is_file():
                    return base / n
        return root / "src" if _real_dir(root / "src") else root
    if language == "cpp":
        if _real_dir(root / "include"):
            return root / "include"
        src = root / "src"
        if _real_dir(src) and next(iter_files(src, (".h", ".hpp", ".hh", ".hxx")), None) is not None:
            return src
        return root
    if language == "java":
        java = root / "src" / "main" / "java"
        if _real_dir(java):
            return java
        # multi-module build (gson/, extras/, metrics/ ...): the module named after the library is the API
        for n in sorted(names) + [f"{n}-core" for n in sorted(names)]:
            if _real_dir(root / n) and _real_dir(root / n / "src" / "main" / "java"):
                return root / n / "src" / "main" / "java"
        return root
    if language == "javascript":
        for d in ("src", "lib"):
            if _real_dir(root / d):
                return root / d
    return root
