"""What the learner or mentor favours, as extra ranking signals (all optional, all in [0, 1]).

* goals        - "I want to read CSV files and plot them": keyword overlap between the goals and an API's name,
                 module and documented purpose (English keywords plus a small synonym table; no LLM here, so
                 goals in other languages only match through API names).
* doc_mentions - how often the mentor's own document (verified sections only) talks about the API: what the
                 mentor chose to teach outranks what the internet uses most.
* centrality   - how many other APIs take or return this class: the types everything else is built on.
* level        - beginner / intermediate / advanced: a multiplier that pushes low-level, extension and
                 meta-programming APIs down for beginners and leaves them alone for advanced learners.

Without goals, documents or a level the Ranker behaves exactly as before (centrality alone is a small weight).
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from ..models import ApiRecord
from ..util import short_name

STOP = frozenset("""a an the and or of to in on for with by from at as is are be been being it its this that these
those i we you they me my our your learn learning study studying understand use using how what when which want
need know basic basics advanced intro introduction beginner beginners about into can do make get some more most
library libraries api apis program programming code course lecture lesson project write writes""".split())
SYNONYMS = {
    "read": {"read", "load", "open", "parse", "import", "input", "fetch"},
    "write": {"write", "save", "dump", "export", "output", "store", "serialize", "to"},
    "http": {"http", "request", "get", "post", "url", "client", "fetch", "session", "response"},
    "web": {"http", "server", "route", "request", "response", "app", "handler", "middleware"},
    "plot": {"plot", "chart", "graph", "figure", "axes", "draw", "show", "visualize"},
    "async": {"async", "await", "coroutine", "future", "promise", "task", "event", "loop"},
    "file": {"file", "path", "open", "read", "write", "stream", "dir", "directory", "fs"},
    "time": {"time", "date", "datetime", "timestamp", "duration", "clock", "timezone"},
    "text": {"str", "string", "text", "format", "regex", "pattern", "encode", "decode"},
    "json": {"json", "serialize", "deserialize", "dump", "load", "parse", "stringify"},
    "database": {"database", "db", "sql", "query", "table", "connection", "cursor", "session", "engine"},
    "error": {"error", "exception", "raise", "throw", "catch", "handle"},
    "thread": {"thread", "lock", "concurrent", "parallel", "pool", "executor", "mutex", "atomic"},
    "test": {"test", "assert", "mock", "fixture", "expect"},
    "matrix": {"matrix", "array", "tensor", "vector", "linalg", "dot", "reshape"},
    "clean": {"clean", "drop", "fill", "na", "null", "missing", "replace", "dedupe", "duplicate"},
    "group": {"group", "groupby", "aggregate", "agg", "pivot", "summarize"},
    "sort": {"sort", "order", "rank", "nlargest", "nsmallest"},
    "log": {"log", "logger", "logging", "debug", "info", "warn"},
    "config": {"config", "settings", "option", "env", "environment"},
    "image": {"image", "img", "picture", "pixel", "resize", "crop"},
    "train": {"train", "fit", "model", "optimizer", "loss", "epoch"},
}
ADVANCED_PARTS = {"internal", "internals", "_internal", "lowlevel", "low_level", "core", "_core", "ext",
                  "extensions", "extension", "experimental", "unsafe", "compat", "meta", "plugin", "plugins",
                  "hooks", "backend", "backends", "detail", "impl", "abi", "ffi", "private", "testing", "typing"}
ADVANCED_NAME = re.compile(r"(?i)^(register|unregister|set_?default|hook|patch|monkey|subclass|metaclass|"
                           r"from_?ptr|raw|unsafe|low_?level|internal)|(?:Base|Mixin|Meta|Protocol|Abstract|Impl|"
                           r"Interface|Visitor|Adapter|Factory|Builder|Policy|Traits?)$")
ADVANCED_KINDS = {"protocol": 0.65, "type_alias": 0.6, "exception": 0.85, "constant": 0.9}
LEVEL_STRENGTH = {"beginner": 1.0, "intermediate": 0.5, "advanced": 0.0}


def words(text: str) -> list[str]:
    """camelCase / snake_case / dotted names and prose -> lower-case word stems."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", text):
        w = w.lower()
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 5 and w.endswith("ing"):
            w = w[:-3]
        elif len(w) > 4 and w.endswith("ed"):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


