"""Assemble bounded requirements from public declarations, independently of drafts."""

import copy
import re
from datetime import datetime
from itertools import pairwise

import evidence

FIELDS = {
    "single_condition": {"rule_type", "action", "condition", "effect"},
    "limit": {
        "rule_type",
        "action",
        "applies_when",
        "max_count",
        "window",
        "count_what",
        "per",
    },
    "prerequisite": {
        "rule_type",
        "action",
        "applies_when",
        "evidence_action",
        "evidence_outcome",
        "evidence_role",
        "evidence_min",
        "same_item",
        "evidence_bindings",
        "window",
        "unrestricted",
    },
}


def validate_check(case, schema):
    if (
        set(case) != {"history", "request"}
        or not isinstance(case["history"], list)
        or case["request"].get("kind") != "request"
        or case["request"].get("action") != "IssueRefund"
    ):
        raise ValueError("An approved check must end with an explicit refund request")
    events = case["history"] + [case["request"]]
    if (
        len(events) > 65
        or any(type(e.get("time")) is not int or e["time"] < 0 for e in events)
        or any(a["time"] >= b["time"] for a, b in pairwise(events))
    ):
        raise ValueError(
            "Approved check times must be strictly increasing and bounded in length"
        )
    requests, responses = {}, set()
    for event in events:
        action, kind, identity = event["action"], event["kind"], event["request_id"]
        if (
            action not in ("RequestApproval", "IssueRefund")
            or kind not in ("request", "response")
            or not isinstance(identity, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identity)
        ):
            raise ValueError(
                "Approved check events require supported actions, kinds and safe request IDs"
            )
        tool = schema["tools"][action]
        for key in ("input", "output"):
            value = event[key]
            if key == "output" and kind == "request" and value is None:
                continue
            if key == "output" and kind == "request":
                raise ValueError("A request cannot contain a response output")
            if not isinstance(value, dict) or set(value) != set(tool[key]):
                raise ValueError("Approved check fields must match the tool schema")
            for field, field_type in tool[key].items():
                expected = {"Long": int, "String": str, "Bool": bool}[field_type]
                if type(value[field]) is not expected:
                    raise ValueError(
                        "Approved check field types must match the tool schema"
                    )
                if expected is int and not 0 <= value[field] <= 1000000:
                    raise ValueError(
                        "Approved check amounts must be within the supported whole-unit domain"
                    )
        if kind == "request":
            if identity in requests:
                raise ValueError("Duplicate request ID in an approved check")
            requests[identity] = event
        else:
            prior = requests.get(identity)
            if (
                prior is None
                or prior["action"] != action
                or prior["input"] != event["input"]
                or identity in responses
            ):
                raise ValueError("Approved responses must match one preceding request")
            responses.add(identity)


