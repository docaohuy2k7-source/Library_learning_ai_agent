"""Wiring: research -> adapter -> planner(+writer) -> plan.json.   Run: python -m study_agent ..."""
from __future__ import annotations

import argparse
import json
import sys

from learning_path import (LearnerProfile, MockWriter, ScheduleScheduler, StudyPlan, TimeSlotDetail,
                           UserAvailability, build_study_plan)

from .adapter import is_user_facing, to_api_items
from .fit_client import make_client
from .research_api import LibraryResearcher, ResearchResult
from .writer import QwenWriter


def run(library: str, language: str, profile: LearnerProfile, keep_internals: bool = False,
        mock: bool = False, quiz_count: int = 6, exercise_count: int = 3, **research_kw) -> tuple[StudyPlan, ResearchResult]:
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

    writer = MockWriter() if mock else QwenWriter(client, records, quiz_count=quiz_count, exercise_count=exercise_count)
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
    ap.add_argument("--exercise-count", type=int, default=3,
                    help="coding exercises per API, levels 1-5 easy->hard (default 3; 0 = none)")
    ap.add_argument("--docs-base-url", default="", help="e.g. https://pandas.pydata.org/pandas-docs/version/2.2.2/")
    ap.add_argument("--trusted-host", action="append", default=[], help="e.g. pandas.pydata.org")
    ap.add_argument("--mock", action="store_true", help="skip the LLM (use placeholder lessons)")
    ap.add_argument("--check-api", action="store_true", help="only test the FIT API and exit")
    ap.add_argument("--slot", action="append", default=[], metavar="SLOT",
                    help='free weekly time slot, repeatable: "Thứ 3 19:00-21:00" or "Thứ 5,Tối,19:00,21:00"')
    ap.add_argument("--timetable-out", default="", help="timetable JSON path (default: <out>_timetable.json)")
    ap.add_argument("-o", "--out", default="plan.json")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):          # Windows consoles default to cp1252: keep Vietnamese readable
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    if a.check_api:
        problem = make_client().preflight()
        print(f"FAILED:\n{problem}" if problem else "FIT API OK")
        return 1 if problem else 0
    if not (a.library and a.language and a.version):
        ap.error("library, language and --version are required")

    try:
        slots = [TimeSlotDetail.parse(t) for t in a.slot]
    except ValueError as e:
        ap.error(str(e))
    prof = LearnerProfile(a.library, a.version, a.level, a.days, a.minutes)
    plan, res = run(a.library, a.language, prof, keep_internals=a.keep_internals, mock=a.mock, quiz_count=a.quiz_count, exercise_count=a.exercise_count,
                    docs_base_url=a.docs_base_url, trusted_doc_hosts=tuple(a.trusted_host),
                    repository=a.repository, official_doc_urls=tuple(a.doc_url))
    with open(a.out, "w", encoding="utf-8") as f:
        f.write(plan.to_json())
    res.export(a.out.replace(".json", "_research.json"))
    print(f"{len(plan.chapters)} chapters -> {a.out}; {len(plan.warnings)} warnings")

    if slots:                                        # group 3b: lay the plan onto the learner's free time
        table = ScheduleScheduler(UserAvailability(slots)).generate_timetable(plan, planned_days=prof.days)
        table.display()
        tt_path = a.timetable_out or a.out.replace(".json", "_timetable.json")
        with open(tt_path, "w", encoding="utf-8") as f:
            json.dump(table.to_dict(), f, ensure_ascii=False, indent=2)
        print(f"timetable -> {tt_path}")
    return 0
