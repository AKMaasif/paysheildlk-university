"""The console's Remove customer button: what goes, what stays, and who may press it."""
import pytest
from fastapi.testclient import TestClient

from app.agents.runner import begin_case, resume_case
from app.db import session_scope
from app.demo import CustomerInUse, remove_customer, trigger
from app.main import app
from app.models import (
    AuditLog,
    Case,
    CaseEvent,
    Device,
    Notification,
    Report,
    SecurityAnswer,
    Transaction,
    User,
)


def _enrol(client, token, name="Test Remove", account="9100000001", email="test.remove@example.lk", phone="+94771110001"):
    questions = client.get("/api/questions", headers={"Authorization": f"Bearer {token}"}).json()["questions"]
    answers = [{"code": q["code"], "answer": f"answer-{i}"} for i, q in enumerate(questions[:6])]
    r = client.post("/api/enrol", headers={"Authorization": f"Bearer {token}"}, json={
        "full_name": name, "phone": phone, "email": email, "nic": "199012345678", "account_number": account,
        "district": "Colombo", "branch": "Kollupitiya", "balance_lkr": 100000, "answers": answers,
    })
    assert r.status_code == 200, r.text
    with session_scope() as session:
        return session.query(User).filter(User.email == email).one().id


def _login(client, email, password):
    r = client.post("/api/auth/login", json={"email": email, "password": password, "portal": "operator"})
    assert r.status_code == 200, r.text
    return r.json().get("token") or r.json().get("access_token") or ""


def _count(model, **where):
    with session_scope() as session:
        return session.query(model).filter_by(**where).count()


def test_a_customer_someone_added_is_removed_with_everything_that_belongs_to_them(boot):
    client = TestClient(app)
    token = _login(client, "analyst@payshield.lk", "pilot-analyst")
    customer_id = _enrol(client, token)
    case_id = trigger(customer_id, "sim_swap_transfer")
    begin_case(case_id)
    assert resume_case(case_id, {"decision": "no"}, "waiting_customer")  # blocked: the case is closed
    assert _count(Case, customer_id=customer_id) == 1 and _count(Transaction, customer_id=customer_id) >= 1
    saver = boot.checkpointer
    assert saver.get_tuple({"configurable": {"thread_id": case_id}}) is not None  # the agent graph saved a state for this case
    before_audit = _count(AuditLog)

    r = client.post(f"/api/demo/customers/{customer_id}/remove", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    removed = r.json()["removed"]
    assert removed["customer"] == 1 and removed["cases"] == 1

    assert _count(User, id=customer_id) == 0
    for model in (Case, Transaction):
        assert _count(model, customer_id=customer_id) == 0
    for model in (Notification, SecurityAnswer, Device):
        assert _count(model, user_id=customer_id) == 0
    assert _count(CaseEvent, case_id=case_id) == 0 and _count(Report, case_id=case_id) == 0
    assert saver.get_tuple({"configurable": {"thread_id": case_id}}) is None  # and that saved state is gone too
    # The audit log keeps its chain, and gains one entry about the removal (the customer's id, not their details).
    assert _count(AuditLog) == before_audit + 1
    assert client.get("/api/demo/customers", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    ids = [c["id"] for c in client.get("/api/demo/customers", headers={"Authorization": f"Bearer {token}"}).json()["customers"]]
    assert customer_id not in ids
    # Removing again says "not found"
    again = client.post(f"/api/demo/customers/{customer_id}/remove", headers={"Authorization": f"Bearer {token}"})
    assert again.status_code == 404


def test_the_ten_fictional_customers_cannot_be_removed(boot):
    client = TestClient(app)
    token = _login(client, "analyst@payshield.lk", "pilot-analyst")
    r = client.post("/api/demo/customers/cus_nimal/remove", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and "fictional" in r.json()["detail"].lower()
    assert _count(User, id="cus_nimal") == 1


def test_a_customer_with_a_case_in_progress_is_not_removed(boot):
    client = TestClient(app)
    token = _login(client, "analyst@payshield.lk", "pilot-analyst")
    customer_id = _enrol(client, token, name="Busy Person", account="9100000002", email="busy.person@example.lk", phone="+94771110002")
    case_id = trigger(customer_id, "sim_swap_transfer")
    begin_case(case_id)  # now waiting for the customer
    r = client.post(f"/api/demo/customers/{customer_id}/remove", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 409 and "in progress" in r.json()["detail"]
    assert _count(User, id=customer_id) == 1
    with pytest.raises(CustomerInUse):
        remove_customer(customer_id)


def test_an_auditor_and_the_other_roles_cannot_remove_a_customer(boot):
    client = TestClient(app)
    analyst = _login(client, "analyst@payshield.lk", "pilot-analyst")
    customer_id = _enrol(client, analyst, name="Safe Person", account="9100000003", email="safe.person@example.lk", phone="+94771110003")
    for email, password in (("auditor@payshield.lk", "pilot-auditor"), ("supervisor@payshield.lk", "pilot-supervisor"), ("telco@payshield.lk", "pilot-telco")):
        token = _login(client, email, password)
        r = client.post(f"/api/demo/customers/{customer_id}/remove", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 403, (email, r.status_code)
    assert _count(User, id=customer_id) == 1
    no_token = client.post(f"/api/demo/customers/{customer_id}/remove")
    assert no_token.status_code in {401, 403}


def test_the_assist_panel_says_which_customers_can_be_removed(boot):
    client = TestClient(app)
    token = _login(client, "analyst@payshield.lk", "pilot-analyst")
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/demo/assist?customer_id=cus_nimal", headers=headers).json()["removable"] is False
    customer_id = _enrol(client, token, name="Panel Person", account="9100000004", email="panel.person@example.lk", phone="+94771110004")
    assert client.get(f"/api/demo/assist?customer_id={customer_id}", headers=headers).json()["removable"] is True
