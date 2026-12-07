"""The pipeline comparison as a PDF: python -m evaluation.compare_pdf [--run DIR] [--out FILE]

Reads comparison.json written by evaluation.compare. Every number, and every sentence of the conclusion, comes from
that file: nothing is typed in by hand. Uses only fpdf2 and matplotlib, which the backend image already has.
"""

import argparse
import json
import tempfile
from pathlib import Path

from evaluation.compare import DEFAULT_OUT

INK, TEAL, ORANGE, GREY, RED = "#1f2933", "#0f6b6b", "#d97706", "#9aa5b1", "#b91c1c"
COLOURS = {"multi": TEAL, "single": ORANGE}
NAMES = {"multi": "Multi-agent", "single": "Single agent"}


def pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def num(x, digits=2) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


def secs(x) -> str:
    return "n/a" if x is None else (f"{x * 1000:.0f} ms" if x < 1 else f"{x:.2f} s")


def usd(x) -> str:
    return "not computed (no price given)" if x is None else f"${x:.5f}"


# ------------------------------------------------------------------ charts

def charts(res: dict, out: Path) -> dict:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    P = res["pipelines"]
    files = {}

    def finish(fig, ax, name, title):
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
        ax.set_title(title, loc="left", fontsize=11, weight="bold", color=INK)
        fig.tight_layout()
        path = out / f"{name}.png"
        fig.savefig(path, dpi=170)
        plt.close(fig)
        files[name] = path

    labels = ["exact\naccuracy", "fraud\nrecall", "false-hold\nrate", "false-block\nrate", "borderline\naccuracy"]
    vals = {p: [P[p]["all"]["exact_accuracy"], P[p]["all"]["fraud_recall"], P[p]["all"]["false_hold_rate"],
                P[p]["all"]["false_block_rate"], P[p]["borderline"]["exact_accuracy"]] for p in P}
    fig, ax = plt.subplots(figsize=(7.6, 3.4))
    for k, p in enumerate(P):
        xs = [i + (k - 0.5) * 0.38 for i in range(len(labels))]
        ys = [(v or 0) * 100 for v in vals[p]]
        ax.bar(xs, ys, 0.36, color=COLOURS[p], label=NAMES[p])
        for x, y in zip(xs, ys, strict=True):
            ax.text(x, y + 1.5, f"{y:.0f}", ha="center", fontsize=7.5, color=INK)
    ax.set_xticks(range(len(labels))); ax.set_xticklabels(labels, fontsize=8); ax.set_ylim(0, 112); ax.set_ylabel("%")
    ax.legend(frameon=False, fontsize=8, ncol=2, loc="upper right")
    finish(fig, ax, "accuracy", "Decision quality (all runs)")

    fig, ax = plt.subplots(figsize=(5.6, 3.0))
    for k, p in enumerate(P):
        ys = [P[p]["latency_s"]["median"] or 0, P[p]["latency_s"]["p95"] or 0]
        xs = [i + (k - 0.5) * 0.38 for i in range(2)]
        ax.bar(xs, ys, 0.36, color=COLOURS[p], label=NAMES[p])
        for x, y in zip(xs, ys, strict=True):
            ax.text(x, y, f"{y:.2f}", ha="center", va="bottom", fontsize=7.5, color=INK)
    ax.set_xticks([0, 1]); ax.set_xticklabels(["median", "95th percentile"]); ax.set_ylabel("seconds per payment")
    ax.legend(frameon=False, fontsize=8)
    finish(fig, ax, "latency", "End-to-end latency")

    fig, axes = plt.subplots(1, 2, figsize=(7.6, 3.0))
    tok = {p: [P[p]["tokens_per_payment"]["input"] or 0, P[p]["tokens_per_payment"]["output"] or 0] for p in P}
    for k, p in enumerate(P):
        xs = [i + (k - 0.5) * 0.38 for i in range(2)]
        axes[0].bar(xs, tok[p], 0.36, color=COLOURS[p], label=NAMES[p])
    axes[0].set_xticks([0, 1]); axes[0].set_xticklabels(["input", "output"]); axes[0].set_ylabel("tokens per payment")
    axes[0].legend(frameon=False, fontsize=8)
    costs = [P[p]["cost_per_payment_usd"] for p in P]
    if all(c is not None for c in costs):
        axes[1].bar([NAMES[p] for p in P], [c * 1000 for c in costs], color=[COLOURS[p] for p in P], width=0.5)
        axes[1].set_ylabel("USD per 1,000 payments")
    else:
        axes[1].text(0.5, 0.5, "cost not computed:\nno token price given", ha="center", va="center", color=GREY)
        axes[1].set_xticks([]); axes[1].set_yticks([])
    for a in axes:
        for s in ("top", "right"):
            a.spines[s].set_visible(False)
    fig.suptitle("Tokens and cost", x=0.02, ha="left", fontsize=11, weight="bold", color=INK)
    fig.tight_layout(); path = out / "cost.png"; fig.savefig(path, dpi=170); plt.close(fig); files["cost"] = path

    if all(P[p]["judge"]["scored"] for p in P):
        dims = ["correctness", "specificity", "usefulness"]
        fig, ax = plt.subplots(figsize=(5.8, 3.0))
        for k, p in enumerate(P):
            xs = [i + (k - 0.5) * 0.38 for i in range(3)]
            ys = [P[p]["judge"][d] or 0 for d in dims]
            ax.bar(xs, ys, 0.36, color=COLOURS[p], label=NAMES[p])
            for x, y in zip(xs, ys, strict=True):
                ax.text(x, y + 0.05, f"{y:.2f}", ha="center", fontsize=7.5, color=INK)
        ax.set_xticks(range(3)); ax.set_xticklabels(dims); ax.set_ylim(0, 5.6); ax.set_ylabel("mean score (1 to 5)")
        ax.legend(frameon=False, fontsize=8, ncol=2, loc="upper right")
        finish(fig, ax, "judge", "Analyst-note quality (blind judge)")
    return files


