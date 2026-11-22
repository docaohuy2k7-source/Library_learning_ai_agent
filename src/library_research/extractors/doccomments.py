"""Turn a docstring / Javadoc / JSDoc / Doxygen comment into facts a lecture or quiz can use.

    parse_doc(text, parameters=["path", "sep=','"]) ->
      {"summary": "...", "params": [{"name": "sep", "type": "str", "default": "','", "description": "..."}],
       "returns": {"type": "DataFrame", "description": "..."}, "raises": [{"type": "ValueError", ...}],
       "notes": [...], "warnings": [...], "since": "2.0", "changed": ["2.1: ..."], "deprecated_note": "",
       "examples": ["code ..."], "see_also": ["read_table"]}

Understood: reST/Sphinx fields (:param x:, :returns:, :raises E:, .. versionadded::, .. note::), NumPy sections
(Parameters / Returns / Raises / Notes / Warnings / Examples / See Also), Google sections (Args: / Returns: /
Raises: / Example:), and @-tags (@param, @return(s), @throws, @exception, @since, @deprecated, @example, @see,
@note, @warning, plus Doxygen's \\param form). Facts are copied, never invented: a missing section stays empty.
"""
from __future__ import annotations

import html
import re
import textwrap
from typing import Any, Optional

MAX_DOC = 4000
_NUMPY_HEAD = re.compile(r"^(Parameters|Other Parameters|Arguments|Returns|Yields|Raises|Warns|Notes|Note|"
                         r"Warnings|Warning|Examples|Example|See Also|References|Attributes|Methods)\s*$")
_GOOGLE_HEAD = re.compile(r"^(Args|Arguments|Parameters|Keyword Args|Kwargs|Returns|Return|Yields|Raises|"
                          r"Examples|Example|Note|Notes|Warning|Warnings|See Also|Attributes):\s*$")
_SECTION_KEY = {"parameters": "params", "other parameters": "params", "arguments": "params", "args": "params",
                "keyword args": "params", "kwargs": "params", "returns": "returns", "return": "returns",
                "yields": "returns", "raises": "raises", "warns": "warnings", "notes": "notes", "note": "notes",
                "warnings": "warnings", "warning": "warnings", "examples": "examples", "example": "examples",
                "see also": "see_also", "references": "skip", "attributes": "skip", "methods": "skip"}


def clean_comment(raw: str) -> str:
    """Strip comment markers (/** */ // /// # * ) and keep the text with its line structure."""
    text = re.sub(r"^\s*/\*+!?|\*+/\s*$", "", raw.strip())
    lines = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:\*(?!/)|///?!?|//!?|#)\s?", "", line)
        lines.append(line.rstrip())
    return "\n".join(lines).strip()


def split_param(p: str) -> dict[str, str]:
    """'sep: str = ","' / "sep=','" / 'const std::string& name' / 'int x = 3' -> name, type, default."""
    p = p.strip()
    default = ""
    if p.startswith("*"):                                            # *args / **kwargs (maybe annotated)
        name, _, typ = p.partition(":")
        return {"name": name.strip(), "type": typ.strip(), "default": ""}
    if "=" in p:
        p, default = p.split("=", 1)
        p, default = p.strip(), default.strip()
    if ":" in p and not p.startswith(("std::", "::")) and "::" not in p.split(":", 1)[0]:
        name, typ = p.split(":", 1)
        return {"name": name.strip(), "type": typ.strip(), "default": default}
    m = re.match(r"^(.*?)([A-Za-z_$][\w$]*)\s*((?:\[[^\]]*\])*)$", p)   # C++/Java/TS: type then name (+ [3])
    if m and m.group(1).strip():
        return {"name": m.group(2), "type": (m.group(1).strip() + (m.group(3) or "")).strip(), "default": default}
    return {"name": p.lstrip("*&"), "type": "", "default": default}


def tidy(text: str) -> str:
    """{@code x} / {@link x} / :class:`x` / ``x`` -> x."""
    text = re.sub(r"\{@(?:code|link|linkplain|literal)\s+([^}]+)\}", r"\1", text or "")
    text = re.sub(r":[\w:]+:`~?([^`<]+?)(?:\s*<[^>]*>)?`", r"\1", text)
    return re.sub(r"``([^`]+)``", r"\1", text).strip()


def _blank_facts() -> dict[str, Any]:
    return {"summary": "", "params": [], "returns": {}, "raises": [], "notes": [], "warnings": [], "since": "",
            "changed": [], "deprecated_note": "", "examples": [], "see_also": []}


