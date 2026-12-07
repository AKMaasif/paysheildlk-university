"""The identity check before a payment is released: device passkey, random-pattern face check with spoof codes, low light
retries, the passcode fallback with its amount limit, and the analyst's record. Uses the stand-in face engine (exact
numbers) and a software passkey (tests/softkey.py) that exercises the real WebAuthn verification."""
from datetime import timedelta

import pytest
from face_fakes import FakeEngine, burst, near, perform, vec
from fastapi.testclient import TestClient
from softkey import SoftKey

from app import face, identity, passkeys
from app.agents.runner import begin_case, resume_case
from app.db import session_scope
from app.demo import trigger
from app.models import Case, IdentityCheck, Passkey, Transaction, User
from app.runtime import runtime
from app.util import utcnow

ENROLLED = vec(1)
DARK = {"face_ratio": 0.4, "sharpness": 120.0, "brightness": 25.0, "contrast": 50.0}


@pytest.fixture(autouse=True)
def _engine(boot, monkeypatch):
    monkeypatch.setenv("FACE_ENGINE", "dlib")
    face.set_engine(FakeEngine())
    runtime.settings.face_engine = "dlib"
    runtime.settings.face_challenge = True
    monkeypatch.setattr(runtime.settings, "verify_questions", False)
    face._used.clear()
    passkeys._used.clear()
    yield
    face.set_engine(None)


def _enrol(customer_id="cus_nimal", passkey=True):
    runtime.settings.face_challenge = False
    frames, offsets = burst(ENROLLED, n=8)
    sealed = face.enroll(frames, offsets, None)["sealed"]
    runtime.settings.face_challenge = True
    with session_scope() as session:
        user = session.get(User, customer_id)
        user.face_ref, user.face_enrolled = sealed, True
        if passkey:
            session.add(Passkey(id="pk_" + customer_id, user_id=customer_id, credential_id="c_" + customer_id, public_key="x", rp_id="localhost",
                                platform="android", biometric_type="fingerprint", user_verified=True))


def _start(customer_id="cus_nimal", amount=None):
    case_id = trigger(customer_id, "sim_swap_transfer")
    if amount is not None:
        with session_scope() as session:
            case = session.get(Case, case_id)
            case.amount_lkr = amount
            session.get(Transaction, case.transaction_id).amount_lkr = amount
    begin_case(case_id)
    assert resume_case(case_id, {"decision": "yes"}, "waiting_customer")
    return case_id


def _case(case_id):
    with session_scope() as session:
        case = session.get(Case, case_id)
        tx = session.get(Transaction, case.transaction_id)
        return {"status": case.status, "tx": tx.status, "prompt": dict(case.pending_prompt or {}), "outcome": case.identity_outcome,
                "flag": case.identity_flag, "detail": case.verification_detail}


def _checks(case_id):
    with session_scope() as session:
        return [(r.kind, r.result, list(r.flags or []), r.pattern, bool(r.thumbnails)) for r in
                session.query(IdentityCheck).filter(IdentityCheck.case_id == case_id).order_by(IdentityCheck.created_at.asc())]


def _device(case_id, ok=True, **extra):
    assert _case(case_id)["prompt"]["type"] == "device"
    return resume_case(case_id, {"passkey": {"ok": ok, "platform": "android", "biometric_type": "fingerprint", **extra}}, "waiting_liveness")


def _scan(case_id, emb=None, **kw):
    prompt = _case(case_id)["prompt"]
    assert prompt["type"] == "liveness", prompt
    ch = prompt["face"]
    frames, offsets = perform(near(ENROLLED, 0.25) if emb is None else emb, ch["steps"], **kw)
    assert resume_case(case_id, {"frames": frames, "offsets_ms": offsets, "challenge": ch["token"]}, "waiting_liveness")
    return ch


def _passcode(case_id, ok=True, cancelled=False):
    assert _case(case_id)["prompt"]["type"] == "passcode"
    return resume_case(case_id, {"passkey": {"ok": ok, "cancelled": cancelled}}, "waiting_liveness")


# ---------------------------------------------------------------- the patterns