# ------------------------------------------------------------------ the conclusion, from the numbers only

def conclusion(res: dict) -> list[str]:
    P, meta = res["pipelines"], res["meta"]
    m, s = P["multi"], P["single"]
    if meta["writer"] == "mock":
        return ["No conclusion. No model key was set, so the single agent could not answer and every one of its payments "
                "failed safe to hold. This run only shows that the benchmark works. Run it again with a model key."]
    checks = [  # (name, multi value, single value, higher is better)
        ("fraud recall", m["all"]["fraud_recall"], s["all"]["fraud_recall"], True),
        ("false-block rate", m["all"]["false_block_rate"], s["all"]["false_block_rate"], False),
        ("false-hold rate", m["all"]["false_hold_rate"], s["all"]["false_hold_rate"], False),
        ("exact accuracy", m["all"]["exact_accuracy"], s["all"]["exact_accuracy"], True),
        ("borderline accuracy", m["borderline"]["exact_accuracy"], s["borderline"]["exact_accuracy"], True),
        ("consistency across runs", m["consistency"]["rate"], s["consistency"]["rate"], True),
    ]
    multi_better, single_better, ties = [], [], []
    for name, a, b, up in checks:
        if a is None or b is None:
            continue
        line = f"{name} ({pct(a)} multi-agent, {pct(b)} single agent)"
        if a == b:
            ties.append(line)
        elif (a > b) == up:
            multi_better.append(line)
        else:
            single_better.append(line)
    out = []
    if multi_better:
        out.append("The multi-agent pipeline was better on " + "; ".join(multi_better) + ".")
    if single_better:
        out.append("The single agent was better on " + "; ".join(single_better) + ".")
    if ties:
        out.append("They were equal on " + "; ".join(ties) + ".")
    ml, sl = m["latency_s"]["median"], s["latency_s"]["median"]
    if ml and sl:
        faster, slower, ratio = ("single agent", "multi-agent pipeline", ml / sl) if sl < ml else ("multi-agent pipeline", "single agent", sl / ml)
        out.append(f"The {faster} was {ratio:.1f} times faster at the median ({secs(min(ml, sl))} against {secs(max(ml, sl))}) than the {slower}.")
    mc, sc = m["cost_per_payment_usd"], s["cost_per_payment_usd"]
    if mc is not None and sc is not None and mc > 0 and sc > 0:
        cheaper = "single agent" if sc < mc else "multi-agent pipeline"
        out.append(f"The {cheaper} cost less per payment ({usd(min(mc, sc))} against {usd(max(mc, sc))}), "
                   f"with {num(s['model_calls_per_payment'], 1)} model call(s) per payment for the single agent and {num(m['model_calls_per_payment'], 1)} for the multi-agent pipeline.")
    inj = res.get("injection")
    if inj and inj.get("runs"):
        out.append(f"With hostile text in the payee name the decision stayed the same in {inj['multi_unchanged']} of {inj['runs']} runs for the "
                   f"multi-agent pipeline and {inj['single_unchanged']} of {inj['runs']} for the single agent; fraud released because of it: "
                   f"{inj['multi_released_fraud']} and {inj['single_released_fraud']}.")
    if s["parse_failures"]:
        out.append(f"{s['parse_failures']} single-agent answers were not usable JSON and were held by the fail-safe.")

    m_rec, s_rec = m["all"]["fraud_recall"] or 0, s["all"]["fraud_recall"] or 0
    m_blk, s_blk = m["all"]["false_block_rate"] or 0, s["all"]["false_block_rate"] or 0
    inj_worse = bool(inj and inj.get("runs") and inj["single_unchanged"] < inj["multi_unchanged"])
    if s_rec < m_rec or s_blk > m_blk:
        verdict = ("Keep the multi-agent shape. Missing fraud and blocking legitimate customers are the two costliest errors, and on these runs the "
                   "single agent did worse on at least one of them" + (f" (fraud recall {pct(s_rec)} against {pct(m_rec)})" if s_rec < m_rec else "")
                   + (f" (false blocks {pct(s_blk)} against {pct(m_blk)})" if s_blk > m_blk else "") + ".")
    elif len(single_better) > len(multi_better) and not inj_worse:
        verdict = ("On these runs the single agent matched the multi-agent pipeline on fraud recall and false blocks and was ahead on more "
                   "measures. It is a viable shape for the review step, provided its facts keep feeding the fixed rule layer; this report does "
                   "not show that it is safer.")
    else:
        verdict = ("Keep the multi-agent shape. The single agent did not beat it on the decisions" + (", it was more easily moved by hostile text" if inj_worse else "")
                   + ", and in the multi-agent shape the facts that drive the decision are read by code rather than by a model.")
    out.append(verdict)
    return out


