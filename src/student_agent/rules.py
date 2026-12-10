"""Evidence-based decisions for payment, refund and delivery investigations."""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from typing import Any

from .agents import Investigation, money
from .decisions import calendar_day, timestamp, unique

ZERO = Decimal("0.00")


def draft(
    inv: Investigation, order: dict[str, Any], issue: str, *,
    status: str = "action_required", party: str = "platform", party_id: str | None = None,
    lines: list[dict[str, Any]] | None = None, actions: list[str],
    items: list[dict[str, Any]] | None = None,
    payments: list[dict[str, Any]] | None = None,
    shipment: dict[str, Any] | None = None,
    conflicts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    items, payments, lines = items or [], payments or [], lines or []
    return {
        "schema_version": "day26-l3a-output-v2", "case_id": inv.cid,
        "assessment": {"primary_issue": issue, "case_status": status, "confidence": 0.95},
        "affected_entities": {
            "order_ids": [order["order_id"]],
            "item_ids": unique([i.get("item_id") for i in items]),
            "seller_ids": unique([i.get("seller_id") for i in items]),
            "payment_references": unique([p.get("payment_reference") for p in payments]),
            "shipment_ids": unique([(shipment or {}).get("shipment_id")]),
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": issue.upper(), "rank": 1}],
            "responsible_parties": [{"party_type": party, "party_id": party_id}],
        },
        "evidence_refs": inv.refs, "data_conflicts": conflicts or [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": float(sum((money(x["amount_brl"]) for x in lines), ZERO)),
            "refund_lines": lines,
        },
        "resolution_actions": actions,
    }


def refund_line(reason: str, amount: Decimal, entity: str) -> dict[str, Any]:
    return {"reason_code": reason, "amount_brl": float(amount), "entity_id": entity}


async def policy(inv: Investigation, topic: str) -> dict[str, Any]:
    return await inv.specialist("policy-agent", "get_policy", topic=topic)


async def cancellation(inv: Investigation, order: dict[str, Any]) -> dict[str, Any]:
    oid = order["order_id"]
    payment_data = await inv.specialist("payment-agent", "get_payments", order_id=oid)
    refund_data = await inv.specialist("refund-agent", "get_refunds", order_id=oid)
    if payment_data.get("found") is False or refund_data.get("found") is False:
        return inv.insufficient("MISSING_PAYMENT_OR_REFUND_RECORD")
    payments = [p for p in payment_data["payments"] if p.get("status") == "captured"]
    captured = sum((money(p["payment_value"]) for p in payments), ZERO)
    refunds = refund_data["refunds"]
    if refunds:
        return await refund_status(inv, order, payments, refunds)
    rules = await policy(inv, "refund")
    if "full amount captured" not in rules.get("canceled_or_unavailable_after_payment", ""):
        return inv.insufficient("UNKNOWN_REFUND_POLICY")
    if captured <= 0:
        return inv.insufficient("NO_CAPTURED_PAYMENT")
    issue = ("canceled_order_paid" if order["order_status"] == "canceled"
             else "unavailable_order_paid")
    return draft(inv, order, issue, payments=payments,
                 lines=[refund_line("FULL_ORDER_REFUND", captured, oid)],
                 actions=["ISSUE_FULL_REFUND"])


async def refund_status(
    inv: Investigation, order: dict[str, Any], payments: list[dict[str, Any]],
    refunds: list[dict[str, Any]],
) -> dict[str, Any]:
    rules = await policy(inv, "refund_sla")
    failed = [r for r in refunds if r.get("status") == "failed"]
    if failed:
        if "full refund amount" not in rules.get("failed_refund", ""):
            return inv.insufficient("UNKNOWN_FAILED_REFUND_POLICY")
        return draft(inv, order, "refund_failed", party="payment_provider", payments=payments,
                     lines=[refund_line("REISSUE_FAILED_REFUND", money(r["amount"]), r["refund_id"])
                            for r in failed], actions=["REISSUE_REFUND"])
    pending = [r for r in refunds if r.get("status") == "pending"]
    today = calendar_day(inv.case.get("received_at"))
    days = rules.get("processing_days")
    if not pending or today is None or not isinstance(days, int):
        return inv.insufficient("REFUND_STATUS_UNRESOLVED")
    for refund in pending:
        requested = calendar_day(refund.get("requested_at"))
        expected = calendar_day(refund.get("expected_by"))
        if requested is None or today < requested:
            return inv.insufficient("REFUND_DATE_MISSING_OR_INVALID")
        deadline = min(expected, requested + timedelta(days=days)) if expected else (
            requested + timedelta(days=days))
        if today > deadline:
            return inv.insufficient("REFUND_OVERDUE_POLICY_UNSPECIFIED")
    if "No new refund" not in rules.get("pending_within_sla", ""):
        return inv.insufficient("UNKNOWN_PENDING_REFUND_POLICY")
    return draft(inv, order, "refund_pending", status="no_action", payments=payments,
                 actions=["INFORM_REFUND_EXPECTED_DATE"])


async def payment(inv: Investigation, order: dict[str, Any]) -> dict[str, Any]:
    oid = order["order_id"]
    data = await inv.specialist("payment-agent", "get_payments", order_id=oid)
    item_data = await inv.specialist("order-agent", "get_order_items", order_id=oid)
    rules = await policy(inv, "payments")
    if data.get("found") is False or item_data.get("found") is False:
        return inv.insufficient("MISSING_PAYMENT_OR_ITEMS")
    payments = [p for p in data["payments"] if p.get("status") == "captured"]
    items = item_data["items"]
    if not payments or not items:
        return inv.insufficient("NO_CAPTURE_OR_ITEM_TOTAL")
    captures: dict[tuple[str, Decimal], list[dict[str, Any]]] = defaultdict(list)
    for capture in payments:
        authorization = capture.get("authorization_id")
        if authorization:
            captures[(authorization, money(capture["payment_value"]))].append(capture)
    duplicates = [p for group in captures.values() for p in group[1:]]
    if duplicates:
        if "same authorization_id and amount" not in rules.get("duplicate_capture", ""):
            return inv.insufficient("UNKNOWN_DUPLICATE_POLICY")
        return draft(inv, order, "duplicate_charge", party="payment_provider",
                     items=items, payments=payments,
                     lines=[refund_line("DUPLICATE_CAPTURE", money(p["payment_value"]),
                                        p["payment_reference"]) for p in duplicates],
                     actions=["REFUND_DUPLICATE_CAPTURE"])
    total = sum((money(p["payment_value"]) for p in payments), ZERO)
    expected = sum((money(i["price"]) + money(i["freight_value"]) for i in items), ZERO)
    if total > expected:
        if "refund the difference" not in rules.get("overcharge", ""):
            return inv.insufficient("UNKNOWN_OVERCHARGE_POLICY")
        return draft(inv, order, "payment_mismatch", items=items, payments=payments,
                     lines=[refund_line("PAYMENT_OVERCHARGE", total - expected, oid)],
                     actions=["REFUND_OVERCHARGE"])
    if total == expected and len(payments) > 1:
        if "sum equals items price plus freight" not in rules.get("split_payment", ""):
            return inv.insufficient("UNKNOWN_SPLIT_PAYMENT_POLICY")
        return draft(inv, order, "valid_split_payment", status="no_action", party="customer",
                     party_id=order.get("customer_id"), items=items, payments=payments,
                     actions=["EXPLAIN_SPLIT_PAYMENT"])
    if total == expected:
        return draft(inv, order, "unsupported_claim", status="no_action", party="customer",
                     party_id=order.get("customer_id"), items=items, payments=payments,
                     actions=["EXPLAIN_PAYMENT_EVIDENCE"])
    return inv.insufficient("UNDERPAYMENT_POLICY_UNSPECIFIED")


async def delivery(inv: Investigation, order: dict[str, Any]) -> dict[str, Any]:
    oid = order["order_id"]
    shipment = await inv.specialist("shipment-agent", "get_shipment", order_id=oid)
    item_data = await inv.specialist("order-agent", "get_order_items", order_id=oid)
    rules = await policy(inv, "late_delivery")
    if shipment.get("found") is False or item_data.get("found") is False:
        return inv.insufficient("MISSING_SHIPMENT_OR_ITEMS")
    items = item_data["items"]
    conflicts: list[dict[str, Any]] = []
    order_day = calendar_day(order.get("order_delivered_customer_date"))
    delivered = calendar_day(shipment.get("delivered_at"))
    expected = calendar_day(order.get("order_estimated_delivery_date"))
    if order_day != delivered:
        sources = await policy(inv, "data_sources")
        if "shipment" not in sources.get("delivery_date", ""):
            return inv.insufficient("UNRESOLVED_DELIVERY_SOURCE_CONFLICT")
        conflicts.append({"field": "delivered_at", "sources": ["order", "shipment"],
                          "selected_source": "shipment",
                          "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})
    if delivered is None or expected is None:
        return inv.insufficient("MISSING_DELIVERY_DATES")
    if delivered <= expected:
        return draft(inv, order, "unsupported_claim", status="no_action", party="customer",
                     party_id=order.get("customer_id"), items=items, shipment=shipment,
                     conflicts=conflicts, actions=["EXPLAIN_ON_TIME_DELIVERY"])
    if "total freight_value" not in rules.get("compensation", ""):
        return inv.insufficient("UNKNOWN_LATE_DELIVERY_COMPENSATION")
    if "latest shipping_limit_date" not in rules.get("responsibility", ""):
        return inv.insufficient("UNKNOWN_DELIVERY_RESPONSIBILITY_POLICY")
    handed = timestamp(shipment.get("handed_to_carrier_at"))
    limits = [timestamp(i.get("shipping_limit_date")) for i in items]
    if handed is None or not limits or any(limit is None for limit in limits):
        return inv.insufficient("MISSING_HANDOFF_OR_SHIPPING_LIMIT")
    seller_late = handed > max(limit for limit in limits if limit is not None)
    sellers = unique([i.get("seller_id") for i in items])
    issue = "late_delivery_seller" if seller_late else "late_delivery_logistics"
    freight = sum((money(i["freight_value"]) for i in items), ZERO)
    output = draft(inv, order, issue, party="seller" if seller_late else "logistics_provider",
                 party_id=(sellers[0] if len(sellers) == 1 else None) if seller_late else (
                     shipment.get("carrier_id")), items=items, shipment=shipment,
                 conflicts=conflicts,
                 lines=[refund_line("LATE_DELIVERY_FREIGHT", freight, oid)] if freight else [],
                 actions=["REFUND_SHIPPING_FEE"])
    if seller_late:
        if not sellers:
            return inv.insufficient("SELLER_IDENTITY_MISSING")
        output["root_cause_analysis"]["responsible_parties"] = [
            {"party_type": "seller", "party_id": seller} for seller in sellers
        ]
        if len(sellers) > 1:
            # Policy attributes delay at order level; individual seller fault is unresolved.
            output["assessment"]["confidence"] = 0.85
    return output
