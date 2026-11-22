"""Lecture material beyond the API list: code examples, topics, version notes and project seeds, all taken from
the library's own repository (README, docs, examples, changelog, doc comments) with the file they came from."""
from . import builder, changelog, codeblocks
from .builder import build, docstring_examples, facts, refine_purposes, topics

__all__ = ["build", "builder", "changelog", "codeblocks", "docstring_examples", "facts", "refine_purposes", "topics"]
