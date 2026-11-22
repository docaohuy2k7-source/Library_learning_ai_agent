"""Code examples and project seeds taken from the library's own README, docs and example programs.

Collected while the checkout exists (`collect`), stored in the cache with the analysis, and linked to the
selected APIs after ranking (`link`). Nothing here is invented: every example and project idea carries the file
(and commit permalink) it came from.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Iterable, Optional

from ..docfiles.readers import read_document
from ..evidence.usage import strip_comments
from ..models import ApiRecord, CodeExample, ProjectIdea
from ..util import iter_files, safe_read_text, short_name

README_NAMES = ("README.md", "README.rst", "README.txt", "README", "readme.md", "Readme.md", "README.markdown")
DOC_DIRS = ("docs", "doc", "documentation", "guide", "guides", "user_guide", "tutorial", "tutorials", "book",
            "website/docs", "site/docs", "docs/source", "doc/source")
EXAMPLE_DIRS = ("examples", "example", "samples", "sample", "demo", "demos", "cookbook", "recipes", "tutorials",
                "showcase")
DOC_SUFFIXES = (".md", ".rst", ".txt", ".markdown", ".ipynb")
CODE_SUFFIXES = {"python": (".py",), "javascript": (".js", ".mjs", ".cjs", ".ts", ".mts"),
                 "java": (".java",), "cpp": (".cpp", ".cc", ".cxx", ".c")}
SKIP_DOC_PARTS = {"changelog", "changes", "history", "news", "release", "releases", "whatsnew", "whats_new",
                  "release-notes", "release_notes", "migration", "contributing", "license", "authors",
                  "code_of_conduct",
                  "_build", "build", "api", "reference", "_static", "_templates", "locale", "i18n", "node_modules"}
_LOCALE = re.compile(r"(?i)(?:zh|ja|ko|ru|es|fr|de|pt|it|he|fa|tr|uk|pl|nl|vi|id|ar|th|hi|cs|sv|hu|ro|bg|el|da|fi|"
                     r"nb|ms|bn|ta|ka|sr|hr|sk|lt|lv|et|sl)(?:[-_](?:[a-z]{2}|hans|hant))?")   # not en: the original
MAX_DOC_FILES = 160
MAX_EXAMPLE_FILES = 80
MAX_EXAMPLES = 240
MAX_LINES = 80
IDEA_HEADING = re.compile(r"(?i)\b(examples?|tutorial|walkthrough|build(?:ing)? an?|project|recipes?|cookbook|"
                          r"use cases?|demos?|in practice|step by step|case study|sample app)\b")
LANG_WORDS = {"python": "python", "java": "java", "javascript": "javascript", "typescript": "javascript",
              "node": "javascript", "node.js": "javascript", "c++": "cpp", "cpp": "cpp"}
_SUFFIX = {"cpp": ".cpp", "java": ".java", "javascript": ".js", "python": ".py"}
_MAIN_RE = {"python": re.compile(r"(?m)^(import |from \w)"),
            "javascript": re.compile(r"\b(require\(|import\s.+from\s|import\s+['\"])"),
            "java": re.compile(r"\bstatic\s+void\s+main\s*\("),
            "cpp": re.compile(r"\bint\s+main\s*\(")}


def _lang(code_lang: str) -> str:
    return {"typescript": "javascript"}.get(code_lang, code_lang)


def _hash(code: str) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", code).strip().encode()).hexdigest()[:10]


def _pseudo(code: str, language: str) -> bool:
    """Prose in a code block ("At initialization:\n  call ImGui::CreateContext()"): C++/Java statements end
    with ; { } or , (or are comments / preprocessor lines); here almost none do."""
    if language not in ("cpp", "java"):
        return False
    lines = [l.strip() for l in code.splitlines() if l.strip()]
    if len(lines) < 3:
        return False
    codey = sum(1 for l in lines if l.endswith((";", "{", "}", ",")) or l.startswith(("#", "//", "/*", "*", "@"))
                or re.search(r";\s*//", l))
    return codey / len(lines) < 0.25


def _complete(code: str, language: str) -> bool:
    m = _MAIN_RE.get(language)
    return bool(m and m.search(code)) and code.count("\n") >= 1 and "..." not in code.replace(">>> ", "")


def _doc_files(root: Path) -> list[Path]:
    out: list[Path] = []
    seen: set[Path] = set()
    for name in README_NAMES:
        p = root / name
        if p.is_file() and not p.is_symlink():
            out.append(p)
            seen.add(p)
            break
    for d in DOC_DIRS:
        base = root / d
        if not base.is_dir() or base.is_symlink():
            continue
        for p in iter_files(base, DOC_SUFFIXES):
            parts = [x.lower() for x in p.relative_to(root).parts[:-1]]
            rel = set(parts) | {p.stem.lower()}
            if p in seen or rel & SKIP_DOC_PARTS or any(_LOCALE.fullmatch(x) for x in parts[1:]) or \
                    re.fullmatch(r"(?i)readme[-_.][a-z]{2}(?:[-_][a-z]{2,4})?", p.stem):
                continue                                  # translations repeat the same examples
            seen.add(p)
            out.append(p)
            if len(out) >= MAX_DOC_FILES:
                return out
    return out


_VENDORED = {"libs", "lib", "third_party", "thirdparty", "3rdparty", "vendor", "external", "extern", "deps"}


def _example_files(root: Path, language: str) -> list[Path]:
    out = []
    for d in EXAMPLE_DIRS:
        base = root / d
        if base.is_dir() and not base.is_symlink():
            for p in iter_files(base, CODE_SUFFIXES.get(language, ())):
                if _VENDORED.intersection(x.lower() for x in p.relative_to(base).parts[:-1]):
                    continue                     # imgui's examples/libs/usynergy: a bundled third-party library
                if p.stat().st_size <= 40_000:
                    out.append(p)
                if len(out) >= MAX_EXAMPLE_FILES:
                    return out
    return out


def _title_of_file(path: Path, text: str, language: str) -> str:
    """The example's own description: module docstring / leading comment, else its file name."""
    m = None
    if language == "python":
        m = re.match(r'\s*(?:#![^\n]*\n)?(?:#[^\n]*\n)*\s*(?:"""|\'\'\')\s*([^\n]+)', text)
    if m is None:
        m = re.match(r"\s*(?:#![^\n]*\n)?\s*(?://+|#|/\*+|\*)\s*([A-Za-z][^\n]{8,120})", text)
    if m:
        line = re.sub(r"(\"\"\"|\'\'\')\s*$", "", m.group(1).strip()).rstrip("*/ ").strip()
        if not re.match(r"(?i)(copyright|license|licensed|spdx|-\*-|eslint|@ts-|use strict|!/)", line):
            return line[:120]
    return path.stem.replace("_", " ").replace("-", " ")


