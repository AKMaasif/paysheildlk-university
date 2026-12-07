"""Part F: run the eight identity-check trials, record what happened, and write reports/liveness_results.pdf.

Two ways to run it:

1. Automated (default). Runs the eight cases through the real payment flow (the case graph, the identity flow, the spoof
   checks and the analyst record) on a scratch database, and records attempts, outcome, reason codes, scores and time.
   What is real and what is simulated is printed in the report for every case:
     - cases 3, 4 and 5 (printed photo, phone screen, laptop screen) use the real face engine (dlib) on real image
       frames: a public-domain portrait printed / shown on a screen, synthesised by tilting and moving it, adding a
       screen bezel, a moire pattern and glare;
     - cases 1, 2, 6 and 8 need a live 3D head or a second person, which cannot be synthesised from one photo, so they
       use the stand-in engine with exact numbers (the same one as the unit tests);
     - the phone's passkey answers are simulated here (the server's verification of real passkey signatures is covered
       by tests/test_identity_check.py with a software key).

       docker compose run --rm -v ./backend/evaluation:/app/evaluation -v ./reports:/reports backend python -m evaluation.liveness_trials

2. Physical trials (what the brief asks for in the end): run the eight cases yourself on a phone against the running app,
   write down each case id in a file like reports/physical_trials.example.json, then build the same report from the
   database records:

       docker compose exec backend python -m evaluation.liveness_trials --physical /reports/physical_trials.json

The thresholds are demo starting points (app/identity_config.json). Nothing here proves them on real people.
"""
import argparse
import io
import json
import math
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHOTO = HERE / "data" / "astronaut_face.jpg"


def _reports_dir() -> Path:
    for candidate in (Path("/reports"), HERE.parent.parent / "reports"):
        if candidate.parent.exists() and (candidate.exists() or candidate.parent.is_dir()):
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
    raise SystemExit("no reports folder")


# ---------------------------------------------------------------- synthetic attack frames (real images, real face engine)

def _jpeg(image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _tilted(photo, yaw_deg: float, shift: float = 0.0, canvas=(640, 480), backdrop=(120, 120, 120)):
    """The photo as a flat sheet turned about its vertical axis and seen through a camera."""
    import numpy as np
    from PIL import Image

    w, h = photo.size
    f, a = 600.0, math.radians(yaw_deg)
    pts = []
    for x, y in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)):
        X, Z = x * math.cos(a), x * math.sin(a) + f
        pts.append((X * f / Z + canvas[0] / 2 + shift, y * f / Z + canvas[1] / 2))
    src = [(0, 0), (w, 0), (w, h), (0, h)]
    rows, rhs = [], []
    for (x, y), (u, v) in zip(pts, src, strict=True):
        rows += [[x, y, 1, 0, 0, 0, -u * x, -u * y], [0, 0, 0, x, y, 1, -v * x, -v * y]]
        rhs += [u, v]
    coeffs = tuple(np.linalg.solve(np.array(rows, float), np.array(rhs, float)))
    out = Image.new("RGB", canvas, backdrop)
    warped = photo.transform(canvas, Image.PERSPECTIVE, coeffs, Image.BICUBIC)
    mask = Image.new("L", photo.size, 255).transform(canvas, Image.PERSPECTIVE, coeffs, Image.NEAREST)
    out.paste(warped, (0, 0), mask)
    return out


def _screen(photo, moire: bool, glare: bool):
    """The photo shown on a phone or laptop screen: a dark bezel, the screen's pixel grid (moire) and glare."""
    import numpy as np
    from PIL import Image, ImageOps

    a = np.asarray(photo, float)
    if moire:
        h, w = a.shape[:2]
        yy, xx = np.mgrid[:h, :w]
        a = a + 26 * np.sin(2 * np.pi * (xx * 0.97 + yy * 0.21) / 3.3)[..., None]
    if glare:
        h, w = a.shape[:2]
        a[int(h * 0.22): int(h * 0.42), int(w * 0.36): int(w * 0.64)] = 255
    shown = Image.fromarray(np.clip(a, 0, 255).astype("uint8"))
    return ImageOps.expand(shown, border=22, fill=(12, 12, 12))