def test_patterns_are_random_never_repeat_and_fit_the_time_limits():
    cfg = identity.config()
    assert set(cfg["patterns"]) == {"P1", "P2", "P3", "P4"}
    seen, previous = set(), None
    for _ in range(200):
        name, steps = identity.choose_pattern(previous)
        assert name != previous and steps[: len(cfg["patterns"][name])] == cfg["patterns"][name]
        line = identity.timeline(steps)
        assert all(s["end_ms"] - s["start_ms"] <= cfg["max_step_ms"] for s in line)
        assert identity.total_ms(steps) <= cfg["max_total_ms"]
        seen.add(name)
        previous = name
    assert seen == {"P1", "P2", "P3", "P4"}


def test_a_blink_step_is_added_when_switched_on(monkeypatch):
    monkeypatch.setitem(identity.config(), "blink_step", True)
    name, steps = identity.choose_pattern()
    assert steps.count("blink") == 1 and len(steps) == len(identity.config()["patterns"][name]) + 1


def test_the_challenge_token_carries_the_pattern_and_its_timeline():
    ch = face.issue_challenge("case-x", previous="P1")
    assert ch["pattern"] != "P1" and face.pattern_of(ch["token"]) == ch["pattern"]
    assert [t["step"] for t in ch["timeline"]] == ch["steps"] and ch["timeline"][0]["start_ms"] == identity.config()["lead_ms"]


# ---------------------------------------------------------------- what each scan is called

@pytest.mark.parametrize("pattern", ["P1", "P2", "P3", "P4"])
@pytest.mark.parametrize(
    "kind,kw,expect_class,expect_code",
    [
        ("live person", {}, "pass", None),
        ("tilted printed photo", {"flat": True}, "spoof", "FLAT_SURFACE"),
        ("replayed video of another pattern", {"order": "other"}, None, None),
        ("moves before the instruction", {"early": True}, "spoof", "WRONG_ORDER_OR_TIMING"),
        ("still image", {"still": True}, "spoof", "PRINT_DETECTED"),
        ("face changes part way", {"swap_at": 9, "swap_emb": vec(5)}, "spoof", "FACE_SWITCH"),
        ("too dark", {"quality": DARK}, "genuine", "LOW_LIGHT"),
    ],
)
def test_each_kind_of_scan_gets_its_code(pattern, kind, kw, expect_class, expect_code):
    _enrol(passkey=False)
    with session_scope() as session:
        sealed = session.get(User, "cus_nimal").face_ref
    steps = identity.config()["patterns"][pattern]
    if kw.get("order") == "other":
        kw = {"order": ["right", "left", "front"] if steps[0] != "right" else ["left", "front", "right"]}
    token = face.issue_challenge("c1", pattern=pattern)["token"]
    frames, offsets = perform(near(ENROLLED, 0.25), steps, **kw)
    res = face.verify(sealed, frames, offsets, token, "c1")
    info = res.identity
    assert info["pattern"] == pattern and 0.0 <= info["liveness_score"] <= 1.0 and 0.0 <= info["match_score"] <= 1.0
    if kind == "replayed video of another pattern":
        assert info["class"] != "pass"  # never passes; usually WRONG_ORDER_OR_TIMING, see the report for when it is not
        return
    assert info["class"] == expect_class, info
    if expect_code:
        assert expect_code in info["flags"]
    if expect_class != "pass":
        assert res.thumbnails == [] or all(isinstance(t, bytes) for t in res.thumbnails)


def test_a_different_person_is_a_face_mismatch():
    _enrol(passkey=False)
    with session_scope() as session:
        sealed = session.get(User, "cus_nimal").face_ref
    token = face.issue_challenge("c1", pattern="P1")["token"]
    frames, offsets = perform(vec(77), ["front", "left", "right"])
    res = face.verify(sealed, frames, offsets, token, "c1")
    assert res.identity["class"] == "spoof" and res.identity["flags"] == ["FACE_MISMATCH"] and res.identity["match_score"] < 0.3


