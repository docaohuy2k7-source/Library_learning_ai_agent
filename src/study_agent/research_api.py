"""The ONE place that knows where the research module lives.

Change this import if the research classes move; nothing else needs to change.
"""
try:
    from library_research import ApiRecord, LibraryResearcher, ResearchResult   # package layout
except ImportError:                                                             # single-file layout
    from research_module import ApiRecord, LibraryResearcher, ResearchResult    # noqa: F401

__all__ = ["ApiRecord", "LibraryResearcher", "ResearchResult"]
