"""Turn the selected APIs into lecture material: structured facts per API, topics in teaching order, examples,
version notes and project seeds. Runs after ranking, on every call (cache hit or not); it only reads what the
analysis stored, so it never needs the (already deleted) checkout.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, OrderedDict
from typing import Callable, Optional

from ..extractors.doccomments import parse_doc
from ..models import ApiRecord, CodeExample, Topic
from ..ranking.ranker import STAGES
from ..util import short_name
from . import changelog, codeblocks

STAGE_ORDER = {s: i for i, s in enumerate(STAGES)}
MAX_DOCSTRING_EXAMPLES = 2


def facts(records: list[ApiRecord]) -> None:
    """Fill `facts` (parameters with types/defaults/descriptions, returns, raises, examples, notes, since,
    deprecation) from each record's own doc comment and signature."""
    for r in records:
        if r.facts:
            continue
        try:
            r.facts = parse_doc(r.doc or "", r.parameters, r.return_type)
        except Exception:  # noqa: BLE001 - a malformed docstring must never break research
            r.facts = {}
        for p in r.facts.get("params", []):           # a parameter's note taken off the purpose (SliderFloat)
            note = getattr(r, "param_notes", {}).get(p.get("name"))
            if note and not p.get("description"):
                p["description"] = note
        if r.purpose and not r.facts.get("summary"):
            r.facts["summary"] = r.purpose
        elif not r.purpose and r.facts.get("summary") and getattr(r, "param_notes", None):
            r.facts["summary"] = ""
        if getattr(r, "group_doc", "") and not r.facts.get("context"):
            r.facts["context"] = r.group_doc      # the section text that explains it (imgui: Begin()/End() rules)
        if r.deprecated and not r.facts.get("deprecated_note"):
            r.facts["deprecated_note"] = "marked deprecated in the source"


def refine_purposes(records: list[ApiRecord]) -> None:
    """Fix two systematic description errors before facts are built (in place):

    * a trailing comment that explains one *parameter* is not the function's purpose: imgui SliderFloat's
      "adjust format to decorate the value..." is about `format`. When a parameter name is in the comment's first
      three words and not part of the API's own name (AddRanges' "Add ranges" stays), it moves to that parameter;
    * an API without a comment of its own takes the definition its section gives it, but only a definition:
      "- Begin() = push window to the stack ..." or a bullet whose subject is the API ("TreeNode functions return
      true when ..."). A section note that merely mentions it (CreateContext's font-atlas note) is not one.
    """
    for r in records:
        if r.purpose and r.kind in ("function", "method"):
            own = short_name(r.name).lower()
            first = " ".join(re.findall(r"\w+", r.purpose)[:3]).lower()
            names = [p.split("=")[0].strip().replace("*", " ").replace("&", " ").split()[-1]
                     for p in r.parameters if p.strip() and p.strip() != "..."]
            hit = [n for n in names if len(n) >= 3 and re.search(rf"\b{re.escape(n.lower())}\b", first)
                   and n.lower() not in own]
            if hit:
                r.param_notes = {hit[0]: r.purpose}
                r.purpose, r.purpose_origin = "", ""
        if r.purpose or not getattr(r, "group_doc", ""):
            continue
        name = re.escape(short_name(r.name))
        m = re.search(rf"\b{name}\(\)\s*=\s*([^.\n]+(?:\.|$))", r.group_doc) or \
            re.search(rf"^\s*-\s*({name}(?:\(\))?\s+(?:functions?\s+)?returns?\b[^\n]*)", r.group_doc, re.M)
        if m:
            text = m.group(1).strip()
            r.purpose, r.purpose_origin = text[:1].upper() + text[1:], "section_comment"


def _topic_id(title: str, used: set[str]) -> str:
    base = "t-" + (re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "topic")
    tid, n = base, 2
    while tid in used:
        tid, n = f"{base}-{n}", n + 1
    used.add(tid)
    return tid