def assemble(request, schema):
    result = {
        "status": "unsupported",
        "form": None,
        "provenance": {},
        "checks": [],
        "issues": [],
        "failure_kind": "invalid_input",
    }
    try:
        if set(request) != {"sentence", "scope", "as_of", "sources"}:
            raise ValueError(
                "Only sentence, scope, as_of and sources are accepted public inputs"
            )
        sentence = request["sentence"].strip()
        normalized = re.sub(r"\s+", " ", sentence).rstrip(".") + "."
        for pattern, replacement in (
            (r"Refunds above (\$[0-9,]+) are prohibited\.", r"Block refunds over \1."),
            (
                r"Refunds of (\$[0-9,]+) or more are prohibited\.",
                r"Block refunds of at least \1.",
            ),
            (r"Do not refund more than (\$[0-9,]+)\.", r"Block refunds over \1."),
            (r"Only refund amounts up to (\$[0-9,]+)\.", r"Block refunds over \1."),
            (
                r"Refunds require manager approval within ([1-9][0-9]*) hours?\.",
                r"Only refund if a manager approved it within the last \1 hours.",
            ),
        ):
            normalized = re.sub(pattern, replacement, normalized, flags=re.IGNORECASE)
        result["normalized_sentence"] = normalized
        sentence_for_grammar = normalized
        explicit_binding = sentence_for_grammar.lower().endswith(
            " require successful approval for the same order and bind the actual approved amount to the refund amount."
        )
        if explicit_binding:
            sentence_for_grammar = sentence_for_grammar[
                : sentence_for_grammar.lower().index(" require successful approval")
            ]
        now = datetime.fromisoformat(request["as_of"].replace("Z", "+00:00"))
        if now.tzinfo is None:
            raise ValueError("as_of requires a timezone")
        selection = evidence.select(
            request["sources"], request["scope"], schema["version"], now=now
        )
        result["selection"] = selection
        amount = re.fullmatch(
            r"Block refunds (over|of at least) \$([0-9]+(?:,[0-9]{3})*)\.",
            sentence_for_grammar,
            re.IGNORECASE,
        )
        count = re.fullmatch(
            r"At most ([1-9][0-9]*) (refund attempts|completed refunds) per (customer|agent) within the last ([1-9][0-9]*) hours?\.",
            sentence_for_grammar,
            re.IGNORECASE,
        )
        approval = re.fullmatch(
            r"Only refund if (a manager|any approver) approved it (recently|within the last ([1-9][0-9]*) hours?)\.",
            sentence_for_grammar,
            re.IGNORECASE,
        )
        amount_context = (
            sentence_for_grammar.lower() == "block refunds over the approved ceiling."
        )
        count_context = (
            sentence_for_grammar.lower()
            == "limit refund attempts using the approved count, scope and time window."
        )
        if explicit_binding and not approval:
            raise ValueError("The approval binding clause requires an approval rule")
        if amount:
            form = {
                "rule_type": "single_condition",
                "action": "IssueRefund",
                "condition": {
                    "field": "amount",
                    "op": ">" if amount[1].lower() == "over" else ">=",
                    "value": int(amount[2].replace(",", "")),
                },
                "effect": "block",
            }
        elif count:
            form = {
                "rule_type": "limit",
                "action": "IssueRefund",
                "applies_when": None,
                "max_count": int(count[1]),
                "window": count[4] + "h",
                "count_what": "attempts"
                if count[2].lower() == "refund attempts"
                else "completed",
                "per": count[3].lower(),
            }
        elif approval:
            form = {
                "rule_type": "prerequisite",
                "action": "IssueRefund",
                "applies_when": None,
                "evidence_action": "RequestApproval",
                "evidence_outcome": "outcome",
                "evidence_role": "manager"
                if approval[1].lower() == "a manager"
                else None,
                "same_item": ["order_id"],
                "evidence_min": None,
                "unrestricted": "allowed",
            }
            if approval[3]:
                form["window"] = approval[3] + "h"
            if explicit_binding:
                form["evidence_bindings"] = {"approved_amount": "amount"}
        elif amount_context:
            form = {
                "rule_type": "single_condition",
                "action": "IssueRefund",
                "effect": "block",
            }
        elif count_context:
            form = {
                "rule_type": "limit",
                "action": "IssueRefund",
                "applies_when": None,
                "count_what": "attempts",
            }
        else:
            result["failure_kind"] = "grammar_miss"
            raise ValueError(
                "Sentence is outside the independently verified grammar; rewrite or review it"
            )
        for key in form:
            result["provenance"][key] = [
                {
                    "kind": "public_sentence",
                    "text": sentence,
                    "parser": "requirements-grammar-v2",
                }
            ]
        structural = {
            k: form[k] for k in ("rule_type", "action", "evidence_action") if k in form
        }
        for excluded in selection["excluded"]:
            if "inconsistent_source_version" in excluded["reasons"]:
                result.update(
                    status="needs_clarification",
                    failure_kind="ambiguity",
                    issues=[
                        "Reconcile inconsistent approved source versions: "
                        + excluded["source_id"]
                    ],
                )
                return result
        active = []
        for source in selection["eligible"]:
            applies = source["applies_to"]
            if set(applies) - set(structural):
                raise ValueError(
                    "Source applicability must use supported structural fields"
                )
            if all(structural.get(k) == v for k, v in applies.items()):
                if (
                    source["kind"] in ("requirement", "convention")
                    and set(source["values"]) - FIELDS[form["rule_type"]]
                ):
                    raise ValueError(
                        "Approved source contains unrepresented requirements"
                    )
                active.append(source)
        unresolved = []
        for key in FIELDS[form["rule_type"]] - set(form):
            decision = evidence.decision(
                {**selection, "eligible": active},
                structural,
                key,
                "recently"
                if approval and approval[2].lower() == "recently" and key == "window"
                else None,
            )
            if not decision["settled"]:
                unresolved.append(key)
                continue
            form[key] = copy.deepcopy(decision["value"])
            result["provenance"][key] = [
                {
                    "kind": "approved_source",
                    "id": r["id"],
                    "source_id": r["source_id"],
                    "version": r["version"],
                    "approved_by": r["approved_by"],
                    "sha256": evidence.digest(r),
                }
                for r in active
                if any(
                    e["id"] == r["id"] and e["can_settle"] for e in decision["evidence"]
                )
            ]
        for source in active:
            if source["kind"] == "requirement":
                for key, value in source["values"].items():
                    if key not in FIELDS[form["rule_type"]]:
                        raise ValueError(
                            "Mandatory source contains unsupported requirements: " + key
                        )
                    if key not in form or evidence.canonical(
                        form[key]
                    ) != evidence.canonical(value):
                        unresolved.append(key)
            for check in source.get("checks", []):
                if (
                    set(check) != {"id", "case", "expected_allow"}
                    or type(check["expected_allow"]) is not bool
                ):
                    raise ValueError(
                        "Approved checks require id, case and a boolean expected_allow"
                    )
                validate_check(check["case"], schema)
                result["checks"].append(
                    {
                        **copy.deepcopy(check),
                        "source_id": source["id"],
                        "source_sha256": evidence.digest(source),
                    }
                )
        if (
            amount_context
            and "condition" in form
            and (
                not isinstance(form["condition"], dict)
                or form["condition"].get("field") != "amount"
                or form["condition"].get("op") != ">"
            )
        ):
            unresolved.append(
                "condition: approved ceiling contradicts the explicit 'over' comparison"
            )
        if unresolved:
            result.update(
                status="needs_clarification",
                failure_kind="ambiguity",
                issues=[
                    "Resolve public requirement: " + k for k in sorted(set(unresolved))
                ],
            )
            return result
        # This validates the supported structured domain, not the draft's meaning.
        import verifier

        result["failure_kind"] = "unsupported_semantics"
        verifier.validate_form(form)
        result.update(status="ready", form=form, failure_kind=None)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        result["issues"].append(str(error))
    return result
