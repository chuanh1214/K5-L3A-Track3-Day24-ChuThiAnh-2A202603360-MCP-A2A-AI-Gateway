"""Scoped specialist calls and conservative, observable verification."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .fallback import insufficient_evidence_output
from .resilience import GatewayError

OWNERS = {
    "order-agent": {"get_order", "get_order_items", "get_seller", "get_product", "get_customer"},
    "payment-agent": {"get_payments"},
    "shipment-agent": {"get_shipment"},
    "refund-agent": {"get_refunds"},
    "policy-agent": {"get_policy"},
}


def money(value: Any) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _scalars(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set().union(*(_scalars(item) for item in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_scalars(item) for item in value)) if value else set()
    return {str(value)} if value is not None else set()


class Investigation:
    def __init__(self, case: dict[str, Any], gateway: Any, trace: Any) -> None:
        self.case = case
        self.cid = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.evidence: list[dict[str, Any]] = []

    @property
    def refs(self) -> list[str]:
        return list(dict.fromkeys(e["evidence_ref"] for e in self.evidence))

    def emit(self, event: str, actor: str, **kwargs: Any) -> None:
        self.trace.emit(case_id=self.cid, event_type=event, actor=actor, **kwargs)

    async def specialist(self, actor: str, tool: str, **args: str) -> dict[str, Any]:
        if tool not in OWNERS[actor]:
            raise ValueError("Tool outside specialist ownership")
        self.emit("task_assigned", "coordinator", target=actor, decision_code="COLLECT_EVIDENCE")
        try:
            evidence = await self.gateway.call(tool, case_id=self.cid, **args)
        except GatewayError:
            self.emit("handoff", actor, target="coordinator", decision_code="SOURCE_UNAVAILABLE")
            raise
        self.evidence.append(evidence)
        self.emit("tool_result_consumed", actor, tool_name=tool,
                  evidence_refs=[evidence["evidence_ref"]])
        self.emit("handoff", actor, target="coordinator", decision_code="EVIDENCE_READY",
                  evidence_refs=[evidence["evidence_ref"]])
        return evidence["data"]

    def insufficient(self, reason: str) -> dict[str, Any]:
        return insufficient_evidence_output(self.cid, reason=reason, evidence_refs=self.refs)

    def verify(self, output: dict[str, Any]) -> dict[str, Any]:
        self.emit("task_assigned", "coordinator", target="verifier",
                  decision_code="VERIFY_DRAFT")
        assessment = output["assessment"]
        financial = output["financial_resolution"]
        refund = money(financial["recommended_refund_brl"])
        known_ids = _scalars([e["data"] for e in self.evidence])
        entity_ids = _scalars(output["affected_entities"])
        party_ids = {p["party_id"] for p in output["root_cause_analysis"]["responsible_parties"]
                     if p["party_id"] is not None}
        line_ids = {line["entity_id"] for line in financial["refund_lines"]
                    if line["entity_id"] is not None}
        valid = (
            output["case_id"] == self.cid
            and entity_ids.issubset(known_ids)
            and party_ids.issubset(known_ids)
            and line_ids.issubset(known_ids)
            and set(output["evidence_refs"]).issubset(self.refs)
            and refund == sum((money(x["amount_brl"]) for x in financial["refund_lines"]),
                              Decimal("0.00"))
            and 0 <= assessment["confidence"] <= 1
            and (assessment["case_status"] != "no_action" or refund == 0)
            and (assessment["case_status"] != "action_required" or output["resolution_actions"])
            and (assessment["primary_issue"] != "insufficient_evidence"
                 or (refund == 0 and assessment["confidence"] <= 0.4))
        )
        if not valid:
            output = self.insufficient("VERIFICATION_FAILED")
        self.emit("verification_completed", "verifier",
                  decision_code="PASS" if valid else "DOWNGRADED_INVALID_DRAFT",
                  evidence_refs=output["evidence_refs"])
        return output