def topics(selected: list[ApiRecord], headings: list[dict], library: str = "") -> list[Topic]:
    """One topic per class (the class and its selected members), one per module for free functions, one for
    errors. Titles prefer a heading of the library's own docs that names the class ("Working with
    DataFrames"); order follows the ranker's stages; prerequisites are the topics whose classes an API of this
    topic takes or returns."""
    groups: "OrderedDict[tuple, list[ApiRecord]]" = OrderedDict()
    index = {(r.module, r.name): r for r in selected}
    owners = {(r.module, r.parent) for r in selected if r.parent}     # incl. functions with statics (dayjs.extend)
    exc = {(r.module, r.name) for r in selected if r.kind == "exception"}
    # "Widgets: Text", "Widgets: Main", "Widgets: Regular Sliders" -> one "Widgets" topic when they share a prefix
    sections = {r.group for r in selected if getattr(r, "group", "")}
    prefix = Counter(g.split(":")[0].strip() for g in sections if ":" in g)
    family = {g: g.split(":")[0].strip() for g in sections if ":" in g and prefix[g.split(":")[0].strip()] >= 2}
    for r in selected:
        if r.kind == "exception" or (r.parent and (r.module, r.parent) in exc):
            key = ("errors", "")
        elif r.parent and (r.module, r.parent) in index:
            key = ("class", r.module, r.parent)
        elif r.kind in ("class", "enum", "protocol", "struct", "interface") or (r.module, r.name) in owners:
            key = ("class", r.module, r.name)
        elif r.parent:                                   # member of a class that was not selected
            key = ("class", r.module, r.parent)
        elif getattr(r, "group", ""):                    # the source's own section: "Windows", "Widgets: Main"
            key = ("group", r.module, family.get(r.group, r.group))
        else:
            key = ("module", r.module)
        groups.setdefault(key, []).append(r)

    used: set[str] = set()
    out: list[Topic] = []
    owner_topic: dict[str, str] = {}
    used_heads: set[str] = set()
    shorts = Counter(short_name(k[2]) for k in groups if k[0] == "class")
    lib_root = selected[0].module.split(".")[0].split("::")[0] if selected else ""
    for key, members in groups.items():
        head = None
        if key[0] == "errors":
            title, summary = "Errors and exceptions", "What can go wrong and which exceptions to catch."
        elif key[0] == "class":
            cls = short_name(key[2])
            lib = library.lower().split("/")[-1]
            plural = "" if lib.startswith(cls.lower()) else "s?"        # `Request` must not match "Requests"
            distinctive = shorts[cls] == 1 and (len(re.findall(r"[A-Z]", cls)) >= 2 or "_" in cls)
            head = next((h for h in headings if distinctive and h["heading"] not in used_heads and
                         not re.match(r"(?i)\s*(q\s*[:.]|faq\b)", h["heading"]) and
                         not h["heading"].rstrip().endswith("?") and
                         re.search(rf"\b{re.escape(cls)}{plural}\b", h["heading"]) and
                         len(h["heading"]) <= 70 and h.get("level", 2) >= 2 and
                         h["heading"].strip().lower() not in (lib, cls.lower(), cls.lower() + "s")), None)
            if head:
                used_heads.add(head["heading"])
            sep = "::" if "::" in key[1] + key[2] else "."
            scope = re.split(r"[.:]+", key[1])[-1] if key[1] else ""
            name = cls if shorts[cls] == 1 or not scope else f"{scope}{sep}{cls}"   # bpe::Model vs word::Model
            title = re.sub(r"^\s*(?:\d+(?:\.\d+)*\.?|[IVX]+\.)\s+", "", head["heading"]) if head else name
            owner = index.get((key[1], key[2]))
            summary = (owner.purpose if owner else "") or f"The {cls} class and the members you will use most."
        elif key[0] == "group":
            title = key[2]
            summary = f"The library's own section \u201c{key[2]}\u201d."
        else:
            mod = key[1]
            top_level = mod in (lib_root, "") or ("." not in mod and "::" not in mod)
            title = "Core functions" if top_level else f"{re.split(r'[.:]+', mod)[-1]} functions"
            summary = f"Functions of {mod or 'the library'}."
        tid = _topic_id(title, used)
        stage = min((m.stage for m in members if m.stage), key=lambda s: STAGE_ORDER.get(s, 9), default="")
        t = Topic(tid, title, summary[:300], [m.api_id for m in members], stage)
        if key[0] == "class" and head:
            t.sources.append(f"{head['path']}#{head['heading']}")
        for m in members:
            m.topic = tid
        if key[0] == "class":
            owner_topic[short_name(key[2])] = tid
        out.append(t)

    topic_of = {r.qualified_name: r.topic for r in selected}
    for t in out:                                        # prerequisites: classes taken or returned, and the
        mem = [r for r in selected if r.topic == t.id]   # APIs these are used after in the library's examples
        text = " ".join(" ".join(r.parameters) + " " + (r.return_type or "") for r in mem)
        for cls, tid in owner_topic.items():
            if tid != t.id and re.search(rf"\b{re.escape(cls)}\b", text):
                t.prerequisites.append(tid)
        for r in mem:      # openers it runs inside (NewFrame for Begin), not whatever precedes it in a template
            for q in getattr(r, "requires", getattr(r, "called_after", [])):
                if topic_of.get(q) and topic_of[q] != t.id:
                    t.prerequisites.append(topic_of[q])
    rank = {r.api_id: i for i, r in enumerate(selected)}      # the ranker's order respects mined call order
    out.sort(key=lambda t: min(rank.get(a, 999) for a in t.apis))
    position = {t.id: i for i, t in enumerate(out)}       # a prerequisite must come earlier
    for t in out:
        t.prerequisites = sorted({p for p in t.prerequisites if position[p] < position[t.id]}, key=position.get)
    for i, t in enumerate(out, 1):
        t.order = i
    return out


