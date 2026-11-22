"""Which comment describes which declaration (C/C++, Java, JavaScript sources parsed with tree-sitter).

C++ has no rule for where a description goes, and projects differ:
    /** Doxygen block. */  void a();     // above (Doxygen, Google/LLVM style, fmt)
    void b();   // formatted text            // at the end of the line (imgui, many engine headers)
    int c;      ///< Doxygen member doc       // after, Doxygen style
    // Widgets: Main                           // a section heading over a group of declarations
    // - Most widgets return true ...
    bool Button(...);  // button

So every possible comment of every declaration is collected and scored on structure, never on meaning:

  candidate                            base   adjustments
  same line, after the declaration     0.90   -0.10 if it names another API of the file
  directly above (no blank line)       0.80   +0.10 Doxygen marker; -0.25 looks like a heading;
                                              -0.35 heads a run of declarations (a section);
                                              -0.30 more if this file documents at the end of lines;
                                              -0.50 if it names another API and not this one;
                                              -0.20 if the API also has a same-line comment and the file
                                              documents at line ends at least as often as above
  above, one blank line between        0.55 for a Doxygen block, else 0.30 (same adjustments)
  every candidate                             +0.10 if it names this API; +0.10 x the share of the
                                              file's declarations documented the same way (house style)

A comment is given to one declaration only (best pairs first), and nothing below MIN_SCORE is used: a missing
description is safe, a wrong one ends up in a lecture. A comment that heads a run of declarations becomes their
`group` (a natural topic: "Windows", "Widgets: Main"); its text is kept in `group_doc` for the declarations it
names (imgui's "Begin() = push window to the stack ..." for Begin and End).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

COMMENT_TYPES = ("comment", "line_comment", "block_comment")
MIN_SCORE = 0.5
DOC_MARK = ("/**", "///", "//!", "/*!")
_HEADING = re.compile(r"^[A-Z][\w,&/()+\- ]{0,48}:?(?:\s+[\w&/()+-]+){0,3}$")
_ANNOTATION = re.compile(rb"^(?:@[\w.]+(?:\([^)]*\))?\s*)+$|^\[\[[^\]]*\]\]$")
_CALLED = re.compile(r"\b([A-Za-z_]\w*)\s*\(")


@dataclass
class Comment:
    start_row: int
    end_row: int
    start_byte: int
    raw: str
    trailing: bool                  # code before it on its first line


@dataclass
class Block:
    """Consecutive own-line comments (no blank line between)."""
    comments: list[Comment]

    @property
    def start_row(self) -> int:
        return self.comments[0].start_row

    @property
    def end_row(self) -> int:
        return self.comments[-1].end_row

    @property
    def raw(self) -> str:
        return "\n".join(c.raw for c in self.comments)

    @property
    def doc_style(self) -> bool:
        return self.comments[0].raw.lstrip().startswith(DOC_MARK)


@dataclass
class Pending:
    """A declaration waiting for its comment."""
    record: Any                     # ApiRecord
    start_row: int
    end_row: int
    start_byte: int
    trailing_rows: tuple[int, ...]
    header: str = ""
    assigned: Optional[str] = None  # raw text of the chosen comment
    how: str = ""                   # trailing | leading | leading_gap
    score: float = 0.0


@dataclass
class Choice:
    score: float
    decl: int
    key: tuple
    raw: str
    how: str


def clean(raw: str) -> str:
    """Comment markers removed, lines kept."""
    text = re.sub(r"(?m)^\s*(/\*+!?<?|\*+/|\*(?!/)|///?[!<]?|//+!?<?)\s?|\*+/\s*$", "", raw)
    return "\n".join(l.rstrip() for l in text.splitlines()).strip()


_TOOLING = re.compile(r"(?i)^(clang-format|nolint|noqa|eslint|prettier|istanbul|jshint|pragma|todo\b|fixme\b|"
                      r"xxx\b|hack\b|spdx-|copyright|-\*-|vim?:|end of |namespace\b|}?\s*//\s*namespace|"
                      r"#(?:if|endif|else|define))")


_DITTO = re.compile(r'^(?:"|\'\'|〃|-"-|ditto|same|idem|same as above)\.?$', re.I)


def first_line(raw: str) -> str:
    lines = [ln for ln in (re.sub(r"^[@\\]brief\s*", "", x.strip()) for x in clean(raw).splitlines())
             if ln and not ln.startswith(("@", "\\")) and not re.fullmatch(r"[-=*/#~ ]+", ln)]
    if not lines or _TOOLING.match(lines[0]):
        return ""                                     # tool directives and notes are not docs
    return re.sub(r'\s+"$', "", lines[0])[:240]       # imgui: `// modify a style ImVec2 variable. "` (ditto)


def purpose_line(raw: str) -> str:
    """The line that describes the declaration: first_line, except that a section heading followed by a
    bullet ("Widgets: Value() Helpers." / "- Those are merely shortcut to calling Text() ...") gives the bullet."""
    first = first_line(raw)
    lines = [x.strip() for x in clean(raw).splitlines() if x.strip()]
    if first and len(lines) > 1 and lines[0].startswith(first[:20]) and _HEADING.match(first.rstrip(".")) and \
            re.match(r"[-*]\s+\w", lines[1]):
        return first_line(re.sub(r"^[-*]\s+", "", lines[1]))
    return first


def collect(root: Any, source: bytes) -> list[Comment]:
    out: list[Comment] = []
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type in COMMENT_TYPES:
            line_start = source.rfind(b"\n", 0, n.start_byte) + 1
            before = source[line_start:n.start_byte].strip()
            if _ANNOTATION.match(before):                # `@CanIgnoreReturnValue // ...` explains the annotation
                continue
            out.append(Comment(n.start_point[0], n.end_point[0], n.start_byte,     # original bytes: the parse
                               source[n.start_byte:n.end_byte].decode("utf-8", "replace"),   # input may have
                               bool(before)))                                                # macros blanked
            continue
        stack.extend(n.children)
    out.sort(key=lambda c: c.start_byte)
    return out


def blocks(comments: list[Comment]) -> list[Block]:
    out: list[Block] = []
    for c in comments:
        if c.trailing:
            continue
        if out and c.start_row == out[-1].end_row + 1:
            out[-1].comments.append(c)
        else:
            out.append(Block([c]))
    return out


_MACRO_LINE = re.compile(rb"^\s*(?:[A-Z][A-Z0-9_]*(?:\([^)]*\))?\s*)+$|^\s*\[\[[^\]]*\]\]\s*$")


def _blank(lines: list[bytes], row: int) -> bool:
    """Nothing but whitespace, an export/attribute macro (FMT_EXPORT, IMGUI_API) or a [[attribute]]."""
    return 0 <= row < len(lines) and (not lines[row].strip() or bool(_MACRO_LINE.match(lines[row])))


def _names(text: str) -> set[str]:
    return set(_CALLED.findall(text)) | set(re.findall(r"`([A-Za-z_]\w*)", text))


def assign(root: Any, source: bytes, pending: list[Pending]) -> None:
    """Choose a comment for each pending declaration (in place) and set `group` / `group_doc`."""
    if not pending:
        return
    comments = collect(root, source)
    if not comments:
        return
    lines = source.split(b"\n")
    blks = blocks(comments)
    block_by_end = {}
    for b in blks:
        block_by_end.setdefault(b.end_row, b)
    file_names = {short(p.record.name) for p in pending}
    own: dict[int, set[str]] = {}               # names a comment may mention and still be about this API
    members: dict[str, set[str]] = {}
    for p in pending:
        if p.record.parent:
            members.setdefault(p.record.parent, set()).add(short(p.record.name))
    for i, p in enumerate(pending):
        own[i] = {short(p.record.name)} | members.get(p.record.name, set()) | \
            ({short(p.record.parent)} if p.record.parent else set())
    order = sorted(range(len(pending)), key=lambda i: pending[i].start_row)

    # trailing candidates: a comment that starts after the declaration on one of its rows
    trailing: dict[int, list[Comment]] = {}
    by_row: dict[int, list[Comment]] = {}
    for c in comments:
        if c.trailing:
            by_row.setdefault(c.start_row, []).append(c)
    for i, p in enumerate(pending):
        cands = [c for r in p.trailing_rows for c in by_row.get(r, []) if c.start_byte > p.start_byte]
        if cands:
            trailing[i] = cands

    # leading candidates and sections
    leading: dict[int, tuple[Block, int]] = {}
    for i, p in enumerate(pending):
        gap = 0                                  # lines between the block and the declaration
        while gap <= 2 and (p.start_row - 1 - gap) not in block_by_end and _blank(lines, p.start_row - 1 - gap):
            gap += 1
        b = block_by_end.get(p.start_row - 1 - gap)
        if b is None or gap > 2:
            continue
        empty = sum(1 for k in range(gap) if not lines[p.start_row - 1 - k].strip())
        if empty == 0:
            leading[i] = (b, 0)                  # adjacent, or only macros / attributes between
        elif empty == 1 and gap <= 2:
            leading[i] = (b, 1)
    run_of: dict[int, list[int]] = {}             # declaration heading a block -> the run it starts
    for pos, i in enumerate(order):
        if i not in leading or leading[i][1] != 0:
            continue
        run = [i]
        head_name = short(pending[i].record.name)
        for j in order[pos + 1:]:
            prev = pending[run[-1]]
            if pending[j].start_row <= prev.end_row:          # same line / nested: part of the run
                continue
            if pending[j].start_row - prev.end_row > 1 or j in leading:
                break
            run.append(j)
        if all(short(pending[j].record.name) == head_name for j in run):
            run = [i]                                         # overloads share one comment: not a section
        run_of[i] = run

    t_share = len(trailing) / len(pending)
    l_share = sum(1 for i in leading if len(run_of.get(i, [i])) == 1) / len(pending)

    choices: list[Choice] = []
    for i, p in enumerate(pending):
        me = short(p.record.name)
        for c in trailing.get(i, []):
            if not first_line(c.raw):
                continue
            text = clean(c.raw)
            s = 0.90 + 0.10 * t_share
            named = _names(text)
            if me in named or re.search(rf"\b{re.escape(me)}\b", text):
                s += 0.10
            elif named & (file_names - own[i]):
                s -= 0.10
            choices.append(Choice(s, i, ("c", c.start_byte), c.raw, "trailing"))
        if i in leading and first_line(leading[i][0].raw):
            b, gap = leading[i]
            text = clean(b.raw)
            first = first_line(b.raw)
            s = (0.80 if gap == 0 else (0.55 if b.doc_style else 0.30)) + 0.10 * l_share
            if b.doc_style:
                s += 0.10
            if first and not b.doc_style and _HEADING.match(first) and not first.endswith(".") \
                    and len(first.split()) <= 5:
                s -= 0.25                                # "Windows", "Widgets: Main": a heading, not a sentence
            if i in trailing and t_share >= l_share:   # this file documents at line ends: the block above is
                s -= 0.20                                # an introduction to what follows, not this API's doc
            if len(run_of.get(i, [i])) >= 2:
                s -= 0.35
                if t_share >= 0.5:
                    s -= 0.30
            named = _names(text)
            mine = me in named or bool(re.search(rf"\b{re.escape(me)}\b", text)) or bool(named & (own[i] - {me}))
            starts = re.match(r"\s*`?([A-Za-z_]\w*)\s*(?:\(|`|=)", first)   # "Begin() = push window ..."
            if mine:
                s += 0.10
            elif starts and starts.group(1) in file_names - own[i]:
                s -= 0.50                        # it is about another declaration
            elif named & (file_names - own[i]):
                s -= 0.10
            choices.append(Choice(s, i, ("b", b.start_row), b.raw, "leading" if gap == 0 else "leading_gap"))

    used: set = set()
    for ch in sorted(choices, key=lambda c: (-c.score, c.decl)):
        p = pending[ch.decl]
        if ch.score < MIN_SCORE or p.assigned is not None or ch.key in used:
            continue
        p.assigned, p.how, p.score = ch.raw, ch.how, round(min(ch.score, 1.0), 2)
        used.add(ch.key)

    # a ditto comment (`// "`) repeats the previous declaration's description
    by_row = sorted(range(len(pending)), key=lambda k: pending[k].start_row)
    for a, b in zip(by_row, by_row[1:]):
        prev, cur = pending[a], pending[b]
        if cur.assigned is not None and _DITTO.match(clean(cur.assigned).strip()):
            if prev.assigned is not None and not _DITTO.match(clean(prev.assigned).strip()):
                cur.assigned, cur.how, cur.score = prev.assigned, "ditto", round(prev.score * 0.9, 2)
            else:
                cur.assigned, cur.how, cur.score = None, "", 0.0

    # a type documented only where it is forward-declared: `struct ImGuiIO;  // Main configuration and I/O ...`
    text = source.decode("utf-8", "replace")
    for p in pending:
        if p.assigned is None and p.record.kind in ("class", "enum"):
            m = re.search(rf"(?m)^[ \t]*(?:struct|class|union|enum(?:\s+class)?)\s+{re.escape(short(p.record.name))}"
                          rf"\s*;[ \t]*(//[^\n]*)$", text)
            if m:
                p.assigned, p.how, p.score = m.group(1), "forward_declaration", 0.7

    # overloads written one after another under one comment share it:
    #   // Converts `value` to a string.
    #   std::string to_string(int value);
    #   std::string to_string(long value);
    for a, b in zip(by_row, by_row[1:]):
        first, nxt = pending[a], pending[b]
        if (first.assigned is not None and first.how in ("leading", "leading_gap", "overload")
                and nxt.assigned is None and not trailing.get(b)
                and short(nxt.record.name) == short(first.record.name)
                and nxt.record.parent == first.record.parent and nxt.start_row - first.end_row == 1):
            score = first.score if first.how == "overload" else round(first.score * 0.9, 2)   # no decay
            nxt.assigned, nxt.how, nxt.score = first.assigned, "overload", score               # along a chain

    # sections: a block over a run of declarations names their group
    for head, run in run_of.items():
        b, _ = leading[head]
        if ("b", b.start_row) in used and len(run) < 2 and purpose_line(b.raw) == first_line(b.raw):
            continue                                  # a plain description, not a "Heading" + "- bullets" block
        title = re.split(r"\s+\(|\.\s", first_line(b.raw))[0].rstrip(":.").strip()   # "Widgets: Color Editor/Picker"
        if not title or len(title) > 60:
            continue
        body = clean(b.raw)[:1500]
        for j in run:
            rec = pending[j].record
            if not getattr(rec, "group", ""):
                rec.group = title
            if body.rstrip(":. ") != title and re.search(rf"\b{re.escape(short(rec.name))}\b", body) and \
                    pending[j].assigned != b.raw:                 # more than the bare heading "Widgets: Text"
                rec.group_doc = body
    for a, b in zip(by_row, by_row[1:]):              # an overload that shares a comment shares its section
        if pending[b].how == "overload" and not pending[b].record.group:
            pending[b].record.group = pending[a].record.group


def short(name: str) -> str:
    return re.split(r"::|\.", name)[-1]

