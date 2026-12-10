from __future__ import annotations

from typing import Any

from .agents import Investigation
from .decisions import complaint_domain
from .resilience import GatewayError, ResilientGateway
from .rules import cancellation, delivery, payment
from .trace import TraceWriter


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinate scoped specialists; retain evidence when a source is unavailable."""
    investigation = Investigation(case, gateway, trace)
    orders = case.get("referenced_order_ids", [])
    if len(orders) != 1:
        return investigation.verify(investigation.insufficient("AMBIGUOUS_ORDER_SCOPE"))
    try:
        order = await investigation.specialist("order-agent", "get_order", order_id=orders[0])
        if order.get("found") is False:
            output = investigation.insufficient("ORDER_NOT_FOUND")
        elif order.get("order_status") in {"canceled", "unavailable"}:
            output = await cancellation(investigation, order)
        elif complaint_domain(case.get("customer_message", "")) == "shipment":
            output = await delivery(investigation, order)
        else:
            output = await payment(investigation, order)
    except GatewayError as exc:
        output = investigation.insufficient(f"TOOL_{exc.kind}")
    return investigation.verify(output)
