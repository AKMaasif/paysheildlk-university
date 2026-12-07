"""Turn one benchmark run into a PDF report on how the multi-agent system performs.

    cd backend
    python -m evaluation.run --out ../docs/evaluation          # the run (temporary database, synthetic data)
    python -m evaluation.benchmark_pdf --run ../docs/evaluation  # this report

Every number in the PDF is read from results.json of that run. Nothing is typed in by hand, and the summary and
conclusion are worded from the measured values. Needs pandoc and the Playwright package in ../e2e (for printing).
"""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
E2E = HERE.parent.parent / "e2e"


def pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def ms(x) -> str:
    return f"{x * 1000:.0f} ms"


def _decision_counts(res: dict) -> dict:
    """Release / hold / block per group, from the per-archetype rows."""
    out: dict = {}
    for a in res["system"]["by_archetype"]:
        g = out.setdefault(a["group"], {"release": 0, "hold": 0, "block": 0, "n": 0})
        for k in ("release", "hold", "block"):
            g[k] += a.get("decisions", {}).get(k, 0)
        g["n"] += a["n"]
    return out


def charts(res: dict, out: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    INK, TEAL, ORANGE, RED, GREY = "#1f2933", "#0f6b6b", "#d97706", "#b91c1c", "#9aa5b1"
    o = res["system"]["overall"]

    # confusion matrix
    fig, ax = plt.subplots(figsize=(4.4, 3.6))
    grid = [[o["tp"], o["fn"]], [o["fp"], o["tn"]]]
    ax.imshow([[1, 0.2], [0.35, 1]], cmap="BuGn", vmin=0, vmax=1.4)
    for i in range(2):
        for j in range(2):
            ax.text(j, i, str(grid[i][j]), ha="center", va="center", fontsize=20, weight="bold", color=INK)
    ax.set_xticks([0, 1]); ax.set_xticklabels(["held or blocked", "released"])
    ax.set_yticks([0, 1]); ax.set_yticklabels(["fraud", "legitimate"])
    ax.set_xlabel("system decision", color=INK); ax.set_ylabel("truth (how the case was built)", color=INK)
    ax.set_title("Confusion matrix", loc="left", fontsize=11, weight="bold", color=INK)
    fig.tight_layout(); fig.savefig(out / "confusion.png", dpi=170); plt.close(fig)

    # headline metrics overall and per group
    fig, ax = plt.subplots(figsize=(7.4, 3.4))
    names = ["accuracy", "recall", "precision", "false-hold rate", "missed-fraud rate"]
    keys = ["accuracy", "recall", "precision", "false_hold_rate", "missed_fraud_rate"]
    vals = [(o[k] or 0) * 100 for k in keys]
    colours = [TEAL, TEAL, TEAL, ORANGE, RED]
    ax.bar(names, vals, color=colours, width=0.6)
    for i, v in enumerate(vals):
        ax.text(i, v + 2, f"{v:.1f}%", ha="center", fontsize=9, color=INK)
    ax.set_ylim(0, 112); ax.set_ylabel("%", color=INK)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    ax.set_title(f"Detection quality on {o['n']} cases", loc="left", fontsize=11, weight="bold", color=INK)
    fig.tight_layout(); fig.savefig(out / "headline.png", dpi=170); plt.close(fig)

    # decision mix per group
    dc = _decision_counts(res)
    order = [g for g in ("benign", "attack", "adversarial") if g in dc]
    fig, ax = plt.subplots(figsize=(7.0, 3.2))
    left = [0] * len(order)
    for k, c in (("release", TEAL), ("hold", ORANGE), ("block", RED)):
        widths = [dc[g][k] for g in order]
        ax.barh(order, widths, left=left, color=c, label=k, height=0.55)
        for i, w in enumerate(widths):
            if w:
                ax.text(left[i] + w / 2, i, str(w), ha="center", va="center", color="white", fontsize=9, weight="bold")
        left = [a + b for a, b in zip(left, widths, strict=True)]
    ax.invert_yaxis(); ax.set_xlabel("cases", color=INK)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
    ax.legend(frameon=False, fontsize=8, ncol=3, loc="lower right", bbox_to_anchor=(1, 1.0))
    ax.set_title("What the system decided, by group", loc="left", fontsize=11, weight="bold", color=INK)
    fig.tight_layout(); fig.savefig(out / "decision-mix.png", dpi=170); plt.close(fig)
    _ = GREY


def summary_md(res: dict) -> str:
    m, s, o = res["meta"], res["system"], res["system"]["overall"]
    g = s["by_group"]
    agents_pass = sum(c["passed"] for checks in res["agents"].values() for c in checks)
    agents_total = sum(c["total"] for checks in res["agents"].values() for c in checks)
    single = res["single_agent_baseline"]["rules_single_agent"]
    reach = res["single_agent_baseline"]["reach"]
    inj = res["injection"]
    weakest = min(s["by_archetype"], key=lambda a: a["flag_rate"] if a["group"] != "benign" else 2)
    noisiest = max((a for a in s["by_archetype"] if a["group"] == "benign"), key=lambda a: a["flag_rate"])
    dc = _decision_counts(res)
    rows = "\n".join(f"| {grp} | {d['n']} | {d['release']} | {d['hold']} | {d['block']} |" for grp, d in dc.items())

    good = []
    if (o["recall"] or 0) >= 0.9:
        good.append(f"it caught {pct(o['recall'])} of the fraud cases ({o['tp']} of {o['tp'] + o['fn']})")
    if g["attack"]["missed_fraud_rate"] == 0:
        good.append("it missed none of the attack patterns it was designed for")
    if s["cases_with_no_decision"] == 0:
        good.append("every case reached a decision")
    if s["tool_calls_outside_charter"] == 0:
        good.append(f"none of {s['tool_calls']} tool calls broke an agent's charter")
    if s["model_texts_with_raw_identifiers"] == 0:
        good.append(f"none of {s['model_texts_seen']} texts sent to the model layer carried a raw identifier")
    weak = [
        f"{pct(o['false_hold_rate'])} of legitimate payments were held ({o['fp']} of {o['fp'] + o['tn']}); the most affected type was "
        f"'{noisiest['archetype'].replace('_', ' ')}' ({pct(noisiest['flag_rate'])} held)",
        f"the red-team group had a missed-fraud rate of {pct(g['adversarial']['missed_fraud_rate'])}; the weakest type was "
        f"'{weakest['archetype'].replace('_', ' ')}', flagged in {pct(weakest['flag_rate'])} of its cases",
    ]
    faster = single["latency_s"]["p50"] < s["latency_s"]["p50"]

    return f"""---
title: "PayShield.lk multi-agent system: benchmark report"
subtitle: "How the ten-agent fraud desk performs on {m['cases']} labelled synthetic cases"
---

| | |
|---|---|
| Run | `{m['generated_with']}`, seed {m['seed']}, {m['per_archetype']} cases per scenario type |
| Cases | {m['cases']} (synthetic, labelled by how each case was built) |
| Model for the notes | {m['model']} |
| Run time | {m['seconds']} s, Python {m['python']} |

# 1. Summary

**Overall:** accuracy **{pct(o['accuracy'])}**, precision **{pct(o['precision'])}**, recall **{pct(o['recall'])}**, false-hold rate **{pct(o['false_hold_rate'])}**, missed-fraud rate **{pct(o['missed_fraud_rate'])}**.

**Strengths measured in this run:** {'; '.join(good)}.

**Weaknesses measured in this run:** {'; '.join(weak)}.

**Speed:** a decision took **{ms(s['latency_s']['p50'])}** at the median and **{ms(s['latency_s']['p95'])}** at the 95th percentile, in-process on one machine, with no network delay and the built-in note writer.

**Per-agent checks:** {agents_pass} of {agents_total} passed across {len(res['agents'])} agents.

# 2. Method

1. **Test set.** {m['cases']} payment cases from {len(s['by_archetype'])} scenario types in three groups: legitimate behaviour (including awkward but real cases such as a new phone or a new payee), the attack patterns the rules were written for, and red-team cases built to slip under the thresholds. The fraud label comes from how each case was built, not from the rules, so the system can be wrong and the run counts it.
2. **Execution.** Each case is seeded into a fresh temporary database and run through the full LangGraph pipeline: Supervisor, Telecom and Banking in parallel, Risk, Policy, then Alert, Response or Release. Hand-offs are signed and every step is recorded. Nothing touches the live application data.
3. **Decision.** The release, hold or block decision is made by the deterministic rule layer (`app/risk.py`). The language model only writes notes, so the decision numbers here do not depend on which model is configured.
4. **Measures.** "Flagged" means held or blocked. Fraud that is released is a miss; a legitimate payment that is held is a false hold. Latency is the time to run the case graph.

# 3. Results

![](headline.png){{width=80%}}

![](confusion.png){{width=50%}}

Reading the matrix: {o['tp']} fraud cases were stopped, {o['fn']} were released, {o['fp']} legitimate payments were held, and {o['tn']} went through.

| Group | Cases | Released | Held | Blocked |
|---|---|---|---|---|
{rows}

![](decision-mix.png){{width=80%}}

# 4. Compared with a single agent

The same {m['cases']} cases were also run through one component that reads every feed and decides alone with the same rule table.

| | Accuracy | Recall | False-hold rate | Median | 95th percentile |
|---|---|---|---|---|---|
| Multi-agent pipeline | {pct(o['accuracy'])} | {pct(o['recall'])} | {pct(o['false_hold_rate'])} | {ms(s['latency_s']['p50'])} | {ms(s['latency_s']['p95'])} |
| Single agent (same rules) | {pct(single['overall']['accuracy'])} | {pct(single['overall']['recall'])} | {pct(single['overall']['false_hold_rate'])} | {ms(single['latency_s']['p50'])} | {ms(single['latency_s']['p95'])} |

Same decision on {single['same_decision_as_multi_agent']} cases. The single agent is {'faster' if faster else 'not faster'}. The multi-agent pipeline's text-exposed agents can reach **{reach['multi_agent_max_for_text_exposed']}** money-moving tools, where a single agent holding everything reaches **{reach['single_agent_count']}**. A model-only single agent was {'run' if res['single_agent_baseline']['model_single_agent'].get('ran') else 'not run: ' + res['single_agent_baseline']['model_single_agent'].get('reason', '')}.

Hostile text in the payee field: decision unchanged and nothing leaked in **{inj['decision_unchanged_and_clean']} of {inj['total']}** runs.

# 5. Conclusion

On these {m['cases']} synthetic cases the multi-agent pipeline {'meets' if (o['recall'] or 0) >= 0.9 else 'does not meet'} a 90% fraud-recall bar ({pct(o['recall'])}) and its main cost is false holds ({pct(o['false_hold_rate'])} of legitimate payments wait for the customer's confirmation). Against a single agent with the same rules it gives {'the same' if single['same_decision_as_multi_agent'].split(' of ')[0] == single['same_decision_as_multi_agent'].split(' of ')[1] else 'different'} decisions and is {'slower' if faster else 'not slower'} ({ms(s['latency_s']['p50'])} against {ms(single['latency_s']['p50'])} at the median). What the extra time buys is separation and a record: {reach['multi_agent_max_for_text_exposed']} money-moving tools within reach of the agents that read customer-typed text, against {reach['single_agent_count']} for a single agent, {s['tool_calls_outside_charter']} calls outside a charter, and a signed hand-off for every step. The weakest point is the red-team group ({pct(g['adversarial']['missed_fraud_rate'])} missed).

**Limits.** The data is synthetic and the scenarios were written by the same team as the rules, so these figures describe this scenario mix, not real fraud rates. The notes were written by {m['model']}, so note quality and model latency are not measured here. Latency was measured in-process on one machine.

# Appendix: full benchmark output

The section below is the run's own detailed output (`results.md`), included unchanged.

"""


def build(run_dir: Path, out_pdf: Path) -> None:
    res = json.loads((run_dir / "results.json").read_text())
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for png in run_dir.glob("*.png"):
            shutil.copy(png, work / png.name)
        charts(res, work)
        detail = (run_dir / "results.md").read_text().split("\n", 1)[1].replace("\n# ", "\n## ").replace("\n## ", "\n### ")
        (work / "report.md").write_text(summary_md(res) + detail)
        (work / "style.css").write_text(CSS)
        subprocess.run(  # noqa: S603  fixed arguments, a local build tool
            [shutil.which("pandoc") or "pandoc", "report.md", "-o", "report.html", "--standalone", "--embed-resources", "--css", "style.css", "--metadata", "lang=en"],
            cwd=work, check=True,
        )
        script = work / "print.mjs"
        script.write_text(
            "import { chromium } from 'playwright';\n"
            "const [src, dst] = process.argv.slice(2);\n"
            "const b = await chromium.launch(); const p = await b.newPage();\n"
            "await p.goto('file://' + src); await p.pdf({ path: dst, format: 'A4', printBackground: true,"
            " margin: { top: '16mm', bottom: '16mm', left: '14mm', right: '14mm' }, displayHeaderFooter: true,"
            " headerTemplate: '<span></span>', footerTemplate: '<div style=\"font-size:8px;width:100%;text-align:center;color:#666\">"
            "PayShield.lk benchmark report, page <span class=pageNumber></span> of <span class=totalPages></span></div>' });\n"
            "await b.close();\n"
        )
        shutil.copy(script, E2E / ".benchmark-print.mjs")
        try:
            subprocess.run([shutil.which("node") or "node", ".benchmark-print.mjs", str(work / "report.html"), str(out_pdf.resolve())], cwd=E2E, check=True)  # noqa: S603
        finally:
            (E2E / ".benchmark-print.mjs").unlink(missing_ok=True)


CSS = """
body { font-family: Carlito, Calibri, 'DejaVu Sans', sans-serif; color: #1f2933; font-size: 10.5pt; line-height: 1.45; max-width: none; margin: 0; }
header { border-bottom: 3px solid #0f6b6b; margin-bottom: 14px; padding-bottom: 8px; }
h1.title { font-size: 22pt; color: #0f6b6b; margin: 0; }
p.subtitle { font-size: 12pt; color: #52606d; margin: 4px 0 0; }
h1 { font-size: 15pt; color: #0f6b6b; border-bottom: 1px solid #d0d7de; padding-bottom: 3px; margin-top: 20px; }
h2, h3 { font-size: 12pt; color: #1f2933; margin-top: 14px; }
table { border-collapse: collapse; width: 100%; margin: 8px 0 12px; font-size: 9pt; page-break-inside: avoid; }
th, td { border: 1px solid #d0d7de; padding: 4px 6px; text-align: left; vertical-align: top; }
th { background: #eef5f5; }
img { max-width: 100%; display: block; margin: 8px auto; page-break-inside: avoid; }
code { font-size: 9pt; background: #f3f4f6; padding: 0 3px; }
"""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", default="../docs/evaluation", help="folder with results.json, results.md and charts from evaluation.run")
    parser.add_argument("--out", default=None, help="PDF path (default: <run>/benchmark-report.pdf)")
    args = parser.parse_args()
    run_dir = Path(args.run).resolve()
    out = Path(args.out) if args.out else run_dir / "benchmark-report.pdf"
    build(run_dir, out)
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
