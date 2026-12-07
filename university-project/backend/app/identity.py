"""Settings for the identity check before a payment is released, read from app/identity_config.json.

Everything that can be tuned (patterns, time limits, thresholds, the fallback amount limit) lives in that one file.
The values are demo starting points, not measurements on real customers.
"""

import json
import secrets
from functools import lru_cache
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("identity_config.json")

# What each step asks the customer to do, in the customer's words.
INSTRUCTIONS = {
    "front": "Look straight at the camera",
    "left": "Turn your head slowly to the LEFT",
    "right": "Turn your head slowly to the RIGHT",
    "blink": "Blink your eyes",
}

# Reason codes. Spoof codes stop the flow: one retry with a new pattern, then the payment is held as high risk and no
# easier check is offered. Genuine codes (bad light, a move not finished, an unsure match) get retries and then the
# device passcode fallback.
SPOOF = {"FLAT_SURFACE", "SCREEN_DETECTED", "PRINT_DETECTED", "WRONG_ORDER_OR_TIMING", "FACE_SWITCH", "FACE_MISMATCH"}
GENUINE = {"LOW_LIGHT", "POOR_QUALITY", "MOVE_NOT_DONE", "FACE_UNCERTAIN", "NO_FACE", "TIMEOUT"}

PLAIN = {
    "FLAT_SURFACE": "the face moved as a flat surface",
    "SCREEN_DETECTED": "a screen was detected around or on the face",
    "PRINT_DETECTED": "it looked like a printed photo",
    "WRONG_ORDER_OR_TIMING": "the moves did not follow the instructions in order or on time",
    "FACE_SWITCH": "the face disappeared or changed part way through",
    "FACE_MISMATCH": "the face does not match the one enrolled",
    "LOW_LIGHT": "the picture was too dark",
    "POOR_QUALITY": "the picture was not clear enough",
    "MOVE_NOT_DONE": "a requested move was not completed",
    "FACE_UNCERTAIN": "the face match was not certain enough",
    "NO_FACE": "no face was found",
    "TIMEOUT": "the check was not finished in time",
}


@lru_cache(maxsize=1)
def config() -> dict:
    data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def reload() -> None:
    config.cache_clear()


def choose_pattern(previous: str | None = None) -> tuple[str, list[str]]:
    """A cryptographically random pattern, never the same as the customer's previous one. With blink_step on, one
    BLINK step is put at a random position."""
    cfg = config()
    names = sorted(cfg["patterns"])
    choices = [n for n in names if n != previous] or names
    name = secrets.choice(choices)
    steps = list(cfg["patterns"][name])
    if cfg.get("blink_step"):
        steps.insert(secrets.randbelow(len(steps) + 1), "blink")
    return name, steps


def timeline(steps: list[str]) -> list[dict]:
    """When each instruction is shown, in milliseconds from the start of the recording. The browser shows exactly these
    and the server checks the frames against exactly these, so a move made before its instruction is visible."""
    cfg = config()
    out, at = [], int(cfg["lead_ms"])
    for step in steps:
        out.append({"step": step, "start_ms": at, "end_ms": at + int(cfg["step_ms"]), "text": INSTRUCTIONS[step]})
        at += int(cfg["step_ms"])
    return out


def total_ms(steps: list[str]) -> int:
    cfg = config()
    return int(cfg["lead_ms"]) + int(cfg["step_ms"]) * len(steps)


def explain(flags: list[str], outcome: str) -> str:
    """One plain line for the analyst."""
    head = {
        "RELEASED": "Released",
        "RELEASED_VIA_FALLBACK": "Released through the device passcode fallback",
        "HELD_FOR_ANALYST": "Held for an analyst",
        "BLOCKED": "Blocked",
        "RETRY": "Asked to try again",
        "PASSED": "Passed",
        "REFUSED": "Refused",
    }.get(outcome, outcome.title())
    if not flags:
        return f"{head}: every check passed." if outcome in {"RELEASED", "PASSED"} else f"{head}."
    parts = [PLAIN.get(f, f.lower().replace("_", " ")) for f in flags]
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"{head}: {text}."
