"""Read a document about a library (.md .rst .txt .html .pdf .docx .ipynb) into sections and code blocks.

Everything here is standard library except PDF, which needs the optional `pypdf` package
(`pip install pypdf`); without it a PDF is reported as unreadable with that hint.
Safety: files over MAX_BYTES are refused; .docx is a zip whose XML is size-checked and must not declare a
DOCTYPE (no entity expansion); nothing in a document is ever executed here.
"""
from __future__ import annotations

import html
import json
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree

MAX_BYTES = 25_000_000
MAX_XML = 60_000_000
FENCE_LANG = {"py": "python", "python": "python", "python3": "python", "pycon": "python", "ipython": "python",
              "js": "javascript", "javascript": "javascript", "node": "javascript", "jsx": "javascript",
              "mjs": "javascript", "ts": "typescript", "typescript": "typescript", "c++": "cpp", "cpp": "cpp",
              "cxx": "cpp", "cc": "cpp", "c": "cpp", "h": "cpp", "hpp": "cpp", "java": "java",
              "bash": "shell", "sh": "shell", "shell": "shell", "console": "shell", "powershell": "shell",
              "text": "text", "output": "text", "json": "json", "xml": "xml", "yaml": "yaml", "toml": "toml"}
MONO_FONTS = ("consolas", "courier", "mono", "menlo", "monaco", "source code", "fira code", "jetbrains",
              "lucida console", "inconsolata")


@dataclass
class CodeBlock:
    code: str
    language: str = ""           # declared or guessed: python | javascript | typescript | cpp | java | shell | ...
    line: int = 0
    declared: bool = False       # the document said which language it is
    doctest: bool = False        # Python >>> session


@dataclass
class Section:
    heading: str
    level: int = 1
    text: str = ""
    code: list[CodeBlock] = field(default_factory=list)
    line: int = 0


@dataclass
class Document:
    path: str
    format: str
    title: str = ""
    sections: list[Section] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(s.heading + "\n" + s.text for s in self.sections)


def guess_language(code: str) -> str:
    c = code
    if re.search(r"(?m)^\s*>>>\s", c):
        return "python"
    if re.search(r"(?m)^\s*#include\s*[<\"]|std::|\bint\s+main\s*\(|::\w+\s*\(|\bcout\s*<<", c):
        return "cpp"
    if re.search(r"\bpublic\s+(static\s+)?(class|void)\b|System\.out\.|\bimport\s+java\.|new\s+\w+<.*>\(\)", c):
        return "java"
    if re.search(r"(?m)^\s*(const|let|var)\s+\w+\s*=|=>|\brequire\(['\"]|console\.log\("
                 r"|\bexport\s+(default|function)", c):
        return "javascript"
    if re.search(r"(?m)^\s*(def|class)\s+\w+.*:\s*$|^\s*(import|from)\s+[\w.]+(\s+import\b|\s*$|\s+as\b)|\bprint\(|"
                 r"^\s*\w+\s*=\s*[\w.]+\(.*\)\s*$", c):
        return "python"
    if re.search(r"(?m)^\s*(\$|#|PS>)\s*(pip|npm|git|cd|ls|python|node|mvn|cmake)\b", c):
        return "shell"
    return ""


def _block(code: str, lang: str, line: int, declared: bool) -> CodeBlock:
    code = code.strip("\n")
    lang = FENCE_LANG.get(lang.lower(), lang.lower()) if lang else ""
    return CodeBlock(code, lang or guess_language(code), line, declared and bool(lang),
                     doctest=bool(re.search(r"(?m)^\s*>>>\s", code)))


