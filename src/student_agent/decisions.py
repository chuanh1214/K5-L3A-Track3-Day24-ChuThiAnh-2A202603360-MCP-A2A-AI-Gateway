"""Pure decision helpers; all business facts must come from MCP evidence."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any


def calendar_day(value: Any) -> date | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def unique(values: list[Any]) -> list[str]:
    return list(dict.fromkeys(str(value) for value in values if value is not None))


def timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)
    except ValueError:
        return None


def complaint_domain(message: str) -> str:
    """Routing only: customer words are never proof of the primary issue."""
    text = message.lower()
    if any(word in text for word in ("late", "promised date", "way after", "shipping")):
        return "shipment"
    if any(word in text for word in ("refund", "money back", "canceled", "cancelled",
                                    "out of stock", "unavailable")):
        return "refund"
    return "payment"