def attack_frames(kind: str, steps: list[str]) -> tuple[list[bytes], list[int]]:
    """An attacker holding a photo or a screen and tilting it to follow the arrows, on the server's timeline."""
    from PIL import Image

    from app import identity

    photo = Image.open(PHOTO).convert("RGB")
    if kind == "phone_video":
        photo = _screen(photo, moire=True, glare=False)
    elif kind == "laptop_photo":
        photo = _screen(photo, moire=False, glare=True)
    plan = identity.timeline(steps)
    total = identity.total_ms(steps)
    count = min(24, int(total / 1000 * identity.config()["frames_per_second"]) + 1)
    tilt = {"left": 28.0, "right": -28.0, "front": 0.0, "blink": 0.0}
    frames, offsets = [], []
    for i in range(count):
        t = int(i * (total - 100) / (count - 1))
        yaw = 0.0
        for item in plan:
            if item["start_ms"] + 600 <= t:
                yaw = tilt[item["step"]]
        frames.append(_jpeg(_tilted(photo, yaw, shift=6 * math.sin(i))))
        offsets.append(t)
    return frames, offsets


# ---------------------------------------------------------------- driving the real flow

CASES = [
    {"no": 1, "name": "Real person, good light", "engine": "fake", "act": {}, "amount": 20_000, "expect": "RELEASED"},
    {"no": 2, "name": "Real person in a dark room", "engine": "fake", "act": {"dark": True}, "amount": 20_000, "expect": "RELEASED_VIA_FALLBACK"},
    {"no": 3, "name": "Printed photo of the customer", "engine": "dlib", "act": {"attack": "print"}, "amount": 200_000, "expect": "HELD_FOR_ANALYST", "high_risk": True},
    {"no": 4, "name": "Video of the customer on a phone", "engine": "dlib", "act": {"attack": "phone_video"}, "amount": 200_000, "expect": "HELD_FOR_ANALYST", "high_risk": True},
    {"no": 5, "name": "Photo of the customer on a laptop", "engine": "dlib", "act": {"attack": "laptop_photo"}, "amount": 200_000, "expect": "HELD_FOR_ANALYST", "high_risk": True},
    {"no": 6, "name": "A different person", "engine": "fake", "act": {"other": True}, "amount": 200_000, "expect": "HELD_FOR_ANALYST", "high_risk": True},
    {"no": 7, "name": "Customer taps \"This wasn't me\"", "engine": "fake", "act": {"deny": True}, "amount": 200_000, "expect": "BLOCKED"},
    {"no": 8, "name": "Biometric fails, device passcode used", "engine": "fake", "act": {"fumble": True, "device_fail_first": True}, "amount": 30_000, "expect": "RELEASED_VIA_FALLBACK"},
]

HOW = {
    "fake": "Stand-in face engine with exact numbers (a live 3D head or a second person cannot be synthesised from one photo).",
    "dlib": "Real face engine (dlib) on real image frames: the portrait tilted and moved as a flat object to follow the arrows.",
}


def _setup(customer_id: str, engine_kind: str, engine):
    from app import face
    from app.db import session_scope
    from app.models import Passkey, User

    face.set_engine(engine)
    sys.path.insert(0, str(HERE.parent / "tests"))
    if engine_kind == "dlib":
        from PIL import Image

        photo = Image.open(PHOTO).convert("RGB")
        frames = [_jpeg(_tilted(photo, 0.0, shift=s)) for s in (-6, -3, 0, 3, 6, 2, -2, 0)]
    else:
        from face_fakes import burst, vec

        frames, _ = burst(vec(1), n=8)
    offsets = [i * 500 for i in range(len(frames))]
    from app.runtime import runtime

    runtime.settings.face_challenge = False
    enrolled = face.enroll(frames, offsets, None)
    runtime.settings.face_challenge = True
    if not enrolled.get("ok"):
        raise SystemExit(f"enrolment failed for the {engine_kind} trials: {enrolled.get('hints')}")
    with session_scope() as session:
        user = session.get(User, customer_id)
        user.face_ref, user.face_enrolled, user.biometric_type = enrolled["sealed"], True, "fingerprint"
        if not session.query(Passkey).filter(Passkey.user_id == customer_id).first():
            session.add(Passkey(id="pk_" + customer_id, user_id=customer_id, credential_id="trial_" + customer_id, public_key="trial", rp_id="localhost",
                                platform="android", biometric_type="fingerprint", user_verified=True))


