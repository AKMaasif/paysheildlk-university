import logging
from datetime import timedelta
from functools import lru_cache

from app.db import session_scope
from app.models import (
    Case,
    CaseEvent,
    DecisionSnapshot,
    Device,
    Notification,
    Report,
    RevokedToken,
    SecurityAnswer,
    SimEvent,
    Transaction,
    User,
)
from app.security import open_totp, totp_uri
from app.seed import CUSTOMERS, PILOT_ANSWERS
from app.util import nid, utcnow

log = logging.getLogger("payshield.demo")


def next_case_id(session) -> str:
    nums = []
    for (value,) in session.query(Case.id).all():
        try:
            nums.append(int(str(value).split("-")[-1]))
        except ValueError:
            continue
    return f"PS-26-{max(nums, default=30) + 1:05d}"


def trigger(customer_id: str, scenario: str) -> str:
    with session_scope() as session:
        user = session.get(User, customer_id)
        if user is None or user.role != "customer":
            raise LookupError("Unknown customer")
        now = utcnow()
        case_id = next_case_id(session)
        tx_id = "TX-" + nid("t").split("_")[-1][:6].upper()
        if scenario == "sim_swap_transfer":
            _sim(session, user.phone, "sim_swap", now - timedelta(minutes=25), {"channel": "ussd", "previous_imsi_suffix": "4412", "new_imsi_suffix": "9081"}, case_id)
            _sim(session, user.phone, "new_imei", now - timedelta(minutes=24), {"imei_masked": "35693810....441", "model": "Samsung Galaxy A15"}, case_id)
            _sim(session, user.phone, "location_change", now - timedelta(minutes=20), {"from": user.district, "to": "Negombo"}, case_id)
            session.add(_tx(user.id, "login", 0, None, False, now - timedelta(minutes=30), "completed", None, {"new_device": True}))
            session.add(_tx(user.id, "new_payee", 0, "K.D. Enterprises", True, now - timedelta(minutes=12), "completed", None, {}))
            tx = _tx(user.id, "transfer", 200_000, "K.D. Enterprises", True, now, "pending", case_id, {"payee_account": "20938411"})
            tx.id = tx_id
            tx.payee_bank = "BankCylone"
            tx.payee_account = "20938411"
            amount, payee = 200_000, "K.D. Enterprises"
        elif scenario == "port_out_critical":
            _sim(session, user.phone, "sim_swap", now - timedelta(hours=2), {"channel": "store"}, case_id)
            _sim(session, user.phone, "port_out", now - timedelta(minutes=40), {"status": "requested", "recipient": "Other operator"}, case_id)
            session.add(_tx(user.id, "password_reset", 0, None, False, now - timedelta(minutes=30), "completed", None, {}))
            session.add(_tx(user.id, "new_payee", 0, "A.R. Imports", True, now - timedelta(minutes=20), "completed", None, {}))
            tx = _tx(user.id, "transfer", 800_000, "A.R. Imports", True, now, "pending", case_id, {})
            tx.id = tx_id
            tx.payee_bank = "BankCylone"
            amount, payee = 800_000, "A.R. Imports"
        elif scenario == "large_payment":
            # No SIM signal and no new payee: the normal rules release this. Emergency mode is what holds it.
            tx = _tx(user.id, "transfer", 75_000, "Ceylon Traders", False, now, "pending", case_id, {})
            tx.id = tx_id
            tx.payee_bank = user.bank
            amount, payee = 75_000, "Ceylon Traders"
        elif scenario == "routine_payment":
            tx = _tx(user.id, "transfer", 4850, "CEB Electricity", False, now, "pending", case_id, {})
            tx.id = tx_id
            tx.payee_bank = user.bank
            amount, payee = 4850, "CEB Electricity"
        else:
            raise ValueError("Unknown scenario")
        session.add(tx)
        session.add(
            Case(
                id=case_id,
                customer_id=user.id,
                transaction_id=tx.id,
                status="new",
                created_at=now,
                updated_at=now,
                alert_count=0,
                origin="demo",
                scenario=scenario,
                amount_lkr=amount,
                payee=payee,
                bank=user.bank,
                province=user.province,
                district=user.district,
                provider_counts={},
            )
        )
        return case_id


