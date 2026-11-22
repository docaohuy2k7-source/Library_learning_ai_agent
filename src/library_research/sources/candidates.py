"""Find which project a library name means, and rank same-name projects by popularity.

Sources, most authoritative first:
1. the repository the caller gave (link or owner/name): used as is;
2. package registries: PyPI and npm list the project's own repository (registry_confirmed);
3. GitHub search, `<name> in:name` (and `user:<author>` when an author was given), sorted by stars.

Many projects share a name (json, http, log ...). Up to MAX_CANDIDATES (5) are returned, most popular first.
Popularity, 0..1:  0.60 stars (log-scaled to the most starred candidate) + 0.15 forks (same)
                 + 0.15 registry confirmed + 0.10 name match; forks of other projects x0.3, archived x0.5.

A candidate is chosen automatically only when the evidence is clear:
* the caller gave the repository;
* an author was given and exactly one of the author's projects has the name;
* a registry for the requested language confirms the repository;
* GitHub search finds exactly one project with that exact name (>= MIN_STARS_ALONE stars), or one that is
  DOMINANCE times more starred than the next same-name project (>= MIN_STARS_DOMINANT stars);
* allow_search_match=True: the most popular exact-name hit.
Otherwise nothing is chosen and the caller gets the candidates to pick from (status "needs_choice").
"""
from __future__ import annotations

import math
import re
import urllib.parse
from typing import Optional

from ..models import RepositoryCandidate
from ..net import HttpClient
from ..util import GH_REPO_RE, GITHUB_LANG

MAX_CANDIDATES = 5
MIN_STARS_ALONE = 100
MIN_STARS_DOMINANT = 1000
DOMINANCE = 10
_AFFIXES = ("python-", "py-", "py", "node-", "js-", "lib", "go-", "rust-", "java-", "cpp-")
_SUFFIXES = ("-python", "-py", ".py", "-js", ".js", "js", "-node", "-java", "4j", "-cpp", "cpp", "-lib", "lib", "-core")


def norm_name(name: str) -> str:
    return re.sub(r"[\s_.\-]+", "-", name.strip().lower()).strip("-")


def name_similarity(repo: str, library: str) -> float:
    """1.0 exact (case, -, _ and . ignored); 0.8 the same name with a language affix (py-, -js, 4j, ...);
    0.4 contains it; 0 otherwise."""
    r, lib = norm_name(repo), norm_name(library.split("/")[-1])
    if not lib:
        return 0.0
    if r == lib:
        return 1.0
    for a in _AFFIXES:
        if r == norm_name(a + lib) or r == a.rstrip("-") + "-" + lib:
            return 0.8
    for s in _SUFFIXES:
        if r == norm_name(lib + s) or r == lib + "-" + s.lstrip("-."):
            return 0.8
    return 0.4 if lib in r else 0.0


