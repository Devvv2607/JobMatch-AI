"""The exchange rates search converts salaries with: the one table in
app/ingest/data/fx_rates.yaml. The frontend reads it here instead of keeping its own."""

import yaml
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.api.deps import rate_limit_by_ip
from app.core.config import get_settings
from app.ingest.salary import FX_FILE, fx_table
from app.retrieval.rules import SalaryInterval

router = APIRouter(tags=["fx"])


class FxRates(BaseModel):
    as_of: str = Field(description="The date the rates were published")
    source: str
    usd_per_unit: dict[str, float] = Field(description="US dollars per one unit, by ISO code")
    intervals: list[SalaryInterval] = Field(description="What `min_salary.interval` accepts")


def _source() -> str:
    return str(yaml.safe_load(FX_FILE.read_text(encoding="utf-8"))["source"])


@router.get(
    "/fx",
    dependencies=[
        Depends(rate_limit_by_ip("fx", lambda: get_settings().rate_limit_default_per_minute))
    ],
)
async def fx_rates() -> FxRates:
    """The dated rate table every salary is converted with (postings and the `min_salary`
    dealbreaker). Public: signed-out visitors enter a minimum salary too."""
    as_of, rates = fx_table()
    return FxRates(
        as_of=as_of,
        source=_source(),
        usd_per_unit=dict(sorted(rates.items())),
        intervals=["year", "month"],
    )
