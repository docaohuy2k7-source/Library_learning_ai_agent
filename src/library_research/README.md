# library_research

Researches one programming library — by name, optionally with a GitHub link or author, or from a document a
mentor supplies — and returns everything an AI agent needs to write a roadmap, study plan, lectures, quizzes,
a midterm/final test and a mini project **accurately**: the public API of the exact version (ranked), the
language learners use, how to set up the sandbox, structured facts per API, topics in teaching order, real
examples, version notes, project seeds, and a verification report for every supplied document.

```python
from library_research import LibraryResearcher, ResearchRequest

res = LibraryResearcher().run(ResearchRequest(
    "polars",                                   # name; everything else is optional
    version="1.9.0", author=None, repository=None, language=None,
    doc_files=["mentor_notes.pdf"],             # verified against the source before use
    goals="read csv, filter rows, group and aggregate", level="beginner", limit=20))

if res.status == "needs_choice":                # several projects share the name, or several languages
    print([c.full_name for c in res.candidates])        # up to 5, most popular first
res.export("polars.json")                       # schema liblearn.research/4
```

CLI: `python -m library_research polars --goals "read csv" --doc-file notes.md --run-examples -o polars.json`
(language is optional; `java.nio.file java` and `fs javascript` research the JDK and Node.js standard libraries).
The 3.x call `LibraryResearcher().research("imgui", "C++", version=..., repository=...)` still works
(it raises `AmbiguousRepositoryError` instead of returning `needs_choice`).

## What comes back (`ResearchResult`, `to_dict()` = schema `liblearn.research/4`)

