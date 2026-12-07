"""When something goes wrong (a blocked payment, a case handed to a person, a failure on our side) the customer is told
to contact customer care, and the number is shown."""
from app.agents.runner import begin_case, escalate_case, resume_case
from app.config import Settings
from app.db import session_scope
from app.demo import trigger
from app.models import Case, Notification, User
from app.routes.common import _customer_steps
from app.routes.customer import customer_home

PHONE = "+94 11 555 0199"


def test_the_default_care_number_is_a_made_up_one_and_can_be_changed(monkeypatch):
    monkeypatch.delenv("CUSTOMER_CARE_PHONE", raising=False)
    assert Settings.from_env().customer_care_phone == PHONE
    monkeypatch.setenv("CUSTOMER_CARE_PHONE", "+94 11 222 3344")
    assert Settings.from_env().customer_care_phone == "+94 11 222 3344"


def _bodies(case_id):
    with session_scope() as session:
        return [(n.title, n.body or "") for n in session.query(Notification).filter(Notification.case_id == case_id).all()]


def test_a_blocked_payment_tells_the_customer_to_contact_customer_care(boot):
    case_id = trigger("cus_nimal", "sim_swap_transfer")
    begin_case(case_id)
    assert resume_case(case_id, {"decision": "no"}, "waiting_customer")
    blocked = [body for title, body in _bodies(case_id) if title == "Payment blocked"]
    assert blocked and all(PHONE in body and "customer care" in body.lower() for body in blocked)
    with session_scope() as session:
        case = session.get(Case, case_id)
        assert case.status == "closed_blocked"
        assert any(PHONE in step for step in _customer_steps(case))


def test_a_case_handed_to_a_person_tells_the_customer_to_contact_customer_care(boot):
    case_id = trigger("cus_nimal", "sim_swap_transfer")
    begin_case(case_id)
    escalate_case(case_id)
    held = [body for title, body in _bodies(case_id) if title == "Payment still on hold"]
    assert held and all(PHONE in body for body in held)
    with session_scope() as session:
        case = session.get(Case, case_id)
        assert case.status == "escalated"
        assert any(PHONE in step for step in _customer_steps(case))


def test_the_customer_home_carries_the_care_number(boot):
    with session_scope() as session:
        user = session.get(User, "cus_nimal")
        session.expunge(user)
    home = customer_home(user)
    assert home["care"]["phone"] == PHONE and home["care"]["hours"]


def test_the_care_number_is_never_put_in_an_sms(boot):
    """The SMS safety check refuses long digit groups, so the number goes in the app, push and email only."""
    from app.agents.nodes.response import BLOCKED_SMS

    assert PHONE not in BLOCKED_SMS and "555" not in BLOCKED_SMS
