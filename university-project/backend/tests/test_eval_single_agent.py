"""The single-agent benchmark pipeline: parsing, the hand-off to the unchanged rule layer, the fail-safe, metrics and the
conclusion. A fake model stands in; nothing here calls a provider."""
import json

import pytest

from app.llm import LLMResult, LLMRouter
from evaluation import compare, compare_pdf
from evaluation.archetypes import ARCHETYPES, generate
from evaluation.single_agent import (
    FACT_FIELDS,
    fact_matches,
    parse,
    review,
    to_signals,
    truth_facts,
)


class FakeLLM:
    def __init__(self, text: str):
        self.text = text
        self.calls = []

    def complete(self, *, system, user, purpose):
        self.calls.append((system, user, purpose))
        return LLMResult(text=self.text, provider="meta", model="fake", latency_ms=3, input_tokens=100, output_tokens=40)


def _answer(facts: dict, note: str = "A note.") -> str:
    return json.dumps({"payment_id": "x", "facts": facts, "risk_signals": dict.fromkeys(["amount_anomaly", "velocity_anomaly", "device_location_risk", "account_history_risk", "merchant_risk"], 0.5),
                       "flags": ["f"], "analyst_note": note})


def test_parse_takes_the_json_object_and_tolerates_a_code_fence():
    assert parse('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse("Here it is: {\"a\": 2}") == {"a": 2}
    assert parse("no json here") is None
    assert parse("{broken") is None
    assert parse("[1, 2]") is None


def test_missing_or_mistyped_facts_are_refused():
    good = dict.fromkeys(FACT_FIELDS)
    good.update(port_out_open=False, new_payee=True, amount_lkr=1000, new_device_login_24h=False, familiar_payment=False, unusual_amount=False)
    assert to_signals({"facts": good}).new_payee is True
    with pytest.raises(ValueError):
        to_signals({"facts": {k: v for k, v in good.items() if k != "new_payee"}})
    with pytest.raises(ValueError):
        to_signals({"facts": {**good, "port_out_open": "yes"}})
    with pytest.raises(ValueError):
        to_signals({"facts": {**good, "sim_swap_age_hours": True}})


def test_fact_matching_allows_rounding_on_ages_only():
    assert fact_matches(10.3, 10.04) and not fact_matches(11.0, 10.0)
    assert fact_matches(None, None) and not fact_matches(0, None)
    assert fact_matches(True, True) and not fact_matches(1, True)


@pytest.mark.parametrize("archetype", ["routine_bill", "classic_takeover", "port_out_takeover", "patient_mule", "legit_rent_after_new_phone"])
def test_correct_facts_give_exactly_the_rule_layers_decision(boot, archetype):
    from app.facts import collect_signals
    from app.risk import decide_policy
    from evaluation import harness
    from evaluation.single_agent import dossier

    sc = next(s for s in generate(1, 3) if s.archetype == archetype)
    ctx = harness.seed_scenario(sc)
    record = dossier(ctx["customer_id"], ctx["transaction_id"])
    # The record carries no identifiers: no phone, NIC, email or account number.
    text = json.dumps(record)
    for secret in (ctx["phone"], ctx["nic"], ctx["email"], ctx["account"]):
        assert secret not in text
    signals, _ = collect_signals(ctx["customer_id"], ctx["transaction_id"])
    llm = FakeLLM(_answer(truth_facts(signals)))
    out = review(record, llm)
    assert out["parse_ok"] and out["decision"] == decide_policy(signals).decision
    assert out["input_tokens"] == 100 and out["output_tokens"] == 40
    system, user, purpose = llm.calls[0]
    assert "single fraud-review agent" in system and purpose == "single_agent" and json.loads(user)["payment_id"] == ctx["transaction_id"]


def test_an_unusable_answer_fails_safe_to_hold(boot):
    from evaluation import harness
    from evaluation.single_agent import dossier

    sc = next(s for s in generate(1, 3) if s.archetype == "routine_bill")
    ctx = harness.seed_scenario(sc)
    out = review(dossier(ctx["customer_id"], ctx["transaction_id"]), FakeLLM("I would release this payment."))
    assert out["decision"] == "hold" and not out["parse_ok"]


def test_testset_labels_and_kinds():
    cases = compare.build_testset(2, 7)
    assert len(cases) == 2 * len(ARCHETYPES)
    for c in cases:
        assert c["expected_decision"] == ("release" if not c["fraud"] else ("block" if c["archetype"] == "port_out_takeover" else "hold"))
        assert c["borderline"] == (c["group"] == "adversarial" or c["archetype"] in compare.BORDERLINE)
    assert compare.scenario(cases[0]).archetype == cases[0]["archetype"]


def _row(pipeline, case, run, decision, calls=1, note="n"):
    return {"pipeline": pipeline, "case": case, "run": run, "decision": decision, "latency_s": 0.5 if pipeline == "multi" else 0.2,
            "calls": [{"provider": "meta", "in": 100, "out": 10, "ms": 5}] * calls, "note": note, "parse_ok": True,
            "facts": {"new_payee": True}, "factors": []}


def test_summary_counts_agreement_consistency_and_cost():
    testset = [{"id": "A", "fraud": True, "borderline": False, "expected_decision": "hold", "archetype": "classic_takeover", "kind": "clear fraud"},
               {"id": "B", "fraud": False, "borderline": True, "expected_decision": "release", "archetype": "legit_travel", "kind": "borderline"}]
    rows = [_row("multi", "A", r, "hold", calls=5) for r in (1, 2)] + [_row("multi", "B", r, "release", calls=5) for r in (1, 2)]
    rows += [_row("single", "A", 1, "hold"), _row("single", "A", 2, "release"), _row("single", "B", 1, "block"), _row("single", "B", 2, "block")]
    s = compare.summarize(rows, [], testset, {"meta": (1.0, 2.0)}, {"writer": "meta"})
    m, g = s["pipelines"]["multi"], s["pipelines"]["single"]
    assert m["all"]["exact_accuracy"] == 1.0 and m["consistency"]["rate"] == 1.0
    assert g["all"]["fraud_recall"] == 0.5 and g["all"]["false_block_rate"] == 1.0 and g["consistency"]["rate"] == 0.5
    assert s["agreement"]["per_run"] == 0.25
    # Majority with a tie goes to the more cautious decision: hold for A.
    assert s["agreement"]["matrix_multi_rows_single_cols"]["hold"]["hold"] == 1
    assert [d["case"] for d in s["disagreements"]] == ["B"]
    assert m["cost_per_payment_usd"] == pytest.approx(5 * (100 / 1e6 * 1 + 10 / 1e6 * 2))
    assert m["model_calls_per_payment"] == 5 and g["model_calls_per_payment"] == 1
    # No price for a provider means no cost, not a guess.
    assert compare.summarize(rows, [], testset, {}, {"writer": "meta"})["pipelines"]["multi"]["cost_per_payment_usd"] is None


def _result(m_recall, s_recall, m_block=0.0, s_block=0.0, writer="meta"):
    def p(recall, block):
        q = {"exact_accuracy": 0.8, "fraud_recall": recall, "false_hold_rate": 0.2, "false_block_rate": block, "stop_accuracy": 0.8}
        return {"all": q, "borderline": q, "clear": q, "consistency": {"rate": 1.0}, "latency_s": {"median": 1.0, "p95": 2.0},
                "cost_per_payment_usd": None, "model_calls_per_payment": 1, "parse_failures": 0}
    return {"meta": {"writer": writer}, "pipelines": {"multi": p(m_recall, m_block), "single": p(s_recall, s_block)}, "injection": None}


def test_conclusion_follows_the_numbers():
    assert "Keep the multi-agent shape" in compare_pdf.conclusion(_result(0.95, 0.80))[-1]
    assert "Keep the multi-agent shape" in compare_pdf.conclusion(_result(0.95, 0.95, 0.0, 0.1))[-1]
    better = _result(0.90, 0.97)
    better["pipelines"]["single"]["all"]["exact_accuracy"] = 0.9
    assert "viable" in compare_pdf.conclusion(better)[-1]
    assert compare_pdf.conclusion(_result(0.9, 0.9, writer="mock"))[0].startswith("No conclusion")


def test_router_reports_tokens_and_keeps_the_app_temperature():
    sent = {}

    class Transport:
        def post_json(self, url, headers, json, timeout):
            sent.update(json)
            return {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 12, "completion_tokens": 3}}

    router = LLMRouter(meta_api_key="k", transport=Transport())
    result = router.complete(system="s", user="u", purpose="risk")
    assert (result.input_tokens, result.output_tokens) == (12, 3)
    assert sent["temperature"] == 0.2
    router.temperature = 0.0
    router.complete(system="s", user="u", purpose="risk")
    assert sent["temperature"] == 0.0
