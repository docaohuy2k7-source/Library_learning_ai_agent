"""What to learn first: evidence filter, scoring (usage, docs, role, public-ness, centrality, user favour)
with written reasons, selection and stages."""
from .favour import Favour, from_request as favour_from_request
from .ranker import (LIFECYCLE, STAGES, Ranker, lifecycle_counterparts, match_names)

__all__ = ["LIFECYCLE", "STAGES", "Favour", "Ranker", "favour_from_request", "lifecycle_counterparts",
           "match_names"]
