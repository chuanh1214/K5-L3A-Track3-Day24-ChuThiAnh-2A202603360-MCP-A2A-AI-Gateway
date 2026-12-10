"""Offline regression checks: python -m student_agent.check_workflow.

Fixtures stay in memory and never enter submission artifacts.
"""

from __future__ import annotations

import copy
import unittest
from pathlib import Path
from typing import Any

from .agents import Investigation
from .contracts import Contracts
from .resilience import ErrorKind, GatewayError
from .workflow import solve_case


class MemoryTrace:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit(self, **event: Any) -> None:
        self.events.append(event)


class FixtureGateway:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self.calls = 0

    async def call(self, tool: str, *, case_id: str, **args: str) -> dict[str, Any]:
        self.calls += 1
        value = self.data[args["topic"] if tool == "get_policy" else tool]
        if isinstance(value, Exception):
            raise value
        return {"evidence_ref": "ev_SIM_" + f"{self.calls:024d}", "data": copy.deepcopy(value)}


class WorkflowChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.case = {"case_id": "CASE_001", "referenced_order_ids": ["order-1"],
                     "customer_message": "charged twice", "received_at": "2018-02-16T00:00:00Z"}
        self.data = {
            "get_order": {"order_id": "order-1", "order_status": "delivered",
                          "customer_id": "customer-1",
                          "order_estimated_delivery_date": "2018-02-01 00:00:00",
                          "order_delivered_customer_date": "2018-02-01 23:59:59"},
            "get_order_items": {"items": [{"item_id": "item-1", "seller_id": "seller-1",
                "price": 10.10, "freight_value": 0.20,
                "shipping_limit_date": "2018-01-20 00:00:00"}]},
            "get_payments": {"payments": [
                {"payment_reference": "p1", "authorization_id": "a1",
                 "payment_value": 5.15, "status": "captured"},
                {"payment_reference": "p2", "authorization_id": "a2",
                 "payment_value": 5.15, "status": "captured"}]},
            "get_refunds": {"refunds": []},
            "get_shipment": {"shipment_id": "shipment-1", "carrier_id": "carrier-1",
                "delivered_at": "2018-02-01 23:59:59",
                "handed_to_carrier_at": "2018-01-19 10:00:00"},
            "payments": {"duplicate_capture": "same authorization_id and amount",
                         "split_payment": "sum equals items price plus freight",
                         "overcharge": "refund the difference"},
            "late_delivery": {"compensation": "total freight_value",
                              "responsibility": "latest shipping_limit_date"},
            "refund": {"canceled_or_unavailable_after_payment": "full amount captured"},
            "refund_sla": {"processing_days": 15, "pending_within_sla": "No new refund",
                           "failed_refund": "full refund amount"},
            "data_sources": {"delivery_date": "shipment"},
        }

    async def run_case(self) -> dict[str, Any]:
        trace = MemoryTrace()
        result = await solve_case(self.case, FixtureGateway(self.data), trace)
        Contracts(Path(__file__).resolve().parents[2] / "contracts" / "schemas").validate_output(
            result, "regression fixture")
        consumed = {ref for e in trace.events if e["event_type"] == "tool_result_consumed"
                    for ref in e["evidence_refs"]}
        self.assertTrue(set(result["evidence_refs"]).issubset(consumed))
        self.assertEqual(trace.events[-1]["event_type"], "verification_completed")
        return result

    async def test_equal_amount_different_authorizations_are_split(self) -> None:
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "valid_split_payment")
        self.assertEqual(out["financial_resolution"]["recommended_refund_brl"], 0)

    async def test_same_authorization_and_amount_is_duplicate(self) -> None:
        self.data["get_payments"]["payments"][1]["authorization_id"] = "a1"
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "duplicate_charge")
        self.assertEqual(out["financial_resolution"]["refund_lines"][0]["entity_id"], "p2")

    async def test_overcharge_uses_item_total_and_freight(self) -> None:
        self.data["get_payments"]["payments"][1]["payment_value"] = 6.16
        out = await self.run_case()
        self.assertEqual(out["financial_resolution"]["recommended_refund_brl"], 1.01)

    async def test_delivery_same_calendar_day_is_on_time(self) -> None:
        self.case["customer_message"] = "arrived late"
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "unsupported_claim")

    async def test_tracking_overrides_order_and_latest_limit_is_used(self) -> None:
        self.case["customer_message"] = "arrived late"
        self.data["get_shipment"]["delivered_at"] = "2018-02-02 00:00:00"
        self.data["get_shipment"]["handed_to_carrier_at"] = "2018-01-21 00:00:00"
        item = copy.deepcopy(self.data["get_order_items"]["items"][0])
        item.update(item_id="item-2", shipping_limit_date="2018-01-22 00:00:00")
        self.data["get_order_items"]["items"].append(item)
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "late_delivery_logistics")
        self.assertEqual(out["data_conflicts"][0]["selected_source"], "shipment")
        self.assertEqual(out["financial_resolution"]["recommended_refund_brl"], 0.4)

    async def test_pending_at_sla_boundary_does_not_refund_twice(self) -> None:
        self.data["get_order"]["order_status"] = "canceled"
        self.data["get_refunds"]["refunds"] = [{"refund_id": "r1", "amount": 10.30,
            "requested_at": "2018-02-01", "expected_by": "2018-02-16", "status": "pending"}]
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "refund_pending")
        self.assertEqual(out["financial_resolution"]["recommended_refund_brl"], 0)

    async def test_failed_refund_reissues_evidenced_amount(self) -> None:
        self.data["get_order"]["order_status"] = "canceled"
        self.data["get_refunds"]["refunds"] = [
            {"refund_id": "r1", "amount": 10.30, "status": "failed"}]
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "refund_failed")
        self.assertEqual(out["financial_resolution"]["recommended_refund_brl"], 10.3)

    async def test_missing_order_keeps_negative_evidence(self) -> None:
        self.data["get_order"] = {"found": False}
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "insufficient_evidence")
        self.assertEqual(len(out["evidence_refs"]), 1)

    async def test_exhausted_tool_retains_prior_evidence(self) -> None:
        self.data["get_payments"] = GatewayError(
            ErrorKind.TRANSIENT, "get_payments", "503", attempts=3, key="fixture")
        out = await self.run_case()
        self.assertEqual(out["assessment"]["primary_issue"], "insufficient_evidence")
        self.assertEqual(len(out["evidence_refs"]), 1)

    async def test_verifier_rejects_invented_entity_and_wrong_total(self) -> None:
        inv = Investigation(self.case, None, MemoryTrace())
        out = inv.insufficient("CHECK")
        out["affected_entities"]["order_ids"] = ["invented-order"]
        self.assertEqual(inv.verify(out)["affected_entities"]["order_ids"], [])
        out = inv.insufficient("CHECK")
        out["financial_resolution"]["recommended_refund_brl"] = 1
        self.assertEqual(inv.verify(out)["financial_resolution"]["recommended_refund_brl"], 0)


if __name__ == "__main__":
    unittest.main()