def _sim(session, phone, kind, when, detail, case_id) -> None:
    session.add(
        SimEvent(
            id=nid("sim"),
            phone=phone,
            event_type=kind,
            occurred_at=when,
            detail=detail,
            origin="demo",
            case_id=case_id,
            received_at=utcnow(),  # it happened a little while ago; this system took it in now
        )
    )


def _tx(customer_id, kind, amount, payee, new_payee, when, status, case_id, detail) -> Transaction:
    return Transaction(
        id=nid("tx"),
        customer_id=customer_id,
        kind=kind,
        amount_lkr=amount,
        payee=payee,
        new_payee=new_payee,
        status=status,
        occurred_at=when,
        case_id=case_id,
        origin="demo",
        detail=detail,
    )


def reset_demo() -> dict:
    with session_scope() as session:
        case_ids = [row[0] for row in session.query(Case.id).filter(Case.origin == "demo").all()]
        if case_ids:
            session.query(CaseEvent).filter(CaseEvent.case_id.in_(case_ids)).delete(synchronize_session=False)
            session.query(Report).filter(Report.case_id.in_(case_ids)).delete(synchronize_session=False)
            session.query(Notification).filter(Notification.case_id.in_(case_ids)).delete(synchronize_session=False)
            session.query(Case).filter(Case.id.in_(case_ids)).delete(synchronize_session=False)
        # A released demonstration payment took money from the (synthetic) account. Removing the payment without giving that
        # back would leave a balance that no payment explains, so the reset restores it. This is for drills only.
        refunded = 0
        for tx in session.query(Transaction).filter(Transaction.origin == "demo", Transaction.status == "released", Transaction.kind == "transfer").all():
            owner = session.get(User, tx.customer_id)
            if owner is not None:
                owner.balance_lkr = int(owner.balance_lkr or 0) + int(tx.amount_lkr or 0)
                refunded += int(tx.amount_lkr or 0)
        session.query(Transaction).filter(Transaction.origin == "demo").delete(synchronize_session=False)
        session.query(SimEvent).filter(SimEvent.origin == "demo").delete(synchronize_session=False)
        cleared = 0
        for user in session.query(User).filter(User.restricted.is_(True)).all():
            if (user.restricted_reason or "").startswith("demo:"):
                user.restricted = False
                user.restricted_actions = []
                user.restricted_reason = None
                cleared += 1
        from app import faults

        # Drill payments are origin "demo", so they were removed above. An analyst's own emergency switch stays.
        return {"cases_removed": len(case_ids), "accounts_cleared": cleared, "refunded_lkr": refunded, "faults_cleared": faults.clear_all()}


@lru_cache(maxsize=64)
def _qr(uri: str) -> str:
    import base64
    import io

    import qrcode

    buffer = io.BytesIO()
    qrcode.make(uri).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def assist(customer_id: str) -> dict:
    """What a presenter types into the registration form, and the answers to the security questions."""
    from app.runtime import runtime

    if not runtime.settings.demo_assist:
        raise PermissionError("Demo assist is off")
    with session_scope() as session:
        user = session.get(User, customer_id)
        if user is None or user.role != "customer":
            raise LookupError(customer_id)
        record = {
            "customer_id": customer_id,
            "full_name": user.full_name,
            "email": user.email,
            "nic": user.nic,
            "phone": user.phone,
            "account_number": user.account_number,
            "bank": user.bank,
            "registered": bool(user.registered),
            "username": user.username,
        }
        secret = open_totp(user.totp_secret) if user.totp_secret else None
        record["authenticator"] = (
            {
                "secret": secret,
                "otpauth_uri": totp_uri(secret, user.email),
                "qr_png_base64": _qr(totp_uri(secret, user.email)),
                "confirmed": bool(user.totp_enrolled),
                "how": "Add this once to an authenticator app (scan the QR code or type the secret). After the password, the customer site asks for the 6-digit code from the app.",
            }
            if secret
            else None
        )
    return {
        **record,
        "removable": is_removable(customer_id),
        "answers": PILOT_ANSWERS.get(customer_id, {}),
        "note": "Fictional customer. Type these details into the registration form. The face scan uses the phone camera.",
    }