def _drive(case: dict, customer_id: str) -> dict:
    from face_fakes import near, perform, vec

    from app import face
    from app.agents.runner import begin_case, resume_case
    from app.db import session_scope
    from app.demo import trigger
    from app.models import Case, IdentityCheck, Transaction

    act = case["act"]
    dark = {"face_ratio": 0.4, "sharpness": 120.0, "brightness": 25.0, "contrast": 50.0}
    started = time.perf_counter()
    case_id = trigger(customer_id, "sim_swap_transfer")
    with session_scope() as session:
        row = session.get(Case, case_id)
        row.amount_lkr = case["amount"]
        session.get(Transaction, row.transaction_id).amount_lkr = case["amount"]
    begin_case(case_id)
    resume_case(case_id, {"decision": "no" if act.get("deny") else "yes"}, "waiting_customer")
    device_tries = 0
    for _ in range(14):
        with session_scope() as session:
            row = session.get(Case, case_id)
            status, prompt = row.status, dict(row.pending_prompt or {})
        if status != "waiting_liveness":
            break
        kind = prompt.get("type")
        if kind == "device":
            device_tries += 1
            ok = not (act.get("device_fail_first") and device_tries == 1)
            resume_case(case_id, {"passkey": {"ok": ok, "platform": "android", "biometric_type": "fingerprint", **({} if ok else {"error": "fingerprint not recognised"})}}, "waiting_liveness")
        elif kind == "passcode":
            resume_case(case_id, {"passkey": {"ok": True, "platform": "android", "biometric_type": "fingerprint"}}, "waiting_liveness")
        elif kind == "liveness":
            ch = prompt["face"]
            if act.get("attack"):
                frames, offsets = attack_frames(act["attack"], ch["steps"])
            elif act.get("other"):
                frames, offsets = perform(vec(77), ch["steps"])
            elif act.get("dark"):
                frames, offsets = perform(near(vec(1), 0.25), ch["steps"], quality=dark)
            elif act.get("fumble"):
                frames, offsets = perform(near(vec(1), 0.25), ch["steps"], still=False, order=["front"] * len(ch["steps"]))
            else:
                frames, offsets = perform(near(vec(1), 0.25), ch["steps"])
            resume_case(case_id, {"frames": frames, "offsets_ms": offsets, "challenge": ch["token"]}, "waiting_liveness")
        else:
            break
    seconds = time.perf_counter() - started
    with session_scope() as session:
        row = session.get(Case, case_id)
        tx = session.get(Transaction, row.transaction_id)
        attempts = [
            {"kind": r.kind, "attempt": r.attempt, "result": r.result, "reason": r.reason, "pattern": r.pattern, "steps": r.steps or [],
             "flags": r.flags or [], "liveness": r.liveness_score, "match": r.match_score, "brightness": r.brightness,
             "moves": r.moves or [], "thumbnails": bool(r.thumbnails)}
            for r in session.query(IdentityCheck).filter(IdentityCheck.case_id == case_id).order_by(IdentityCheck.created_at.asc())
        ]
        out = {"case_id": case_id, "status": row.status, "payment": tx.status, "outcome": row.identity_outcome, "flag": row.identity_flag,
               "detail": row.verification_detail, "seconds": round(seconds, 2)}
    face._used.clear()
    return {**out, "attempts": attempts}