def _add_doc(doc, r: str, kind: str, lang: str, examples: list, ideas: list, headings: list, seen: set) -> None:
    for s in doc.sections:
        if s.heading:
            headings.append({"heading": s.heading, "path": r, "line": s.line, "level": s.level})
            mine = [c for c in s.code if _lang(c.language) == lang]
            other_lang = re.search(r"(?i)(?<![\w+#])(python|java(?:script)?|typescript|node(?:\.js)?|c\+\+|cpp|"
                                   r"rust|go|golang|ruby|c#|kotlin|swift|php)(?![\w+#])", s.heading)
            named_other = other_lang and _lang(LANG_WORDS.get(other_lang.group(1).lower(), "")) != lang
            if IDEA_HEADING.search(s.heading) and not named_other and (mine or (not s.code and len(s.text) > 200)):
                first = next((p.strip() for p in s.text.split("\n\n") if p.strip()), "")
                ideas.append({"title": s.heading[:120], "description": re.sub(r"\s+", " ", first)[:400],
                              "source_path": r, "line": s.line, "code": "\n".join(c.code for c in mine)[:4000],
                          "language": lang})
        for c in s.code:
            if _lang(c.language) != lang or len(examples) >= MAX_EXAMPLES:
                continue
            code = c.code.strip("\n")
            if code.count("\n") + 1 > MAX_LINES or len(code) < 12 or _pseudo(code, lang):
                continue
            h = _hash(code)
            if h in seen:
                continue
            seen.add(h)
            examples.append({"id": f"ex-{h}", "language": lang, "code": code, "title": s.heading[:120],
                             "kind": kind, "source_path": r, "line": c.line or s.line,
                             "complete_program": _complete(code, lang) or c.doctest})