IN_PROGRESS = ("new", "running", "waiting_customer", "waiting_liveness", "waiting_verification", "escalating")


def is_removable(customer_id: str) -> bool:
    """The ten fictional pilot customers carry the seeded history and the scenarios, so only customers someone added can be removed."""
    return customer_id not in {item["id"] for item in CUSTOMERS}


class CustomerInUse(Exception):
    pass


def remove_customer(customer_id: str) -> dict:
    """Delete a customer someone added, with everything that belongs to them: cases and their events, snapshots, reports,
    SIM events and payments, messages, devices, security answers and revoked tokens. The audit log is kept on purpose, because
    it is a hash chain and deleting from it would break it. Returns how many rows went."""
    if not is_removable(customer_id):
        raise PermissionError("This is one of the ten fictional demo customers that the scenarios and the history use. Only customers added with Add customer can be removed.")
    removed: dict[str, int] = {}
    with session_scope() as session:
        user = session.get(User, customer_id)
        if user is None or user.role != "customer":
            raise LookupError(customer_id)
        busy = session.query(Case).filter(Case.customer_id == customer_id, Case.status.in_(IN_PROGRESS)).count()
        if busy:
            raise CustomerInUse("This customer has a payment case in progress. Press Reset demo state, or wait for the case to finish, then try again.")
        case_ids = [row[0] for row in session.query(Case.id).filter(Case.customer_id == customer_id).all()]
        if case_ids:
            for label, model in (("case_events", CaseEvent), ("snapshots", DecisionSnapshot), ("reports", Report), ("sim_events", SimEvent)):
                removed[label] = session.query(model).filter(model.case_id.in_(case_ids)).delete(synchronize_session=False)
        for label, model in (("notifications", Notification), ("security_answers", SecurityAnswer), ("devices", Device), ("revoked_tokens", RevokedToken)):
            removed[label] = session.query(model).filter(model.user_id == customer_id).delete(synchronize_session=False)
        removed["transactions"] = session.query(Transaction).filter(Transaction.customer_id == customer_id).delete(synchronize_session=False)
        removed["cases"] = session.query(Case).filter(Case.customer_id == customer_id).delete(synchronize_session=False)
        session.delete(user)
        removed["customer"] = 1
    _forget_checkpoints(case_ids)
    return removed


def _forget_checkpoints(case_ids: list[str]) -> None:
    """The agent graph keeps a saved state for each case. Drop it too. Best effort: the customer is already gone."""
    from app.runtime import runtime

    saver = getattr(runtime, "checkpointer", None)
    if saver is None:
        return
    for case_id in case_ids:
        try:
            saver.delete_thread(case_id)
        except Exception as exc:  # a missing saved state is not a reason to fail the removal
            log.info("could not drop the saved state of %s: %s", case_id, type(exc).__name__)


def unregister(customer_id: str) -> bool:
    """Put a customer back to the first-time state so the registration can be shown again."""
    import secrets

    from app.security import hash_password

    with session_scope() as session:
        user = session.get(User, customer_id)
        if user is None or user.role != "customer":
            return False
        user.registered = False
        user.registered_at = None
        user.username = None
        user.face_ref = None
        user.face_hash = None
        user.must_change_password = False
        user.password_changed_at = None
        user.password_hash = hash_password(secrets.token_urlsafe(24))
        user.totp_enrolled = False  # the preset secret is kept; registering confirms it again with a first code
        return True


def list_customers() -> list[dict]:
    with session_scope() as session:
        rows = session.query(User).filter(User.role == "customer").order_by(User.full_name.asc()).all()
        return [
            {
                "id": row.id,
                "full_name": row.full_name,
                "email": row.email,
                "phone": row.phone,
                "bank": row.bank,
                "province": row.province,
                "district": row.district,
                "restricted": row.restricted,
                "registered": bool(row.registered),
            }
            for row in rows
        ]