def _dedent(lines: list[str]) -> list[str]:
    ind = min((len(l) - len(l.lstrip()) for l in lines if l.strip()), default=0)
    return [l[ind:] for l in lines]


def _items(block: list[str]) -> list[tuple[str, str]]:
    """NumPy-style 'name : type' entries followed by indented descriptions; or Google 'name (type): desc'."""
    out: list[tuple[str, str]] = []
    block = _dedent(block)
    for line in block:
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            out.append((line.strip(), ""))
        elif out:
            head, desc = out[-1]
            out[-1] = (head, (desc + " " + line.strip()).strip())
    return out


def _code_from_doctest(lines: list[str]) -> str:
    code = [l for l in _dedent(lines) if l.strip()]
    return "\n".join(code).strip()


def parse_doc(text: str, parameters: Optional[list[str]] = None, return_type: str = "") -> dict[str, Any]:
    facts = _blank_facts()
    text = (text or "")[:MAX_DOC]
    sig_params: dict[str, dict] = {}
    for sp in (split_param(p) for p in (parameters or [])):
        key = sp["name"].rstrip("?")
        if key and key not in sig_params:            # overloads repeat a name: keep the first, typed one
            sig_params[key] = {**sp, "name": key, "optional": sp["name"].endswith("?")} if sp["name"].endswith("?") \
                else sp
    if not text.strip():
        facts["params"] = [{"name": sp["name"], "type": re.sub(r"\s+", " ", sp.get("type", "")).strip(),
                            "default": sp.get("default", ""), "description": ""} for sp in sig_params.values()]
        if return_type:
            facts["returns"] = {"type": return_type, "description": ""}
        return facts
    fenced = []                                   # ```js ... ``` blocks (Node's typings, Markdown doc comments)

    def _fence(m: "re.Match") -> str:
        fenced.append(textwrap.dedent(m.group(1)).strip())
        return ""
    text = re.sub(r"(?ms)^[ \t]*```[\w+#\-]*[ \t]*\n(.*?)^[ \t]*```[ \t]*$", _fence, text)

    def _pre(m: "re.Match") -> str:              # Javadoc: <pre>{@code ...}</pre> or <pre>...</pre>
        code = html.unescape(re.sub(r"</?(?:b|i|em|strong|code)>", "", m.group(1) or m.group(2) or ""))
        fenced.append(textwrap.dedent(code).strip("\n").rstrip())
        return ""
    text = re.sub(r"(?is)<pre[^>]*>\s*\{@code(.*?)\}\s*</pre>|<pre[^>]*>(.*?)</pre>", _pre, text)
    lines = text.replace("\t", "    ").splitlines()
    section, buf = "summary", []
    sections: dict[str, list[list[str]]] = {}

    def flush() -> None:
        if buf:
            sections.setdefault(section, []).append(list(buf))
        buf.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if _NUMPY_HEAD.match(s) and re.fullmatch(r"-{3,}", nxt):
            flush()
            section = _SECTION_KEY.get(s.lower(), "skip")
            i += 2
            continue
        g = _GOOGLE_HEAD.match(s)
        if g:
            flush()
            section = _SECTION_KEY.get(g.group(1).lower(), "skip")
            i += 1
            continue
        m = re.match(r"^\.\.\s+(versionadded|versionchanged|deprecated|note|warning|seealso|code-block)::\s*(.*)$", s)
        if m:
            flush()
            kind, arg = m.group(1), m.group(2).strip()
            body = []
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].startswith((" ", "\t"))):
                body.append(lines[j])
                j += 1
            content = " ".join(x.strip() for x in body if x.strip())
            if kind == "versionadded":
                facts["since"] = facts["since"] or arg.split()[0] if arg else facts["since"]
            elif kind == "versionchanged":
                facts["changed"].append(f"{arg}: {content}".strip(": "))
            elif kind == "deprecated":
                facts["deprecated_note"] = f"{arg} {content}".strip()
            elif kind == "note":
                facts["notes"].append((arg + " " + content).strip())
            elif kind == "warning":
                facts["warnings"].append((arg + " " + content).strip())
            elif kind == "seealso":
                facts["see_also"] += [x.strip(" `") for x in re.split(r"[,\n]", arg + " " + content) if x.strip()][:6]
            elif kind == "code-block":
                facts["examples"].append("\n".join(_dedent(body)).strip())
            i = j
            continue
        buf.append(line)
        i += 1
    flush()

    def text_of(name: str) -> list[list[str]]:
        return sections.get(name, [])

    # ---- summary and inline fields (reST :param:, @tags) live in the "summary" part
    free: list[str] = []
    tag_re = re.compile(r"^\s*(?:[@\\])(param|arg|argument|tparam|return|returns|retval|throws?|exception|since|"
                        r"deprecated|example|see|note|warning|brief|author|version|type|typedef|callback|"
                        r"property|template)\b\s*(.*)$")
    field_re = re.compile(r"^\s*:(param|parameter|arg|argument|key|keyword|type|returns?|rtype|raises?|except|"
                          r"exception)\s*([^:]*):\s*(.*)$")
    cur: Optional[tuple[str, dict]] = None
    params_doc: dict[str, dict] = {}
    for block in text_of("summary"):
        for line in block:
            m = tag_re.match(line) or None
            f = field_re.match(line) or None
            if m:
                tag, rest = m.group(1), m.group(2).strip()
                cur = None
                if tag in ("param", "arg", "argument", "tparam"):
                    pm = re.match(r"^(?:\{(?!@)([^}]*)\}\s*)?\[?([\w$.]+)(?:=([^\]]*))?\]?\s*(?:-\s*)?(.*)$", rest)
                    if pm:
                        d = params_doc.setdefault(pm.group(2).split(".")[-1], {"type": pm.group(1) or "",
                                                                               "description": ""})
                        d["description"] = pm.group(4).strip()
                        if pm.group(3):
                            d["default"] = pm.group(3).strip()
                        cur = ("param", d)
                elif tag in ("return", "returns", "retval"):
                    rm = re.match(r"^(?:\{(?!@)([^}]*)\}\s*)?(.*)$", rest)
                    facts["returns"] = {"type": (rm.group(1) or "") if rm else "",
                                        "description": rm.group(2) if rm else rest}
                    cur = ("returns", facts["returns"])
                elif tag in ("throws", "throw", "exception"):
                    tm = re.match(r"^(?:\{(?!@)([^}]*)\}\s*)?([\w.:$]+)?\s*(.*)$", rest)
                    entry = {"type": (tm.group(1) or tm.group(2) or "") if tm else "",
                             "description": tm.group(3) if tm else rest}
                    facts["raises"].append(entry)
                    cur = ("raises", entry)
                elif tag == "since":
                    facts["since"] = rest.split()[0] if rest else ""
                elif tag == "deprecated":
                    facts["deprecated_note"] = rest or "deprecated"
                    cur = ("deprecated", facts)
                elif tag == "example":
                    cur = ("example", {"lines": [rest] if rest else []})
                    facts["examples"].append(cur[1])
                elif tag == "see":
                    facts["see_also"].append(re.sub(r"\{@link\s+([^}]+)\}", r"\1", rest).strip()[:80])
                elif tag in ("note", "warning"):
                    facts["notes" if tag == "note" else "warnings"].append(rest)
                    cur = (tag, {"list": facts["notes" if tag == "note" else "warnings"]})
                elif tag == "brief":
                    free.append(rest)
                continue
            if f:
                kind, arg, rest = f.group(1), f.group(2).strip(), f.group(3).strip()
                cur = None
                if kind in ("param", "parameter", "arg", "argument", "key", "keyword"):
                    parts = arg.split()
                    name = parts[-1] if parts else ""
                    d = params_doc.setdefault(name, {"type": " ".join(parts[:-1]), "description": ""})
                    d["description"] = rest
                    cur = ("param", d)
                elif kind == "type":
                    params_doc.setdefault(arg, {"type": "", "description": ""})["type"] = rest
                elif kind in ("return", "returns"):
                    facts["returns"] = {**facts.get("returns", {}), "description": rest}
                    facts["returns"].setdefault("type", "")
                    cur = ("returns", facts["returns"])
                elif kind == "rtype":
                    facts["returns"] = {**facts.get("returns", {}), "type": rest}
                    facts["returns"].setdefault("description", "")
                else:
                    entry = {"type": arg, "description": rest}
                    facts["raises"].append(entry)
                    cur = ("raises", entry)
                continue
            if cur is not None and line.strip() and line.startswith((" ", "\t")):
                kind, d = cur
                if kind == "example":
                    d["lines"].append(line)
                elif kind in ("note", "warning"):
                    d["list"][-1] = (d["list"][-1] + " " + line.strip()).strip()
                elif kind == "deprecated":
                    facts["deprecated_note"] += " " + line.strip()
                else:
                    d["description"] = (d.get("description", "") + " " + line.strip()).strip()
                continue
            if cur is not None and cur[0] == "example" and line.strip():
                cur[1]["lines"].append(line)
                continue
            cur = None
            free.append(line)
    facts["examples"] = ["\n".join(_dedent(e["lines"])).strip() if isinstance(e, dict) else e
                         for e in facts["examples"]]

    # summary: the first paragraph of free text that is not a doctest
    para: list[str] = []
    doctest: list[str] = []
    for line in free:
        if line.strip().startswith((">>>", "...")) or (doctest and line.strip()):
            doctest.append(line)
            continue
        if doctest:
            facts["examples"].append(_code_from_doctest(doctest))
            doctest = []
        if not line.strip():
            if para:
                break
            continue
        para.append(line.strip())
    if doctest:
        facts["examples"].append(_code_from_doctest(doctest))
    summary_text = " ".join(para)
    facts["summary"] = tidy(summary_text)[:600]

    # ---- NumPy / Google sections
    for block in text_of("params"):
        for head, desc in _items(block):
            gm = re.match(r"^\*{0,2}([\w$]+)\s*(?:\(([^)]*)\))?\s*:\s*(.*)$", head)   # Google: name (type): desc
            nm = re.match(r"^\*{0,2}([\w$, ]+?)\s*:\s*(.*)$", head)                    # NumPy:  name : type
            if gm and (gm.group(2) is not None or desc == ""):
                params_doc[gm.group(1)] = {"type": gm.group(2) or "", "description": (gm.group(3) + " " + desc).strip()}
            elif nm:
                for name in [n.strip() for n in nm.group(1).split(",") if n.strip()]:
                    params_doc[name] = {"type": nm.group(2).strip(), "description": desc}
            else:
                params_doc[head.strip("* ")] = {"type": "", "description": desc}
    for block in text_of("returns"):
        items = _items(block)
        if items:
            head, desc = items[0]
            if ":" in head and not desc:
                typ, _, d = head.partition(":")
                facts["returns"] = {"type": typ.strip(), "description": d.strip()}
            else:
                nm = re.match(r"^([\w$]+)\s*:\s*(.*)$", head)
                facts["returns"] = {"type": (nm.group(2) if nm else head).strip(), "description": desc}
    for block in text_of("raises"):
        for head, desc in _items(block):
            typ, _, d = head.partition(":")
            facts["raises"].append({"type": typ.strip(), "description": (d.strip() + " " + desc).strip()})
    for key in ("notes", "warnings"):
        for block in text_of(key):
            body = " ".join(l.strip() for l in block if l.strip())
            if body:
                facts[key].append(body[:600])
    for block in text_of("examples"):
        code = [l for l in _dedent(block)]
        doct = [l for l in code if l.strip().startswith((">>>", "..."))]
        facts["examples"].append(_code_from_doctest(code if not doct else code))
    for block in text_of("see_also"):
        for head, _ in _items(block):
            facts["see_also"] += [x.strip(" `") for x in head.split(",") if x.strip()][:6]

    # ---- merge with the signature: every real parameter, in signature order
    params_doc = {k.replace("\\", "").strip(): v for k, v in params_doc.items()}   # rst-escaped \\*\\*kwargs
    merged = []
    for name, sp in sig_params.items():
        bare = name.lstrip("*")
        d = params_doc.pop(bare, None) or params_doc.pop(name, None) or {}
        merged.append({"name": name, "type": re.sub(r"\s+", " ", sp["type"] or d.get("type", "")).strip(),
                       "default": sp["default"] or d.get("default", ""),
                       "description": tidy(d.get("description", ""))[:400]})
    for name, d in params_doc.items():          # documented but not in the signature (**kwargs, JS options)
        if name and len(merged) < 40:
            merged.append({"name": name, "type": d.get("type", ""), "default": d.get("default", ""),
                           "description": tidy(d.get("description", ""))[:400], "documented_only": True})
    facts["params"] = merged
    if facts["returns"]:
        facts["returns"] = {"type": tidy(facts["returns"].get("type", "")),
                            "description": tidy(facts["returns"].get("description", ""))}
    facts["raises"] = [{"type": tidy(r.get("type", "")), "description": tidy(r.get("description", ""))}
                       for r in facts["raises"]][:8]
    facts["notes"] = [tidy(n) for n in facts["notes"]]
    facts["warnings"] = [tidy(n) for n in facts["warnings"]]
    facts["deprecated_note"] = tidy(facts["deprecated_note"])
    if return_type and not facts["returns"].get("type"):
        facts["returns"] = {"type": return_type, "description": facts["returns"].get("description", "")}
    facts["examples"] = [e for e in facts["examples"] + fenced if e][:4]
    facts["notes"] = facts["notes"][:5]
    facts["warnings"] = facts["warnings"][:5]
    facts["see_also"] = list(dict.fromkeys(facts["see_also"]))[:8]
    for key in ("since", "deprecated_note"):
        facts[key] = facts[key].strip()[:200]
    return facts
