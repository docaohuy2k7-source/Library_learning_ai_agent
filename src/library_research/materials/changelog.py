"""Version notes from the library's changelog: what changed around the version being studied.

Lecture writers need two things from a changelog: what is new in (or just before) the studied version, so the
lecture can say "since 2.0 you can ...", and what changes right after it, so the lecture does not teach
something that the next release deprecates or removes without warning about it.

Supported layouts: CHANGELOG/CHANGES/HISTORY/NEWS/RELEASE_NOTES (.md/.rst/.txt or none) at the root or in docs/,
"Keep a Changelog" (## [1.2.0] + ### Added/Changed/...), Sphinx whatsnew/ and release-notes/ folders
(one file per version), and GitHub-style "v1.2.0" headings.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from ..models import ApiRecord, VersionNote
from ..util import safe_read_text, short_name

NAMES = ("CHANGELOG", "CHANGES", "HISTORY", "NEWS", "RELEASES", "RELEASE_NOTES", "RELEASE-NOTES", "ChangeLog",
         "Changelog", "changelog", "changes", "history", "news")
SUFFIXES = ("", ".md", ".rst", ".txt", ".markdown")
FOLDERS = ("docs/whatsnew", "doc/whatsnew", "docs/source/whatsnew", "doc/source/whatsnew", "docs/release-notes",
           "docs/release_notes", "docs/releases", "doc/release", "docs/changelog", "changelog.d", "docs/changes",
           "doc/source/release", "docs/source/release")
MAX_FILE = 3_000_000
MAX_NOTES = 80
MAX_UNLINKED = 12      # notes that name no selected API: a few for context, the rest is noise for a learner
_VER = r"v?(\d+\.\d+(?:\.\d+)?(?:[-.]?(?:a|b|rc|alpha|beta|dev|post)\d*)?)"
_HEAD_VER = re.compile(r"^(?:#{1,4}\s*|\*\*)?\s*\[?(?:version\s+|release\s+|v\.?\s*)?" + _VER +
                       r"\]?(?:\s|$|[(:,\-–—]|\*\*)",
                       re.I)
_RST_UNDER = re.compile(r"^([=\-~^\"'`#*+])\1{2,}\s*$")
_KIND_HEAD = {"bugfixes and improvements": "", "other changes": "", "added": "added", "new": "added",
              "features": "added", "feature": "added", "enhancements": "added",
              "new features": "added", "changed": "changed", "changes": "changed", "breaking changes": "changed",
              "backwards incompatible changes": "changed", "api changes": "changed", "deprecated": "deprecated",
              "deprecations": "deprecated", "removed": "removed", "removals": "removed", "fixed": "fixed",
              "bug fixes": "fixed", "bugfixes": "fixed", "fixes": "fixed", "security": "fixed"}
_KIND_WORDS = [("deprecated", re.compile(r"(?i)\bdeprecat")),
               ("removed", re.compile(r"(?i)\b(remov(e|ed|al)|drop(ped)? support|no longer (support|available))")),
               ("changed", re.compile(r"(?i)\b(breaking|renam(e|ed)|chang(e|ed|es)\b|tweak(ed|s)?|refresh(ed)?|"
                                      r"now (returns|raises|requires|defaults)|"
                                      r"default .* is now)")),
               ("added", re.compile(r"(?i)\b(add(ed|s)?|new|introduc(e|ed)|support for|now supports?|"
                                    r"implement(ed)?)\b")),
               ("fixed", re.compile(r"(?i)\b(fix(ed|es)?|bug|regression|crash|correct(ed|ly)?)\b"))]
_ITEM = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+(.*)")
_NAMES = re.compile(r"``?([A-Za-z_$][\w$.:]*(?:\(\))?)``?|:(?:func|meth|class|attr|mod|obj):`~?([\w.]+)`")
# plain-text calls, "StyleColorsDark(): ..." / "Supported by: Checkbox(), SliderXXX()" / `ImGui::Checkbox("x", &b)`;
# only linked when the name is a selected API of 4+ characters
_CALLS = re.compile(r"(?<![\w$.:])((?:[A-Za-z_]\w*::)*[A-Za-z_]\w{3,})\(")


def vkey(v: str) -> tuple:
    nums = [int(x) for x in re.findall(r"\d+", v.split("-")[0])[:3]]
    pre = re.search(r"(?i)(a|b|rc|alpha|beta|dev)\d*$", v)
    return tuple(nums + [0] * (3 - len(nums))) + ((0,) if pre else (1,))


def find_files(root: Path) -> list[Path]:
    root = Path(root)
    out = []
    for base in (root, root / "docs", root / "doc"):
        for n in NAMES:
            for suf in SUFFIXES:
                p = base / (n + suf)
                if p.is_file() and not p.is_symlink() and p not in out:
                    out.append(p)
    for folder in FOLDERS:
        d = root / folder
        if d.is_dir() and not d.is_symlink():
            files = sorted((p for p in d.iterdir() if p.is_file() and not p.is_symlink() and
                            p.suffix in (".md", ".rst", ".txt")), key=lambda p: vkey(p.stem), reverse=True)
            out.extend(files[:40])
    return out


_VERB = [("fixed", r"fix(?:ed|es)?|corrected|resolved"), ("added", r"add(?:ed|s)?|new|introduc(?:e|ed|es)|"
          r"implement(?:ed|s)?|support(?:ed|s)?"),
         ("removed", r"remov(?:e|ed|es)|drop(?:ped|s)?|delet(?:e|ed)|commented\s+out"),
         ("deprecated", r"deprecat(?:e|ed|es)|obsolet(?:e|ed)|marked .{0,160}?obsolete"),
         ("changed", r"renam(?:e|ed|es)|chang(?:e|ed|es)|made|rework(?:ed)?|mov(?:e|ed)|replac(?:e|ed)|breaking|"
          r"modif(?:y|ied)|updat(?:e|ed)|improv(?:e|ed)|reduc(?:e|ed)|increas(?:e|ed)|optimi[sz]ed")]


def _kind(text: str, section_kind: str) -> str:
    """By the entry's leading verb ("Fixed ...", "Fonts: renamed X ..."), then its section, then keywords."""
    body = re.sub(r"^(?:[\w./+#,()\- ]{1,40}:\s+)+", "", text)       # "Fonts: ", "AddLine(): ", "A, B: "
    for k, rx in _VERB:
        if re.match(rf"(?i)(?:`[^`]*`\s*:?\s*)?(?:{rx})\b", body):
            return k
    if section_kind:
        return section_kind
    if re.match(r"(?i)\S+\s*(?:\(\))?\s*:\s*(?:add|fix|remov|renam|deprecat)", text):
        return _kind(text.split(":", 1)[1].strip(), "")
    # the earliest keyword wins: "StyleColorsDark(): minor refresh ...; Changed WindowBg ... removed opacity" is a
    # change that happens to mention a removal, not a removal
    hits = [(m.start(), k) for k, rx in _KIND_WORDS for m in [rx.search(text)] if m]
    return min(hits)[1] if hits else "other"


