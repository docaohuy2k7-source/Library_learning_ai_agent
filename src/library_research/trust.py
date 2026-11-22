"""Moved to library_research.evidence.trust. This old name is an alias of that module (the same module
object), so old imports and attribute patching keep working."""
import sys

from .evidence import trust as _impl

sys.modules[__name__] = _impl
