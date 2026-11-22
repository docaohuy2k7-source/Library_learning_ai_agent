"""Select and order core APIs: evidence filter first, then transparent scoring with written reasons.

Signals: real usage (docs/tutorials/examples, and with a smaller share the library's own tests),
documentation source quality (not length), structural role, and *why and how deeply* the item is public.
Weights are re-normalised over the signals that exist. Importance and stage are relative to the selected
set. Enclosing classes and lifecycle partners (open -> close) are added with an explicit reason.

What to teach first follows how the library is used, not how well it is commented:
* stage comes from usage, role and how public an API is (doc quality only decides *selection*, because an
  undocumented API is harder to explain, not harder to learn);
* call order is mined from the library's example programs and code blocks (partial-order mining, as in
  Acharya et al. 2007 / Çergani et al. 2018): "A is used before B" in at least ORDER_PRECEDENCE of the distinct
  call patterns that use both, seen in at least ORDER_MIN_SUPPORT of them, and A appears in at least
  ORDER_REQUIRES of the complete example programs that use B. A is listed in B.called_after and taught before B
  within a stage. Only a *setup step* (also at least as widespread across example programs as B:
  CreateContext, not a widget that sits before End in one template) pulls A into B's stage. Each distinct
  pattern counts once (UP-Miner / PAM: patterns, not copies);
* lifecycle partners (Begin/End) and APIs the library groups together and that are always used together
  (NewFrame/Render) share a stage;
* the final order is a topological order of these constraints, ties broken by stage and score.
The roadmap planner owns the real curriculum; these are proposals.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Any, Iterable, Optional

from ..models import ApiRecord, Evidence
from ..evidence.usage import Usage
from ..util import short_name

STAGES = ("beginner", "intermediate", "advanced")

LIFECYCLE = {"open": ("close",), "connect": ("disconnect", "close"), "start": ("stop", "shutdown"),
             "begin": ("end", "commit", "rollback"), "acquire": ("release",), "lock": ("unlock",),
             "init": ("cleanup", "shutdown", "deinit", "free", "destroy", "terminate"),
             "initialize": ("finalize", "shutdown", "cleanup", "terminate"), "create": ("destroy", "free", "release"),
             "alloc": ("free",), "subscribe": ("unsubscribe",), "attach": ("detach",), "login": ("logout",),
             "push": ("pop",), "enter": ("exit", "leave"), "register": ("unregister", "deregister"),
             "__enter__": ("__exit__",), "__aenter__": ("__aexit__",)}


def lifecycle_counterparts(name: str) -> list[str]:
    """open_file -> close_file, openFile -> closeFile, curl_easy_init -> curl_easy_cleanup."""
    out = []
    for verb, cps in LIFECYCLE.items():
        if name == verb:
            out += list(cps)
            continue
        if verb.startswith("_"):
            continue
        for v, case in ((verb, str.lower), (verb.capitalize(), str.capitalize)):
            pat = re.compile(rf"(^|_){re.escape(v)}(?=_|$|[A-Z0-9])")
            if pat.search(name):
                out += [pat.sub(lambda m, c=cp: m.group(1) + case(c), name, count=1) for cp in cps]
    return out


# "start a new frame, you can submit any command from this point until Render()/EndFrame()" (imgui NewFrame):
# an opener whose own comment names its closing call. Only an opening verb counts: "valid after Render() and
# until the next call to NewFrame()" (GetDrawData) describes a lifetime, not a pair.
_UNTIL = re.compile(r"^\s*(?:start|begin|open|push|enter|acquire|lock)s?\b.*?\buntil\s+(?:the\s+next\s+call\s+to\s+)?"
                    r"(?:[A-Za-z_]\w*(?:::|\.))?([A-Za-z_]\w*)\s*\(\)", re.I | re.S)


def documented_closer(r: ApiRecord) -> Optional[str]:
    """Name of the call that closes what this API opens, when its own description says so (NewFrame -> Render)."""
    m = _UNTIL.search(r.purpose or r.doc or "")
    return m.group(1) if m else None


def match_names(names: Iterable[str], records: list[ApiRecord]) -> tuple[dict[str, ApiRecord], list[str]]:
    """Resolve names a person typed: qualified name (pandas.DataFrame.groupby), scoped name
    (DataFrame.groupby), or a short name (read_csv) when exactly one public record has it."""
    by_q = {r.qualified_name: r for r in records}
    by_scoped: dict[str, list[ApiRecord]] = defaultdict(list)
    by_short: dict[str, list[ApiRecord]] = defaultdict(list)
    for r in records:
        by_scoped[r.name].append(r)
        by_short[short_name(r.name)].append(r)
    found: dict[str, ApiRecord] = {}
    missing: list[str] = []
    for raw in names:
        name = raw.strip()
        if not name:
            continue
        cands = [by_q[name]] if name in by_q else by_scoped.get(name) or by_short.get(name) or []
        public = [c for c in cands if c.exported] or cands
        if len(public) == 1 or (public and len({c.qualified_name for c in public}) == 1):
            found[name] = public[0]
        elif public:                               # ambiguous short name: take the shallowest public one
            found[name] = min(public, key=lambda c: (c.module.count("."), c.parent != "", c.qualified_name))
        else:
            missing.append(name)
    return found, missing


class Ranker:
    """Proposes what a learner should study first. Three steps, each recorded in `selection_reasons`.

    1. Eligibility: public (really reachable from a public namespace), not deprecated, one record per
       API (overloads are one concept), evidence at or above `min_evidence`.
    2. Scoring, weights re-normalised over the signals that exist:
       * usage   - docs/tutorials/examples and the library's own tests are log-scaled and normalised
                   separately, then blended DOC_SHARE : 1-DOC_SHARE (tests over-represent internals and
                   test helpers). Classes are matched case-sensitively (`Index`, not the word "index"). When several APIs share a name
                   (DataFrame.groupby / Series.groupby / Index.groupby) the calls are attributed in
                   proportion to how much each owner class is used and how public it is, not split evenly.
       * docs    - quality of the documentation source.
       * role    - class / function / method / property / exception.
       * public  - why it is public and how deep the public name is (pandas.DataFrame beats
                   pandas.api.extensions.ExtensionArray).
       Testing utilities (modules named testing/_testing/...) are multiplied by TESTING_PENALTY.
    3. Selection: greedy by score; each further member of the same class is multiplied by MEMBER_DECAY
       (optional hard `per_class_cap`), a method name is taught once (on its most-used class), and a
       member's class is pulled in (within `limit`) as its prerequisite.
    Importance and stage are relative to the selected set; the planner owns the real curriculum.
    """
    LEVELS = {"weak": 0, "moderate": 1, "strong": 2}
    FOUND = {"class": 1.0, "function": 0.9, "method": 0.8, "property": 0.75, "enum": 0.6, "protocol": 0.3,
             "type_alias": 0.3, "constant": 0.2, "exception": 0.15}
    PUB = {"package_root": 1.0, "__all__": 0.95, "header": 1.0, "export_statement": 1.0,
           "public_modifier": 1.0, "interface_member": 1.0, "returned_by_export": 0.9, "public_module": 0.75,
           "source_fallback": 0.5}
    TEST_WEIGHT = 0.2          # only used to weigh owner classes when attributing shared names
    DOC_SHARE = 0.75           # share of the usage signal from docs/tutorials (rest: tests), if both exist
    DOC_FILES_FOR_FULL_SHARE = 15   # fewer doc files read -> docs get proportionally less of that share
    CLASS_KINDS = ("class", "enum", "exception")
    MEMBER_DECAY = 0.8         # soft per-class budget: k-th member x 0.8^(k x (1 - class usage score)),
                               # so pandas.DataFrame barely decays and a niche class decays fast
    COLLISION_FACTOR = 0.5     # member names shared with built-in str/list/dict/set methods: usage unreliable
    PY_BUILTIN_METHODS = frozenset(n for t in (str, list, dict, set, tuple, bytes) for n in dir(t)
                                   if not n.startswith("_"))
    TESTING_PENALTY = 0.35
    INHERITED_FACTOR = 0.6
    SIGNAL_NAMES = {"freq": "usage", "doc": "doc_quality", "found": "role", "pub": "public",
                    "prog": "program_coverage"}
    PROGRAM_WEIGHT = 0.2       # share of example programs using it (SpotWeb hotspots); needs MIN_PROGRAMS
    MIN_PROGRAMS = 3
    TESTING_PARTS = {"testing", "_testing", "tests", "test", "conftest", "test_utils", "testutils", "pytest_plugin"}
    ORDER_MIN_SUPPORT = 3      # weighted call patterns (1 + log2 copies each) that must show a pair
    ORDER_PRECEDENCE = 0.9     # share of those patterns in which A comes first
    ORDER_REQUIRES = 0.6       # ... and A appears in this share of the patterns that use B (A comes with B)
    PAIR_JACCARD = 0.85        # used together this consistently -> taught in the same stage
    SKELETON_COVERAGE = 0.9    # an opener/closer pair (Create/Destroy, Begin/End, NewFrame/Render) used by this share
    SKELETON_SHARE = 0.6       # of the example programs is the program's skeleton: reserved first, up to this
                               # share of `limit` (the learner's own picks come before it)

    def __init__(self, minutes_per_item: int = 15, freq_weight: float = 0.55, doc_weight: float = 0.15,
                 foundational_weight: float = 0.15, public_api_weight: float = 0.15,
                 per_class_cap: Optional[int] = None):
        self.minutes_per_item = max(5, int(minutes_per_item))
        self.w = {"freq": freq_weight, "doc": doc_weight, "found": foundational_weight, "pub": public_api_weight}
        self.per_class_cap = per_class_cap

    # ---- signals ---------------------------------------------------------------------
    @staticmethod
    def evidence_level(r: ApiRecord) -> str:
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types or r.doc_usage_count > 0:
            return "strong"
        if r.test_usage_count > 0 or types & {"docstring", "source_comment", "unverified_docs", "supplied_docs"}:
            return "moderate"
        return "weak"

    @staticmethod
    def doc_score(r: ApiRecord) -> float:
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types:
            return 1.0
        if types & {"docstring", "source_comment"}:
            return 0.6
        if types & {"unverified_docs", "supplied_docs"} or getattr(r, "group_doc", ""):
            return 0.4                              # incl. a section comment that explains it (imgui Begin/End)
        return 0.0

    def public_score(self, r: ApiRecord) -> float:
        if not r.exported:
            return 0.05
        depth = r.module.count(".") + r.module.count("::")
        return self.PUB.get(r.export_evidence, 0.5) * ((1.0, 0.85, 0.65)[depth] if depth < 3 else 0.5)

    OTHER_BUILTIN_METHODS = {
        "java": frozenset({"toString", "equals", "hashCode", "getClass", "compareTo", "contains", "isEmpty",
                           "size", "iterator", "stream", "forEach", "length", "charAt", "valueOf"}),
        "javascript": frozenset({"toString", "valueOf", "toJSON", "push", "map", "filter", "forEach", "slice",
                                 "join", "split", "replace", "then", "includes", "indexOf", "keys", "values",
                                 # EventEmitter / stream members every Node object has
                                 "on", "once", "off", "emit", "addListener", "removeListener", "removeAllListeners",
                                 "pipe", "write", "end", "close", "destroy", "catch", "finally"}),
        "cpp": frozenset({"size", "data", "begin", "end", "empty", "clear", "push_back", "c_str", "get",
                          "reset", "swap", "str"})}

    def doc_confidence(self, usage: "Usage") -> float:
        """How far to trust the docs signal: a README plus one guide is a thin sample in which a single mention
        would otherwise outweigh a hundred uses in tests. Supplied tutorials are trusted fully."""
        files = getattr(usage, "files", {}) or {}
        if files.get("tutorials_supplied") or "doc_files_read" not in files:
            return 1.0
        read = files["doc_files_read"] + files.get("package_description", 0)   # an installed package's README
        return min(1.0, read / self.DOC_FILES_FOR_FULL_SHARE)

    def name_collides(self, r: ApiRecord) -> bool:
        """A member called join/format/copy/toString is matched by every str.join / Object.toString call too."""
        if not r.parent:
            return False
        lang = r.api_id.split(":", 1)[0]
        names = self.PY_BUILTIN_METHODS if lang == "python" else self.OTHER_BUILTIN_METHODS.get(lang, frozenset())
        return short_name(r.name) in names

    @staticmethod
    def _inherited_public(r: ApiRecord) -> bool:
        """Inherited from a class of another package or built-in module (fs.ReadStream.pipe <- stream.Readable,
        .on <- events.EventEmitter): learners meet it there. A base inside the library itself (pandas NDFrame)
        does not count: DataFrame.head is where learners meet head()."""
        base = getattr(r, "inherited_from", "")
        if not base or not re.search(r"[.:/]", base):
            return False
        root, own = re.split(r"[.:/]", base)[0], re.split(r"[.:/]", r.module)[0]
        return root != own and not root.startswith("_")

    def is_testing(self, r: ApiRecord) -> bool:
        parts = set(re.split(r"\.|::|/", (r.defined_in or r.module).lower()))
        return bool(parts & self.TESTING_PARTS)

    def _counts(self, r: ApiRecord, bucket: Counter, receivers: Optional[set[str]] = None) -> float:
        exact = short_name(r.name)
        n = exact.lower()
        calls, toks, attrs = bucket.get(n, 0), bucket.get("tok:" + n, 0), bucket.get("attr:" + n, 0)
        if r.kind in ("class", "enum", "exception"):
            if exact[:1].isupper() and self._case_sensitive(bucket):
                return max(bucket.get("ccall:" + exact, 0), 0.5 * bucket.get("ctok:" + exact, 0))
            return max(calls, 0.5 * toks)   # lower-case class names, or a plain Counter from old callers
        if r.kind == "protocol":   # __iter__ / toString / equals: implemented, not called by name
            return 0.0
        if r.kind == "method":     # only `x.name(`: a bare `len(` / `format(` is not this method
            return bucket.get("mcall:" + exact, 0)
        if r.kind == "function" and not r.parent and receivers is not None:
            # requests.get( / pd.read_csv( / bare read_csv( -- but not session.get(, dict.get( or requests.Request(
            return bucket.get("fcall:" + exact, 0) + sum(bucket.get(f"qcall:{a}.{exact}", 0) for a in receivers)
        if r.kind == "property":
            return attrs
        if r.kind == "constant":
            return attrs + 0.5 * toks
        return calls

    def _case_sensitive(self, bucket: Counter) -> bool:
        """Does this counter carry case-sensitive class keys (a Usage, not a plain legacy Counter)?"""
        cache = self.__dict__.setdefault("_cs_cache", {})
        key = id(bucket)
        if key not in cache:
            cache[key] = any(k.startswith(("ctok:", "ccall:")) for k in bucket)
        return cache[key]

    @staticmethod
    def _concept_kind(r: ApiRecord) -> str:
        """Response.json() (a method) and Request.json (an attribute) are different things to learn."""
        return "attr" if r.kind in ("property", "constant") else "call"

    @classmethod
    def _concept(cls, r: ApiRecord) -> tuple[str, str]:
        return short_name(r.name).lower(), cls._concept_kind(r)

    @staticmethod
    def _example_sites(r: ApiRecord, usage: "Usage") -> list[tuple]:
        """Lines that show this API in use, most specific match first."""
        exact = short_name(r.name)
        n = exact.lower()
        if r.kind in ("class", "enum", "exception"):
            keys = [("ctok:" + exact, "name")]
        elif r.kind == "property":
            keys = [("attr:" + n, "attribute access")]
        elif r.kind == "method":
            keys = [("mcall:" + exact, "method call")]
        elif r.kind == "function" and not r.parent:
            last = (re.split(r"\.|::", r.module) or [""])[-1].lower()
            keys = [(f"qcall:{last}.{exact}", "qualified call"), ("fcall:" + exact, "call")]
        else:
            keys = [(n, "name")]
        out = []
        for key, how in keys:
            out += [tuple(s[:4]) + (how,) for s in usage.sites.get(key, []) if len(s) >= 4]
        return out

    def _attributed_usage(self, reps: list[ApiRecord], usage: "Usage") -> dict[int, tuple[float, float, float]]:
        """id(record) -> (doc uses, test uses, example programs) after attributing shared names to their
        likely owner."""
        self._cs_cache: dict[int, bool] = {}
        doc, test = (usage.doc, usage.test) if (usage.doc or usage.test) else (usage.counts, Counter())
        programs = getattr(usage, "programs", None) or Counter()

        def prog(r: ApiRecord, rc: Optional[set] = None) -> float:
            """Example programs using it: for a class, naming the type is using it (`ImGuiIO& io = ...`)."""
            exact = short_name(r.name)
            if r.kind in self.CLASS_KINDS and exact[:1].isupper():
                return max(programs.get("ccall:" + exact, 0), programs.get("ctok:" + exact, 0))
            return self._counts(r, programs, rc)
        groups: dict[tuple[str, str], list[ApiRecord]] = defaultdict(list)
        classes = {(r.module, r.name): r for r in reps if r.kind in self.CLASS_KINDS}
        for r in reps:       # `Div` the class, `div` the method and a `div` function are different things
            role = "class" if r.kind in self.CLASS_KINDS else "member" if r.parent else "top"
            groups[(short_name(r.name).lower(), role, self._concept_kind(r))].append(r)
        qualified = any(k.startswith("fcall:") for k in usage.counts)
        recv_cache: dict[str, set[str]] = {}

        def receivers(r: ApiRecord) -> Optional[set[str]]:
            if not qualified:
                return None
            parts = [p for p in re.split(r"\.|::", r.module) if p]
            key = r.module
            if key not in recv_cache:
                recv_cache[key] = (usage.receivers(parts[0]) if parts else set()) | \
                    ({parts[-1].lower()} if len(parts) > 1 else set())
            return recv_cache[key]

        def owner_use(r: ApiRecord) -> float:
            if not r.parent:
                return 1.0
            p = classes.get((r.module, r.parent))
            if p is None:
                return 1.0
            if usage.doc or usage.test:   # uncapped totals: how much each owner class is really used
                return 1.0 + self._counts(p, usage.counts)
            return 1.0 + self._counts(p, doc)

        out: dict[int, tuple[float, float]] = {}
        self._also_on: dict[int, list[str]] = {}
        for (_, role, _), members in groups.items():
            if role == "member" and len(members) > 1:
                # df.groupby / s.groupby / idx.groupby: one concept for a learner. The most-used owner
                # carries it with the full count; the others keep their proportional share.
                weights = [self.public_score(r) ** 8 * owner_use(r) for r in members]
                total = sum(weights) or 1.0
                best = max(range(len(members)), key=lambda i: (weights[i], -len(members[i].qualified_name)))
                for i, (r, w) in enumerate(zip(members, weights)):
                    share = 1.0 if i == best else w / total
                    out[id(r)] = (self._counts(r, doc) * share, self._counts(r, test) * share,
                                  prog(r) * share)
                ranked = sorted(range(len(members)), key=lambda i: -weights[i])
                self._also_on[id(members[best])] = [members[i].parent for i in ranked if i != best][:4]
                continue
            # public_score**8: two classes both called DataFrame -> pandas.DataFrame gets ~all the credit,
            # pandas.api.interchange.DataFrame a few percent
            weights = [self.public_score(r) ** 8 * owner_use(r) for r in members]
            total = sum(weights) or 1.0
            for r, w in zip(members, weights):
                rc = receivers(r)
                out[id(r)] = (self._counts(r, doc, rc) * w / total, self._counts(r, test, rc) * w / total,
                              prog(r, rc) * w / total)
        return out

    # ---- selection -------------------------------------------------------------------
    @staticmethod
    def partners(r: ApiRecord, by_key: dict) -> list[tuple[str, str]]:
        """Keys of the APIs that close what `r` opens: by name (open -> close, CreateContext -> DestroyContext)
        and by r's own description (NewFrame "... until Render()")."""
        sep = "::" if "::" in r.name or "::" in r.parent else "."
        names = lifecycle_counterparts(short_name(r.name))
        closer = documented_closer(r)
        if closer and closer not in names:
            names.append(closer)
        out = []
        for cp in names:
            k = (r.module, f"{r.parent}{sep}{cp}" if r.parent else cp)
            if k in by_key and k != (r.module, r.name) and k not in out:
                out.append(k)
        return out

    def select_core(self, records: list[ApiRecord], limit: int = 20, usage: Optional[Any] = None,
                    include_deprecated: bool = False, min_evidence: str = "weak",
                    include_private: bool = False, include: Iterable[str] = (),
                    exclude: Iterable[str] = (), favour: Optional[Any] = None) -> list[ApiRecord]:
        """`include`: names the learner asked for, placed first (their class comes with them).
        `exclude`: names never selected. Unknown names are reported in `self.last_unmatched`.
        `favour` (ranking.favour.Favour): goals, the mentor's document, centrality and level as extra signals;
        every scored record gets `score_breakdown` (each signal, its weight, the factors and the total)."""
        self.last_unmatched: list[str] = []
        self.last_excluded: list[ApiRecord] = []
        if limit <= 0 or not records:
            return []
        if isinstance(usage, Counter):
            usage = Usage(counts=usage)
        usage = usage or Usage()

        reps: dict[tuple[str, str], ApiRecord] = {}
        for r in records:                         # overloads / repeated declarations = one API
            if r.kind != "constructor":
                reps.setdefault((r.module, r.name), r)
        by_key = reps
        use = self._attributed_usage(list(reps.values()), usage)
        wanted, missing_in = match_names(include, list(reps.values()))
        dropped, missing_ex = match_names(exclude, list(reps.values()))
        self.last_unmatched = missing_in + missing_ex
        self.last_excluded = list(dropped.values())
        excluded = {(r.module, r.name) for r in dropped.values()}

        for r in reps.values():                   # stage 1: evidence
            d, t, _ = use[id(r)]
            r.doc_usage_count, r.test_usage_count = int(round(d)), int(round(t))
            r.usage_count = r.doc_usage_count + r.test_usage_count
            if not r.examples and r.usage_count:
                r.examples = [Evidence("usage_example", excerpt=line, source_path=p, line=ln, api_id=r.api_id,
                                       location=f"matched by {how} in {src}")
                              for p, ln, line, src, how in self._example_sites(r, usage)[:2]]
            r.evidence_level = self.evidence_level(r)

        any_public = any(r.exported for r in reps.values())
        floor = self.LEVELS.get(min_evidence, 0)
        pool = [r for r in reps.values()
                if (include_deprecated or not r.deprecated)
                and (include_private or r.exported or not any_public)
                and self.LEVELS[r.evidence_level] >= floor]

        max_doc = math.log1p(max((use[id(r)][0] for r in pool), default=0))
        max_test = math.log1p(max((use[id(r)][1] for r in pool), default=0))
        doc_share = self.DOC_SHARE * self.doc_confidence(usage)
        shares = {"doc": doc_share if max_doc else 0.0, "test": (1 - doc_share) if max_test else 0.0}
        share_total = sum(shares.values())
        weights = dict(self.w)
        if share_total == 0:
            weights["freq"] = 0.0
        n_programs = (getattr(usage, "files", {}) or {}).get("programs", 0)
        if n_programs >= self.MIN_PROGRAMS:      # SpotWeb: what most example programs use is where to start
            weights["prog"] = self.PROGRAM_WEIGHT
        if favour is not None:
            favour.prepare(list(reps.values()))
            weights.update(favour.active())
        total = sum(weights.values()) or 1.0

        def freq(r: ApiRecord) -> float:   # docs and tests normalised separately, then blended
            if not share_total:
                return 0.0
            d = math.log1p(use[id(r)][0]) / max_doc if max_doc else 0.0
            t = math.log1p(use[id(r)][1]) / max_test if max_test else 0.0
            return (shares["doc"] * d + shares["test"] * t) / share_total

        scored = []
        teach_of: dict[int, float] = {}
        self._constructed = {k[6:] for k, v in (usage.doc + usage.test).items() if k.startswith("ccall:") and v}
        self._constructed |= {k[4:] for k, v in usage.counts.items() if k.startswith("ccall:") and v}
        for r in pool:                            # stage 2: scoring
            parts = {"freq": freq(r), "doc": self.doc_score(r),
                     "prog": min(1.0, use[id(r)][2] / n_programs) if n_programs else 0.0,
                     "found": self.FOUND.get(r.kind, 0.5),
                     "pub": self.public_score(r)}
            if self.name_collides(r):             # `.join(` is mostly str.join: trust the count less
                parts["freq"] *= self.COLLISION_FACTOR
            if favour is not None:
                parts.update({k: v for k, v in favour.signals(r).items() if k in weights})
            s = sum(weights[k] * parts.get(k, 0.0) for k in weights) / total
            no_doc = total - weights.get("doc", 0.0)       # stage basis: everything except doc quality
            teach = (sum(weights[k] * parts.get(k, 0.0) for k in weights if k != "doc") / no_doc) if no_doc else s
            factors = {}
            if self.is_testing(r):
                s *= self.TESTING_PENALTY
                factors["testing"] = self.TESTING_PENALTY
            if self._inherited_public(r):         # taught on its own module's class (EventEmitter.on)
                s *= self.INHERITED_FACTOR
                factors["inherited"] = self.INHERITED_FACTOR
            if favour is not None:
                lf = favour.level_factor(r)
                if lf != 1.0:
                    s *= lf
                    factors["level"] = round(lf, 3)
            for f in factors.values():
                teach *= f
            teach_of[id(r)] = teach
            r.score_breakdown = {"signals": {self.SIGNAL_NAMES.get(k, k): round(parts.get(k, 0.0), 3) for k in weights},
                                 "weights": {self.SIGNAL_NAMES.get(k, k): round(w / total, 3)
                                             for k, w in weights.items() if w},
                                 "factors": factors, "score": round(s, 4), "stage_score": round(teach, 4)}
            scored.append((s, r))
        scored.sort(key=lambda p: (-p[0], p[1].qualified_name, p[1].signature))
        score_of = {id(r): s for s, r in scored}

        # stage 3: greedy selection. Each further member of a class decays by MEMBER_DECAY, so a dominant
        # class (pandas.DataFrame) can take many slots while one well-documented niche class cannot.
        chosen: list[ApiRecord] = []
        picked: set[tuple[str, str]] = set()
        per_parent: Counter = Counter()
        pulled_in: dict[tuple[str, str], str] = {}
        concepts: set[tuple[str, str]] = set()    # member names (call / attribute) already taught on some class
        requested: set[tuple[str, str]] = set()
        for r in wanted.values():                 # learner's picks first, whatever their score
            k = (r.module, r.name)
            if k in excluded or k in picked:
                continue
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None and (p.module, p.name) not in picked and (p.module, p.name) not in excluded:
                picked.add((p.module, p.name))
                chosen.append(p)
                pulled_in[(p.module, p.name)] = r.name
            if p is not None:
                per_parent[(p.module, p.name)] += 1
                concepts.add(self._concept(r))
            picked.add(k)
            requested.add(k)
            chosen.append(r)
        cands = [(s, r) for s, r in scored[: max(50, 30 * limit)] if (r.module, r.name) not in excluded]
        in_pool = {(r.module, r.name) for r in pool}
        coverage_of = lambda r: (use[id(r)][2] / n_programs) if n_programs and id(r) in use else 0.0  # noqa: E731
        partner_reason: dict[tuple[str, str], str] = {}

        opener_of: dict[tuple[str, str], tuple[str, str]] = {}   # Render -> NewFrame, End -> Begin
        for _, r in cands:
            for pk in self.partners(r, by_key):
                opener_of.setdefault(pk, (r.module, r.name))

        def free_partner(r: ApiRecord) -> Optional[ApiRecord]:
            """The partner of r that can still be added (taught together, counted in `limit`): its closer, or the
            opener when r is the closing half."""
            keys = self.partners(r, by_key)
            if (r.module, r.name) in opener_of:
                keys = keys + [opener_of[(r.module, r.name)]]
            for pk in keys:
                c = by_key[pk]
                if pk not in excluded and (include_deprecated or not c.deprecated):
                    return None if pk in picked else c
            return None

        def take(r: ApiRecord, partner: Optional[ApiRecord]) -> None:
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None:
                pk = (p.module, p.name)
                if pk not in picked and pk not in excluded:
                    picked.add(pk)
                    chosen.append(p)
                    pulled_in[pk] = r.name
                per_parent[pk] += 1
                concepts.add(self._concept(r))
            picked.add((r.module, r.name))
            chosen.append(r)
            if partner is not None and (partner.module, partner.name) not in picked:
                picked.add((partner.module, partner.name))
                chosen.append(partner)
                closes = (partner.module, partner.name) in self.partners(r, by_key)
                partner_reason[(partner.module, partner.name)] = (r.name, closes)

        def room_for(r: ApiRecord, partner: Optional[ApiRecord]) -> int:
            p = by_key.get((r.module, r.parent)) if r.parent else None
            return 1 + (p is not None and (p.module, p.name) not in picked) + (partner is not None)

        # the program's skeleton first: opener/closer pairs nearly every example program uses
        skeleton: set[tuple[str, str]] = set()
        if n_programs >= self.MIN_PROGRAMS:
            bundles, seen_b = [], set()
            for s, r in cands:
                if r.kind in self.CLASS_KINDS or coverage_of(r) < self.SKELETON_COVERAGE:
                    continue
                for pk in self.partners(r, by_key):
                    c = by_key[pk]
                    pair = frozenset(((r.module, r.name), pk))
                    if pk in in_pool and pk not in excluded and pair not in seen_b and \
                            coverage_of(c) >= self.SKELETON_COVERAGE and (include_deprecated or not c.deprecated):
                        seen_b.add(pair)
                        bundles.append((max(s, score_of.get(id(c), 0.0)), r, c))
                        break
            budget = len(chosen) + math.ceil(limit * self.SKELETON_SHARE)
            for _, r, c in sorted(bundles, key=lambda b: -b[0]):
                if (r.module, r.name) in picked or (c.module, c.name) in picked:
                    continue
                if len(chosen) + room_for(r, c) > min(limit, budget):
                    continue
                take(r, c)
                skeleton |= {(r.module, r.name), (c.module, c.name)}

        skipped: set[tuple[str, str]] = set()
        while len(chosen) < limit:
            best, best_s = None, 0.0
            for s, r in cands:
                k = (r.module, r.name)
                if k in picked or k in skipped or (r.parent and self._concept(r) in concepts):
                    continue
                p = by_key.get((r.module, r.parent)) if r.parent else None
                if p is not None:
                    pk = (p.module, p.name)
                    if self.per_class_cap and per_parent[pk] >= self.per_class_cap:
                        continue
                    s *= self.MEMBER_DECAY ** (per_parent[pk] * (1.0 - freq(p)))
                if s > best_s:
                    best, best_s = r, s
            if best is None:
                break
            partner = free_partner(best)
            if len(chosen) + room_for(best, partner) > limit:   # Begin without End is not a lesson
                skipped.add((best.module, best.name))
                continue
            take(best, partner)

        n_sel = len(chosen)
        stage_idx: dict[tuple[str, str], int] = {}
        by_teach = sorted(range(n_sel), key=lambda i: (-teach_of.get(id(chosen[i]), 0.0), i))
        teach_rank = {id(chosen[i]): pos for pos, i in enumerate(by_teach)}
        # "ranked #N" is the score rank: the skeleton is reserved first, which is a reason, not a score
        score_rank = {id(r): i for i, r in enumerate(sorted(chosen, key=lambda r: (-score_of.get(id(r), 0.0),
                                                                                    r.qualified_name)))}
        for rank, r in enumerate(chosen):
            k = (r.module, r.name)
            r.importance = max(1, 5 - (5 * rank) // max(n_sel, 1))
            t = teach_rank[id(r)]
            stage_idx[k] = 0 if k in requested or t < n_sel * 0.4 else 1 if t < n_sel * 0.75 else 2
            if self.is_testing(r) or r.kind == "exception":
                stage_idx[k] = 2
            r.selection_reasons = (["requested by the learner"] if k in requested else []) + \
                ([f"prerequisite: class of {pulled_in[k]}"] if k in pulled_in else []) + \
                ([f"lifecycle partner of {partner_reason[k][0]}: teaches correct cleanup" if partner_reason[k][1]
                  else f"opens what {partner_reason[k][0]} closes: taught as a pair"]
                 if k in partner_reason else []) + \
                ([f"program skeleton: opener/closer pair used in {coverage_of(r):.0%} of the example programs"]
                 if k in skeleton else []) + \
                self._reasons(r, score_rank[id(r)] + 1, score_of.get(id(r)))
        for r in chosen:                          # a class is taught no later than its first member
            if r.parent and (r.module, r.parent) in stage_idx:
                pk = (r.module, r.parent)
                stage_idx[(r.module, r.name)] = max(stage_idx[(r.module, r.name)], stage_idx[pk])
        for r in chosen:
            kids = [stage_idx[(c.module, c.name)] for c in chosen if c.parent == r.name and c.module == r.module]
            if kids:
                stage_idx[(r.module, r.name)] = min(stage_idx[(r.module, r.name)], min(kids))

        result = list(chosen)
        for r in list(result):                    # lifecycle partners (open -> close): taught together
            for ck in self.partners(r, by_key):
                cand = by_key[ck]
                if ck in stage_idx:                                          # both chosen: same stage
                    k1, k2 = (r.module, r.name), ck
                    stage_idx[k1] = stage_idx[k2] = min(stage_idx[k1], stage_idx[k2])
                    break
                # selection already adds partners within `limit`; only the learner's own picks can still lack
                # one, and then only while there is room
                if ck not in picked and ck not in excluded and len(result) < limit and \
                        (include_deprecated or not cand.deprecated):
                    picked.add((cand.module, cand.name))
                    stage_idx[(cand.module, cand.name)] = stage_idx[(r.module, r.name)]
                    cand.importance = r.importance
                    cand.selection_reasons = [f"lifecycle partner of {r.name}: teaches correct cleanup"] + \
                        self._reasons(cand, None, None)
                    result.append(cand)
                    break
        keys = {(r.module, r.name) for r in result}
        n_prog = (getattr(usage, "files", {}) or {}).get("programs", 0)
        coverage = {(r.module, r.name): (use[id(r)][2] / n_prog if n_prog and id(r) in use else 0.0)
                    for r in result}
        edges, setup, pairs, support, position = self._mine_order(result, usage, coverage)
        self.last_order = {"patterns": support, "edges": sum(len(v) for v in edges.values()),
                           "setup_edges": sum(len(v) for v in setup.values()), "pairs": len(pairs)}
        must: dict[tuple, set] = defaultdict(set)       # a -> {b}: a is taught no later stage than b
        openers: set[tuple] = set()                     # the opening half of a pair taught together
        for a, bs in setup.items():
            must[a] |= bs
        for r in result:
            if r.parent and (r.module, r.parent) in keys:
                must[(r.module, r.parent)].add((r.module, r.name))
            if r.kind not in self.CLASS_KINDS and r.return_type:   # GetIO() -> ImGuiIO&: met with the call
                for c in result:                       # (parameter types would drag every option class ahead of
                    if c.kind in self.CLASS_KINDS and c is not r and not c.parent and \
                            re.search(rf"\b{re.escape(short_name(c.name))}\b", r.return_type):   # fmt::print)
                        must[(c.module, c.name)].add((r.module, r.name))
            for ck in self.partners(r, by_key):        # open before close, Create before Destroy, NewFrame/Render
                if ck in keys:
                    must[(r.module, r.name)].add(ck)
                    pairs.add(frozenset(((r.module, r.name), ck)))
                    openers.add((r.module, r.name))
        for _ in range(len(result) + 1):               # fixpoint: prerequisites and pairs never later
            changed = False
            for a, bs in must.items():
                for b in bs:
                    if stage_idx[a] > stage_idx[b]:
                        stage_idx[a], changed = stage_idx[b], True
            for pair in pairs:
                low = min(stage_idx[k] for k in pair)
                for k in pair:
                    if stage_idx[k] != low:
                        stage_idx[k], changed = low, True
            if not changed:
                break
        for r in result:
            r.stage = STAGES[stage_idx[(r.module, r.name)]]
            k = (r.module, r.name)
            before = self._reduce({a for a, bs in edges.items() if k in bs}, edges)
            r.called_after = sorted(by_key[a].qualified_name for a in before)
            # what a topic really needs first: an opener whose span this API lives in (Begin inside
            # NewFrame/Render), not every call that happens to sit above it in the template
            r.requires = sorted(by_key[a].qualified_name for a, bs in edges.items()
                                if k in bs and a in openers and a != k)
            if before:
                shares = [self._edge_share.get((a, k)) for a in sorted(before)]
                txt = ", ".join(f"{short_name(by_key[a].name)} ({sh[0]:.0%} of {sh[1]:.0f})" if sh else
                                short_name(by_key[a].name) for a, sh in zip(sorted(before), shares))
                r.selection_reasons.append(f"used after {txt} in the library's examples "
                                           "(share of the weighted call patterns using both that show this order)")
            r.minutes = self._estimate_minutes(r)

        rank_of = {id(r): i for i, r in enumerate(result)}
        node = {(r.module, r.name): r for r in result}
        after: dict[tuple, set] = defaultdict(set)     # ordering: stage constraints + mined order within a stage
        for src in (must, edges):
            for a, bs in src.items():
                for b in bs:
                    if a in node and b in node and a != b and stage_idx[a] <= stage_idx[b]:
                        after[a].add(b)
        indeg = {k: 0 for k in node}
        for a, bs in after.items():
            for b in bs:
                indeg[b] += 1
        ordered: list[ApiRecord] = []
        left = set(node)

        def prio(k: tuple) -> tuple:   # the learner's picks first; then by stage, following the example programs
            return k not in requested, stage_idx[k], position.get(k, 2.0), rank_of[id(node[k])]
        while left:                                    # Kahn's algorithm; a cycle is broken at its best node
            ready = [k for k in left if indeg[k] == 0] or [min(left, key=prio)]
            k = min(ready, key=prio)
            left.discard(k)
            ordered.append(node[k])
            for b in after.get(k, ()):
                if b in left:
                    indeg[b] = max(0, indeg[b] - 1)
        return ordered

    def _mine_order(self, result: list[ApiRecord], usage: "Usage",
                    coverage: dict) -> tuple[dict, dict, set, int, dict]:
        """(order edges a -> {b}, setup edges a -> {b}, pairs, number of distinct call patterns, median position).
        Median position (0 = first, 1 = last) is taken over complete programs only, so "within a stage, follow
        the example program" is possible; APIs never seen in a program have none.

        Patterns are the first-use orders of the selected names in each example program / code block; a
        distinct pattern weighs 1 + log2(its copies). a -> b (order) when a comes first in >= ORDER_PRECEDENCE
        of the weight of the patterns using both (at least ORDER_MIN_SUPPORT of weight) and a appears in
        >= ORDER_REQUIRES of the weight of the *complete programs* using b: a docs snippet that shows Begin()
        without CreateContext() leaves the setup out, it does not prove Begin works without it. A setup edge
        also needs a to be at least as widespread across example programs as b (CreateContext is in every
        program; Checkbox merely sits before End in one template): only setup edges pull a into b's stage."""
        names: dict[str, list[tuple]] = defaultdict(list)
        for r in result:
            names[short_name(r.name)].append((r.module, r.name))
        unique = {n: ks[0] for n, ks in names.items() if len(ks) == 1 and len(n) > 1}
        rec = {(r.module, r.name): r for r in result}
        # types keep a position (taught where programs first name them) but form no order edges: naming a type
        # (`ImVec4 clear_color = ...`) is not a step that comes "after" a call
        is_type = {n for n, k in unique.items() if rec[k].kind in self.CLASS_KINDS}
        seen_pat: dict[tuple, list] = {}               # pattern -> [is a complete program, copies]
        for seq in getattr(usage, "sequences", []) or []:
            names_ = seq.get("names", []) if isinstance(seq, dict) else seq
            pat = tuple(n for n in names_ if n in unique)
            if len(pat) >= 2:
                prog = bool(seq.get("program")) if isinstance(seq, dict) else False
                entry = seen_pat.setdefault(pat, [False, 0])
                entry[0], entry[1] = entry[0] or prog, entry[1] + 1
        # each distinct pattern weighs 1 + log2(copies): the template 20 programs share outweighs the one
        # program that defines its cleanup above its main loop, but copies cannot swamp the evidence
        w_co: Counter = Counter()
        w_co_prog: Counter = Counter()
        w_present: Counter = Counter()
        w_present_prog: Counter = Counter()
        first: Counter = Counter()
        positions: dict[str, list] = defaultdict(list)
        for pat, (prog, copies) in seen_pat.items():
            w = 1.0 + math.log2(copies)
            for n in pat:
                w_present[n] += w
            if prog:
                for i, n in enumerate(pat):
                    w_present_prog[n] += w
                    positions[n] += [i / (len(pat) - 1)] * min(copies, 8)
            for i, a in enumerate(pat):
                for b in pat[i + 1:]:
                    w_co[frozenset((a, b))] += w
                    first[(a, b)] += w
                    if prog:
                        w_co_prog[frozenset((a, b))] += w
        edges: dict[tuple, set] = defaultdict(set)
        setup: dict[tuple, set] = defaultdict(set)
        pairs: set = set()
        self._edge_share: dict[tuple, tuple[float, float]] = {}   # (a, b) -> (share a comes first, weight)
        for pair, wn in w_co.items():
            if wn < self.ORDER_MIN_SUPPORT:                 # weighted: one program alone (w=1) is not enough;
                continue                                    # a template 12 programs share (w=4.6) is
            a, b = sorted(pair)
            if a in is_type or b in is_type:
                continue
            for x, y in ((a, b), (b, a)):
                if first[(x, y)] / wn < self.ORDER_PRECEDENCE:
                    continue
                with_y = w_co_prog[pair] / w_present_prog[y] if w_present_prog[y] else wn / w_present[y]
                if with_y < self.ORDER_REQUIRES:
                    continue
                kx, ky = unique[x], unique[y]
                edges[kx].add(ky)
                self._edge_share[(kx, ky)] = (first[(x, y)] / wn, wn)
                if coverage.get(kx, 0.0) >= coverage.get(ky, 0.0) - 1e-9 and with_y >= self.ORDER_PRECEDENCE:
                    setup[kx].add(ky)
            ka, kb = unique[a], unique[b]
            if wn / (w_present[a] + w_present[b] - wn) >= self.PAIR_JACCARD and self._same_section(rec[ka], rec[kb]):
                pairs.add(frozenset((ka, kb)))
        position = {unique[n]: sorted(v)[len(v) // 2] for n, v in positions.items() if v}   # median
        return edges, setup, pairs, len(seen_pat), position

    @staticmethod
    def _same_section(ra: ApiRecord, rb: ApiRecord) -> bool:
        """Always used together *and* placed together by the library (same class, or the same section of its
        header): NewFrame/Render in imgui's "Main". Two widgets that happen to sit in one demo template are not."""
        if ra.parent or rb.parent:
            return ra.parent == rb.parent and ra.module == rb.module
        ga, gb = getattr(ra, "group", ""), getattr(rb, "group", "")
        return bool(ga) and ga == gb

    @staticmethod
    def _reduce(preds: set, edges: dict) -> set:
        """Transitive reduction of one node's predecessors: drop A when A -> C and C is also a predecessor."""
        def reaches(a: tuple, b: tuple, seen: set) -> bool:
            for c in edges.get(a, ()):
                if c == b or (c not in seen and (seen.add(c) or reaches(c, b, seen))):
                    return True
            return False
        return {a for a in preds if not any(c != a and reaches(a, c, set()) for c in preds)}

    def _reasons(self, r: ApiRecord, rank: Optional[int], score: Optional[float]) -> list[str]:
        out = [f"ranked #{rank} (score {score:.2f})" if rank and score is not None else f"ranked #{rank}"] if rank else []
        if r.doc_usage_count or r.test_usage_count:
            out.append(f"used {r.doc_usage_count}x in docs/tutorials/examples, {r.test_usage_count}x in tests")
        else:
            out.append("no usage found in docs, examples or tests")
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types:
            out.append("described in trusted official documentation")
        elif types & {"docstring", "source_comment"}:
            out.append("documented in source")
        elif types & {"unverified_docs", "supplied_docs"}:
            out.append("mentioned in documentation from an unverified source")
        if r.exported and r.export_evidence:
            where = f" as {r.qualified_name}" if r.defined_in and r.defined_in != r.module else ""
            out.append(f"public ({r.export_evidence}){where}")
        elif not r.exported:
            out.append("NOT PUBLIC: not reachable from a public namespace")
        if r.inherited_from:
            out.append(f"inherited from {r.inherited_from}")
        also = getattr(self, "_also_on", {}).get(id(r))
        if also:
            out.append(f"same method also on {', '.join(also)}: taught once, here")
        if r.kind == "class" and r.constructors and short_name(r.name) in getattr(self, "_constructed", set()):
            out.append("entry point: users construct it directly")   # seen constructed in docs/examples
        if self.is_testing(r):
            out.append("testing utility: deprioritised for learners")
        if self.name_collides(r):
            out.append("name also used by built-in/standard methods: usage count trusted at 50%")
        if r.evidence_level == "weak":
            out.append("WEAK EVIDENCE: declaration only, no docs or usage found")
        return out

    def _estimate_minutes(self, r: ApiRecord) -> int:
        params = 0 if r.kind in self.CLASS_KINDS else len(r.parameters)    # a class's are its constructor's
        complexity = params + 2 * len(r.prerequisites) + (2 if r.kind == "class" else 0)
        return max(5, min(60, self.minutes_per_item + 3 * complexity))