# ---------------------------------------------------------------------------------------------- text formats
def _markdown(text: str) -> list[Section]:
    sections = [Section("", 0, line=1)]
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        fm = re.match(r"^\s*(```+|~~~+)\s*\{?\.?([\w+#\-]*)", line)
        if fm:
            fence, lang, start = fm.group(1), fm.group(2), i + 1
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith(fence[:3]):
                j += 1
            sections[-1].code.append(_block("\n".join(lines[i + 1:j]), lang, start, True))
            i = j + 1
            continue
        if line.lstrip().startswith(">>>"):                    # an unfenced Python session
            j = i
            while j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith(("```", "~~~")):
                j += 1
            sections[-1].code.append(_block("\n".join(l.strip() if l.lstrip().startswith((">>>", "...")) else l
                                                       for l in lines[i:j]), "python", i + 1, False))
            i = j
            continue
        if line.startswith(("    ", "\t")) and line.strip() and (i == 0 or not lines[i - 1].strip()) and \
                not _in_list(lines, i):                         # an indented code block
            j = i
            while j < len(lines) and (lines[j].startswith(("    ", "\t")) or not lines[j].strip()):
                j += 1
            body = lines[i:j]
            while body and not body[-1].strip():
                body.pop()
            if len(body) >= 2 or _code_like(body[0].strip()):
                sections[-1].code.append(_block("\n".join(l[4:] if l.startswith("    ") else l[1:] for l in body),
                                                "", i + 1, False))
                i = j
                continue
        hm = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        setext = i + 1 < len(lines) and line.strip() and re.fullmatch(r"\s*(=+|-+)\s*", lines[i + 1]) and \
            not line.startswith(("    ", "\t", "-", "*"))
        if hm or setext:
            heading = hm.group(2) if hm else line.strip()
            level = len(hm.group(1)) if hm else (1 if lines[i + 1].strip().startswith("=") else 2)
            sections.append(Section(re.sub(r"[*_`]", "", heading)[:200], level, line=i + 1))
            i += 1 if hm else 2
            continue
        sections[-1].text += line + "\n"
        i += 1
    return sections


def _in_list(lines: list[str], i: int) -> bool:
    """Is the indented line i a continuation of a list item (not a code block)?"""
    k = i - 1
    while k >= 0 and (not lines[k].strip() or lines[k].startswith(("    ", "\t"))):
        k -= 1
    return k >= 0 and bool(re.match(r"^\s*([-*+]|\d+[.)])\s", lines[k]))


def _rst(text: str) -> list[Section]:
    sections = [Section("", 0, line=1)]
    lines = text.splitlines()
    i = 0
    adornments: list[str] = []
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if line.strip() and re.fullmatch(r"([=\-~^\"'`#*+])\1{2,}\s*", nxt) and \
                len(nxt.strip()) >= len(line.strip()) - 2 \
                and not line.startswith((" ", "\t")):
            ch = nxt.strip()[0]
            if ch not in adornments:
                adornments.append(ch)
            sections.append(Section(line.strip()[:200], adornments.index(ch) + 1, line=i + 1))
            i += 2
            continue
        dm = re.match(r"^\s*\.\.\s+(?:code-block|code|sourcecode)::\s*([\w+#\-]*)", line)
        literal = line.rstrip().endswith("::") and not dm
        if dm or literal:
            start = i + 1
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].startswith((" ", "\t"))):
                j += 1
            body = [l for l in lines[i + 1:j] if not re.match(r"^\s+:\w[\w-]*:", l)]   # directive options
            ind = min((len(l) - len(l.lstrip()) for l in body if l.strip()), default=0)
            code = "\n".join(l[ind:] for l in body)
            if code.strip():
                sections[-1].code.append(_block(code, dm.group(1) if dm else "", start, bool(dm)))
            if literal:
                sections[-1].text += line.rstrip()[:-1] + "\n"
            i = j
            continue
        if line.lstrip().startswith(">>>"):
            j = i
            while j < len(lines) and lines[j].strip():
                j += 1
            sections[-1].code.append(_block("\n".join(lines[i:j]), "python", i + 1, False))
            i = j
            continue
        sections[-1].text += line + "\n"
        i += 1
    return sections


def _plain(text: str) -> list[Section]:
    """Paragraphs; >>> sessions and blocks indented by 4+ spaces (or looking like code) become code blocks.
    Short title-like lines followed by text, and numbered headings (1.2 Title), start sections."""
    sections = [Section("", 0, line=1)]
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith(">>>") or (line.startswith(("    ", "\t")) and s and (i == 0 or not lines[i - 1].strip())):
            j = i
            while j < len(lines) and (lines[j].startswith(("    ", "\t", ">>>", "...")) or
                                      (lines[j].strip() and lines[j].lstrip().startswith((">>>", "...")))):
                j += 1
            ind = min((len(l) - len(l.lstrip()) for l in lines[i:j] if l.strip()), default=0)
            sections[-1].code.append(_block("\n".join(l[ind:] for l in lines[i:j]), "", i + 1, False))
            i = max(j, i + 1)
            continue
        if _code_like(s):
            j = i
            while j < len(lines) and lines[j].strip() and (_code_like(lines[j].strip()) or lines[j].startswith(" ")):
                j += 1
            if j - i >= 2:
                sections[-1].code.append(_block("\n".join(lines[i:j]), "", i + 1, False))
                i = j
                continue
        if re.match(r"^(\d+(\.\d+)*\.?)\s+[A-Z]\w", s) and len(s) < 90 and not s.endswith((".", ",", ";")) or \
                (s and len(s) < 70 and s[0].isupper() and not s.endswith((".", ",", ";", ":")) and
                 i + 1 < len(lines) and not lines[i + 1].strip() and len(s.split()) <= 9 and not _code_like(s)):
            sections.append(Section(s[:200], 2, line=i + 1))
            i += 1
            continue
        sections[-1].text += line + "\n"
        i += 1
    return sections