def collect_from_text(text: str, name: str, language: str, fmt: str = "markdown") -> dict:
    """The same material from a README given as text (an installed package's long description)."""
    from ..docfiles.readers import Document, _markdown, _plain, _rst
    sections = {"markdown": _markdown, "rst": _rst}.get(fmt, _plain)(text or "")
    examples: list[dict] = []
    ideas: list[dict] = []
    headings: list[dict] = []
    _add_doc(Document(name, fmt, "", sections), name, "readme", _lang(language), examples, ideas, headings, set())
    return {"examples": examples, "project_ideas": ideas[:40], "doc_headings": headings[:600]}


def merge(*parts: dict) -> dict:
    out: dict = {"examples": [], "project_ideas": [], "doc_headings": []}
    seen_ex, seen_idea = set(), set()
    for p in parts:
        for e in p.get("examples", []):
            if e["id"] not in seen_ex:
                seen_ex.add(e["id"])
                out["examples"].append(e)
        for i in p.get("project_ideas", []):
            if i["title"].lower() not in seen_idea:
                seen_idea.add(i["title"].lower())
                out["project_ideas"].append(i)
        out["doc_headings"] += p.get("doc_headings", [])
    out["examples"] = out["examples"][:MAX_EXAMPLES]
    out["project_ideas"] = out["project_ideas"][:40]
    out["doc_headings"] = out["doc_headings"][:600]
    return out


def collect(root: Path, language: str, rel_to: Optional[Path] = None) -> dict:
    """Raw material from a source tree: {"examples": [...], "project_ideas": [...], "doc_headings": [...]}
    (plain dicts, cache-friendly). `rel_to`: the repository root that source paths are relative to."""
    root = Path(root)
    rel_to = Path(rel_to or root)
    lang = _lang(language)
    examples: list[dict] = []
    ideas: list[dict] = []
    headings: list[dict] = []
    seen: set[str] = set()

    def rel(p: Path) -> str:
        try:
            return p.resolve().relative_to(rel_to.resolve()).as_posix()
        except ValueError:
            return p.name

    for path in _doc_files(root):
        doc = read_document(str(path))
        kind = "readme" if path.name.lower().startswith("readme") else "docs"
        _add_doc(doc, rel(path), kind, lang, examples, ideas, headings, seen)
    for path in _example_files(root, lang):
        text = safe_read_text(path, root, limit=40_000)
        if not text.strip():
            continue
        r = rel(path)
        title = _title_of_file(path, text, lang)
        # the whole file: imgui's Vulkan examples reach the library only after 20 KB of setup code
        ideas.append({"title": title, "description": f"Example program {r} in the library's repository.",
                      "source_path": r, "line": 1, "code": text, "language": lang})
        lines = text.count("\n") + 1
        if lines <= MAX_LINES * 2 and len(examples) < MAX_EXAMPLES:
            h = _hash(text)
            if h not in seen:
                seen.add(h)
                examples.append({"id": f"ex-{h}", "language": lang, "code": text.strip("\n"), "title": title,
                                 "kind": "example_file", "source_path": r, "line": 1,
                                 "complete_program": _complete(text, lang)})
    dedup: dict[str, dict] = {}
    for i in ideas:
        dedup.setdefault(i["title"].lower(), i)
    return {"examples": examples, "project_ideas": list(dedup.values())[:40], "doc_headings": headings[:600]}


