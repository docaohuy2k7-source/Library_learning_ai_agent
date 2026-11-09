"""Select and order core APIs: evidence filter first, then transparent scoring with written reasons.

Signals: real usage (docs/tutorials/examples, and with a smaller share the library's own tests),
documentation source quality (not length), structural role, and *why and how deeply* the item is public.
Weights are re-normalised over the signals that exist. Importance and stage are relative to the selected
set. Enclosing classes and lifecycle partners (open -> close) are added with an explicit reason.
The roadmap planner owns the real curriculum; these are proposals.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from typing import Any, Iterable, Optional

from .models import ApiRecord, Evidence
from .usage import Usage
from .util import short_name

STAGES = ("beginner", "intermediate", "advanced")

LIFECYCLE = {"open": ("close",), "connect": ("disconnect", "close"), "start": ("stop", "shutdown"),
             "begin": ("end", "commit", "rollback"), "acquire": ("release",), "lock": ("unlock",),
             "init": ("cleanup", "shutdown", "deinit", "free", "destroy", "terminate"),
             "initialize": ("finalize", "shutdown", "cleanup", "terminate"), "create": ("destroy", "free", "release"),
             "alloc": ("free",), "subscribe": ("unsubscribe",), "attach": ("detach",), "login": ("logout",),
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
    TESTING_PARTS = {"testing", "_testing", "tests", "test", "conftest", "test_utils", "testutils", "pytest_plugin"}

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
        return 0.4 if types & {"unverified_docs", "supplied_docs"} else 0.0

    def public_score(self, r: ApiRecord) -> float:
        if not r.exported:
            return 0.05
        depth = r.module.count(".") + r.module.count("::")
        return self.PUB.get(r.export_evidence, 0.5) * ((1.0, 0.85, 0.65)[depth] if depth < 3 else 0.5)

    OTHER_BUILTIN_METHODS = {
        "java": frozenset({"toString", "equals", "hashCode", "getClass", "compareTo", "contains", "isEmpty",
                           "size", "iterator", "stream", "forEach", "length", "charAt", "valueOf"}),
        "javascript": frozenset({"toString", "valueOf", "toJSON", "push", "map", "filter", "forEach", "slice",
                                 "join", "split", "replace", "then", "includes", "indexOf", "keys", "values"}),
        "cpp": frozenset({"size", "data", "begin", "end", "empty", "clear", "push_back", "c_str", "get",
                          "reset", "swap", "str"})}

    def doc_confidence(self, usage: "Usage") -> float:
        """How far to trust the docs signal: a README plus one guide is a thin sample in which a single mention
        would otherwise outweigh a hundred uses in tests. Supplied tutorials are trusted fully."""
        files = getattr(usage, "files", {}) or {}
        if files.get("tutorials_supplied") or "doc_files_read" not in files:
            return 1.0
        return min(1.0, files["doc_files_read"] / self.DOC_FILES_FOR_FULL_SHARE)

    def name_collides(self, r: ApiRecord) -> bool:
        """A member called join/format/copy/toString is matched by every str.join / Object.toString call too."""
        if not r.parent:
            return False
        lang = r.api_id.split(":", 1)[0]
        names = self.PY_BUILTIN_METHODS if lang == "python" else self.OTHER_BUILTIN_METHODS.get(lang, frozenset())
        return short_name(r.name) in names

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
            return bucket.get("mcall:" + n, 0)
        if r.kind == "function" and not r.parent and receivers is not None:
            # requests.get( / pd.read_csv( / bare read_csv( -- but not session.get( or dict.get(
            return bucket.get("fcall:" + n, 0) + sum(bucket.get(f"qcall:{a}.{n}", 0) for a in receivers)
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
            keys = [("mcall:" + n, "method call")]
        elif r.kind == "function" and not r.parent:
            last = (re.split(r"\.|::", r.module) or [""])[-1].lower()
            keys = [(f"qcall:{last}.{n}", "qualified call"), ("fcall:" + n, "call")]
        else:
            keys = [(n, "name")]
        out = []
        for key, how in keys:
            out += [tuple(s[:4]) + (how,) for s in usage.sites.get(key, []) if len(s) >= 4]
        return out

    def _attributed_usage(self, reps: list[ApiRecord], usage: "Usage") -> dict[int, tuple[float, float]]:
        """id(record) -> (doc uses, test uses) after attributing shared names to their likely owner."""
        self._cs_cache: dict[int, bool] = {}
        doc, test = (usage.doc, usage.test) if (usage.doc or usage.test) else (usage.counts, Counter())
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
                    out[id(r)] = (self._counts(r, doc) * share, self._counts(r, test) * share)
                ranked = sorted(range(len(members)), key=lambda i: -weights[i])
                self._also_on[id(members[best])] = [members[i].parent for i in ranked if i != best][:4]
                continue
            # public_score**8: two classes both called DataFrame -> pandas.DataFrame gets ~all the credit,
            # pandas.api.interchange.DataFrame a few percent
            weights = [self.public_score(r) ** 8 * owner_use(r) for r in members]
            total = sum(weights) or 1.0
            for r, w in zip(members, weights):
                rc = receivers(r)
                out[id(r)] = (self._counts(r, doc, rc) * w / total, self._counts(r, test, rc) * w / total)
        return out

    # ---- selection -------------------------------------------------------------------
    def select_core(self, records: list[ApiRecord], limit: int = 20, usage: Optional[Any] = None,
                    include_deprecated: bool = False, min_evidence: str = "weak",
                    include_private: bool = False, include: Iterable[str] = (),
                    exclude: Iterable[str] = ()) -> list[ApiRecord]:
        """`include`: names the learner asked for, placed first (their class comes with them).
        `exclude`: names never selected. Unknown names are reported in `self.last_unmatched`."""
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
            d, t = use[id(r)]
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
        total = sum(weights.values()) or 1.0

        def freq(r: ApiRecord) -> float:   # docs and tests normalised separately, then blended
            if not share_total:
                return 0.0
            d = math.log1p(use[id(r)][0]) / max_doc if max_doc else 0.0
            t = math.log1p(use[id(r)][1]) / max_test if max_test else 0.0
            return (shares["doc"] * d + shares["test"] * t) / share_total

        scored = []
        for r in pool:                            # stage 2: scoring
            parts = {"freq": freq(r), "doc": self.doc_score(r),
                     "found": self.FOUND.get(r.kind, 0.5),
                     "pub": self.public_score(r)}
            if self.name_collides(r):             # `.join(` is mostly str.join: trust the count less
                parts["freq"] *= self.COLLISION_FACTOR
            s = sum(weights[k] * parts[k] for k in parts) / total
            if self.is_testing(r):
                s *= self.TESTING_PENALTY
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
        while len(chosen) < limit:
            best, best_s = None, 0.0
            for s, r in cands:
                if (r.module, r.name) in picked or (r.parent and self._concept(r) in concepts):
                    continue
                p = by_key.get((r.module, r.parent)) if r.parent else None
                if p is not None:
                    pk = (p.module, p.name)
                    if self.per_class_cap and per_parent[pk] >= self.per_class_cap:
                        continue
                    if pk not in picked and len(chosen) + 2 > limit:
                        continue
                    s *= self.MEMBER_DECAY ** (per_parent[pk] * (1.0 - freq(p)))
                if s > best_s:
                    best, best_s = r, s
            if best is None:
                break
            p = by_key.get((best.module, best.parent)) if best.parent else None
            if p is not None:
                pk = (p.module, p.name)
                if pk not in picked and pk not in excluded:
                    picked.add(pk)
                    chosen.append(p)
                    pulled_in[pk] = best.name
                per_parent[pk] += 1
                concepts.add(self._concept(best))
            picked.add((best.module, best.name))
            chosen.append(best)

        n_sel = len(chosen)
        stage_idx: dict[tuple[str, str], int] = {}
        for rank, r in enumerate(chosen):
            k = (r.module, r.name)
            r.importance = max(1, 5 - (5 * rank) // max(n_sel, 1))
            stage_idx[k] = 0 if rank < n_sel * 0.4 else 1 if rank < n_sel * 0.75 else 2
            if self.is_testing(r) or r.kind == "exception":
                stage_idx[k] = 2
            r.selection_reasons = (["requested by the learner"] if k in requested else []) + \
                ([f"prerequisite: class of {pulled_in[k]}"] if k in pulled_in else []) + \
                self._reasons(r, rank + 1, score_of.get(id(r)))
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
            sep = "::" if "::" in r.name or "::" in r.parent else "."
            for cp in lifecycle_counterparts(short_name(r.name)):
                cand = by_key.get((r.module, f"{r.parent}{sep}{cp}" if r.parent else cp))
                if cand is not None and (cand.module, cand.name) not in picked and \
                        (include_deprecated or not cand.deprecated):
                    picked.add((cand.module, cand.name))
                    stage_idx[(cand.module, cand.name)] = stage_idx[(r.module, r.name)]
                    cand.importance = r.importance
                    cand.selection_reasons = [f"lifecycle partner of {r.name}: teaches correct cleanup"] + \
                        self._reasons(cand, None, None)
                    result.append(cand)
                    break
        for r in result:
            r.stage = STAGES[stage_idx[(r.module, r.name)]]
            r.minutes = self._estimate_minutes(r)

        rank_of = {id(r): i for i, r in enumerate(result)}
        ordered, emitted = [], set()

        def emit(r: ApiRecord) -> None:
            if (r.module, r.name) in emitted:
                return
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None and (p.module, p.name) in picked:
                emit(p)
            emitted.add((r.module, r.name))
            ordered.append(r)
        for r in sorted(result, key=lambda r: (stage_idx[(r.module, r.name)], rank_of[id(r)])):
            emit(r)
        return ordered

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
        if r.kind == "class" and r.constructors:
            out.append("entry point: users construct it directly")
        if self.is_testing(r):
            out.append("testing utility: deprioritised for learners")
        if self.name_collides(r):
            out.append("name also used by built-in/standard methods: usage count trusted at 50%")
        if r.evidence_level == "weak":
            out.append("WEAK EVIDENCE: declaration only, no docs or usage found")
        return out

    def _estimate_minutes(self, r: ApiRecord) -> int:
        complexity = len(r.parameters) + 2 * len(r.prerequisites) + (2 if r.kind == "class" else 0)
        return max(5, min(60, self.minutes_per_item + 3 * complexity))