@dataclass
class Favour:
    goals: list[str] = field(default_factory=list)
    level: str = ""
    doc_mentions: dict[str, int] = field(default_factory=dict)     # api_id or qualified_name -> mentions
    centrality: bool = True
    weights: dict[str, float] = field(default_factory=lambda: {"goals": 0.30, "doc_mentions": 0.20,
                                                               "centrality": 0.08})

    def __post_init__(self) -> None:
        self._phrases: list[list[set[str]]] = []
        for g in self.goals:
            keys = [w for w in words(g) if w not in STOP and len(w) > 1]
            self._phrases.append([({k} | SYNONYMS.get(k, set())) for k in dict.fromkeys(keys)])
        self._phrases = [p for p in self._phrases if p]
        self._central: Counter = Counter()
        self._max_central = 0.0
        self._max_mention = math.log1p(max(self.doc_mentions.values(), default=0))

    # ---- which signals exist ----------------------------------------------------------------------
    def active(self) -> dict[str, float]:
        out = {}
        if self._phrases:
            out["goals"] = self.weights["goals"]
        if self._max_mention:
            out["doc_mentions"] = self.weights["doc_mentions"]
        if self.centrality and self._max_central:
            out["centrality"] = self.weights["centrality"]
        return out

    def prepare(self, records: list[ApiRecord]) -> None:
        """Centrality: classes named in other APIs' parameters / return types (not their own members')."""
        if not self.centrality:
            return
        classes = {short_name(r.name): r for r in records if r.kind in ("class", "enum", "protocol", "struct")}
        if not classes:
            return
        names = sorted(classes, key=len, reverse=True)[:3000]
        pat = re.compile(r"\b(" + "|".join(re.escape(c) for c in names) + r")\b")
        for r in records:
            if r.kind == "constructor":
                continue
            seen = set(pat.findall(" ".join(r.parameters) + " -> " + (r.return_type or "")))
            for c in seen:
                if c != short_name(r.parent or "") and c != short_name(r.name):
                    self._central[c] += 1
        self._max_central = math.log1p(max(self._central.values(), default=0))

    # ---- per record ---------------------------------------------------------------------------------
    def signals(self, r: ApiRecord) -> dict[str, float]:
        out: dict[str, float] = {}
        if self._phrases:
            out["goals"] = self.goal_score(r)
        if self._max_mention:
            n = self.doc_mentions.get(r.api_id, 0) or self.doc_mentions.get(r.qualified_name, 0)
            out["doc_mentions"] = math.log1p(n) / self._max_mention
        if self.centrality and self._max_central:
            n = self._central.get(short_name(r.name), 0) if r.kind in ("class", "enum", "protocol", "struct") else 0
            out["centrality"] = math.log1p(n) / self._max_central
        return out

    def goal_score(self, r: ApiRecord) -> float:
        name = set(words(r.name))
        module = set(words(r.module)) - {w for w in words(r.module.split(".")[0])}
        purpose = set(words(r.purpose)) | set(words(getattr(r, "topic", "") or ""))
        best = 0.0
        for phrase in self._phrases:
            got, used = 0.0, set()           # one word of the API can satisfy only one goal word
            for alts in phrase:
                for words_, weight in ((name, 1.0), (module, 0.6), (purpose, 0.4)):
                    hit = (alts & words_) - used
                    if hit:
                        used.add(sorted(hit)[0])
                        got += weight
                        break
            best = max(best, got / len(phrase))
        return round(min(1.0, best), 3)

    def level_factor(self, r: ApiRecord) -> float:
        strength = LEVEL_STRENGTH.get(self.level, 0.0)
        if not strength:
            return 1.0
        f = ADVANCED_KINDS.get(r.kind, 1.0)
        parts = set(re.split(r"[.:/]+", r.module.lower())[1:])
        if parts & ADVANCED_PARTS:
            f *= 0.6
        if ADVANCED_NAME.search(short_name(r.name)):
            f *= 0.75
        if r.name.count(".") + r.name.count("::") >= 2:          # Outer.Inner.member
            f *= 0.85
        return 1.0 - strength * (1.0 - f)

    def describe(self) -> dict:
        return {"goals": self.goals, "level": self.level, "doc_mentions": len(self.doc_mentions),
                "signals": sorted(self.active())}


def from_request(goals: Optional[list[str]] = None, level: str = "", doc_mentions: Optional[dict] = None,
                 centrality: bool = True) -> Favour:
    return Favour(goals=[g for g in (goals or []) if g and g.strip()], level=(level or "").lower(),
                  doc_mentions=dict(doc_mentions or {}), centrality=centrality)
