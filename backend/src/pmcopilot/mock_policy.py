"""Deterministic stand-in for the model in mock mode.

It reads the conversation like a model would and picks the next delegation or
tool from earlier results, so different incidents take different paths. Traces
it produces are labelled ``mock`` and never presented as model reasoning.
"""

from __future__ import annotations

import contextlib
import json
import re
from typing import Any

from pmcopilot.gateway import ModelReply

ORDER_RE = re.compile(r"\bPO-[A-Z0-9-]+\b")


def _text(m: dict[str, Any]) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return " ".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in c)
    return str(c or "")


def _json_in(text: str) -> dict[str, Any] | None:
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start : i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
                    break
        start = text.find("{", start + 1)
    return None


WORDS = {"three": 3, "five": 5, "seven": 7, "ten": 10, "twelve": 12, "fourteen": 14, "eighteen": 18}
NUM = r"(\d+|" + "|".join(WORDS) + r")"


def _num(t: str) -> int:
    return int(t) if t.isdigit() else WORDS[t]


def _parse_one(q: str) -> dict[str, Any]:
    low = q.lower()
    params: dict[str, Any] = {}
    m = re.search(r"recover (?:at least |by )?" + NUM + r"(?:-| )days?", low) or re.search(NUM + r"[- ]day (?:target|improvement|recovery)", low)
    if m:
        params["target_recovery_days"] = _num(m.group(1))
    m = re.search(r"(?:eliminate|remove|recover|close|clear) (?:the )?(?:entire |whole |full |all (?:of )?(?:the )?)" + NUM + r"[- ]day", low)
    if m:
        params["target_recovery_days"] = _num(m.group(1))
    m = re.search(r"aed\s*([\d,]+(?:\.\d+)?)\s*(k|m)?", low)
    if m:
        amount = float(m.group(1).replace(",", "")) * {"k": 1_000, "m": 1_000_000, None: 1}[m.group(2)]
        params["budget_aed"] = str(int(amount))
    if "lift" in low or "elevator" in low:
        m = re.search(r"(?:eta|deliver\w*|arriv\w*|slip\w*|delay\w*|late)[^.]{0,40}?(?:by |of |\+)?" + NUM + r" (?:calendar )?days?", low) or re.search(
            NUM + r" days? (?:late|later|delay)", low
        )
        if m:
            params["delivery_shifts"] = [{"order_id": "PO-LIFT-T1", "days": _num(m.group(1))}]
    if re.search(r"(minimum|least|lowest|cheapest) (spend|expenditure|cost|budget)|how much (would|will|does) it cost|regardless of (cost|budget)", low):
        params["intent"] = "min_cost"
    elif re.search(r"(maximum|most|how many days)[^.]{0,60}(within|for|under|with)", low):
        params["intent"] = "max_within"
    m = ORDER_RE.search(q)
    if m:
        params["order_id"] = m.group(0)
    if "lift" in low or "elevator" in low:
        params["mentions_lift"] = True
    if "crane" in low:
        params["mentions_crane"] = True
    return params


def parse_question(q: str) -> dict[str, Any]:
    """Earlier turns of a conversation set the context; the follow-up overrides what it restates."""
    params: dict[str, Any] = {"mentions_lift": False, "mentions_crane": False}
    if "Follow-up question:" in q:
        head, follow = q.rsplit("Follow-up question:", 1)
        for earlier in re.findall(r"Earlier question \d+: (.*)", head):
            params.update(_parse_one(earlier))
        params.update(_parse_one(follow))
        return params
    params.update(_parse_one(q))
    return params


def _call(name: str, args: dict[str, Any], n: int) -> ModelReply:
    return ModelReply(None, [{"id": f"call_mock_{n}", "name": name, "arguments": json.dumps(args)}], {}, "mock")


def _final(obj: dict[str, Any]) -> ModelReply:
    return ModelReply(json.dumps(obj), [], {}, "mock")


def policy(messages: list[dict[str, Any]], tools: list[dict[str, Any]], agent: str) -> ModelReply:
    names = [t["name"] for t in tools]
    n = sum(1 for m in messages if m.get("role") == "assistant" and m.get("tool_calls")) + 1
    if agent == "coordinator":
        return _coordinator(messages, names, n)
    return _specialist(agent, messages, names, n)