| Key | Content |
|---|---|
| `status` | `verified` · `unverified` (version not provable) · `incomplete` (extraction failed) · `needs_choice` |
| `candidates` | Same-name projects, top 5 by popularity (stars, forks, registry confirmation, name match), the chosen one marked |
| `library` | Name, exact version, description, license, homepage/docs/repository, README introduction |
| `languages` | `main` (what learners mostly write), `researched`, every language with a public API and its folder, `multi_language_api`, `choice_required`, per-language score and evidence |
| `sandbox` | What to prepare: `pip install x==v` / `npm install x@v` / Maven coordinates / CMake or header-only + headers, imports, runtime requirement (`requires-python`, `engines.node`, Java release, C++ standard), stdlib flag, notes (compiled extension, ESM-only, ...) |
| `apis` | Ranked public APIs: signature, purpose, `facts` (parameters with type/default/description, returns, raises, examples, since, deprecation), evidence, permalinks, stage, `topic`, `score_breakdown` |
| `topics` | Teaching units in order (a class with its members, a module's functions, errors), prerequisites, linked examples |
| `examples` | Code from the README, docs, example programs, doc comments and verified supplied documents, with the APIs each uses |
| `version_notes` | Changelog entries for the studied version, the releases before it and the next one (`relation`: studied / older / newer) |
| `project_ideas` | Example programs and tutorial sections of the library itself, with the APIs they exercise |
| `doc_reports` | Per supplied document and per section: `verified` / `contradicted` / `unverified`, problems, example runs; `usable_for_lectures` only when verified |
| `metadata`, `coverage`, `limitations` | Exact source identity (commit / distribution / runtime), extraction coverage, every warning in words |

`res.usable_doc_sections()` returns only the verified sections: everything else in a document must not be
turned into a lecture.

## Layout

| Package | Responsibility |
|---|---|
| `request.py` | `ResearchRequest`: one validated input (CLI, agent, tests) |
| `models.py` | The data model above |
| `sources/` | `candidates.py` (PyPI / npm / GitHub search, top 5, choose or ask), `repository.py` (tags, latest release, `Checkout` that deletes itself), `languages.py` (language profile), `packaging.py` (sandbox spec, library card), `manifest.py`, `stdlib.py` (JDK `src.zip`, `@types/node`, Python stdlib) |
| `extractors/` | Python (ast), C++ / Java / JavaScript (tree-sitter), TypeScript declarations (`.d.ts`), `doccomments.py` (reST, NumPy, Google, JSDoc, Javadoc, Doxygen -> facts) |
| `evidence/` | Documentation excerpts, trusted hosts, usage mining |
| `docfiles/` | `readers.py` (.md .rst .txt .html .pdf .docx .ipynb), `verify.py` (check a document against the source and run its examples) |
| `ranking/` | `ranker.py` (evidence, usage, docs, role, public-ness), `favour.py` (goals, level, the mentor's document, centrality) |
| `materials/` | Facts, topics, examples, changelog notes, project seeds |
| `cache.py`, `researcher.py` | Analysis cache; orchestration and cleanup |

## Finding the right library

* **Standard libraries first.** `json`/`os` (Python, also frozen modules), `java.*` packages (sources from the
  JDK's `lib/src.zip`, unpacked to a temp folder and deleted) and Node.js built-ins (`@types/node` for the
  installed Node major, sha512-checked, deleted afterwards). A name that is a standard module of several
  languages (`os`) returns `needs_choice` with the languages.
* **Same-name projects.** PyPI and npm say which repository a package comes from; GitHub search adds the
  rest. Up to 5 candidates come back, most popular first. One is chosen only when that is safe: the repository
  was given, the author owns exactly one, a registry confirms it for the requested language, it is the only
  exact-name project with 100+ stars, or it has 10x the stars of the next one (and 1000+). Otherwise:
  `needs_choice` — nothing is cloned on a guess.
* **Which version.** The requested version's tag; without a version, the registry's latest release (what
  `pip/npm install` gives the sandbox), else the newest final release tag in the project's usual tag style —
  not the unreleased default branch. A manifest placeholder version (`0.0.0-development`) is reported.

## Several languages in one repository

Every language with a publishing manifest (pyproject, package.json, pom/gradle, CMake `add_library`, Cargo,
go.mod, ...) or registry confirmation has a public API. The **main** one is what learners touch:

    score = 0.45 docs code-block share + 0.30 registry confirmation + 0.15 manifest at the root + 0.10 code share

(code size only breaks ties: a binding is small and its core big). Without a requested language the main one
is researched; when several runnable languages have a public API, `choice_required` is set and a
`language_choice` warning says so, so the learner can pick and the sandbox be prepared for that language.

## Documents are verified before they are taught

Readers keep headings and code blocks (Markdown, reST, plain text, HTML, Word, PDF with `pypdf`, notebooks;
25 MB cap; `.docx` with a DOCTYPE is refused). Each section is checked against the exact version:

1. names it attributes to the library must exist (`pd.read_csvv` -> "does not appear anywhere in the source",
   with a suggestion); a name that exists in the source but not in the public API is only *unconfirmed*;
2. calls must fit a signature (too many positional arguments, unknown keyword, too few arguments — judged
   only when every overload disagrees);
3. "new in / added in / since / deprecated in / removed in X" must fit the studied version;
4. examples in the studied language run in the sandbox (Python doctests through `doctest`, Java snippets
   wrapped in `Main.main`, C++ in `main()`). Failures caused by the library are contradictions; missing
   context (`NameError`, placeholders), network, files and other packages are *skipped*, not blamed.

A section is `verified` only when it makes a checkable claim and nothing contradicts the source. Verified
sections feed the ranking (`doc_mentions`) and their passing examples become `supplied_doc` examples.
Without a runner the static checks still run and the result says the examples were not run.

## Which comment describes which API (C++, Java, JavaScript)

There is no fixed comment rule in C++ (only conventions such as Doxygen), so every comment near a declaration
is a candidate and `extractors/comments.py` picks the best fit:

* candidates: a comment on the declaration's own line (`void Text(...);  // formatted text`), a comment block
  right above it (export macros and annotations between them are skipped), one with a blank line between, and a
  forward declaration's comment (`struct ImGuiIO;  // Main configuration ...`);
* score: the file's own habit counts (imgui documents at line ends, fmt above), doc-style blocks (`/** */`,
  `///`) score higher, a comment that names this API scores higher, and one that starts with another API's name
  (`Begin() = push window ...`) or reads like a heading over several declarations scores lower;
* every comment describes at most one declaration (best score first); nothing under 0.5 is used, so an API
  without a fitting comment gets no description rather than a neighbour's;
* overloads written together share the comment above them; imgui's ditto mark (`// "`) repeats the line above;
  tool directives (`clang-format off`, `NOLINT`, `eslint-...`) and closing-brace comments (`}  // namespace`)
  are never descriptions;
* a heading block over several declarations (`// Widgets: Text`) becomes their `group` (a topic), and its
  explanation becomes `group_doc` / `facts["context"]` for the APIs it names (imgui's Begin/End).

`doc_confidence` is the winning score (0-1). Audited against the line-end comments of imgui 1.93: 379 correct,
0 wrong, 0 missed.

## Ranking: what to learn first

`score_breakdown` shows each signal, its weight and the factors for every scored API:

* usage — calls in docs/README/examples (and an installed package's README), weighted above the test
  suite; shared names attributed to the most-used class; names every object has (`toString`, `on`, `pipe`)
  count half; members inherited from another package or built-in module (`fs.ReadStream.pipe` from
  `stream.Readable`) × 0.6;
* doc quality, role (class / function / method ...), public-ness (how learners reach it);
* the learner's favour — `goals` (keyword match on name, module and description, with a small synonym table;
  English only, no LLM here), `include` / `exclude`, `level` (beginner pushes internals, extension and
  meta-programming APIs down), the mentor's document (verified mentions);
* centrality — classes that many other APIs take or return;
* program coverage — the share of the library's example programs that use it (SpotWeb's "hotspots"); only
  when there are at least 3 example programs.

Copies are discounted before counting (the UP-Miner / Context7 idea): a docs line already present in k other
docs files counts 1/(k+1). imgui's demo block, copied into 30 example programs, counts about 4 times, not 30.

**Stage and order** follow how the library is used, not how well it is commented:

* stage comes from `score_breakdown.stage_score` (everything except doc quality); a missing comment makes an
  API harder to explain, not harder to learn;
* the order of calls is mined from example programs and fenced code blocks (partial-order mining, Acharya et
  al. 2007, Çergani et al. 2018). "A before B" needs A first in ≥ 90 % of the patterns using both (each distinct
  pattern weighs 1 + log2 copies, at least 3 in total) and A in ≥ 60 % of the complete programs using B; docs
  snippets that leave the setup out do not count against it. Such an A is listed in `called_after` of B,
  explained in its `selection_reasons`, and comes first within a stage;
* a *setup step* (also at least as widespread across example programs: `CreateContext`) is never in a later
  stage than what needs it; lifecycle partners (Begin/End, Create/Destroy) and APIs the library groups together
  that are always used together (`NewFrame`/`Render`) share a stage;
* within a stage APIs follow their median position in the example programs, then score; topics follow the
  same order and list the topics whose APIs they are used after as prerequisites.

imgui 1.93: CreateContext › ImGuiIO › GetIO › style › NewFrame › Begin › Text … End › Render › GetDrawData ›
DestroyContext, the order of its own example programs. Libraries with few example programs (fmt, gson, axios)
keep the score order.

## Temporary copies are always removed

Clones, the unpacked JDK package and `@types/node` live in fresh temp folders and are deleted when research
returns **or raises** (`keep_checkout=True` keeps clones as a cache). Results stay checkable through
commit-pinned permalinks; `source_root` becomes `None` and `checkout_removed` `True`. Folders you pass as
`source_root` and installed packages are never modified. Clones use `core.symlinks=false` and every walk skips
symlinks.

## Cache

The analysis (records, evidence, usage, language profile, sandbox spec, raw lecture material and the source's
identifiers) is cached by exact revision and inputs; ranking, document verification and material building run
on every call, so `goals`, `level`, documents and `limit` never need a new clone. See the 3.x notes in
`cache.py`: atomic gzip JSON, a damaged entry is a miss, `LIBRARY_RESEARCH_CACHE=0` disables it.

## Honest limits

* Goals are matched on English keywords; goals in another language match only through API names.
* Method calls are matched by name, not by full type inference (variables assigned from a constructor or a
  function with a known return type are typed).
* Node.js built-ins have no real-world usage corpus here: their order rests on the examples in Node's own
  documentation (stated in the result).
* PDF reading needs `pypdf` (`pip install "liblearn-agent[docs]"`); scanned PDFs have no text.
* C++ standard library research is not supported (no source to verify against).

## Tests

Run from `src/`: `pytest`. Everything runs offline (fake registry/GitHub clients, a copying resolver, a fake
JDK `src.zip` and a fake `@types/node` tarball). Checked on Python 3.9, 3.13 and 3.14.
