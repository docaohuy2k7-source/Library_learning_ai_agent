"""Select and order core APIs: evidence filter first, then transparent scoring with written reasons.

Signals: real usage (tests/examples/tutorials), documentation source quality (not length), structural
role, and *why* the item is public. Weights are re-normalised over the signals that exist. Importance
and stage are relative to the selected set. Enclosing classes and lifecycle partners (open -> close)
are added with an explicit reason. The roadmap planner owns the real curriculum; these are proposals.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Optional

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
    """open_file -> close_file, openFile -> closeFile, Begin -> End, curl_easy_init -> curl_easy_cleanup."""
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


class Ranker:
    LEVELS = {"weak": 0, "moderate": 1, "strong": 2}
    FOUND = {"class": 1.0, "enum": 0.7, "function": 0.75, "method": 0.45, "protocol": 0.4,
             "property": 0.3, "type_alias": 0.3, "constant": 0.2}
    PUB = {"package_root": 1.0, "__all__": 1.0, "header": 1.0, "export_statement": 1.0,
           "public_modifier": 1.0, "interface_member": 1.0, "public_module": 0.7, "source_fallback": 0.5}

    def __init__(self, minutes_per_item: int = 15, freq_weight: float = 0.45, doc_weight: float = 0.25,
                 foundational_weight: float = 0.20, public_api_weight: float = 0.10):
        self.minutes_per_item = max(5, int(minutes_per_item))
        self.w = {"freq": freq_weight, "doc": doc_weight, "found": foundational_weight, "pub": public_api_weight}

    # ---- evidence ----------------------------------------------------------------------
    @staticmethod
    def evidence_level(r: ApiRecord) -> str:
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types or r.usage_count > 0 or r.examples:
            return "strong"
        if types & {"docstring", "source_comment", "unverified_docs", "supplied_docs"}:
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

    # ---- selection ---------------------------------------------------------------------
    def select_core(self, records: list[ApiRecord], limit: int = 20, usage: Optional[Any] = None,
                    include_deprecated: bool = False, min_evidence: str = "weak") -> list[ApiRecord]:
        if limit <= 0 or not records:
            return []
        if isinstance(usage, Counter):
            usage = Usage(counts=usage)
        usage = usage or Usage()
        share = Counter(short_name(r.name).lower() for r in records)

        def qualified_key(r: ApiRecord) -> str:
            """q:scope.name for ImGui::Begin / json.dumps style calls (scope = namespace, module or class)."""
            scope = r.parent or r.module
            last = short_name(scope).lower() if scope else ""
            return f"q:{last}.{short_name(r.name).lower()}" if last else ""

        def use(r: ApiRecord) -> float:
            n = short_name(r.name).lower()
            q = usage.counts.get(qualified_key(r), 0) if r.kind not in ("class", "enum") else 0
            if q:
                return float(q)            # exact: the call names this record's scope
            calls, toks = usage.counts.get(n, 0), usage.counts.get("tok:" + n, 0)
            return (max(calls, 0.5 * toks) if r.kind in ("class", "enum") else calls) / share[n]

        # stage 1: evidence. Examples come from exact qualified calls, or from the bare name when unique.
        for r in records:
            n = short_name(r.name).lower()
            r.usage_count = int(round(use(r)))
            if not r.examples:
                qk = qualified_key(r)
                if qk and usage.sites.get(qk) and r.kind not in ("class", "enum"):
                    sites, how = usage.sites[qk], "matched by qualified call"
                elif share[n] == 1:
                    sites, how = usage.sites.get(("tok:" + n) if r.kind in ("class", "enum") else n, []), "matched by name"
                else:
                    sites, how = [], ""
                r.examples = [Evidence("usage_example", excerpt=line, source_path=p, line=ln, api_id=r.api_id,
                                       location=how) for p, ln, line in sites[:2]]
            r.evidence_level = self.evidence_level(r)
        floor = self.LEVELS.get(min_evidence, 0)
        pool = [r for r in records if (include_deprecated or not r.deprecated)
                and self.LEVELS[r.evidence_level] >= floor]

        # stage 2: scoring
        chosen = self._score(pool, use)[:limit]
        return self._stage_and_order(chosen, records, include_deprecated)

    def _score(self, pool: list[ApiRecord], use) -> list[ApiRecord]:
        raw = {id(r): use(r) for r in pool}
        max_use = max(raw.values(), default=0)
        weights = dict(self.w)
        if max_use == 0:
            weights["freq"] = 0.0      # no usage evidence: drop the signal rather than fake it
        total = sum(weights.values()) or 1.0
        scored = []
        for r in pool:
            parts = {"freq": raw[id(r)] / max_use if max_use else 0.0, "doc": self.doc_score(r),
                     "found": self.FOUND.get(r.kind, 0.5) / (1.0 + 0.25 * len(r.prerequisites)),
                     "pub": self.PUB.get(r.export_evidence, 0.2)}
            scored.append((sum(weights[k] * parts[k] for k in parts) / total, r))
        scored.sort(key=lambda p: (-p[0], p[1].qualified_name, p[1].signature))
        return [r for _, r in scored]

    def _stage_and_order(self, chosen: list[ApiRecord], records: list[ApiRecord],
                         include_deprecated: bool) -> list[ApiRecord]:
        by_key = {(r.module, r.name): r for r in records}
        picked = {(r.module, r.name) for r in chosen}
        stage_idx: dict[tuple[str, str], int] = {}
        n_sel = len(chosen)
        for rank, r in enumerate(chosen):
            r.importance = max(1, 5 - (5 * rank) // max(n_sel, 1))
            stage_idx[(r.module, r.name)] = 0 if rank < n_sel * 0.4 else 1 if rank < n_sel * 0.75 else 2
            r.selection_reasons = self._reasons(r, rank + 1)
        for r in chosen:                          # a member is never staged before its class
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None and (p.module, p.name) in stage_idx:
                stage_idx[(r.module, r.name)] = max(stage_idx[(r.module, r.name)], stage_idx[(p.module, p.name)])

        result = list(chosen)

        def add_extra(extra: ApiRecord, stage: int, reason: str, importance: int) -> None:
            k = (extra.module, extra.name)
            if k in picked:
                return
            picked.add(k)
            extra.importance = importance
            extra.selection_reasons = [reason] + self._reasons(extra, None)
            stage_idx[k] = stage
            result.append(extra)

        for r in list(chosen):                    # enclosing classes of selected members
            p = by_key.get((r.module, r.parent)) if r.parent else None
            if p is not None:
                kids = [stage_idx[(c.module, c.name)] for c in chosen if c.parent == p.name and c.module == p.module]
                add_extra(p, min(kids), f"prerequisite: enclosing class of {r.name}", r.importance)
        for r in list(result):                    # lifecycle partners
            sep = "::" if "::" in r.name or "::" in r.parent else "."
            for cp in lifecycle_counterparts(short_name(r.name)):
                cand = by_key.get((r.module, f"{r.parent}{sep}{cp}" if r.parent else cp))
                if cand is not None and (include_deprecated or not cand.deprecated):
                    add_extra(cand, stage_idx[(r.module, r.name)],
                              f"lifecycle partner of {r.name}: teaches correct cleanup", r.importance)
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

    @staticmethod
    def _reasons(r: ApiRecord, rank: Optional[int]) -> list[str]:
        out = [f"ranked #{rank} of the scored candidates"] if rank else []
        if r.usage_count:
            out.append(f"called {r.usage_count}x in tests/examples/tutorials")
        types = {e.source_type for e in r.evidence}
        if "official_docs" in types:
            out.append("described in trusted official documentation")
        elif types & {"docstring", "source_comment"}:
            out.append("documented in source")
        elif types & {"unverified_docs", "supplied_docs"}:
            out.append("mentioned in documentation from an unverified source")
        if r.export_evidence in ("package_root", "__all__", "export_statement", "header", "public_modifier"):
            out.append(f"declared public ({r.export_evidence})")
        if r.kind == "class" and r.constructors:
            out.append("entry point: users construct it directly")
        if r.evidence_level == "weak":
            out.append("WEAK EVIDENCE: declaration only, no docs or usage found")
        return out

    def _estimate_minutes(self, r: ApiRecord) -> int:
        complexity = len(r.parameters) + 2 * len(r.prerequisites) + (2 if r.kind == "class" else 0)
        return max(5, min(60, self.minutes_per_item + 3 * complexity))
