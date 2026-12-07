"""The single-agent pipeline: one model call reads the whole case record and returns facts, risk scores and a note.

Its facts are turned into the same Signals the multi-agent pipeline reads from the records, and the SAME, unchanged
rule layer (app.risk.decide_policy) makes the release / hold / block decision. The model never decides.
If the answer is not valid JSON, or a fact is missing, the pipeline fails safe: the payment is held and the run is
marked as a parse failure.
"""

import json
import re
import time
from pathlib import Path

PROMPT = Path(__file__).with_name("prompts") / "single_agent.txt"

FACT_FIELDS = [
    "sim_swap_age_hours", "new_imei_age_hours", "location_change_age_hours", "port_out_open", "new_payee", "amount_lkr",
    "password_reset_age_hours", "new_device_login_24h", "familiar_payment", "unusual_amount",
]
SIGNAL_FIELDS = ["amount_anomaly", "velocity_anomaly", "device_location_risk", "account_history_risk", "merchant_risk"]


def system_prompt() -> str:
    return PROMPT.read_text(encoding="utf-8")


def dossier(customer_id: str, transaction_id: str) -> dict:
    """The raw case record, read from the same tables the multi-agent tools read. No phone, NIC, email or account."""
    from datetime import timedelta

    from app.db import session_scope
    from app.models import SimEvent, Transaction, User
    from app.privacy import untrusted
    from app.profile import LOOKBACK_DAYS, SPENDING_KINDS
    from app.util import aware, iso, utcnow

    now = utcnow()
    with session_scope() as session:
        user = session.get(User, customer_id)
        tx = session.get(Transaction, transaction_id)
        events = session.query(SimEvent).filter(SimEvent.phone == user.phone).order_by(SimEvent.occurred_at).all()
        rows = session.query(Transaction).filter(Transaction.customer_id == customer_id).order_by(Transaction.occurred_at).all()
        since = now - timedelta(days=LOOKBACK_DAYS)
        history = [
            {"payee": untrusted(r.payee), "amount_lkr": r.amount_lkr, "occurred_at": iso(r.occurred_at)}
            for r in rows
            if r.id != tx.id and r.kind in SPENDING_KINDS and r.status in ("completed", "released")
            and aware(r.occurred_at) >= aware(since) and aware(r.occurred_at) < aware(now)
        ]
        account = [
            {"kind": r.kind, "occurred_at": iso(r.occurred_at), **({"new_device": bool((r.detail or {}).get("new_device"))} if r.kind == "login" else {})}
            for r in rows if r.kind in ("password_reset", "login")
        ]
        return {
            "payment_id": tx.id,
            "now": iso(now),
            "pending_payment": {"amount_lkr": tx.amount_lkr, "payee": untrusted(tx.payee), "new_payee": bool(tx.new_payee), "created_at": iso(tx.occurred_at)},
            "operator_events": [{"type": e.event_type, "occurred_at": iso(e.occurred_at), "detail": e.detail or {}} for e in events],
            "account_events": account,
            "payment_history": history,
        }


def parse(text: str) -> dict | None:
    """The JSON object in the reply, or None. Tolerates a code fence around it, nothing else."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(cleaned[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _num(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("number expected")
    return float(value)


def to_signals(answer: dict):
    """The model's facts as the rule layer's Signals. Raises ValueError when a fact is missing or the wrong type."""
    from app.risk import Signals

    facts = answer.get("facts")
    if not isinstance(facts, dict) or any(k not in facts for k in FACT_FIELDS):
        raise ValueError("facts missing")
    for k in ("port_out_open", "new_payee", "new_device_login_24h", "familiar_payment", "unusual_amount"):
        if not isinstance(facts[k], bool):
            raise ValueError(f"{k} must be true or false")
    swap = _num(facts["sim_swap_age_hours"])
    return Signals(
        sim_swap_age_hours=swap,
        new_imei_age_hours=_num(facts["new_imei_age_hours"]),
        location_change_age_hours=_num(facts["location_change_age_hours"]),
        port_out=facts["port_out_open"],
        new_payee=facts["new_payee"],
        amount_lkr=int(_num(facts["amount_lkr"]) or 0),
        password_reset_age_hours=_num(facts["password_reset_age_hours"]),
        new_device_login=facts["new_device_login_24h"],
        swapped=swap is not None and swap <= 240,
        familiar_payment=facts["familiar_payment"],
        unusual_amount=facts["unusual_amount"],
    )


def truth_facts(signals) -> dict:
    """The facts as the multi-agent pipeline reads them from the records, in the single agent's field names."""
    return {
        "sim_swap_age_hours": signals.sim_swap_age_hours, "new_imei_age_hours": signals.new_imei_age_hours,
        "location_change_age_hours": signals.location_change_age_hours, "port_out_open": signals.port_out,
        "new_payee": signals.new_payee, "amount_lkr": signals.amount_lkr, "password_reset_age_hours": signals.password_reset_age_hours,
        "new_device_login_24h": signals.new_device_login, "familiar_payment": signals.familiar_payment, "unusual_amount": signals.unusual_amount,
    }


def fact_matches(got, want) -> bool:
    """Ages count as right within 0.5 hours (the reply rounds); everything else must be equal."""
    if want is None or got is None:
        return want is None and got is None
    if isinstance(want, bool):
        return got is want
    try:
        return abs(float(got) - float(want)) <= 0.5
    except (TypeError, ValueError):
        return False


def review(record: dict, llm) -> dict:
    """One model call and the rule layer. Returns the decision and everything measured about the call."""
    from app.privacy import PrivacyViolation
    from app.risk import Signals, decide_policy

    started = time.perf_counter()
    try:
        reply = llm.complete(system=system_prompt(), user=json.dumps(record, ensure_ascii=False, indent=1), purpose="single_agent")
        text, provider, model = reply.text, reply.provider, reply.model
        tokens_in, tokens_out = reply.input_tokens, reply.output_tokens
    except PrivacyViolation:
        text, provider, model, tokens_in, tokens_out = "", "refused", "privacy guard", None, None
    model_s = time.perf_counter() - started
    answer = parse(text)
    error = None
    try:
        if answer is None:
            raise ValueError("reply is not JSON")
        signals = to_signals(answer)
    except (ValueError, TypeError) as exc:
        error = str(exc)
        signals = None
    if signals is None:
        # Fail safe: with no usable facts the payment waits for the customer, as a held payment does.
        result = decide_policy(Signals(amount_lkr=record["pending_payment"]["amount_lkr"] or 0))
        decision, score, factors = "hold", result.score, []
    else:
        result = decide_policy(signals)
        decision, score, factors = result.decision, result.score, [f["code"] for f in result.factors]
    answer = answer or {}
    return {
        "decision": decision, "score": score, "factors": factors, "parse_ok": error is None, "parse_error": error,
        "facts": answer.get("facts") if isinstance(answer.get("facts"), dict) else None,
        "risk_signals": answer.get("risk_signals") if isinstance(answer.get("risk_signals"), dict) else None,
        "flags": answer.get("flags") if isinstance(answer.get("flags"), list) else None,
        "note": str(answer.get("analyst_note") or ""),
        "model_s": model_s, "provider": provider, "model": model, "input_tokens": tokens_in, "output_tokens": tokens_out,
    }
