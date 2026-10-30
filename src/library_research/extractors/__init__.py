"""Language extractors. Add a language by subclassing TreeSitterExtractor and registering it here."""
from .base import FunctionExtractor, new_coverage
from .cpp import CppExtractor, blank_macros, collect_attribute_macros
from .java import JavaExtractor
from .javascript import JavaScriptExtractor
from .python import PythonExtractor
from .treesitter import TreeSitterExtractor

EXTRACTORS: dict[str, type[FunctionExtractor]] = {
    "python": PythonExtractor,
    "cpp": CppExtractor,
    "javascript": JavaScriptExtractor,
    "java": JavaExtractor,
}
SUPPORTED_LANGUAGES = tuple(EXTRACTORS)


def extractor_for(language: str) -> FunctionExtractor:
    try:
        return EXTRACTORS[language]()
    except KeyError:
        raise ValueError(f"Unsupported language {language!r}. Supported: cpp (c/c++), python, javascript, java.") from None


__all__ = ["EXTRACTORS", "SUPPORTED_LANGUAGES", "CppExtractor", "FunctionExtractor", "JavaExtractor",
           "JavaScriptExtractor", "PythonExtractor", "TreeSitterExtractor", "blank_macros",
           "collect_attribute_macros", "extractor_for", "new_coverage"]