# ---------------------------------------------------------------------------------------------- linking
class ApiMatcher:
    """Finds which of the given APIs a piece of code (or text) uses.
    Members (`.groupby(`, `.on(`, `->send(`) need a call/attribute on something; classes and functions need
    their own name as a word. A receiver whose class is evident (`r = requests.get(...)` returns Response,
    `s = Session()`) only matches that class's members. Short, common names (get, set, run, ...) need their
    class name nearby."""
    COMMON = frozenset("get set run call add put pop len size name type value data key keys items list map open close "
                       "read write next send init new start stop update apply copy clear append remove find test "
                       "join split format parse load dump show print log info sort filter reduce headers text "
                       "json content body status".split())

    def __init__(self, records: Iterable[ApiRecord], universe: Optional[Iterable[ApiRecord]] = None):
        self.members: dict[str, list[ApiRecord]] = {}
        self.tops: dict[str, list[ApiRecord]] = {}
        for r in records:
            if r.kind == "constructor":
                continue
            target = self.members if r.parent else self.tops
            target.setdefault(short_name(r.name), []).append(r)
        universe = list(universe) if universe is not None else []
        self.classes = {short_name(r.name) for r in universe if r.kind in ("class", "enum", "struct", "interface")}
        self.returns: dict[str, str] = {}          # callable short name -> class it returns (when unambiguous)
        for r in universe:
            if r.kind in ("function", "method") and r.return_type:
                cls = next((c for c in re.findall(r"[A-Za-z_]\w*", r.return_type) if c in self.classes), "")
                name = short_name(r.name)
                if cls and self.returns.get(name, cls) == cls:
                    self.returns[name] = cls
                elif cls:
                    self.returns[name] = ""            # different classes for the same name: unknown
        names = sorted(set(self.members) | set(self.tops), key=len, reverse=True)
        self._re = re.compile(r"(?:(\.|->|::)|(?<![\w$.:>]))(" + "|".join(re.escape(n) for n in names[:4000]) +
                              r")(?![\w$])") if names else None

    def _types(self, code: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for m in re.finditer(r"\b(\w+)\s*=\s*(?:new\s+|await\s+)?([A-Za-z_$][\w$.]*?)\s*\(", code):
            last = re.split(r"[.:]+", m.group(2))[-1]
            cls = last if last in self.classes else self.returns.get(last, "")
            if cls:
                out[m.group(1)] = cls
        return out

    def find(self, code: str, language: str = "") -> list[ApiRecord]:
        if self._re is None:
            return []
        code = strip_comments(code, _SUFFIX.get(language, ".md"))   # `//ImGui::PushFont()` is not a use
        found: dict[int, ApiRecord] = {}
        words = set(re.findall(r"[A-Za-z_$][\w$]*", code))
        types = self._types(code)
        for m in self._re.finditer(code):
            accessor, name = m.group(1), m.group(2)
            if accessor and name in self.members:
                cands = self.members[name]
                recv = re.search(r"(\w+)\s*(?:\(\))?$", code[:m.start()])
                known = types.get(recv.group(1)) if recv else None
                if known:
                    pick = [r for r in cands if short_name(r.parent) == known]
                else:
                    owned = [r for r in cands if short_name(r.parent) in words]
                    pick = owned or (cands if (name not in self.COMMON and len(cands) <= 3) else [])
                for r in pick[:2]:
                    found[id(r)] = r
            elif name in self.tops and not accessor or (accessor and name in self.tops and
                                                         re.search(r"\w$", code[:m.start()])):
                cands = self.tops[name]
                if name in self.COMMON and not accessor and len(cands) > 1:
                    continue
                for r in cands[:1]:
                    found[id(r)] = r
        return list(found.values())


def link(raw: list[dict], records: list[ApiRecord], selected_ids: set[str], repo_url: str = "",
         commit: str = "", permalink=None, limit: int = 60) -> list[CodeExample]:
    """CodeExamples that use at least one selected API, most useful first (more selected APIs, complete
    programs, README before deep docs), with `apis` filled in."""
    matcher = ApiMatcher((r for r in records if r.api_id in selected_ids), records)
    out: list[tuple[tuple, CodeExample]] = []
    for e in raw:
        used = matcher.find(e["code"], e.get("language", ""))
        if not used:
            continue
        ex = CodeExample(id=e["id"], language=e["language"], code=e["code"], title=e.get("title", ""),
                         kind=e.get("kind", "docs"), source_path=e.get("source_path", ""), line=e.get("line", 0),
                         apis=sorted({r.api_id for r in used}), complete_program=bool(e.get("complete_program")))
        if permalink and repo_url and commit and ex.source_path:
            ex.source_url = permalink(repo_url, commit, ex.source_path, ex.line or None)
        rank = {"readme": 0, "example_file": 1, "docs": 2, "docstring": 3, "supplied_doc": 0}.get(ex.kind, 2)
        out.append(((-len(ex.apis), not ex.complete_program, rank, ex.code.count("\n")), ex))
    out.sort(key=lambda p: p[0])
    return [ex for _, ex in out[:limit]]


def _stem(title: str) -> str:
    """The part of an idea title before what it is specialised for: "standalone example application for
    GLFW + Vulkan" -> "standalone example application". Empty when the title has no such tail."""
    t = re.sub(r"^[^:]{0,40}:\s*", "", title.lower().strip())          # "Dear ImGui: ..." prefix
    m = re.match(r"(.{8,}?)\s+(?:for|with|using|on|via)\s+\S", t)
    return re.sub(r"\W+", " ", m.group(1)).strip() if m else ""


def project_ideas(raw: list[dict], records: list[ApiRecord], selected_ids: set[str],
                  repo_url: str = "", commit: str = "", permalink=None, limit: int = 15) -> list[ProjectIdea]:
    """Project seeds the library itself demonstrates (its example programs and tutorial sections), with the
    selected APIs each one exercises. Ideas that use none of the selected APIs come last."""
    matcher = ApiMatcher((r for r in records if r.api_id in selected_ids), records)
    everything = ApiMatcher(records, records)     # which of the library's APIs a program uses, selected or not
    scored = []
    for i in raw:
        used = matcher.find(i.get("code", ""), i.get("language", "")) + matcher.find(i.get("description", ""))
        idea = ProjectIdea(i["title"], i.get("description", ""), sorted({r.api_id for r in used}),
                           i.get("source_path", ""))
        if permalink and repo_url and commit and idea.source_path:
            idea.source_url = permalink(repo_url, commit, idea.source_path, i.get("line") or None)
        words = {r.api_id for r in everything.find(i.get("code", ""), i.get("language", ""))}
        scored.append((-len(idea.apis), idea, (words, _stem(idea.title))))
    scored.sort(key=lambda p: p[0])
    kept: list[ProjectIdea] = []
    kept_words: list[tuple] = []
    variants: dict[int, list[str]] = {}
    for _, idea, (words, stem) in scored:         # the same program for 15 platforms is one idea, not 15
        def same(other) -> bool:
            o_words, o_stem = other
            if len(words) < 5 or len(o_words) < 5:
                return False
            share = len(words & o_words) / len(words)        # o_words: everything the group's programs use
            return share >= 0.8 or (share >= 0.5 and bool(stem) and stem == o_stem)
        twin = next((k for k, other in enumerate(kept_words) if same(other)), None)
        if twin is None:
            kept.append(idea)
            kept_words.append((set(words), stem))
        else:
            kept_words[twin][0].update(words)
            variants.setdefault(twin, []).append(idea.source_path or idea.title)
    for k, more in variants.items():
        kept[k].description += f" The same program also exists in {len(more)} other variant(s): " + \
            ", ".join(more[:6]) + (" ..." if len(more) > 6 else "") + "."
    return kept[:limit]