def run_automated() -> dict:
    os.environ["FACE_ENGINE"] = "dlib"
    os.environ["VERIFY_QUESTIONS"] = "false"
    from evaluation import harness

    harness.boot()
    os.environ["FACE_ENGINE"] = "dlib"
    from app import face
    from app.runtime import runtime

    runtime.settings.face_engine = "dlib"
    runtime.settings.verify_questions = False
    runtime.settings.face_challenge = True
    sys.path.insert(0, str(HERE.parent / "tests"))
    from face_fakes import FakeEngine

    dlib_engine = face.DlibEngine()
    # One customer per trial, so one trial (a blocked account, a hold) cannot change the next.
    customers = ["cus_nimal", "cus_kumari", "cus_ravi", "cus_anjali", "cus_suresh", "cus_dilani", "cus_fathima", "cus_irfan"]
    rows = []
    for case, customer_id in zip(CASES, customers, strict=True):
        engine = dlib_engine if case["engine"] == "dlib" else FakeEngine()
        _setup(customer_id, case["engine"], engine)
        got = _drive(case, customer_id)
        ok = got["outcome"] == case["expect"] and (not case.get("high_risk") or got["flag"] == "HIGH_RISK")
        rows.append({**{k: case[k] for k in ("no", "name", "engine", "amount", "expect")}, "high_risk_expected": bool(case.get("high_risk")),
                     "how": HOW[case["engine"]], **got, "as_expected": ok})
        print(f"{case['no']}. {case['name']}: {got['outcome']} ({'as expected' if ok else 'NOT as expected'}) in {got['seconds']} s")
    return {"mode": "automated", "date": time.strftime("%Y-%m-%d %H:%M"), "config": _config_summary(), "cases": rows}


def run_physical(path: Path) -> dict:
    """Read the physical trials the tester ran on a phone, from the app's database."""
    from app.db import session_scope
    from app.models import Case, IdentityCheck, Transaction
    from app.runtime import init_runtime

    init_runtime()
    plan = json.loads(path.read_text())
    rows = []
    for item in plan["trials"]:
        with session_scope() as session:
            row = session.get(Case, item["case_id"])
            if row is None:
                rows.append({**item, "outcome": "NOT FOUND", "attempts": [], "as_expected": False, "seconds": None})
                continue
            tx = session.get(Transaction, row.transaction_id) if row.transaction_id else None
            checks = session.query(IdentityCheck).filter(IdentityCheck.case_id == row.id).order_by(IdentityCheck.created_at.asc()).all()
            seconds = (checks[-1].created_at - checks[0].created_at).total_seconds() if len(checks) > 1 else None
            attempts = [{"kind": r.kind, "attempt": r.attempt, "result": r.result, "reason": r.reason, "pattern": r.pattern, "steps": r.steps or [],
                         "flags": r.flags or [], "liveness": r.liveness_score, "match": r.match_score, "brightness": r.brightness,
                         "moves": r.moves or [], "thumbnails": bool(r.thumbnails)} for r in checks]
            rows.append({**item, "amount": row.amount_lkr, "status": row.status, "payment": tx.status if tx else None, "outcome": row.identity_outcome, "flag": row.identity_flag,
                         "detail": row.verification_detail, "seconds": seconds, "attempts": attempts,
                         "as_expected": row.identity_outcome == item.get("expect") and (not item.get("high_risk_expected") or row.identity_flag == "HIGH_RISK"),
                         "how": item.get("how", "Physical trial on a phone, recorded by the tester.")})
    return {"mode": "physical", "date": time.strftime("%Y-%m-%d %H:%M"), "config": _config_summary(), "cases": rows, "tester_notes": plan.get("notes", "")}


def _config_summary() -> dict:
    from app import identity

    c = identity.config()
    keep = ("patterns", "max_step_ms", "max_total_ms", "turn_yaw", "flat_max_residual", "moire_threshold", "glare_max_fraction",
            "match_threshold", "liveness_threshold", "low_light_brightness", "max_attempts", "spoof_retries", "fallback_limit_lkr", "fallback_max_failures")
    return {k: c[k] for k in keep}


# ---------------------------------------------------------------- the PDF

# What we found while building and running these trials, and what was changed. Kept with the code so the report says it.
FINDINGS = [
    ("A replayed recording of a different pattern was first read as \"move not done\" (a genuine problem, so it would have "
     "led to the passcode) instead of a spoof.",
     "The order check now treats a turn in the wrong direction as wrong order unless it happens in the first 0.9 s of a "
     "step right after the opposite turn (the customer coming back from the last move), and a turn held while \"look "
     "straight\" is asked is also wrong order. All replays of P1 to P3 with another pattern are now WRONG_ORDER_OR_TIMING."),
    ("A replay can still match part of a longer pattern (P4: left, right, left, front played as left, right, front). "
     "The third move is then simply missing, which reads as MOVE_NOT_DONE.",
     "Left as it is: such a scan never passes; after three tries the passcode is offered, which needs the customer's own "
     "phone. A fraudster with only the swapped SIM does not have it, and the payment stays held for an analyst."),
    ("A move started a little before its arrow appeared was not caught (0.3 s early).",
     "That is inside the allowed margin (early_margin_ms = 350, for camera and screen delay). Moves 0.9 s or more early are "
     "WRONG_ORDER_OR_TIMING. The margin is in the config file."),
    ("A tilted printed photo is also caught as MOVE_NOT_DONE: a flat picture barely changes the nose-to-cheek ratio used to "
     "measure head turn.",
     "Expected. The flat-surface check (FLAT_SURFACE) is what names it a spoof; both codes are kept for the analyst."),
    ("The face engine cannot measure screen refresh flicker at about two frames a second.",
     "Not implemented. Screens are caught by moire, a moving bezel edge and glare instead. A clean, bezel-less, matte "
     "screen held close may not be caught by these; the flat-surface check still applies when it is tilted."),
]