def _coordinator(messages: list[dict[str, Any]], names: list[str], n: int) -> ModelReply:
    first = next((_text(m) for m in messages if m.get("role") == "user"), "")
    qm = re.search(r"Project director question:(.*?)(?:\n\n|$)", first, re.DOTALL)
    question = qm.group(1).strip() if qm else first
    params = parse_question(question)
    asked: list[str] = []
    for m in messages:
        for tc in m.get("tool_calls") or []:
            with contextlib.suppress(KeyError, json.JSONDecodeError):
                asked.append(json.loads(tc["function"]["arguments"]).get("coworker", ""))
    answers = {}
    for role, m in zip(asked, [m for m in messages if m.get("role") == "tool"], strict=False):
        answers[role] = _json_in(_text(m)) or {"raw": _text(m)[:400]}
    delegate = next((x for x in names if "delegate" in x.lower()), None)

    def go(role: str, task: str, extra: dict[str, Any]) -> ModelReply:
        assert delegate is not None
        ctx = json.dumps({"PARAMS": {**{k: v for k, v in params.items() if not k.startswith("mentions_")}, **extra}})
        return _call(delegate, {"task": task, "context": ctx, "coworker": role}, n)

    sched = answers.get("Schedule diagnosis specialist")
    proc = answers.get("Procurement delay specialist")
    strat = answers.get("Recovery strategy specialist")
    res = answers.get("Resource analysis specialist")
    pol = answers.get("Policy review specialist")
    cost = answers.get("Cost analysis specialist")

    if delegate and sched is None:
        return go("Schedule diagnosis specialist", "Identify which recorded deviations drive the forecast finish and list the critical path.", {})
    eta_driver = None
    if sched:
        for d in [*sched.get("supplier_eta_revisions", []), *sched.get("drivers", []), *sched.get("non_driving", [])]:
            if str(d.get("cause_id", "")).startswith("ETA-"):
                eta_driver = d
                break
    order = params.get("order_id") or (eta_driver["cause_id"][4:] if eta_driver else None)
    if delegate and proc is None and order and (params.get("mentions_lift") or eta_driver):
        return go("Procurement delay specialist", f"Check whether delivery of {order} controls the finish or has float.", {"order_id": order})
    if delegate and strat is None:
        return go("Recovery strategy specialist", "Find the least-cost validated recovery plan for the target within the budget, and the best alternatives.", {})
    feasible = bool(strat and strat.get("target_achievable"))
    target_status = (strat or {}).get("target_status") or "unknown"
    proven_infeasible = target_status == "infeasible"
    blocking = ((strat or {}).get("blocking_groups") or []) if proven_infeasible else []
    if delegate and strat and not feasible and res is None and proc is None and "materials" in blocking and order:
        return go("Procurement delay specialist", f"Target is blocked by material dates; review approved delivery options for {order}.", {"order_id": order})
    if delegate and strat and not feasible and res is None and "resources" in blocking:
        rid = "EQ-CRANE" if params.get("mentions_crane") else (strat.get("resource_hint") or "CR-LIFT")
        return go("Resource analysis specialist", f"Target is blocked by capacity; check {rid} usage and approved additions.", {"resource_id": rid})
    if delegate and feasible and strat and pol is None and strat.get("scenario_ref"):
        return go("Policy review specialist", "Validate the recommended plan against inspections, safety gates and limits.", {"scenario_ref": strat["scenario_ref"]})
    if delegate and feasible and strat and cost is None and proc is None and strat.get("interventions"):
        return go("Cost analysis specialist", "Price the recommended interventions.", {"intervention_ids": strat["interventions"]})

    evidence = sorted({e for a in answers.values() for e in a.get("evidence_ids", [])})
    decisions = [d for a in answers.values() for d in a.get("required_decisions", [])]
    controlling = [x for x in [(sched or {}).get("controlling"), (strat or {}).get("controlling"), (proc or {}).get("assessment")] if x]
    intent = params.get("intent")
    if strat is not None and not feasible and not proven_infeasible and target_status not in ("optimal", "feasible"):
        stated = str(strat.get("statement") or "No optimiser result is available.").rstrip(".") + "."
        if "unresolved" not in stated:
            stated += " Feasibility of the target is unresolved; it has not been shown to be impossible."
        return _final(
            {
                "summary": stated,
                "controlling_constraints": controlling,
                "recommended_scenario_ref": None,
                "evidence_ids": evidence,
                "assumptions": ["Mandatory gates and limits were not relaxed"],
                "uncertainties": [f"Solver status for the target: {target_status}"],
                "required_decisions": [*decisions, "Director to decide whether to re-run the analysis with a longer solver time limit"],
                "escalate": True,
                "escalation_reason": f"Optimiser did not resolve the target (status {target_status})",
            }
        )
    best = (strat or {}).get("best_within_budget") or {}
    uncapped = (strat or {}).get("uncapped") or {}
    if intent == "max_within" and strat:
        summary = (
            f"Within the budget, the most the optimiser can recover is {best.get('recovery_days')} days for AED {best.get('cost_aed')} "
            f"(residual delay {best.get('residual_delay_days')} days)."
            if best.get("feasible")
            else f"No validated plan was found within the budget (solver status {best.get('status', 'unknown')})."
        )
        return _final(
            {
                "summary": summary,
                "controlling_constraints": controlling,
                "recommended_scenario_ref": best.get("scenario_ref") if best.get("feasible") else None,
                "evidence_ids": evidence,
                "assumptions": ["Only approved alternatives were considered"],
                "uncertainties": (strat or {}).get("uncertainties", []),
                "required_decisions": decisions or ["Director to decide whether to submit the scenario for review"],
                "escalate": False,
                "escalation_reason": None,
            }
        )
    if intent == "min_cost" and strat:
        if uncapped.get("feasible"):
            summary = (
                f"The least expenditure that recovers {params.get('target_recovery_days', 12)} days is AED {uncapped.get('cost_aed')} "
                f"(validated; {uncapped.get('approval_label') or 'approval status as shown'})."
            )
        elif uncapped.get("status") == "infeasible":
            summary = f"No approved combination of options recovers {params.get('target_recovery_days', 12)} days at any cost (proven by the solver)."
        else:
            summary = f"The optimiser did not resolve the least cost for {params.get('target_recovery_days', 12)} days (status {uncapped.get('status', 'unknown')})."
            if best.get("feasible"):
                summary += f" The most that can be recovered within the budget is {best.get('recovery_days')} days for AED {best.get('cost_aed')}."
        return _final(
            {
                "summary": summary,
                "controlling_constraints": controlling,
                "recommended_scenario_ref": uncapped.get("scenario_ref") if uncapped.get("feasible") and uncapped.get("approved") else None,
                "evidence_ids": evidence,
                "assumptions": ["Only approved alternatives were considered", "Costs are incremental to the unchanged forecast"],
                "uncertainties": (strat or {}).get("uncertainties", []),
                "required_decisions": [*decisions, "Director to decide whether a spend above the approved budget should be sought"]
                if uncapped.get("feasible") and not uncapped.get("approved")
                else decisions,
                "escalate": not uncapped.get("feasible") or not uncapped.get("approved"),
                "escalation_reason": None if uncapped.get("feasible") and uncapped.get("approved") else "Target needs a decision beyond the approved budget or options",
            }
        )
    if feasible:
        summary = str((strat or {}).get("statement") or "")
        if proc and "slack" in str(proc.get("assessment", "")):
            summary += " The lift delivery has float and is not controlling; the recovery targets the controlling activities instead."
        return _final(
            {
                "summary": summary,
                "controlling_constraints": controlling,
                "recommended_scenario_ref": (strat or {}).get("scenario_ref"),
                "evidence_ids": evidence,
                "assumptions": ["Only approved alternatives were considered"],
                "uncertainties": (strat or {}).get("uncertainties", []),
                "required_decisions": decisions or ["Director to decide whether to submit the scenario for review"],
                "escalate": False,
                "escalation_reason": None,
            }
        )
    reason = str((strat or {}).get("statement") or "No validated plan was found.")
    if blocking:
        reason += f" Blocking constraint groups (isolated sensitivity runs): {', '.join(blocking)}."
    inconclusive = (strat or {}).get("inconclusive_groups") or []
    if inconclusive:
        reason += f" Sensitivity runs reached the time limit for: {', '.join(inconclusive)}; their effect is unresolved."
    if best.get("feasible"):
        reason += f" Feasible alternative: recover {best.get('recovery_days')} days within the budget for AED {best.get('cost_aed')}."
    if uncapped.get("feasible"):
        reason += f" Reaching the target needs AED {uncapped.get('cost_aed')}, above the approved budget."
    elif uncapped.get("status") == "infeasible":
        reason += " The target is not reachable with the approved options at any cost (proven by the solver)."
    elif strat:
        reason += f" Whether more budget would reach the target is unresolved (solver status {uncapped.get('status', 'unknown')})."
    return _final(
        {
            "summary": reason,
            "controlling_constraints": controlling,
            "recommended_scenario_ref": best.get("scenario_ref") if best.get("feasible") else None,
            "evidence_ids": evidence,
            "assumptions": ["Mandatory gates and limits were not relaxed"],
            "uncertainties": [],
            "required_decisions": [*decisions, "Director to decide: accept a smaller recovery, revise the target, or seek approval for additional options"],
            "escalate": True,
            "escalation_reason": "Target not achievable with approved alternatives after bounded attempts",
        }
    )


