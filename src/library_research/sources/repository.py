"""Find a library's repository, pin it to a tag/commit, and manage a temporary checkout.

Checkout lifecycle
* A clone made for a research run is temporary: `Checkout.close()` deletes it, and the researcher
  calls close() in a `finally`, so it is removed after success *and* after any failure.
* `keep=True` turns the clone into a cache entry keyed by repo@ref that is reused and never deleted.
* Directories the caller passed in (`source_root`) and installed packages are never touched.
* Deletion is refused for any path outside the directory the checkout was created in.

Clone hardening: https only, `--` before positional args, refs validated, no submodules, and
`core.symlinks=false` so a repository's symlinks are checked out as plain text files.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import Counter
import urllib.parse
from pathlib import Path
from typing import Optional

from ..models import RepositoryCandidate
from ..net import HttpClient, UnsafeURLError
from ..util import GH_REPO_RE, GITHUB_LANG, versions_equal

_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+\-]*$")


def _git(args: list[str], timeout: int = 300) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"}
    try:
        git = os.environ.get("SANDBOX_GIT") or "git"      # the installer's bundled MinGit, when set
        return subprocess.run([git, *args], check=True, capture_output=True, text=True,
                              timeout=timeout, env=env).stdout.strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise RuntimeError(f"git {' '.join(args[:2])} failed: {getattr(exc, 'stderr', '') or exc}") from exc


# --------------------------------------------------------------------------- resolution
class RepositoryResolver:
    """Registry first (authoritative); GitHub search only proposes candidates."""
    def __init__(self, client: Optional[HttpClient] = None):
        self.client = client or HttpClient()
        self.last_search_incomplete = False

    @staticmethod
    def to_clone_url(repository: str) -> str:
        if repository.startswith("https://") and urllib.parse.urlparse(repository).hostname:
            return repository
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9\-]*/[\w.\-]+", repository) and \
                repository.split("/")[1] not in (".", ".."):
            return f"https://github.com/{repository}.git"
        raise UnsafeURLError(f"Only https URLs or owner/repo are allowed, got {repository!r}")

    def candidates(self, library: str, language: str, limit: int = 5) -> list[RepositoryCandidate]:
        if not library.strip():
            raise ValueError("Library name must not be empty.")
        self.last_search_incomplete = False
        found: list[RepositoryCandidate] = []
        try:
            if language == "python":
                found += self._from_pypi(library)
            elif language == "javascript":
                found += self._from_npm(library)
        except (RuntimeError, ValueError):
            pass   # a registry miss is normal (stdlib, C++ libraries): fall back to search
        if not found:
            found += self._from_github(library, language, limit)
        return found

    @staticmethod
    def _gh(owner: str, repo: str, source: str, doc_urls: list[str]) -> RepositoryCandidate:
        return RepositoryCandidate(f"{owner}/{repo}", f"https://github.com/{owner}/{repo}.git",
                                   f"https://github.com/{owner}/{repo}", source=source, exact_match=True,
                                   doc_urls=doc_urls)

    def _from_pypi(self, name: str) -> list[RepositoryCandidate]:
        info = self.client.get_json(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json").get("info", {})
        urls = [u for u in list((info.get("project_urls") or {}).values()) + [info.get("home_page") or ""] if u]
        return self._first_github(urls, "pypi")

    def _from_npm(self, name: str) -> list[RepositoryCandidate]:
        data = self.client.get_json(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
        repo = data.get("repository") or {}
        urls = [u for u in [repo.get("url", "") if isinstance(repo, dict) else str(repo), data.get("homepage") or ""] if u]
        return self._first_github(urls, "npm")

    def _first_github(self, urls: list[str], source: str) -> list[RepositoryCandidate]:
        for url in urls:
            m = GH_REPO_RE.search(url)
            if m:
                return [self._gh(m.group(1), m.group(2), source, urls)]
        return []

    def _from_github(self, library: str, language: str, limit: int) -> list[RepositoryCandidate]:
        q = f"{library} in:name"
        if language in GITHUB_LANG:
            q += f' language:"{GITHUB_LANG[language]}"'
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
            {"q": q, "sort": "stars", "order": "desc", "per_page": max(1, min(limit, 30))})
        payload = self.client.get_json(url)
        self.last_search_incomplete = bool(payload.get("incomplete_results"))
        out = []
        for item in payload.get("items", []):
            fork, archived = bool(item.get("fork")), bool(item.get("archived"))
            out.append(RepositoryCandidate(
                item.get("full_name", ""), item.get("clone_url", ""), item.get("html_url", ""),
                item.get("description") or "", int(item.get("stargazers_count") or 0),
                item.get("default_branch") or "main", item.get("language") or "", "github-search",
                exact_match=item.get("name", "").lower() == library.lower() and not fork and not archived,
                fork=fork, archived=archived, doc_urls=[u for u in [item.get("homepage") or ""] if u]))
        out.sort(key=lambda c: (not c.exact_match, c.fork or c.archived, -c.stars))
        return out

    @staticmethod
    def tag_versions(tag: str) -> list[tuple[str, str]]:
        """(prefix, version) splits of a tag: v1.2.3 -> ("v", "1.2.3"); gson-parent-2.10.1 -> ("gson-parent-", "2.10.1")."""
        out = []
        for i in [0] + [j + 1 for j, ch in enumerate(tag) if ch in "-_/"]:
            rest = tag[i:]
            head = rest[1:] if rest[:1] in ("v", "V") else rest
            if head[:1].isdigit() and re.fullmatch(r"\d[\w.\-+]*", head):
                out.append((tag[:len(tag) - len(head)], head))
        return out

    def resolve_ref(self, repository_url: str, version: str, library: str = "") -> Optional[str]:
        """Map a version like 1.4.2 to a tag (1.4.2, v1.4.2, release-1.4.2, gson-parent-1.4.2, ...).

        Preference: the tag text equals the version (after an optional v), then a prefix that is empty,
        `v`, `release`/`version`, or names the library (monorepos tag several packages), then the shortest."""
        out = _git(["ls-remote", "--tags", "--refs", "--", repository_url], timeout=60)
        lib = library.lower().replace("_", "-")
        matches = []
        for line in out.splitlines():
            tag = line.split("refs/tags/", 1)[-1].strip()
            for prefix, ver in self.tag_versions(tag):
                if versions_equal(ver, version):
                    p = prefix.lower().rstrip("-_/v")
                    rank = 0 if p in ("", "release", "version", "rel") else 1 if lib and lib in p.replace("_", "-") else 2
                    matches.append(((tag.lstrip("vV") != version.lstrip("vV"), rank, len(tag), tag), tag))
                    break
        return min(matches)[1] if matches else None

    def latest_release(self, repository_url: str, library: str = "") -> Optional[tuple[str, str]]:
        """(tag, version) of the newest final release (1.2.3 / v1.2.3 / release-1.2.3 / <library>-1.2.3; no
        rc/beta/dev), or None. Only the project's usual tag style counts (most tags use it), so one stray old tag
        such as `1.0.0` among `v0.2.x` tags is not taken for the newest release. One ls-remote, no clone."""
        out = _git(["ls-remote", "--tags", "--refs", "--", repository_url], timeout=60)
        lib = library.lower().replace("_", "-").split("/")[-1]
        found: list[tuple[str, tuple, str, str]] = []
        for line in out.splitlines():
            tag = line.split("refs/tags/", 1)[-1].strip()
            for prefix, ver in self.tag_versions(tag):
                p = prefix.lower().rstrip("-_/v")
                if p not in ("", "release", "version", "rel") and not (lib and lib in p.replace("_", "-")):
                    continue
                if re.fullmatch(r"\d+(?:\.\d+){1,3}", ver):
                    found.append((prefix.lower(), tuple(int(x) for x in ver.split(".")), tag, ver))
                break
        if not found:
            return None
        styles = Counter(f[0] for f in found)
        usual = max(styles, key=lambda st: (styles[st], max(f[1] for f in found if f[0] == st)))
        best = max((f for f in found if f[0] == usual), key=lambda f: f[1])
        return best[2], best[3]

    def remote_commit(self, repository_url: str, ref: Optional[str]) -> Optional[str]:
        """Commit a ref points to on the remote, without cloning (None if it cannot be determined).

        Annotated tags are peeled to their commit, so the value equals `git rev-parse HEAD` after checkout."""
        if ref is not None and re.fullmatch(r"[0-9a-fA-F]{40}", ref):
            return ref.lower()
        if ref is not None and not _REF_RE.match(ref):
            return None
        args = ["ls-remote", "--", repository_url, "HEAD"] if ref is None else \
            ["ls-remote", "--tags", "--heads", "--", repository_url, ref, ref + "^{}"]   # ^{}: peeled tag
        try:
            out = _git(args, timeout=60)
        except RuntimeError:
            return None
        found: dict[str, str] = {}
        for line in out.splitlines():
            sha, _, name = line.partition("\t")
            found[name.strip()] = sha.strip()
        if ref is None:
            return found.get("HEAD")
        for name in (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"):
            if name in found:
                return found[name]
        return None

    def clone(self, repository_url: str, destination: str, ref: Optional[str] = None) -> str:
        """Clone into an empty (or missing) directory, check out `ref`, return the commit hash."""
        if ref is not None and not _REF_RE.match(ref):
            raise ValueError(f"Unsafe git ref: {ref!r}")
        dest = Path(destination)
        if not (dest / ".git").exists():
            if dest.exists() and any(dest.iterdir()):
                raise FileExistsError(f"Destination is not empty: {destination}")
            _git(["clone", "--filter=blob:none", "--no-checkout", "--config", "core.symlinks=false",
                  "--", repository_url, destination])
        _git(["-C", destination, "checkout", "--detach", ref or "HEAD"], timeout=300)
        return _git(["-C", destination, "rev-parse", "HEAD"], timeout=15)


# --------------------------------------------------------------------------- checkout lifecycle
def remove_tree(path: Path, within: Path) -> bool:
    """Delete `path` (a directory strictly inside `within`). Returns True when it is gone."""
    path, within = Path(path).resolve(), Path(within).resolve()
    if path == within or within not in path.parents:
        raise RuntimeError(f"Refusing to delete {path}: it is not inside {within}")
    if not path.exists():
        return True

    def retry(func, p, *_):          # git object files are read-only (matters on Windows)
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:   # pragma: no cover
        shutil.rmtree(path, onerror=retry)
    return not path.exists()


class Checkout:
    """A clone owned by one research run.

        with Checkout(resolver, url, ref) as co:     # clones into a fresh temp dir
            analyse(co.path, co.commit)
        # directory is gone here, even if analyse() raised

    keep=False (default): a fresh unique directory under `workdir` (or the system temp dir), deleted on close.
    keep=True: a reusable cache directory `<workdir>/libresearch_<hash of url@ref>`, never deleted.
    """
    def __init__(self, resolver: RepositoryResolver, url: str, ref: Optional[str] = None,
                 workdir: Optional[str] = None, keep: bool = False):
        self.resolver, self.url, self.ref, self.keep = resolver, url, ref, keep
        self.base = Path(workdir).resolve() if workdir else Path(tempfile.gettempdir()).resolve()
        self.path: Optional[Path] = None
        self.commit = ""
        self.created = False      # this run created the directory (so it may delete it)
        self.removed = False

    def open(self) -> "Checkout":
        self.base.mkdir(parents=True, exist_ok=True)
        if self.keep:
            key = hashlib.sha1(f"{self.url}@{self.ref or 'HEAD'}".encode()).hexdigest()[:12]
            self.path = self.base / f"libresearch_{key}"
            self.created = not (self.path / ".git").exists()
        else:
            self.path = Path(tempfile.mkdtemp(prefix="libresearch_", dir=self.base)).resolve()
            self.created = True
        try:
            self.commit = self.resolver.clone(self.url, str(self.path), self.ref)
        except BaseException:
            if self.created:            # never leave a half-written clone behind
                self._delete()
            raise
        return self

    def close(self) -> None:
        if self.keep or not self.created or self.removed or self.path is None:
            return
        self._delete()

    def _delete(self) -> None:
        if self.path is not None:
            self.removed = remove_tree(self.path, self.base)

    def __enter__(self) -> "Checkout":
        return self.open()

    def __exit__(self, *exc) -> bool:
        self.close()
        return False


def permalink(repository_url: str, commit: str, path: str, line: int = 0) -> str:
    """Commit-pinned GitHub link, so evidence stays checkable after the checkout is deleted."""
    m = GH_REPO_RE.search(repository_url or "")
    if not (m and commit and path) or path.startswith(("/", "..")):
        return ""
    return (f"https://github.com/{m.group(1)}/{m.group(2)}/blob/{commit}/{urllib.parse.quote(path)}"
            + (f"#L{line}" if line else ""))
