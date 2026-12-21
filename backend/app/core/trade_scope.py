"""One place that says "only this trade's rows".

Shared tables (classifications, takeoff items, open questions, facts, AI runs) hold every trade's rows. Every query that
belongs to ONE trade goes through these helpers, so drywall code can never see, change or delete a roofing or flooring row,
and the other way round. Rows written before trades existed carry trade = "drywall" (column default), so for a project
with only drywall data these filters change nothing."""

from sqlalchemy import select

from app.models import Classification, TakeoffItem

DRYWALL = "drywall"


def conditions_of(query, trade: str = DRYWALL):
    """A query on Classification limited to one trade."""
    return query.filter(Classification.trade == trade)


def items_of(query, trade: str = DRYWALL):
    """A query on TakeoffItem limited to one trade (an item belongs to the trade of its condition)."""
    other = select(Classification.id).where(Classification.trade != trade)
    return query.filter(~TakeoffItem.classification_id.in_(other))
