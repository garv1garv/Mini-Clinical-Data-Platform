"""Query module: dual SQL/pandas verification, funnel receipt, and safe FastAPI."""

from src.query.api import create_app
from src.query.engine import (
    CohortFunnel,
    ResearchResult,
    compute_research_question,
    suppress_count,
)

__all__ = [
    "CohortFunnel",
    "ResearchResult",
    "compute_research_question",
    "create_app",
    "suppress_count",
]