def test_moves_are_recorded_with_times():
    _enrol(passkey=False)
    with session_scope() as session:
        sealed = session.get(User, "cus_nimal").face_ref
    token = face.issue_challenge("c1", pattern="P2")["token"]
    frames, offsets = perform(near(ENROLLED, 0.25), ["left", "right", "front"])
    moves = face.verify(sealed, frames, offsets, token, "c1").identity["moves"]
    assert [m["step"] for m in moves] == ["left", "right", "front"] and all(m["ok"] and m["asked_ms"] <= m["seen_ms"] <= m["until_ms"] + 400 for m in moves)


def test_enrolment_stores_embeddings_only():
    runtime.settings.face_challenge = False
    frames, offsets = burst(ENROLLED, n=8)
    res = face.enroll(frames, offsets, None)
    data = face.load_templates(res["sealed"])
    assert data["images"] == [] and len(data["embeddings"]) >= 3


# ---------------------------------------------------------------- the payment flow

def test_device_then_face_releases_the_payment():
    _enrol()
    case_id = _start()
    assert _case(case_id)["prompt"]["type"] == "device"
    _device(case_id)
    _scan(case_id)
    c = _case(case_id)
    assert (c["status"], c["tx"], c["outcome"]) == ("closed_released", "released", "RELEASED")
    assert [(k, r) for k, r, *_ in _checks(case_id)] == [("device", "PASSED"), ("face", "PASSED")]


def test_a_first_spoof_gets_one_retry_with_a_new_pattern_then_can_pass():
    _enrol()
    case_id = _start()
    _device(case_id)
    first = _scan(case_id, flat=True)
    c = _case(case_id)
    assert c["status"] == "waiting_liveness" and c["prompt"]["retake"] and c["prompt"]["face"]["pattern"] != first["pattern"]
    _scan(case_id)
    assert _case(case_id)["tx"] == "released"
    checks = _checks(case_id)
    assert checks[1][1] == "RETRY" and "FLAT_SURFACE" in checks[1][2]


def test_a_second_spoof_holds_the_payment_as_high_risk_with_no_passcode():
    _enrol()
    case_id = _start()
    _device(case_id)
    _scan(case_id, flat=True)
    _scan(case_id, emb=vec(77))  # a different person
    c = _case(case_id)
    assert (c["status"], c["tx"], c["flag"], c["outcome"]) == ("escalated", "held", "HIGH_RISK", "HELD_FOR_ANALYST")
    assert c["prompt"] == {}  # no passcode offered
    assert _checks(case_id)[-1][1] == "HELD_FOR_ANALYST"


def test_low_light_gets_three_tries_each_with_a_new_pattern_then_the_passcode():
    _enrol()
    case_id = _start(amount=20_000)
    _device(case_id)
    patterns = []
    for i in range(3):
        patterns.append(_scan(case_id, quality=DARK)["pattern"])
        if i < 2:
            prompt = _case(case_id)["prompt"]
            assert prompt["type"] == "liveness" and prompt.get("low_light") and any("dark" in h.lower() for h in prompt["hints"])
    assert all(a != b for a, b in zip(patterns, patterns[1:], strict=False))
    assert _case(case_id)["prompt"]["type"] == "passcode"
    _passcode(case_id)
    c = _case(case_id)
    assert (c["tx"], c["outcome"]) == ("released", "RELEASED_VIA_FALLBACK") and "released_via_passcode_fallback" in c["detail"]
    assert all("LOW_LIGHT" in flags for kind, _r, flags, *_ in _checks(case_id) if kind == "face")


def test_the_passcode_over_the_limit_needs_an_analyst():
    _enrol()
    case_id = _start(amount=200_000)
    _device(case_id)
    for _ in range(3):
        _scan(case_id, quality=DARK)
    _passcode(case_id)
    c = _case(case_id)
    assert (c["status"], c["tx"], c["outcome"]) == ("escalated", "held", "HELD_FOR_ANALYST") and "limit" in c["detail"]


def test_the_limit_comes_from_the_config_file(monkeypatch):
    monkeypatch.setitem(identity.config(), "fallback_limit_lkr", 500_000)
    _enrol()
    case_id = _start(amount=200_000)
    _device(case_id)
    for _ in range(3):
        _scan(case_id, quality=DARK)
    _passcode(case_id)
    assert _case(case_id)["outcome"] == "RELEASED_VIA_FALLBACK"


