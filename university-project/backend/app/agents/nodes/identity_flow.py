"""The identity check before a payment is released (after the customer said "Yes, it was me").

    Step 1  device biometric: the customer's registered phone signs a challenge after Face ID or the fingerprint
            (skipped when the customer has no passkey yet; the face check then decides alone)
    Step 2  live face check: a random pattern of head moves, checked for spoofs, and matched to the enrolled face

    both pass                          -> the payment goes on to release (through the usual last re-check)
    a spoof code, first time           -> a friendly message and one more try with a new pattern
    a spoof code, second time          -> STOP: held for an analyst, marked HIGH RISK, no passcode offered
    a genuine problem (dark, a move    -> up to three tries in all, each with a new pattern; then the phone's passcode
    not finished, an unsure match)
    passcode right, amount <= limit    -> released, logged "released_via_passcode_fallback"
    passcode right, amount > limit     -> held for an analyst to approve (the customer is told it is a short hold)
    passcode wrong 3 times, or cancel  -> held for an analyst

The flow never ends with a bare "verification failed": every end is a release or a hold with a person and a reason.
Every attempt is saved for the analyst (app.models.IdentityCheck): scores, reason codes, the moves with their times and,
for a failed face step, three small encrypted thumbnails that are deleted after a few days.
"""
import base64
import json
import logging
from datetime import timedelta

from app import identity
from app.events import emit
from app.ledger import set_case_fields
from app.util import nid, utcnow

log = logging.getLogger("payshield.identity")


# ---------------------------------------------------------------- the record for the analyst

def record(case_id: str, customer_id: str, kind: str, result: str, reason: str, *, attempt: int = 1, info: dict | None = None,
           thumbnails: list | None = None, platform: str | None = None, biometric_type: str | None = None) -> None:
    from app.crypto import encrypt
    from app.db import session_scope
    from app.models import IdentityCheck
    from app.runtime import runtime

    info = info or {}
    sealed = None
    until = None
    if thumbnails:
        sealed = encrypt(json.dumps([base64.b64encode(t).decode() for t in thumbnails]), runtime.settings.encryption_key, "thumbs")
        until = utcnow() + timedelta(days=int(identity.config()["thumbnail_days"]))
    with session_scope() as session:
        session.add(IdentityCheck(
            id=nid("idc"), case_id=case_id, customer_id=customer_id, attempt=attempt, kind=kind, platform=platform,
            biometric_type=biometric_type, pattern=info.get("pattern"), steps=info.get("steps"), moves=info.get("moves"),
            liveness_score=info.get("liveness_score"), match_score=info.get("match_score"), brightness=info.get("brightness"),
            scores=info.get("scores"), flags=info.get("flags") or [], result=result, reason=reason, thumbnails=sealed, thumbnails_until=until,
        ))


def purge_thumbnails() -> int:
    """Delete thumbnails past their keep-until time. Called whenever the analyst view reads the checks."""
    from app.db import session_scope
    from app.models import IdentityCheck

    with session_scope() as session:
        rows = session.query(IdentityCheck).filter(IdentityCheck.thumbnails.isnot(None), IdentityCheck.thumbnails_until < utcnow()).all()
        for row in rows:
            row.thumbnails = None
        return len(rows)


# ---------------------------------------------------------------- prompts

def device_prompt(retake: bool = False) -> dict:
    prompt = {"type": "device", "purpose": "device", "title": "Confirm it is you", "message": "Use Face ID or your fingerprint on this phone."}
    if retake:
        prompt["retake"] = True
        prompt["hints"] = ["That did not go through. Try again, and use the same phone you registered with."]
    return prompt


def passcode_prompt(failures: int = 0) -> dict:
    prompt = {
        "type": "passcode", "purpose": "passcode", "title": "Use your phone's passcode",
        "message": "We could not finish the face check. Unlock with your phone's passcode (or Face ID / fingerprint if it offers it) to continue.",
    }
    if failures:
        prompt["retake"] = True
        prompt["hints"] = [f"That did not work. {int(identity.config()['fallback_max_failures']) - failures} tries left."]
    return prompt


# ---------------------------------------------------------------- ends of the flow

def hold(case_id: str, state: dict, *, reason_code: str, analyst: str, customer: str, high_risk: bool = False) -> dict:
    """Keep the money held and give the case to an analyst, with a plain reason. Never a dead end for the customer."""
    from app.agents.base import _send

    fields = {"verification_passed": False, "verification_detail": analyst, "pending_prompt": None, "identity_outcome": "HELD_FOR_ANALYST"}
    if high_risk:
        fields["identity_flag"] = "HIGH_RISK"
    set_case_fields(case_id, **fields)
    emit(case_id, agent="verification", state="done", message=analyst)
    return {
        "customer_decision": "yes", "timed_out": True, "verification_passed": False, "step": "timeout", "escalation_reason": reason_code,
        "hold_message": customer, "hold_analyst": analyst, **_send(case_id, "verify_wait", "escalate", {"reason": reason_code}),
    }


