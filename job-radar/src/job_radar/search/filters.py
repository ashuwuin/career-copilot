"""Stage A: Hard SQL dealbreaker compiler with 0% leak guarantee."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class SearchFilters(BaseModel):
    """Hard Stage A dealbreakers evaluated strictly inside PostgreSQL WHERE clauses."""

    workplace_types: list[Literal["onsite", "hybrid", "remote", "unknown"]] | None = None
    country_codes: list[str] | None = None
    locations: list[str] | None = None
    min_salary_usd: int | None = Field(default=None, ge=0)
    include_undisclosed_salary: bool = False
    max_yoe: int | None = Field(default=None, ge=0)
    management_required: bool | None = None
    excluded_industries: list[str] | None = None
    excluded_companies: list[str] | None = None
    exclude_job_ids: list[UUID] | None = None


def build_stage_a_where(
    filters: SearchFilters | None,
    *,
    table_alias: str = "j",
) -> tuple[str, dict[str, Any]]:
    """Compile SearchFilters into parameterized SQL predicates + named param dict.

    Every predicate is evaluated inside PostgreSQL (never post-filtered in Python)
    to enforce a 0% dealbreaker leak guarantee across both vector and FTS branches.
    """
    clauses: list[str] = [f"{table_alias}.is_active = true"]
    params: dict[str, Any] = {}

    if filters is None:
        return " AND ".join(clauses), params

    if filters.workplace_types:
        clauses.append(f"{table_alias}.workplace_type = ANY(%(workplace_types)s::text[])")
        params["workplace_types"] = list(filters.workplace_types)

    loc_subclauses: list[str] = []
    if filters.country_codes:
        loc_subclauses.append(f"{table_alias}.country_code = ANY(%(country_codes)s::text[])")
        params["country_codes"] = [c.strip().upper() for c in filters.country_codes if c.strip()]
    if filters.locations:
        loc_subclauses.append(f"{table_alias}.locations_normalized && %(locations)s::text[]")
        params["locations"] = [loc.strip().lower() for loc in filters.locations if loc.strip()]
    if loc_subclauses:
        clauses.append("(" + " OR ".join(loc_subclauses) + ")")

    if filters.min_salary_usd is not None:
        params["min_salary_usd"] = filters.min_salary_usd
        if filters.include_undisclosed_salary:
            clauses.append(
                f"({table_alias}.salary_max_usd >= %(min_salary_usd)s "
                f"OR {table_alias}.salary_max_usd IS NULL)"
            )
        else:
            clauses.append(f"{table_alias}.salary_max_usd >= %(min_salary_usd)s")

    if filters.max_yoe is not None:
        clauses.append(
            f"({table_alias}.min_yoe IS NULL OR {table_alias}.min_yoe <= %(max_yoe)s)"
        )
        params["max_yoe"] = filters.max_yoe

    if filters.management_required is False:
        clauses.append(f"({table_alias}.management_required IS NOT TRUE)")
    elif filters.management_required is True:
        clauses.append(f"{table_alias}.management_required = true")

    if filters.excluded_industries:
        clauses.append(
            f"NOT ({table_alias}.industry_tags && %(excluded_industries)s::text[])"
        )
        params["excluded_industries"] = [
            ind.strip().lower() for ind in filters.excluded_industries if ind.strip()
        ]

    if filters.excluded_companies:
        clauses.append(
            f"{table_alias}.company_name_norm != ALL(%(excluded_companies)s::text[])"
        )
        params["excluded_companies"] = [
            c.strip().lower() for c in filters.excluded_companies if c.strip()
        ]

    if filters.exclude_job_ids:
        clauses.append(f"{table_alias}.id != ALL(%(exclude_job_ids)s::uuid[])")
        params["exclude_job_ids"] = list(filters.exclude_job_ids)

    return " AND ".join(clauses), params
