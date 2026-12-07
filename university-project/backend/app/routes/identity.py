"""Routes for the identity check before a payment is released: device passkeys and the analyst's view of each attempt."""
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import passkeys, ratelimit
from app.db import session_scope
from app.ledger import audit
from app.models import Case, IdentityCheck, User
from app.routes.common import require_customer, require_operator

log = logging.getLogger("payshield.api")
router = APIRouter()


def _site(request: Request) -> tuple[str, str]:
    try:
        return passkeys.site(request.headers.get("origin"), request.headers.get("x-forwarded-host") or request.headers.get("host"))
    except passkeys.PasskeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class CredentialIn(BaseModel):
    token: str = Field(default="", max_length=2000)
    credential: dict | None = None
    cancelled: bool = False
    error: str = Field(default="", max_length=200)


# ---------------------------------------------------------------- enrolment (signed-in customer, on their phone)

@router.get("/api/customer/passkeys")
def passkey_status(user: User = Depends(require_customer)):
    has = passkeys.has_passkey(user.id)  # its own session: never open a second one inside another (SQLite would lock)
    with session_scope() as session:
        row = session.get(User, user.id)
        return {
            "has_passkey": has, "biometric_type": row.biometric_type, "face_enrolled": bool(row.face_enrolled or row.face_ref),
            "passcode_confirmed": bool(row.passcode_confirmed), "enrolled_at": row.enrolled_at.isoformat() if row.enrolled_at else None,
        }


@router.post("/api/customer/passkeys/options")
def passkey_register_options(request: Request, user: User = Depends(require_customer)):
    ratelimit.take("passkey", user.id)
    _origin, rp_id = _site(request)
    return passkeys.registration_options(user, rp_id)


@router.post("/api/customer/passkeys")
def passkey_register(body: CredentialIn, request: Request, user: User = Depends(require_customer)):
    ratelimit.take("passkey", user.id)
    origin, rp_id = _site(request)
    if not body.credential:
        raise HTTPException(status_code=422, detail="The phone did not create a passkey. Make sure a screen lock and Face ID or a fingerprint are set up, then try again.")
    try:
        done = passkeys.finish_registration(user, body.token, body.credential, origin, rp_id, request.headers.get("user-agent"))
    except passkeys.PasskeyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(user.email, "passkey_registered", user.id, f"{done['platform']} {done['biometric_type']}")
    return {"ok": True, **done}


# ---------------------------------------------------------------- the device step and the passcode fallback of a case

def _waiting_step(case_id: str, user: User) -> str:
    with session_scope() as session:
        case = session.get(Case, case_id)
        if case is None or case.customer_id != user.id:
            raise HTTPException(status_code=404, detail="Case not found")
        kind = (case.pending_prompt or {}).get("type")
        if case.status != "waiting_liveness" or kind not in {"device", "passcode"}:
            raise HTTPException(status_code=409, detail="This payment is not waiting for your phone")
        return kind


@router.post("/api/customer/cases/{case_id}/passkey/options")
def case_passkey_options(case_id: str, request: Request, user: User = Depends(require_customer)):
    kind = _waiting_step(case_id, user)
    _origin, rp_id = _site(request)
    ratelimit.take("passkey", case_id)
    try:
        return {"purpose": kind, **passkeys.authentication_options(user.id, kind, case_id, rp_id)}
    except passkeys.PasskeyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/customer/cases/{case_id}/passkey")
def case_passkey(case_id: str, body: CredentialIn, request: Request, user: User = Depends(require_customer)):
    """The phone's answer. The signature is checked here; only the verified outcome goes to the case (a client cannot send
    a pass)."""
    from app.agents.runner import resume_case
    from app.api import _customer_case_state

    kind = _waiting_step(case_id, user)
    origin, rp_id = _site(request)
    ratelimit.take("passkey", case_id)
    if body.cancelled:
        answer = {"ok": False, "cancelled": True}
    elif not body.credential:
        answer = {"ok": False, "error": "the phone did not confirm its owner"}
    else:
        try:
            answer = passkeys.verify_authentication(user.id, kind, case_id, body.token, body.credential, origin, rp_id)
        except passkeys.PasskeyError as exc:
            answer = {"ok": False, "error": str(exc)}
    if not resume_case(case_id, {"passkey": answer}, "waiting_liveness"):
        raise HTTPException(status_code=409, detail="This payment is not waiting for your phone")
    return _customer_case_state(case_id, user.id)


# ---------------------------------------------------------------- the analyst's view

@router.get("/api/cases/{case_id}/identity")
def case_identity(case_id: str, user: User = Depends(require_operator)):
    from app.agents.nodes.identity_flow import purge_thumbnails
    from app.crypto import decrypt
    from app.routes.console import _case_passes
    from app.runtime import runtime

    purge_thumbnails()
    with session_scope() as session:
        case = session.get(Case, case_id)
        if case is None or not _case_passes(case, user, None, None, None):
            raise HTTPException(status_code=404, detail="Case not found")
        rows = session.query(IdentityCheck).filter(IdentityCheck.case_id == case_id).order_by(IdentityCheck.created_at.asc()).all()
        out = []
        for r in rows:
            thumbs = []
            if r.thumbnails:
                try:
                    thumbs = ["data:image/jpeg;base64," + t for t in json.loads(decrypt(r.thumbnails, runtime.settings.encryption_key, "thumbs"))]
                except Exception:
                    log.warning("identity thumbnails could not be decrypted")
            out.append({
                "id": r.id, "attempt": r.attempt, "kind": r.kind, "time": r.created_at.isoformat(), "platform": r.platform, "biometric_type": r.biometric_type,
                "pattern": r.pattern, "steps": r.steps or [], "moves": r.moves or [], "liveness_score": r.liveness_score, "match_score": r.match_score,
                "brightness": r.brightness, "scores": r.scores or {}, "flags": r.flags or [], "result": r.result, "reason": r.reason,
                "thumbnails": thumbs, "thumbnails_until": r.thumbnails_until.isoformat() if r.thumbnails_until else None,
            })
        customer = session.get(User, case.customer_id)
        summary = {
            "payment_id": case.transaction_id, "customer_id": case.customer_id, "amount_lkr": case.amount_lkr,
            "outcome": case.identity_outcome, "flag": case.identity_flag, "biometric_type": customer.biometric_type if customer else None,
        }
    audit(user.email, "identity_checks_viewed", case_id, f"{len(out)} attempts")
    return {"summary": summary, "attempts": out}

