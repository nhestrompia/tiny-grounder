"""Deterministic typed queries over `grounder.records` collections.

The package is platform-neutral: it operates only on pure-Python Page/Collection/Row/Cell records, never on
Playwright pages or platform accessibility objects. Public API names are re-exported here for compatibility with
the former single-module `grounder_tool.query` implementation.
"""

from .base import QueryError, QueryResult
from .engine import run_query, run_query_steps, validate_query_plan
from .format import format_result, result_to_collection

__all__ = ["QueryError", "QueryResult", "format_result", "result_to_collection", "run_query", "run_query_steps", "validate_query_plan"]