def _specialist(agent: str, messages: list[dict[str, Any]], names: list[str], n: int) -> ModelReply:
    task_text = " ".join(_text(m) for m in messages if m.get("role") == "user")
    found = _json_in(task_text[task_text.find("PARAMS") - 2 :]) if "PARAMS" in task_text else None
    params = (found or {}).get("PARAMS", {})
    results = [_json_in(_text(m)) or {} for m in messages if m.get("role") == "tool"]
    if not results:
        if agent == "schedule" and "identify_delay_causes" in names:
            return _call("identify_delay_causes", {}, n)
        if agent == "procurement" and "inspect_material_availability" in names:
            return _call("inspect_material_availability", {"order_id": params.get("order_id", "PO-LIFT-T1")}, n)
        if agent == "strategy" and "optimise_recovery_schedule" in names:
            args = {k: params[k] for k in ("target_recovery_days", "budget_aed", "delivery_shifts") if k in params}
            return _call("optimise_recovery_schedule", args, n)
        if agent == "resources" and "check_resource_capacity" in names:
            return _call("check_resource_capacity", {"resource_id": params.get("resource_id", "EQ-CRANE")}, n)
        if agent == "policy" and "validate_mandatory_constraints" in names:
            return _call("validate_mandatory_constraints", {"scenario_ref": params.get("scenario_ref", "")}, n)
        if agent == "cost" and "calculate_acceleration_cost" in names:
            return _call("calculate_acceleration_cost", {"intervention_ids": params.get("intervention_ids", [])[:30] or ["none"]}, n)
        return _final({"note": "no suitable tool for this request", "required_decisions": ["Coordinator to supply missing information"]})
    r = results[-1]
    if "error" in r:
        return _final({"error": r["error"], "required_decisions": ["Missing or invalid input; coordinator to clarify"]})
    data = r.get("data", {})
    base = {"evidence_ids": r.get("evidence_ids", []), "required_decisions": r.get("required_decisions", []), "uncertainties": r.get("uncertainties", [])}
    if agent == "schedule":
        drivers = data.get("drivers", [])
        top = drivers[0] if drivers else {}
        return _final(
            {
                **base,
                "drivers": drivers[:5],
                "non_driving": data.get("non_driving", []),
                "supplier_eta_revisions": data.get("supplier_eta_revisions", []),
                "controlling": f"{top.get('description', 'n/a')} (but-for {top.get('but_for_days')} days)" if top else None,
            }
        )
    if agent == "procurement":
        return _final({**base, "assessment": data.get("assessment"), "minimum_float_wd": data.get("minimum_float_wd"), "alternatives": r.get("alternatives", [])})
    if agent == "strategy":
        outcome = data.get("target_outcome") or {}
        alts = data.get("alternatives") or []
        status = outcome.get("status") or data.get("status") or "unknown"
        rec = alts[0] if alts and alts[0].get("approved") else None
        infeas = data.get("infeasibility") or {}
        return _final(
            {
                **base,
                "target_achievable": bool(outcome.get("achievable_within_budget")),
                "target_status": status,
                "statement": outcome.get("statement") or data.get("error") or f"The optimiser returned no result for the target (status {status}); feasibility is not established.",
                "scenario_ref": rec["scenario_ref"] if rec else None,
                "interventions": rec["interventions"] if rec else [],
                "controlling": rec.get("controlling") if rec else None,
                "blocking_groups": infeas.get("blocking_groups", []),
                "inconclusive_groups": infeas.get("inconclusive_groups", []),
                "best_within_budget": next((a for a in alts if a.get("label", "").startswith("Maximum recovery within")), None),
                "uncapped": next((a for a in alts if "without budget cap" in a.get("label", "")), None),
            }
        )
    if agent == "resources":
        return _final({**base, "peak_units": data.get("peak_units"), "days_at_capacity": data.get("days_at_capacity"), "additions": data.get("approved_additions", [])})
    if agent == "policy":
        return _final({**base, "valid": data.get("valid"), "conditional_gates": data.get("conditional_gates", []), "violations": data.get("violations", [])})
    return _final({**base, "total_aed": data.get("total_aed"), "within_budget": data.get("within_budget")})