def _code_like(s: str) -> bool:
    return bool(re.match(r"^(import |from \w|#include|using |public |private |static |const |let |var |def |class \w|"
                         r"return |if \(|for \(|while \(|\w+(\.\w+)*\(.*\)\s*;?$|\w+\s*=\s*[\w.\[\"'({]|[}{]\s*$|"
                         r"System\.|std::|console\.)", s))


# ---------------------------------------------------------------------------------------------- HTML
class _Html(HTMLParser):
    SKIP = {"script", "style", "nav", "header", "footer", "noscript", "svg", "button", "form"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.sections = [Section("", 0)]
        self.skip = 0
        self.pre = 0
        self.pre_lang = ""
        self.buf: list[str] = []
        self.heading: Optional[int] = None
        self.hbuf: list[str] = []
        self.title = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif re.fullmatch(r"h[1-6]", tag) and not self.pre:
            self.heading, self.hbuf = int(tag[1]), []
        elif tag == "pre":
            self.pre += 1
            self.buf = []
            self.pre_lang = self._lang(a)
        elif tag in ("code", "div") and self.pre:
            self.pre_lang = self.pre_lang or self._lang(a)
        elif tag in ("p", "li", "br", "tr", "div") and not self.pre:
            self.sections[-1].text += "\n"
        if tag == "div" and not self.pre and "highlight-" in (a.get("class") or ""):
            self.pre_lang = self._lang(a)

    @staticmethod
    def _lang(a: dict) -> str:
        cls = (a.get("class") or "") + " " + (a.get("data-lang") or "")
        m = re.search(r"(?:language|lang|highlight|brush:)-?\s*([\w+#]+)", cls)
        return m.group(1) if m else ""

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self.in_title = False
        elif re.fullmatch(r"h[1-6]", tag) and self.heading is not None:
            text = re.sub(r"\s+", " ", "".join(self.hbuf)).strip().rstrip("¶#").strip()
            if text:
                self.sections.append(Section(text[:200], self.heading))
            self.heading = None
        elif tag == "pre" and self.pre:
            self.pre -= 1
            if not self.pre:
                code = "".join(self.buf)
                if code.strip():
                    self.sections[-1].code.append(_block(code, self.pre_lang, 0, bool(self.pre_lang)))
                self.pre_lang = ""

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.title += data
        elif self.heading is not None:
            self.hbuf.append(data)
        elif self.pre:
            self.buf.append(data)
        else:
            self.sections[-1].text += data


# ---------------------------------------------------------------------------------------------- docx / pdf / ipynb
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(path: Path) -> list[Section]:
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > MAX_XML:
            raise ValueError("document.xml is too large")
        raw = z.read(info)
    if b"<!DOCTYPE" in raw[:2000].upper():
        raise ValueError("document.xml declares a DOCTYPE (refused)")
    root = ElementTree.fromstring(raw)
    sections = [Section("", 0)]
    code: list[str] = []

    def flush_code() -> None:
        if code:
            sections[-1].code.append(_block("\n".join(code), "", 0, False))
            code.clear()
    for p in root.iter(_W + "p"):
        style = ""
        ps = p.find(f"{_W}pPr/{_W}pStyle")
        if ps is not None:
            style = (ps.get(_W + "val") or "").lower()
        text = "".join(t.text or "" for t in p.iter(_W + "t"))
        fonts = [(f.get(_W + "ascii") or f.get(_W + "hAnsi") or "").lower() for f in p.iter(_W + "rFonts")]
        mono = bool(fonts) and all(any(m in f for m in MONO_FONTS) for f in fonts if f) and any(fonts)
        is_code = mono or any(k in style for k in ("code", "preformatted", "sourcecode", "listing", "verbatim"))
        if is_code:
            code.append(text)
            continue
        flush_code()
        hm = re.match(r"^(heading|title|subtitle)\s*(\d*)", style)
        if hm and text.strip():
            level = int(hm.group(2) or 1) if hm.group(1) == "heading" else 1
            sections.append(Section(text.strip()[:200], level))
        elif text.strip():
            sections[-1].text += text + "\n"
    flush_code()
    return sections


def _pdf(path: Path) -> tuple[list[Section], list[str]]:
    try:
        from pypdf import PdfReader          # optional dependency
    except ImportError:
        return [], ["PDF needs the optional package pypdf (pip install pypdf); the document was not read."]
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception:                    # noqa: BLE001
            return [], ["The PDF is encrypted."]
    pages = []
    for n, page in enumerate(reader.pages[:400], 1):
        try:
            pages.append((n, page.extract_text() or ""))
        except Exception as exc:             # noqa: BLE001 - one bad page must not lose the document
            pages.append((n, ""))
            del exc
    sections: list[Section] = []
    for n, text in pages:
        for s in _plain(text):
            if not s.heading and sections:   # text before the first heading on a page continues the last section
                sections[-1].text += s.text
                sections[-1].code += s.code
            else:
                s.heading = s.heading or f"Page {n}"
                sections.append(s)
    problems = [] if any(t.strip() for _, t in pages) else ["No text could be extracted from the PDF (scanned "
                                                             "images need OCR, which is not done here)."]
    return sections, problems


def _ipynb(text: str) -> list[Section]:
    nb = json.loads(text)
    lang = ((nb.get("metadata") or {}).get("kernelspec") or {}).get("language") or "python"
    sections = [Section("", 0)]
    for cell in nb.get("cells", []):
        src = "".join(cell.get("source", [])) if isinstance(cell.get("source"), list) else str(cell.get("source", ""))
        if cell.get("cell_type") == "markdown":
            for s in _markdown(src):
                if s.heading:
                    sections.append(s)
                else:
                    sections[-1].text += s.text
                    sections[-1].code += s.code
        elif cell.get("cell_type") == "code" and src.strip():
            sections[-1].code.append(_block(src, lang, 0, True))
    return sections


# ---------------------------------------------------------------------------------------------- entry point
FORMATS = {".md": "markdown", ".markdown": "markdown", ".mdx": "markdown", ".rst": "rst", ".txt": "text",
           ".text": "text", ".html": "html", ".htm": "html", ".pdf": "pdf", ".docx": "docx", ".ipynb": "notebook"}


def read_document(path: str) -> Document:
    p = Path(path)
    fmt = FORMATS.get(p.suffix.lower(), "text")
    doc = Document(str(p), fmt, title=p.stem)
    try:
        size = p.stat().st_size
    except OSError as exc:
        doc.problems.append(f"Cannot read the file: {exc}")
        return doc
    if size > MAX_BYTES:
        doc.problems.append(f"The file is larger than {MAX_BYTES // 1_000_000} MB.")
        return doc
    try:
        if fmt == "docx":
            sections = _docx(p)
        elif fmt == "pdf":
            sections, problems = _pdf(p)
            doc.problems += problems
        else:
            raw = p.read_bytes()
            text = raw.decode("utf-8-sig", errors="replace")
            if fmt == "html":
                parser = _Html()
                parser.feed(text)
                parser.close()
                sections = parser.sections
                doc.title = html.unescape(parser.title.strip()) or doc.title
            elif fmt == "markdown":
                sections = _markdown(text)
            elif fmt == "rst":
                sections = _rst(text)
            elif fmt == "notebook":
                sections = _ipynb(text)
            else:
                sections = _plain(text)
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, ValueError, UnicodeError) as exc:
        doc.problems.append(f"Could not read the {fmt} file: {exc}")
        return doc
    for s in sections:
        s.text = re.sub(r"\n{3,}", "\n\n", html.unescape(s.text)).strip()
    doc.sections = [s for s in sections if s.text or s.code or s.heading]
    first = next((s.heading for s in doc.sections if s.heading), "")
    if fmt != "html" and first:
        doc.title = first
    return doc