class CandidateFinder:
    def __init__(self, client: Optional[HttpClient] = None):
        self.client = client or HttpClient()
        self.last_search_incomplete = False
        self.notes: list[str] = []

    # ---- public --------------------------------------------------------------------------
    def find(self, library: str, language: Optional[str] = None, author: Optional[str] = None,
             repository: Optional[str] = None, limit: int = MAX_CANDIDATES) -> list[RepositoryCandidate]:
        """Up to `limit` candidates, most popular first. Nothing is cloned."""
        if not library.strip():
            raise ValueError("Library name must not be empty.")
        self.last_search_incomplete, self.notes = False, []
        if repository:
            return [self._given(repository)]
        found: list[RepositoryCandidate] = []
        for registry in self._registries(language):
            try:
                c = registry(library)
            except (RuntimeError, ValueError):
                c = None                    # a registry miss is normal (stdlib, C++ and Java libraries)
            if c is not None:
                found.append(c)
        try:
            found += self._search(library, language, author)
        except (RuntimeError, ValueError) as exc:
            self.notes.append(f"GitHub search failed: {exc}")
        for c in found:                      # registry hits: fetch stars/forks so they can be compared
            if c.registry_confirmed and not c.stars:
                self._enrich(c)
        merged = self._dedupe(found)
        if author:
            mine = [c for c in merged if c.owner.lower() == author.lower()]
            if mine:
                merged = mine
            else:
                self.notes.append(f"No project named {library!r} by {author!r} was found; showing other owners.")
        self._score(merged, library)
        same = [c for c in merged
                if name_similarity(c.full_name.split("/")[-1], library) >= 0.8 or c.registry_confirmed]
        pool = same or merged
        pool.sort(key=lambda c: (-c.popularity, c.full_name.lower()))
        return pool[:limit]

    def choose(self, cands: list[RepositoryCandidate], library: str, language: Optional[str],
               author: Optional[str], allow_search_match: bool = False) -> tuple[Optional[RepositoryCandidate], str]:
        """(chosen candidate or None, why). Marks the chosen one."""
        def pick(c: RepositoryCandidate, why: str) -> tuple[RepositoryCandidate, str]:
            c.chosen = True
            return c, why
        if not cands:
            return None, "no candidates"
        if cands[0].source == "given":
            return pick(cands[0], "repository given by the caller")
        exact = [c for c in cands if c.exact_match and not (c.fork or c.archived)]
        if author:
            own = [c for c in exact if c.owner.lower() == author.lower()]
            if len(own) == 1:
                return pick(own[0], f"the only project named {library!r} by {author}")
        reg = [c for c in cands if c.registry_confirmed]
        wanted = {"python": "pypi", "javascript": "npm"}.get(language or "")
        reg_lang = [c for c in reg if wanted and c.source == wanted]
        if len(reg_lang) == 1:
            return pick(reg_lang[0], f"{reg_lang[0].source} lists this repository for {library!r}")
        if not language and len({c.full_name.lower() for c in reg}) == 1:
            return pick(reg[0], f"{reg[0].source} lists this repository for {library!r}")
        if exact and allow_search_match:
            return pick(exact[0], "most popular exact-name GitHub result (allow_search_match)")
        if not reg:
            if len(exact) == 1 and exact[0].stars >= MIN_STARS_ALONE:
                return pick(exact[0], f"the only GitHub project named exactly {library!r} "
                                      f"({exact[0].stars} stars)")
            if len(exact) >= 2 and exact[0].stars >= MIN_STARS_DOMINANT and \
                    exact[0].stars >= DOMINANCE * max(1, exact[1].stars):
                return pick(exact[0], f"far more popular than the other projects named {library!r} "
                                      f"({exact[0].stars} vs {exact[1].stars} stars)")
        return None, "several projects match; pick one (repository=... or author=...)"

    # ---- sources ---------------------------------------------------------------------------
    def _registries(self, language: Optional[str]):
        if language in (None, "python"):
            yield self._pypi
        if language in (None, "javascript"):
            yield self._npm

    def _given(self, repository: str) -> RepositoryCandidate:
        m = GH_REPO_RE.search(repository) if "://" in repository else re.fullmatch(r"([\w.\-]+)/([\w.\-]+)", repository)
        if m:
            owner, repo = m.group(1), m.group(2).removesuffix(".git")
            c = RepositoryCandidate(f"{owner}/{repo}", f"https://github.com/{owner}/{repo}.git",
                                    f"https://github.com/{owner}/{repo}", source="given", exact_match=True,
                                    owner=owner, chosen=True)
            self._enrich(c)
            return c
        name = urllib.parse.urlparse(repository).path.strip("/") or repository
        return RepositoryCandidate(name, repository, repository, source="given", exact_match=True, chosen=True)

    def _from_urls(self, urls: list[str], source: str, description: str) -> Optional[RepositoryCandidate]:
        for url in urls:
            m = GH_REPO_RE.search(url or "")
            if m:
                owner, repo = m.group(1), m.group(2)
                return RepositoryCandidate(f"{owner}/{repo}", f"https://github.com/{owner}/{repo}.git",
                                           f"https://github.com/{owner}/{repo}", description=description,
                                           source=source, exact_match=True, doc_urls=[u for u in urls if u],
                                           owner=owner, registry_confirmed=True)
        return None

    def _pypi(self, name: str) -> Optional[RepositoryCandidate]:
        info = self.client.get_json(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json").get("info", {})
        urls = [u for u in list((info.get("project_urls") or {}).values()) + [info.get("home_page") or ""] if u]
        c = self._from_urls(urls, "pypi", info.get("summary") or "")
        if c is not None:
            c.latest_version = str(info.get("version") or "")
        return c

    def _npm(self, name: str) -> Optional[RepositoryCandidate]:
        data = self.client.get_json(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
        repo = data.get("repository") or {}
        repo_url = repo.get("url", "") if isinstance(repo, dict) else str(repo)
        urls = [u for u in [repo_url, data.get("homepage") or ""] if u]
        c = self._from_urls(urls, "npm", data.get("description") or "")
        if c is not None:
            c.latest_version = str((data.get("dist-tags") or {}).get("latest") or "")
        return c

    def _search(self, library: str, language: Optional[str], author: Optional[str]) -> list[RepositoryCandidate]:
        q = f"{library.split('/')[-1]} in:name"
        if author:
            q += f" user:{author}"
        if language in GITHUB_LANG:
            q += f' language:"{GITHUB_LANG[language]}"'
        url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(
            {"q": q, "sort": "stars", "order": "desc", "per_page": 30})
        payload = self.client.get_json(url)
        self.last_search_incomplete = bool(payload.get("incomplete_results"))
        out = []
        for item in payload.get("items", []):
            out.append(self._from_api(item, "github-search", library))
        return out

    def _from_api(self, item: dict, source: str, library: str) -> RepositoryCandidate:
        fork, archived = bool(item.get("fork")), bool(item.get("archived"))
        owner = (item.get("owner") or {}).get("login") or item.get("full_name", "/").split("/")[0]
        lic = (item.get("license") or {}).get("spdx_id") or ""
        return RepositoryCandidate(
            item.get("full_name", ""), item.get("clone_url", ""), item.get("html_url", ""),
            item.get("description") or "", int(item.get("stargazers_count") or 0),
            item.get("default_branch") or "main", item.get("language") or "", source,
            exact_match=name_similarity(item.get("name", ""), library) == 1.0 and not fork and not archived,
            fork=fork, archived=archived, doc_urls=[u for u in [item.get("homepage") or ""] if u], owner=owner,
            forks=int(item.get("forks_count") or 0), pushed_at=item.get("pushed_at") or "",
            license="" if lic == "NOASSERTION" else lic)

    def _enrich(self, c: RepositoryCandidate) -> None:
        """Stars, forks, description of a GitHub repository (best effort: one API call)."""
        m = GH_REPO_RE.search(c.html_url or c.clone_url)
        if not m:
            return
        try:
            item = self.client.get_json(f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}")
        except (RuntimeError, ValueError):
            return
        api = self._from_api(item, c.source, m.group(2))
        c.stars, c.forks, c.language, c.pushed_at = api.stars, api.forks, api.language, api.pushed_at
        c.fork, c.archived, c.license = api.fork, api.archived, api.license or c.license
        c.description = c.description or api.description
        c.default_branch = api.default_branch
        c.full_name = api.full_name or c.full_name          # the canonical case and any rename
        c.owner = c.full_name.split("/")[0]
        c.doc_urls = sorted(set(c.doc_urls) | set(api.doc_urls))

    # ---- ranking ---------------------------------------------------------------------------
    @staticmethod
    def _dedupe(cands: list[RepositoryCandidate]) -> list[RepositoryCandidate]:
        out: dict[str, RepositoryCandidate] = {}
        for c in cands:
            key = c.full_name.lower()
            if key not in out:
                out[key] = c
                continue
            keep = out[key]                     # merge: registry confirmation + GitHub numbers
            keep.registry_confirmed = keep.registry_confirmed or c.registry_confirmed
            if c.registry_confirmed and keep.source == "github-search":
                keep.source = c.source
            keep.stars, keep.forks = max(keep.stars, c.stars), max(keep.forks, c.forks)
            keep.description = keep.description or c.description
            keep.doc_urls = sorted(set(keep.doc_urls) | set(c.doc_urls))
            keep.exact_match = keep.exact_match or c.exact_match
            keep.latest_version = keep.latest_version or c.latest_version
        return list(out.values())

    @staticmethod
    def _score(cands: list[RepositoryCandidate], library: str) -> None:
        top_s = math.log10(max([c.stars for c in cands] + [1]) + 1)
        top_f = math.log10(max([c.forks for c in cands] + [1]) + 1)
        for c in cands:
            sim = name_similarity(c.full_name.split("/")[-1], library)
            if c.registry_confirmed:
                sim = max(sim, 0.8)
            p = (0.6 * math.log10(c.stars + 1) / top_s + 0.15 * math.log10(c.forks + 1) / top_f
                 + 0.15 * c.registry_confirmed + 0.1 * sim)
            if c.fork:
                p *= 0.3
            if c.archived:
                p *= 0.5
            c.popularity = round(p, 3)