def parse(text: str, file_version: str = "") -> list[tuple[str, str, str]]:
    """[(version, kind, entry text)] in document order. `file_version`: for one-file-per-version folders.
    Indented sub-bullets stay with their entry; plain-text section labels ("Breaking changes:") are understood."""
    lines = text.splitlines()
    out: list[tuple[str, str, str]] = []
    version, section_kind = file_version, ""
    cur: list[str] = []
    cur_indent = -1
    group: Optional[tuple[int, str]] = None      # ("- Backends:" at indent n) -> sub-bullets are entries of their own

    def flush() -> None:
        nonlocal cur_indent
        if cur and version:
            entry = re.sub(r"\s+", " ", " ".join(cur)).strip()
            entry = re.sub(r"\[([^\]]+)\]\((?:https?://|#)[^)]*\)", r"\1", entry)     # [text](link) -> text
            entry = re.sub(r"\(\s*(?:#\d+|[0-9a-f]{7,40})(?:\s*,\s*(?:#\d+|[0-9a-f]{7,40}))*\s*\)", "", entry)
            entry = re.sub(r"\*\*([^*]+)\*\*", r"\1", entry).strip(" ,;")
            prose = re.sub(r"<?https?://\S+>?|\([^)]*\)|\[@[^\]]*\]", " ", entry)
            linky = "://" in entry and len(prose.split()) < 12      # a reading list / discussion link
            if len(entry) > 3 and not re.fullmatch(r"[^:]{1,40}:", entry):
                out.append((version, "other" if linky else _kind(entry, section_kind), entry[:800]))
        cur.clear()
        cur_indent = -1
    for i, line in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        is_head = line.lstrip().startswith("#") or bool(_RST_UNDER.match(nxt)) or \
            (line.startswith("**") and line.rstrip().endswith("**"))
        head_text = re.sub(r"^#+\s*|\*\*", "", line).strip()
        m = _HEAD_VER.match(head_text) if is_head or not line.startswith((" ", "\t", "-", "*")) else None
        if m and (is_head or re.match(r"^v?\d+\.\d+", line.strip())) and len(head_text) < 120:
            flush()
            version, section_kind = m.group(1), ""
            continue
        label = re.fullmatch(r"([A-Z][\w ,&/-]{2,40}):", line.strip())       # "Breaking changes:"
        if (is_head and head_text) or (label and not line.startswith((" ", "\t"))):
            flush()
            name = (label.group(1) if label and not is_head else head_text).lower().strip(":[] ")
            section_kind = _KIND_HEAD.get(name, "")
            continue
        if _RST_UNDER.match(line):
            continue
        im = _ITEM.match(line)
        if im:
            indent = len(line) - len(line.lstrip())
            head = " ".join(cur).strip()
            if cur and indent > cur_indent >= 0 and re.fullmatch(r"[^:]{1,40}:", head):
                group = (cur_indent, head.rstrip(":"))     # "- Backends:" introduces entries, it is not one
                cur.clear()
            if group is not None and indent > group[0]:
                if cur and indent > cur_indent >= 0:         # a detail of the entry above
                    cur.append(("; " if not cur[-1].rstrip().endswith((":", ";", ".")) else " ") + im.group(1))
                    continue
                flush()
                cur.append(f"{group[1]}: {im.group(1)}")
                cur_indent = indent
                continue
            group = None
            if cur and indent > cur_indent >= 0:             # a sub-bullet: part of the entry above
                cur.append(("; " if not cur[-1].rstrip().endswith((":", ";", ".")) else " ") + im.group(1))
                continue
            flush()
            cur.append(im.group(1))
            cur_indent = indent
        elif line.strip() and cur:
            cur.append(line.strip())
        elif not line.strip():
            flush()
    flush()
    return out