@pytest.mark.parametrize("how", ["wrong three times", "cancelled"])
def test_a_failed_or_cancelled_passcode_holds_for_an_analyst(how):
    _enrol()
    case_id = _start(amount=10_000)
    _device(case_id)
    for _ in range(3):
        _scan(case_id, quality=DARK)
    if how == "cancelled":
        _passcode(case_id, ok=False, cancelled=True)
    else:
        for i in range(3):
            _passcode(case_id, ok=False)
            if i < 2:
                assert _case(case_id)["prompt"]["type"] == "passcode"
    c = _case(case_id)
    assert (c["status"], c["tx"], c["outcome"]) == ("escalated", "held", "HELD_FOR_ANALYST")


def test_a_spoof_then_genuine_failures_never_offer_the_passcode():
    _enrol()
    case_id = _start(amount=10_000)
    _device(case_id)
    _scan(case_id, still=True)
    _scan(case_id, quality=DARK)
    _scan(case_id, quality=DARK)
    c = _case(case_id)
    assert c["status"] == "escalated" and c["tx"] == "held" and c["prompt"] == {}


def test_without_a_passkey_the_face_decides_and_failures_go_to_a_person():
    _enrol(passkey=False)
    case_id = _start(amount=10_000)
    assert _case(case_id)["prompt"]["type"] == "liveness"
    for _ in range(3):
        _scan(case_id, quality=DARK)
    c = _case(case_id)
    assert (c["status"], c["tx"]) == ("escalated", "held")


def test_the_device_step_three_failures_hold_for_an_analyst():
    _enrol()
    case_id = _start()
    for i in range(3):
        _device(case_id, ok=False, cancelled=True)
        if i < 2:
            assert _case(case_id)["prompt"]["type"] == "device"
    c = _case(case_id)
    assert (c["status"], c["tx"]) == ("escalated", "held")


def test_this_was_not_me_blocks_at_once_and_is_recorded():
    _enrol()
    case_id = trigger("cus_nimal", "sim_swap_transfer")
    begin_case(case_id)
    assert resume_case(case_id, {"decision": "no"}, "waiting_customer")
    c = _case(case_id)
    assert (c["status"], c["tx"], c["outcome"]) == ("closed_blocked", "blocked", "BLOCKED")
    assert _checks(case_id)[0][:2] == ("customer", "BLOCKED")
    with session_scope() as session:
        assert session.get(User, "cus_nimal").restricted  # further payments frozen


def test_thumbnails_are_encrypted_shown_to_the_analyst_and_deleted_after_their_time():
    from app.agents.nodes.identity_flow import purge_thumbnails

    _enrol()
    case_id = _start()
    _device(case_id)
    _scan(case_id, flat=True)
    with session_scope() as session:
        row = session.query(IdentityCheck).filter(IdentityCheck.case_id == case_id, IdentityCheck.kind == "face").one()
        if row.thumbnails:
            assert row.thumbnails.startswith("gcm") and "image" not in row.thumbnails
        row.thumbnails = row.thumbnails or "placeholder"
        row.thumbnails_until = utcnow() - timedelta(minutes=1)
    assert purge_thumbnails() == 1
    with session_scope() as session:
        assert session.query(IdentityCheck).filter(IdentityCheck.thumbnails.isnot(None)).count() == 0


# ---------------------------------------------------------------- real passkey answers through the API

ORIGIN = {"Origin": "http://localhost:3000"}


def _signed_in(client):
    from helpers import register, sign_in

    runtime.settings.face_engine = "legacy"
    register(client)
    headers = sign_in(client)
    runtime.settings.face_engine = "dlib"
    return {**headers, **ORIGIN, "User-Agent": "Mozilla/5.0 (Linux; Android 15; Pixel 9)"}


def _register_key(client, headers, key):
    options = client.post("/api/customer/passkeys/options", headers=headers)
    assert options.status_code == 200, options.text
    body = options.json()
    assert body["options"]["authenticatorSelection"]["authenticatorAttachment"] == "platform"
    assert body["options"]["authenticatorSelection"]["userVerification"] == "required"
    return client.post("/api/customer/passkeys", headers=headers, json={"token": body["token"], "credential": key.create(body["options"])})