def docstring_examples(selected: list[ApiRecord], language: str) -> list[CodeExample]:
    out = []
    for r in selected:
        for j, code in enumerate((r.facts or {}).get("examples", [])[:MAX_DOCSTRING_EXAMPLES]):
            if not code.strip():
                continue
            h = hashlib.sha1(f"{r.api_id}#{j}".encode()).hexdigest()[:10]
            out.append(CodeExample(f"doc-{h}", language, code.strip("\n"),
                                   f"Example from the documentation of {r.name}", "docstring", r.source_path,
                                   r.source_url, r.source_line, [r.api_id],
                                   complete_program=bool(re.search(r"(?m)^\s*>>>", code))))
    return out


def build(selected: list[ApiRecord], records: list[ApiRecord], raw: dict, language: str, version: str,
          repo_url: str = "", commit: str = "", permalink: Optional[Callable] = None) -> dict:
    """Everything a lecture writer needs beyond the API list. `raw`: what codeblocks.collect and
    changelog.collect stored with the analysis."""
    facts(selected)
    ids = {r.api_id for r in selected}
    tops = topics(selected, raw.get("doc_headings", []), selected[0].module.split(".")[0] if selected else "")
    examples = codeblocks.link(raw.get("examples", []), records, ids, repo_url, commit, permalink)
    have = {a for e in examples for a in e.apis}
    examples += [e for e in docstring_examples(selected, language) if e.apis[0] not in have or len(examples) < 20]
    by_topic = {t.id: t for t in tops}
    topic_of = {r.api_id: r.topic for r in selected}
    for e in examples:
        for a in e.apis:
            t = by_topic.get(topic_of.get(a, ""))
            if t is not None and e.id not in t.examples and len(t.examples) < 6:
                t.examples.append(e.id)
    notes = changelog.around(raw.get("changelog", []), version, records, ids)
    ideas = codeblocks.project_ideas(raw.get("project_ideas", []), records, ids, repo_url, commit, permalink)
    return {"topics": tops, "examples": examples, "version_notes": notes, "project_ideas": ideas}