def release(case_id: str, state: dict, detail: str, outcome: str, extra: dict | None = None) -> dict:
    from app.agents.nodes.verification import _pass_on_face

    set_case_fields(case_id, identity_outcome=outcome)
    return _pass_on_face(case_id, detail, extra)


# ---------------------------------------------------------------- after each step

def after_device(state: dict, payload: dict, start_face) -> dict:
    """Step 1 answered. payload["passkey"] is built by the server route after it verified the phone's signature."""
    case_id, customer_id = state["case_id"], state["customer_id"]
    answer = payload.get("passkey") or {}
    attempt = int(state.get("device_failures") or 0) + 1
    if answer.get("ok"):
        record(case_id, customer_id, "device", "PASSED", "The registered phone confirmed its owner.", attempt=attempt,
               platform=answer.get("platform"), biometric_type=answer.get("biometric_type"))
        emit(case_id, agent="verification", state="calling_tool", tool_name="device_biometric", tool_args={"platform": answer.get("platform")}, result_summary="the registered phone confirmed its owner")
        return {**start_face(state), "device_ok": True}
    failures = attempt
    why = "cancelled on the phone" if answer.get("cancelled") else (answer.get("error") or "the phone's answer was not accepted")
    record(case_id, customer_id, "device", "RETRY" if failures < int(identity.config()["fallback_max_failures"]) else "HELD_FOR_ANALYST", f"Device check failed: {why}.", attempt=attempt)
    if failures >= int(identity.config()["fallback_max_failures"]):
        return hold(case_id, state, reason_code="device", analyst=f"The phone could not confirm its owner ({why}, {failures} times). Held for an analyst.",
                    customer="We could not confirm it is you on this phone. The payment is safely on hold and a person on our fraud desk will review it.")
    from app.agents.nodes.verification import _fresh_clock

    set_case_fields(case_id, status="waiting_liveness", pending_prompt=device_prompt(retake=True), **_fresh_clock())
    return {"customer_decision": "yes", "timed_out": False, "step": "device", "device_failures": failures}


def after_face(state: dict, result, start_questions, liveness_prompt) -> dict:
    """Step 2 answered with a random-pattern scan (face.Result with .identity)."""
    from app.agents.nodes.verification import _fresh_clock, _questions_on

    cfg = identity.config()
    case_id, customer_id = state["case_id"], state["customer_id"]
    info = result.identity
    cls = info.get("class")
    attempts = int(state.get("identity_attempts") or 0) + 1
    spoofs = int(state.get("spoof_strikes") or 0)
    spoof_seen = bool(state.get("spoof_seen"))
    flags = info.get("flags") or []
    base = {"customer_decision": "yes", "timed_out": False, "identity_attempts": attempts, "last_pattern": info.get("pattern"), "face_verdict": result.verdict}
    set_case_fields(case_id, face_score=result.score, face_verdict=result.verdict)
    emit(
        case_id, agent="verification", state="calling_tool", tool_name="liveness_check",
        tool_args={"pattern": info.get("pattern"), "steps": ", ".join(info.get("steps") or [])},
        result_summary=f"{cls}: liveness {info.get('liveness_score')}, match {info.get('match_score')}" + (f", codes {', '.join(flags)}" if flags else ""),
    )

    if cls == "pass":
        record(case_id, customer_id, "face", "PASSED", identity.explain([], "PASSED"), attempt=attempts, info=info)
        if _questions_on():
            return {**base, **start_questions(result)}
        out = release(case_id, state, f"Device and live face check passed (pattern {info.get('pattern')}, liveness {info.get('liveness_score')}, match {info.get('match_score')}).",
                      "RELEASED", {**base, "face_score": result.score or 0.0})
        if result.embedding and (result.score or 0) >= 90 and result.verdict == "match":
            out["face_embedding"] = result.embedding
        return out

    if cls == "spoof":
        spoofs += 1
        if spoofs > int(cfg["spoof_retries"]):
            record(case_id, customer_id, "face", "HELD_FOR_ANALYST", identity.explain(flags, "HELD_FOR_ANALYST") + " Second spoof signal: high risk.", attempt=attempts, info=info, thumbnails=result.thumbnails)
            return {**base, "spoof_strikes": spoofs, "spoof_seen": True, **hold(
                case_id, state, reason_code="face_spoof", high_risk=True,
                analyst="HIGH RISK: the face check showed signs of a spoof twice (" + ", ".join(flags) + "). Held for an analyst; no passcode fallback was offered.",
                customer="We could not complete the check, so the payment is safely on hold. A person on our fraud desk will contact you.",
            )}
        record(case_id, customer_id, "face", "RETRY", identity.explain(flags, "RETRY"), attempt=attempts, info=info, thumbnails=result.thumbnails)
        hints = ["We could not confirm a live face. Hold the phone yourself, in good light, and follow each arrow as it appears."]
        set_case_fields(case_id, status="waiting_liveness", pending_prompt=liveness_prompt(case_id, retake=True, hints=hints, previous=info.get("pattern")), **_fresh_clock())
        return {**base, "step": "liveness", "spoof_strikes": spoofs, "spoof_seen": True}

    # genuine: dark, a move not finished, an unsure match, poor picture
    if attempts < int(cfg["max_attempts"]):
        record(case_id, customer_id, "face", "RETRY", identity.explain(flags, "RETRY"), attempt=attempts, info=info, thumbnails=result.thumbnails)
        hints = result.hints or ["Let's try once more. Follow each arrow as it appears."]
        prompt = liveness_prompt(case_id, retake=True, hints=hints, previous=info.get("pattern"))
        if "LOW_LIGHT" in flags:
            prompt["low_light"] = True  # the app flashes the screen white and asks for more light
        set_case_fields(case_id, status="waiting_liveness", pending_prompt=prompt, **_fresh_clock())
        return {**base, "step": "liveness"}
    from app.passkeys import has_passkey

    if spoof_seen or not has_passkey(customer_id):
        why = "an earlier attempt showed a spoof signal" if spoof_seen else "this customer has no registered phone for the passcode fallback"
        record(case_id, customer_id, "face", "HELD_FOR_ANALYST", identity.explain(flags, "HELD_FOR_ANALYST"), attempt=attempts, info=info, thumbnails=result.thumbnails)
        return {**base, **hold(case_id, state, reason_code="face", analyst=f"The face check did not pass in {attempts} tries ({', '.join(flags)}), and {why}. Held for an analyst.",
                               customer="We could not finish the check. The payment is safely on hold and a person on our fraud desk will review it.")}
    record(case_id, customer_id, "face", "FAILED", identity.explain(flags, "FAILED") + " Passcode fallback offered.", attempt=attempts, info=info, thumbnails=result.thumbnails)
    set_case_fields(case_id, status="waiting_liveness", pending_prompt=passcode_prompt(), **_fresh_clock())
    emit(case_id, agent="verification", state="waiting_for_customer", message=f"Face check not passed in {attempts} tries with no spoof signal ({', '.join(flags)}). Offering the phone's passcode.")
    return {**base, "step": "passcode", "passcode_failures": 0}