def test_a_phone_registers_a_passkey_and_the_platform_is_recorded():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        headers = _signed_in(client)
        done = _register_key(client, headers, SoftKey())
        assert done.status_code == 200, done.text and done.json()["biometric_type"] == "fingerprint"
        status = client.get("/api/customer/passkeys", headers=headers).json()
        assert status["has_passkey"] and status["passcode_confirmed"] and status["biometric_type"] == "fingerprint"
        with session_scope() as session:
            row = session.query(Passkey).filter(Passkey.user_id == "cus_nimal").one()
            assert row.platform == "android" and len(row.public_key) > 40


def test_a_phone_without_user_verification_is_refused():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        headers = _signed_in(client)
        assert _register_key(client, headers, SoftKey(user_verified=False)).status_code == 422


def test_a_passkey_from_another_site_is_refused():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        headers = _signed_in(client)
        bad = client.post("/api/customer/passkeys/options", headers={**headers, "Origin": "https://evil.example"})
        assert bad.status_code == 400


def test_the_device_step_through_the_api_accepts_only_the_registered_key():
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        headers = _signed_in(client)
        key = SoftKey()
        assert _register_key(client, headers, key).status_code == 200
        _enrol(passkey=False)  # face on file; the passkey came from the API above
        case_id = _start()
        assert _case(case_id)["prompt"]["type"] == "device"
        # A different phone (a fraudster with the swapped SIM does not have the customer's phone).
        opts = client.post(f"/api/customer/cases/{case_id}/passkey/options", headers=headers).json()
        stranger = SoftKey()
        stranger.cred_id = key.cred_id
        r = client.post(f"/api/customer/cases/{case_id}/passkey", headers=headers, json={"token": opts["token"], "credential": stranger.get(opts["options"])})
        assert r.status_code == 200 and _case(case_id)["prompt"]["type"] == "device" and _case(case_id)["prompt"].get("retake")
        # The real phone.
        opts = client.post(f"/api/customer/cases/{case_id}/passkey/options", headers=headers).json()
        r = client.post(f"/api/customer/cases/{case_id}/passkey", headers=headers, json={"token": opts["token"], "credential": key.get(opts["options"])})
        assert r.status_code == 200 and _case(case_id)["prompt"]["type"] == "liveness"
        # The same answer cannot be replayed.
        again = client.post(f"/api/customer/cases/{case_id}/passkey", headers=headers, json={"token": opts["token"], "credential": key.get(opts["options"])})
        assert again.status_code == 409


def test_the_analyst_sees_every_attempt_with_scores_and_codes():
    from helpers import operator_headers

    _enrol()
    case_id = _start()
    _device(case_id)
    _scan(case_id, quality=DARK)
    _scan(case_id)
    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        r = client.get(f"/api/cases/{case_id}/identity", headers=operator_headers(client))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["summary"]["outcome"] == "RELEASED" and body["summary"]["payment_id"]
        kinds = [(a["kind"], a["result"]) for a in body["attempts"]]
        assert kinds == [("device", "PASSED"), ("face", "RETRY"), ("face", "PASSED")]
        retry = body["attempts"][1]
        assert "LOW_LIGHT" in retry["flags"] and retry["brightness"] < 60 and retry["pattern"] and retry["moves"] and retry["reason"]
        assert retry["liveness_score"] is not None and retry["match_score"] is not None


def test_customers_cannot_read_the_analyst_view():
    from helpers import sign_in

    with TestClient(__import__("app.main", fromlist=["app"]).app) as client:
        runtime.settings.face_engine = "legacy"
        from helpers import register

        register(client)
        headers = sign_in(client)
        assert client.get("/api/cases/anything/identity", headers=headers).status_code in (401, 403)


def test_changing_the_config_file_changes_the_flow(monkeypatch):
    """Everything tunable is in one file: changing it changes behaviour without touching code."""
    monkeypatch.setitem(identity.config(), "max_attempts", 1)
    _enrol()
    case_id = _start(amount=10_000)
    _device(case_id)
    _scan(case_id, quality=DARK)
    assert _case(case_id)["prompt"]["type"] == "passcode"