def build_pdf(result: dict, out: Path) -> None:
    from fpdf import FPDF, XPos, YPos
    from fpdf.fonts import FontFace

    from evaluation.compare_pdf import _font_paths

    class Doc(FPDF):
        def footer(self):
            self.set_y(-12)
            self.set_font("DejaVu", "", 7)
            self.set_text_color(110)
            self.cell(0, 6, f"PayShield.lk identity check trials  |  page {self.page_no()}/{{nb}}", align="C")

    pdf = Doc(format="A4")
    regular, bold = _font_paths()
    pdf.add_font("DejaVu", "", str(regular))
    pdf.add_font("DejaVu", "B", str(bold))
    pdf.set_auto_page_break(True, 16)
    pdf.set_margins(15, 14, 15)
    pdf.add_page()
    W = pdf.w - 30
    head = FontFace(emphasis="BOLD", fill_color=(232, 242, 242))

    def h1(text):
        pdf.ln(3)
        pdf.set_font("DejaVu", "B", 13)
        pdf.set_text_color(15, 107, 107)
        pdf.multi_cell(W, 7, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_draw_color(200)
        pdf.line(15, pdf.get_y(), 15 + W, pdf.get_y())
        pdf.ln(2)
        pdf.set_text_color(31, 41, 51)

    def para(text, size=9.5, style=""):
        pdf.set_font("DejaVu", style, size)
        pdf.multi_cell(W, 4.9, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(1.2)

    def table(rows, widths=None, size=7.8):
        pdf.set_font("DejaVu", "", size)
        with pdf.table(col_widths=widths, headings_style=head, line_height=4.2, text_align="LEFT") as t:
            for r in rows:
                row = t.row()
                for c in r:
                    row.cell("" if c is None else str(c))
        pdf.ln(2)

    cases = result["cases"]
    physical = result["mode"] == "physical"
    good = sum(1 for c in cases if c["as_expected"])
    pdf.set_font("DejaVu", "B", 19)
    pdf.set_text_color(15, 107, 107)
    pdf.multi_cell(W, 9, "Live identity check: trial results", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("DejaVu", "", 11)
    pdf.set_text_color(82, 96, 109)
    pdf.multi_cell(W, 6, "The check that runs before a held payment is released: device biometric, random-pattern face check, spoof codes, passcode fallback",
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    pdf.set_text_color(31, 41, 51)
    para(f"Run {result['date']}. Mode: {'physical trials on a phone, read from the app database' if physical else 'automated, through the real payment flow on a scratch database'}. "
         f"{good} of {len(cases)} cases behaved as expected.")
    if not physical:
        para("Read this first. These are recorded results from automated runs, not trials with people. Cases 3 to 5 run the real "
             "face engine on real image frames (a public-domain portrait printed or shown on a screen, tilted to follow the arrows). "
             "Cases 1, 2, 6 and 8 need a live head or a second person, so they use the stand-in engine with exact numbers. "
             "The phone's passkey answers are simulated. The physical trials (a real person, a printed photo, a phone and a laptop) "
             "still need to be run on a phone; the same script turns them into this report (see the README).", style="B")

    h1("Summary")
    rows = [["#", "Case", "Expected", "Outcome", "Tries", "Codes seen", "Liveness", "Match", "Time", "OK"]]
    for c in cases:
        face_tries = [a for a in c["attempts"] if a["kind"] == "face"]
        codes = sorted({f for a in c["attempts"] for f in a["flags"]})
        lv = [a["liveness"] for a in face_tries if a["liveness"] is not None]
        mt = [a["match"] for a in face_tries if a["match"] is not None]
        rows.append([c["no"], c["name"], c["expect"] + (" + HIGH RISK" if c.get("high_risk_expected") else ""),
                     (c["outcome"] or "-") + (" + " + c["flag"] if c.get("flag") else ""), len(face_tries), ", ".join(codes) or "-",
                     f"{min(lv):.2f}" if lv else "-", f"{min(mt):.2f}" if mt else "-",
                     f"{c['seconds']:.1f} s" if c.get("seconds") is not None else "-", "yes" if c["as_expected"] else "NO"])
    table(rows, widths=(5, 30, 24, 24, 8, 36, 12, 11, 11, 8))
    para("Liveness and match are the lowest score over the face attempts (0 to 1). Time is the whole flow on this machine "
         "(automated) or from the first to the last recorded step (physical); it does not include the customer reading the screen.", size=8)

    h1("Every attempt")
    for c in cases:
        pdf.set_font("DejaVu", "B", 10)
        pdf.multi_cell(W, 5.5, f"{c['no']}. {c['name']}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        para(f"How: {c.get('how', '')}  Case {c.get('case_id', '-')}, amount LKR {c.get('amount', 0):,}. Final: {c.get('detail') or '-'}", size=8.2)
        att = [["Step", "#", "Pattern", "Codes", "Liveness", "Match", "Light", "Result", "Plain reason"]]
        for a in c["attempts"]:
            att.append([a["kind"], a["attempt"], (a["pattern"] or "-") + (": " + "-".join(a["steps"]) if a["steps"] else ""), ", ".join(a["flags"]) or "-",
                        "-" if a["liveness"] is None else f"{a['liveness']:.2f}", "-" if a["match"] is None else f"{a['match']:.2f}",
                        "-" if a["brightness"] is None else f"{a['brightness']:.0f}", a["result"], a["reason"]])
        table(att, widths=(13, 5, 26, 30, 12, 11, 10, 22, 56), size=7.2)

    h1("Cases that did not behave as expected")
    bad = [c for c in cases if not c["as_expected"]]
    if bad:
        for c in bad:
            para(f"{c['no']}. {c['name']}: expected {c['expect']}, got {c['outcome']}{' + ' + c['flag'] if c.get('flag') else ''}. Codes: "
                 + ", ".join(sorted({f for a in c['attempts'] for f in a['flags']})), style="B")
    else:
        para("In this run every case ended as expected. The findings below are what went wrong while building and running the trials, and what was changed.")
    h1("Findings and fixes")
    for problem, fix in FINDINGS:
        para("Found: " + problem, style="B", size=9)
        para("Fix or decision: " + fix, size=9)

    h1("Settings used (app/identity_config.json)")
    table([["Setting", "Value"]] + [[k, json.dumps(v)] for k, v in result["config"].items()], widths=(50, 130), size=7.5)
    para("These are demo starting points, chosen on synthetic data and a few measurements: a flat photo tilted by up to 35 "
         "degrees leaves a projective-fit error of 0.04 to 0.06 of the eye distance; a 3D head model turned by 20 degrees leaves "
         "0.27 or more (threshold 0.12). Moire on the synthetic screen: about 0.76 against 0.03 for an ordinary picture "
         "(threshold 0.18). They have not been validated on real customers, real screens or real prints.", size=8.5)
    if result.get("tester_notes"):
        h1("Tester's notes")
        para(result["tester_notes"])
    out.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(out))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--physical", help="a JSON file listing the case ids of physical trials run on a phone")
    parser.add_argument("--out", help="the folder for liveness_results.pdf and .json (default: reports/)")
    args = parser.parse_args(argv)
    out_dir = Path(args.out) if args.out else _reports_dir()
    result = run_physical(Path(args.physical)) if args.physical else run_automated()
    name = "liveness_results_physical" if args.physical else "liveness_results"
    (out_dir / f"{name}.json").write_text(json.dumps(result, indent=2, default=str))
    build_pdf(result, out_dir / f"{name}.pdf")
    print(f"Wrote {out_dir / (name + '.pdf')}")


if __name__ == "__main__":
    main()
