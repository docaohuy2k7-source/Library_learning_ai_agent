"""Wiring: research -> adapter -> planner(+writer) -> plan.json.   Run: python -m study_agent ..."""
from __future__ import annotations

import argparse
import sys

from learning_path import LearnerProfile, MockWriter, StudyPlan, build_study_plan

from .adapter import is_user_facing, to_api_items
from .fit_client import make_client
from .research_api import LibraryResearcher, ResearchResult
from .writer import QwenWriter


def run(library: str, language: str, profile: LearnerProfile, keep_internals: bool = False,
        mock: bool = False, quiz_count: int = 6, **research_kw) -> tuple[StudyPlan, ResearchResult]:
    client = None
    if not mock:
        client = make_client()
        problem = client.preflight()           # fail BEFORE the slow research step
        if problem:
            sys.exit(f"FIT API check failed:\n{problem}\n\n"
                     "If the server is down, add --mock to build the plan without the LLM.")

    budget_apis = max(5, int(profile.days * profile.minutes_per_day * 0.8 / 20))
    result = LibraryResearcher().research(library, language, version=profile.version,
                                          limit=budget_apis * (1 if keep_internals else 4), **research_kw)
    records = result.records if keep_internals else [r for r in result.records if is_user_facing(r)]
    records = records[:budget_apis]

    writer = MockWriter() if mock else QwenWriter(client, records, quiz_count=quiz_count)
    plan = build_study_plan(to_api_items(records, result.source), profile, writer)

    plan.warnings.insert(0, f"Research status: {result.status} (revision {result.source.revision or 'n/a'})")
    lazy = [l.message.split(" defines")[0] for l in result.limitations
            if l.code == "unsupported_feature" and "module-level __getattr__" in l.message]
    if lazy:   # one summary line instead of one warning per module
        plan.warnings.append(f"[info] {len(lazy)} modules export names lazily (module-level __getattr__) "
                             f"and are only partly visible to static analysis: {', '.join(lazy)}")
    plan.warnings += [f"[{l.severity}] {l.code}: {l.message}" for l in result.limitations
                      if l.severity in ("error", "warning")
                      and not (l.code == "unsupported_feature" and "module-level __getattr__" in l.message)]
    if mock:
        plan.warnings.append("MOCK MODE: explanations/code/quizzes are placeholders, not LLM output.")
    else:
        if writer.fatal:
            plan.warnings.append(f"LLM disabled after fatal error: {writer.fatal}")
        plan.warnings += writer.failures
    return plan, result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("library", nargs="?"); ap.add_argument("language", nargs="?")
    ap.add_argument("--version")
    ap.add_argument("--level", default="beginner")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--minutes", type=int, default=60)
    ap.add_argument("--repository"); ap.add_argument("--doc-url", action="append", default=[])
    ap.add_argument("--keep-internals", action="store_true", help="do not filter private/internal APIs")
    ap.add_argument("--quiz-count", type=int, default=6, help="quiz questions per API (default 6)")
    ap.add_argument("--docs-base-url", default="", help="e.g. https://pandas.pydata.org/pandas-docs/version/2.2.2/")
    ap.add_argument("--trusted-host", action="append", default=[], help="e.g. pandas.pydata.org")
    ap.add_argument("--mock", action="store_true", help="skip the LLM (use placeholder lessons)")
    ap.add_argument("--check-api", action="store_true", help="only test the FIT API and exit")
    ap.add_argument("-o", "--out", default="plan.json")
    a = ap.parse_args(argv)

    if a.check_api:
        problem = make_client().preflight()
        print(f"FAILED:\n{problem}" if problem else "FIT API OK")
        return 1 if problem else 0
    if not (a.library and a.language and a.version):
        ap.error("library, language and --version are required")

    prof = LearnerProfile(a.library, a.version, a.level, a.days, a.minutes)
    plan, res = run(a.library, a.language, prof, keep_internals=a.keep_internals, mock=a.mock, quiz_count=a.quiz_count,
                    docs_base_url=a.docs_base_url, trusted_doc_hosts=tuple(a.trusted_host),
                    repository=a.repository, official_doc_urls=tuple(a.doc_url))
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(plan.to_json())
    res.export(a.out.replace(".json", "_research.json"))
    print(f"{len(plan.chapters)} chapters -> {a.out}; {len(plan.warnings)} warnings")
    return 0