def collect(root: Path, rel_to: Optional[Path] = None) -> list[dict]:
    """Every entry of the changelog(s), cache-friendly: [{"version", "kind", "text", "source_path"}]."""
    rel_to = Path(rel_to or root)
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for p in find_files(Path(root)):
        text = safe_read_text(p, None, limit=MAX_FILE)
        if not text:
            continue
        fv = ""
        if p.parent.name not in ("", ".") and re.match(r"^v?\d+\.\d+", p.stem):
            fv = re.match(r"^v?(\d+\.\d+(?:\.\d+)?)", p.stem).group(1)
        try:
            rel = p.resolve().relative_to(rel_to.resolve()).as_posix()
        except ValueError:
            rel = p.name
        for version, kind, entry in parse(text, fv):
            key = (version, entry[:120])
            if key in seen:
                continue
            seen.add(key)
            entries.append({"version": version, "kind": kind, "text": entry, "source_path": rel})
        if len(entries) > 6000:
            break
    return entries


def around(entries: list[dict], version: str, records: list[ApiRecord], selected_ids: set[str],
           before: int = 2, after: int = 1) -> list[VersionNote]:
    """Notes for the studied version, the `before` releases preceding it and the `after` releases following
    it (newest first within each), entries naming a selected API first. Without a version: the latest releases."""
    versions = sorted({e["version"] for e in entries}, key=vkey, reverse=True)
    if not versions:
        return []
    if version:
        k = vkey(version)
        older = [v for v in versions if vkey(v) <= k]
        newer = [v for v in reversed(versions) if vkey(v) > k]
        window = set(older[: before + 1]) | set(newer[:after])
    else:
        window = set(versions[: before + 1])
    by_name: dict[str, str] = {}
    for r in records:
        if r.api_id in selected_ids:
            by_name.setdefault(r.qualified_name, r.api_id)
            by_name.setdefault(r.name, r.api_id)
            by_name.setdefault(short_name(r.name), r.api_id)
    notes = []
    for e in entries:
        if e["version"] not in window:
            continue
        names = {a or b for a, b in _NAMES.findall(e["text"])}
        names = {n.rstrip("()").lstrip("~") for n in names}
        names |= {n.split("::")[-1] for n in _CALLS.findall(e["text"])}
        apis = sorted({by_name[n] for n in names if n in by_name} |
                      {by_name[n.split(".")[-1]] for n in names if "." in n and n.split(".")[-1] in by_name
                       and len(n.split(".")[-1]) > 3})
        rel = "studied" if version and versions_equal_loose(e["version"], version) else \
            "newer" if version and vkey(e["version"]) > vkey(version) else "older"
        note = VersionNote(e["version"], e["kind"], e["text"], apis, e.get("source_path", ""), rel)
        order = {"removed": 0, "deprecated": 1, "changed": 2, "added": 3, "fixed": 5, "other": 6}.get(e["kind"], 6)
        notes.append(((not apis, {"studied": 0, "newer": 1, "older": 2}[rel], order), rel, note))
    notes.sort(key=lambda p: p[0])
    linked = [n for _, _, n in notes if n.apis]
    unlinked = [n for _, _, n in notes if not n.apis][:MAX_UNLINKED]   # context, not 60 backend entries
    return (linked + unlinked)[:MAX_NOTES]


def versions_equal_loose(a: str, b: str) -> bool:
    ka, kb = vkey(a)[:3], vkey(b)[:3]
    return ka == kb
