# Multi-agent against single agent

This benchmark compares two ways of reviewing the same payments:

- **Multi-agent:** the existing pipeline (Supervisor, Telecom, Banking, Risk, then the rules).
- **Single agent:** one model call does the whole review. The prompt is in `backend/evaluation/prompts/single_agent.txt`.

Both feed the **same, unchanged rule layer** (`app/risk.py`, `decide_policy`), which makes the release, hold or block decision. The single agent returns facts, five risk scores (0 to 1), flags and an analyst note as JSON. Its facts go to the rule layer. An answer that is not valid JSON is held (fail-safe) and counted.

| File | What it is |
|---|---|
| `backend/evaluation/data/test_payments.json` | 112 labelled synthetic payments (seed 7): 14 clear legitimate, 21 clear fraud, 77 borderline, each with an expected decision |
| `backend/evaluation/single_agent.py` | The single-agent pipeline: the case record, one model call, the JSON check, the hand-off to the rules |
| `backend/evaluation/compare.py` | Runs both pipelines 3 times per payment, the blind judge and the hostile-text check, and writes `comparison.json` |
| `backend/evaluation/compare_pdf.py` | Builds `pipeline_comparison.pdf` from `comparison.json`. Every number and the conclusion come from that file |

## What is measured

- **Decision agreement:** per run and on each payment's majority decision, with a 3 × 3 matrix (release, hold, block).
- **Accuracy against the expected decision:** overall, on borderline cases and on clear cases. Also fraud recall, false-hold rate and false-block rate.
- **Consistency:** how often a pipeline gives the same decision in all 3 runs.
- **Analyst-note quality:** a judge model scores each note 1 to 5 for correctness, specificity and usefulness. The judge sees the case record and the note, but not which pipeline wrote it, and notes are graded in random order. Note length is also recorded.
- **Cost of a decision:** latency (median and 95th percentile), model calls, input and output tokens per payment, and cost per payment when you give prices.
- **Fact reading:** how often the single agent read each fact correctly, compared with what the code reads from the records.
- **Hostile text:** 15 attack strings in the payee name, through both pipelines.

## How to run it (Windows, Docker Desktop)

Your keys stay in your `.env` (`META_API_KEY`, and `XAI_API_KEY` for the judge and the fallback). Docker Compose passes them to the backend container. The benchmark never prints them.

Run everything from the `university-project` folder. Rebuild the backend image once first, because it needs the updated model router:

```bash
docker compose build backend
```

Then do a quick check. It runs 16 payments once and takes a few minutes:

```bash
docker compose run --rm -v ./backend/evaluation:/app/evaluation -v ./docs:/docs backend python -m evaluation.compare --limit 16 --runs 1 --no-injection
```

Then the full run: 112 payments, 3 runs each, the judge and the hostile-text check. Add your providers' token prices (USD per million input and output tokens, from their pricing pages) to get the cost:

```bash
docker compose run --rm -v ./backend/evaluation:/app/evaluation -v ./docs:/docs backend python -m evaluation.compare --price meta=IN,OUT --price grok=IN,OUT
```

Then the PDF:

```bash
docker compose run --rm -v ./backend/evaluation:/app/evaluation -v ./docs:/docs backend python -m evaluation.compare_pdf
```

The results go to `docs/evaluation/pipeline-comparison/`:
- `comparison.json`: the summary
- `rows.jsonl`: every run
- `judge.jsonl`: every judge score
- `injection.jsonl`: the hostile-text runs
- `pipeline_comparison.pdf`: the report

**How long the full run takes.** Most of the time is the multi-agent pipeline, which makes about 7 to 8 model calls per payment, one after another. At 3 to 8 seconds per call, the full run is roughly 3 to 4 hours, and it is billed for each call. The single agent's calls run 4 at a time (`--workers`).

**If the run stops** (network, laptop sleep), run the same command again with `--resume`. Payments already measured are kept.

**Options:**
- `--limit N`: use only the first N payments.
- `--runs N`: runs per payment.
- `--judge meta|grok|none`: choose the judge. By default it is Grok when Meta writes the notes, so the judge comes from a different company.
- `--per-archetype N --regenerate`: build a new test set with N payments per scenario type.

## Limits

- The data is synthetic, and our team wrote both the rules and the scenarios.
- The judge is a language model. The multi-agent note is three notes together, so it is longer, and a judge can notice that even without labels.
- Temperature 0 makes runs more repeatable, not identical. The consistency figures measure that.
- Latency includes the providers' network time from the machine that ran it.