def after_passcode(state: dict, payload: dict) -> dict:
    from app.agents.nodes.verification import _fresh_clock

    cfg = identity.config()
    case_id, customer_id = state["case_id"], state["customer_id"]
    answer = payload.get("passkey") or {}
    failures = int(state.get("passcode_failures") or 0)
    amount = int(state.get("amount_lkr") or 0)
    limit = int(cfg["fallback_limit_lkr"])
    if answer.get("ok"):
        if amount <= limit:
            record(case_id, customer_id, "passcode", "RELEASED_VIA_FALLBACK", f"Released via the passcode fallback (LKR {amount:,} is within the LKR {limit:,} limit).",
                   attempt=failures + 1, platform=answer.get("platform"), biometric_type=answer.get("biometric_type"))
            log.info("released_via_passcode_fallback case=%s", case_id)
            return release(case_id, state, f"released_via_passcode_fallback: the registered phone's passcode confirmed the owner; LKR {amount:,} is within the LKR {limit:,} fallback limit.",
                           "RELEASED_VIA_FALLBACK", {"customer_decision": "yes", "timed_out": False})
        record(case_id, customer_id, "passcode", "HELD_FOR_ANALYST", f"Passcode correct, but LKR {amount:,} is above the LKR {limit:,} fallback limit: an analyst approves.",
               attempt=failures + 1, platform=answer.get("platform"), biometric_type=answer.get("biometric_type"))
        return hold(case_id, state, reason_code="fallback_limit",
                    analyst=f"Passcode fallback passed, but LKR {amount:,} is above the LKR {limit:,} limit. Needs an analyst's approval to release.",
                    customer="Thank you. Because this is a larger payment, it is on a short hold while a member of our team approves it. We will let you know.")
    failures += 1
    cancelled = bool(answer.get("cancelled"))
    if cancelled or failures >= int(cfg["fallback_max_failures"]):
        why = "cancelled" if cancelled else f"failed {failures} times"
        record(case_id, customer_id, "passcode", "HELD_FOR_ANALYST", f"Passcode fallback {why}.", attempt=failures)
        return hold(case_id, state, reason_code="passcode", analyst=f"Passcode fallback {why}. Held for an analyst.",
                    customer="The payment is safely on hold and a person on our fraud desk will review it.")
    record(case_id, customer_id, "passcode", "RETRY", "Passcode not accepted.", attempt=failures)
    set_case_fields(case_id, status="waiting_liveness", pending_prompt=passcode_prompt(failures), **_fresh_clock())
    return {"customer_decision": "yes", "timed_out": False, "step": "passcode", "passcode_failures": failures}