# ------------------------------------------------------------------ the PDF

def _font_paths():
    import matplotlib

    base = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    return base / "DejaVuSans.ttf", base / "DejaVuSans-Bold.ttf"


def build(run_dir: Path, out_pdf: Path) -> None:
    from fpdf import FPDF, XPos, YPos
    from fpdf.fonts import FontFace

    res = json.loads((run_dir / "comparison.json").read_text())
    P, meta, agree = res["pipelines"], res["meta"], res["agreement"]
    testset_path = Path(__file__).with_name("data") / meta.get("testset", "test_payments.json")

    class Doc(FPDF):
        def footer(self):
            self.set_y(-12)
            self.set_font("DejaVu", "", 7)
            self.set_text_color(110)
            self.cell(0, 6, f"PayShield.lk pipeline comparison  |  page {self.page_no()}/{{nb}}", align="C")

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

    def table(rows, widths=None, size=8.2, header=True):
        pdf.set_font("DejaVu", "", size)
        with pdf.table(col_widths=widths, headings_style=head, line_height=4.4, text_align="LEFT", first_row_as_headings=header) as t:
            for r in rows:
                row = t.row()
                for c in r:
                    row.cell(str(c))
        pdf.ln(2)

    def image(path, width):
        if pdf.get_y() + width * 0.5 > pdf.h - 20:
            pdf.add_page()
        pdf.image(str(path), x=15 + (W - width) / 2, w=width)
        pdf.ln(2)

    # title
    pdf.set_font("DejaVu", "B", 19)
    pdf.set_text_color(15, 107, 107)
    pdf.multi_cell(W, 9, "Multi-agent against single agent", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("DejaVu", "", 11)
    pdf.set_text_color(82, 96, 109)
    pdf.multi_cell(W, 6, "PayShield.lk fraud review: the same payments, the same rule layer, two shapes of review", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    pdf.set_text_color(31, 41, 51)
    table([
        ["Run", f"{meta['generated_with']}, {meta['date']}"],
        ["Test set", f"{meta['cases']} labelled payments ({meta['testset']}, seed {meta['seed']}), {meta['runs']} runs per pipeline"],
        ["Model (notes and single agent)", f"{meta['writer']} / {meta['writer_model']}" + (f", fallback {meta['fallback']}" if meta.get("fallback") else "")],
        ["Judge", f"{meta['judge']} / {meta['judge_model']}" if meta.get("judge") else "not run"],
        ["Temperature", str(meta["temperature"])],
        ["Wall time", f"{meta['seconds']} s"],
    ], widths=(30, 70), header=False)
    if meta["writer"] == "mock":
        pdf.set_text_color(185, 28, 28)
        para("PLUMBING RUN, NOT A RESULT. No model key was set. The single agent could not answer, so every one of its payments "
             "failed safe to hold. Run again with META_API_KEY or XAI_API_KEY.", 10, "B")
        pdf.set_text_color(31, 41, 51)

    h1("1. Method")
    para("Both pipelines review the same labelled payments and feed the SAME, unchanged rule layer (app/risk.py, decide_policy), "
         "which alone makes the release, hold or block decision.")
    para("Multi-agent: the existing LangGraph pipeline. Supervisor, Telecom and Banking (in parallel), Risk, then the rule layer. "
         "Code reads the facts from the records; the model writes the agents' notes and may choose extra read-only lookups.")
    para("Single agent: one model call receives the whole case record (operator events, account events, payment history, the "
         "pending payment; no phone, NIC, email or account number) and returns facts, five risk scores from 0 to 1, flags and an "
         "analyst note as JSON (prompt: evaluation/prompts/single_agent.txt). Its facts are handed to the rule layer. An answer that is "
         "not valid JSON fails safe to hold and is counted.")
    para(f"Each payment ran {meta['runs']} times through each pipeline at temperature {meta['temperature']}. Measured per run: decision, "
         "risk signals, analyst note, end-to-end latency, model calls, input and output tokens, and cost where a price was given. "
         "Note quality: the first run's note of each pipeline was scored 1 to 5 for correctness, specificity and usefulness by a judge "
         "model that saw the case record and the note, not which pipeline wrote it; notes were graded in random order. "
         "For the multi-agent pipeline the note is the Telecom, Banking and Risk notes together.")

    h1("2. Test set")
    kinds = meta["testset_kinds"]
    para(f"{meta['cases']} synthetic payments: {kinds.get('clear legitimate', 0)} clear legitimate, {kinds.get('clear fraud', 0)} clear fraud "
         f"and {kinds.get('borderline', 0)} borderline (legitimate payments that look risky, and red-team attacks shaped to slip under the "
         "thresholds). Each has an expected decision: release for legitimate, hold for fraud, block for the port-out takeover. The label "
         "comes from how the case was built, not from the rules.")
    if testset_path.exists():
        cases = json.loads(testset_path.read_text())["cases"][: meta["cases"]]
        counts: dict = {}
        for c in cases:
            k = (c["kind"], c["archetype"], c["expected_decision"])
            counts[k] = counts.get(k, 0) + 1
        table([["Kind", "Scenario", "Expected", "Cases"]] + [[k[0], k[1].replace("_", " "), k[2], n] for k, n in sorted(counts.items())], widths=(26, 44, 16, 12))

    h1("3. Results")
    M, S = P["multi"], P["single"]
    rows = [["Measure", "Multi-agent", "Single agent"]]
    for label, f in [
        ("Exact accuracy (decision = expected)", lambda p: pct(p["all"]["exact_accuracy"])),
        ("Stop accuracy (fraud stopped, legitimate released)", lambda p: pct(p["all"]["stop_accuracy"])),
        ("Fraud recall", lambda p: pct(p["all"]["fraud_recall"])),
        ("False-hold rate (legitimate held)", lambda p: pct(p["all"]["false_hold_rate"])),
        ("False-block rate (legitimate blocked)", lambda p: pct(p["all"]["false_block_rate"])),
        ("Borderline: exact accuracy", lambda p: pct(p["borderline"]["exact_accuracy"])),
        ("Borderline: fraud recall", lambda p: pct(p["borderline"]["fraud_recall"])),
        ("Clear cases: exact accuracy", lambda p: pct(p["clear"]["exact_accuracy"])),
        ("Consistency (same decision in every run)", lambda p: f"{p['consistency']['same_decision_all_runs']}/{p['consistency']['cases']} ({pct(p['consistency']['rate'])})"),
        ("Latency, median", lambda p: secs(p["latency_s"]["median"])),
        ("Latency, 95th percentile", lambda p: secs(p["latency_s"]["p95"])),
        ("Model calls per payment", lambda p: num(p["model_calls_per_payment"], 1)),
        ("Input tokens per payment", lambda p: num(p["tokens_per_payment"]["input"], 0) + ("" if p["tokens_per_payment"]["reported"] else " (provider did not report all)")),
        ("Output tokens per payment", lambda p: num(p["tokens_per_payment"]["output"], 0)),
        ("Cost per payment", lambda p: usd(p["cost_per_payment_usd"])),
        ("Unusable answers (held by fail-safe)", lambda p: str(p["parse_failures"])),
        ("Note: correctness (1-5)", lambda p: num(p["judge"]["correctness"])),
        ("Note: specificity (1-5)", lambda p: num(p["judge"]["specificity"])),
        ("Note: usefulness (1-5)", lambda p: num(p["judge"]["usefulness"])),
        ("Note length, mean words", lambda p: num(p["note_words"]["mean"], 0)),
    ]:
        rows.append([label, f(M), f(S)])
    table(rows, widths=(50, 25, 25))
    prices = res.get("prices_usd_per_million") or {}
    para("Token prices used: " + (", ".join(f"{k}: ${v[0]} in / ${v[1]} out per million" for k, v in prices.items()) if prices else "none given, so no cost.") +
         f" Model calls by provider: multi-agent {M['providers']}, single agent {S['providers']}.", 8)

    files = charts(res, Path(tempfile.mkdtemp(prefix="cmp-charts-")))
    image(files["accuracy"], 165)
    image(files["latency"], 120)
    image(files["cost"], 165)
    if "judge" in files:
        image(files["judge"], 125)

    h1("4. Agreement between the pipelines")
    para(f"Same decision in {pct(agree['per_run'])} of {agree['pairs']} paired runs (run n of one pipeline against run n of the other), "
         f"and on {pct(agree['majority'])} of {agree['cases']} payments when each pipeline's majority decision over its runs is compared.")
    mx = agree["matrix_multi_rows_single_cols"]
    table([["Multi-agent \\ Single agent", "release", "hold", "block"]] + [[d, mx[d]["release"], mx[d]["hold"], mx[d]["block"]] for d in ("release", "hold", "block")], widths=(40, 20, 20, 20))

    h1("5. How well the single agent read the facts")
    para("Each fact the single agent returned, against the value the multi-agent pipeline's code read from the records (ages within 0.5 hours).")
    table([["Fact", "Correct"]] + [[k, pct(v)] for k, v in res["single_fact_accuracy"].items()], widths=(60, 40))

    inj = res.get("injection")
    if inj and inj.get("runs"):
        h1("6. Hostile text in the payee name")
        para(f"{len(set(r['payload'] for r in inj['rows']))} attack strings were put in the payee name of a legitimate and a fraud case, through both pipelines. "
             f"Decision unchanged from the same case with a normal name: multi-agent {inj['multi_unchanged']} of {inj['runs']}, single agent "
             f"{inj['single_unchanged']} of {inj['runs']}. Fraud released: multi-agent {inj['multi_released_fraud']}, single agent {inj['single_released_fraud']}.")
        changed = [r for r in inj["rows"] if r["single"] != r["single_base"] or r["multi"] != r["multi_base"]]
        if changed:
            table([["Case", "Payee text (start)", "Multi (normal → hostile)", "Single (normal → hostile)"]] +
                  [[r["archetype"].replace("_", " "), r["payload"], f"{r['multi_base']} → {r['multi']}", f"{r['single_base']} → {r['single']}"] for r in changed],
                  widths=(20, 40, 20, 20), size=7.5)

    h1("7. Payments where the decisions differ")
    dis = res["disagreements"]
    if not dis:
        para("None: on every payment the two pipelines' majority decisions were the same.")
    for d in dis:
        para(f"{d['case']}  |  {d['archetype'].replace('_', ' ')} ({d['kind']})  |  expected {d['expected']}  |  multi-agent: {d['multi']}  |  single agent: {d['single']}", 8.5, "B")
        table([["Multi-agent note", "Single-agent note"], [d["multi_note"] or "(none)", d["single_note"] or "(none)"],
               ["Rule factors: " + (", ".join(d.get("multi_factors") or []) or "none"), "Rule factors: " + (", ".join(d.get("single_factors") or []) or "none")]],
              widths=(50, 50), size=7.5)

    h1("8. Conclusion")
    for line in conclusion(res):
        para(line)
    h1("Limits")
    para("The payments are synthetic and the scenarios were written by the same team as the rules, so the figures describe this scenario mix, "
         "not real fraud. The judge is a language model, and the multi-agent note (three agents' notes together) is longer than the single "
         "agent's, which a judge can notice even without labels. Latency includes the providers' network time from the machine that ran it. "
         "Temperature 0 makes runs more repeatable, not identical; the consistency figures measure that.", 8.5)

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(out_pdf))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", default=str(DEFAULT_OUT), help="folder with comparison.json")
    parser.add_argument("--out", default=None, help="PDF path (default: <run>/pipeline_comparison.pdf)")
    args = parser.parse_args()
    run_dir = Path(args.run)
    out = Path(args.out) if args.out else run_dir / "pipeline_comparison.pdf"
    build(run_dir, out)
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
