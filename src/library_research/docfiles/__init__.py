"""Documents the user supplies (a mentor's notes, an official manual, a tutorial): read them, then verify every
section against the researched source before any of it is used for lectures."""
from .readers import FORMATS, CodeBlock, Document, Section, guess_language, read_document
from .verify import MAX_RUNS_PER_DOC, DocVerifier, RunOutcome, Runner, runner_from_sandbox, source_tokens

__all__ = ["FORMATS", "CodeBlock", "Document", "Section", "guess_language", "read_document",
           "MAX_RUNS_PER_DOC", "DocVerifier", "RunOutcome", "Runner", "runner_from_sandbox", "source_tokens"]
