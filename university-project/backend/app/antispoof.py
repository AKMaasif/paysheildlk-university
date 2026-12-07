"""Liveness and spoof checks for one random-pattern face capture.

Each check looks at the frames for one way a camera can be fooled, and returns a score from 0 to 1 (1 = looks like a live
face) and, when it is not satisfied, a reason code. The codes are in app/identity.py: spoof codes (a printed photo, a
screen, a replayed video, a different face) and genuine codes (dark, blurry, a move not finished). All thresholds come
from app/identity_config.json.

How each check works, and what it can and cannot see:

* Order and timing. The server knows exactly when each instruction was on screen (the signed challenge carries the
  pattern, and identity.timeline() gives the times). A head turn is counted only inside its own window and only in the
  right direction. A turn in the wrong direction, or a turn already done before its instruction appeared, is what a
  replayed video does, so it is WRONG_ORDER_OR_TIMING. A move that simply never happens is MOVE_NOT_DONE (genuine: slow,
  or did not understand).
* Flat surface. A photo or a screen is a flat plane. Every view of a flat plane is related to every other view by one
  3 x 3 projective transform (a homography), whichever way it is tilted. A real head is not flat: when it turns, the nose
  moves against the cheeks and jaw, and no single transform maps one view onto the other. We fit a homography between a
  frontal frame and each turned frame on nine landmarks and measure what is left over, relative to the eye distance.
  Measured here: a photo tilted by up to 35 degrees leaves 0.04 to 0.06; a 3D head model turned by 20 degrees leaves
  0.27 or more. The threshold (flat_max_residual) sits between.
* Screen. A phone, tablet or laptop held up to the camera shows (a) a straight edge around the face that moves with the
  face, (b) moire, a fine regular pattern from the screen's pixel grid, seen as sharp peaks in the image spectrum, and
  (c) glare, a large saturated patch on the face. Refresh-rate flicker cannot be measured at about two frames a second,
  so it is not checked.
* Print. A printed photo is flat (above or a moving edge), its texture hardly changes from frame to frame, and it never
  blinks.
* Face switch. More than one face, or the face changing person part way (embeddings far apart from start to end).
* Light. The brightness of the face region. Too dark is LOW_LIGHT, a genuine problem: the app flashes the screen white and
  asks for more light.

These are demonstration-grade detectors with thresholds chosen on synthetic data and a few measurements, not a certified
presentation-attack-detection system. A good-quality replay that happens to follow the random pattern, or a 3D mask, is
not reliably caught.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass, field

from app import identity

# Landmarks used for the planarity fit: nose tip, chin, outer eye corners, mouth corners, nose bridge, jaw ends.
PLANE_POINTS = (30, 8, 36, 45, 48, 54, 27, 0, 16)


@dataclass
class Analysis:
    flags: list = field(default_factory=list)  # reason codes, spoof first
    scores: dict = field(default_factory=dict)  # check name -> 0..1
    liveness_score: float = 0.0
    brightness: float | None = None
    moves: list = field(default_factory=list)  # per step: what was asked, when, and what was seen
    failed_step: int | None = None  # index of the first step not done, for the analyst's thumbnails
    hints: list = field(default_factory=list)  # friendly words for the customer

    @property
    def spoof(self) -> list:
        return [f for f in self.flags if f in identity.SPOOF]

    @property
    def genuine(self) -> list:
        return [f for f in self.flags if f in identity.GENUINE]

    def public(self) -> dict:
        return {
            "flags": self.flags, "scores": {k: round(v, 3) for k, v in self.scores.items()}, "liveness_score": round(self.liveness_score, 3),
            "brightness": self.brightness, "moves": self.moves, "failed_step": self.failed_step,
        }


# ---------------------------------------------------------------- helpers

def _median(values: list) -> float | None:
    values = sorted(v for v in values if v is not None)
    return values[len(values) // 2] if values else None


def _homography_residual(src: list, dst: list) -> float | None:
    """RMS error after the best projective transform from src to dst (direct linear transform, least squares)."""
    import numpy as np

    a = []
    for (x, y), (u, v) in zip(src, dst, strict=True):
        a.append([x, y, 1, 0, 0, 0, -u * x, -u * y, -u])
        a.append([0, 0, 0, x, y, 1, -v * x, -v * y, -v])
    try:
        _, _, vt = np.linalg.svd(np.array(a, dtype=float))
    except np.linalg.LinAlgError:
        return None
    h = vt[-1].reshape(3, 3)
    p = np.c_[np.array(src, float), np.ones(len(src))] @ h.T
    if np.any(np.abs(p[:, 2]) < 1e-9):
        return None
    p = p[:, :2] / p[:, 2:]
    return float(np.sqrt(((p - np.array(dst, float)) ** 2).sum(1).mean()))


def _gray(jpeg: bytes, box: tuple | None, grow: float = 1.0, size: int = 128):
    """The face region (optionally grown) as a small grey array, or None for something that is not an image (the test
    engine sends descriptions instead of pictures)."""
    try:
        import numpy as np
        from PIL import Image

        image = Image.open(io.BytesIO(jpeg))
        image.load()
    except Exception:
        return None
    image = image.convert("L")
    w, h = image.size
    if box:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        half_w, half_h = (box[2] - box[0]) * grow / 2, (box[3] - box[1]) * grow / 2
        image = image.crop((max(0, int(cx - half_w)), max(0, int(cy - half_h)), min(w, int(cx + half_w)), min(h, int(cy + half_h))))
    if image.size[0] < 8 or image.size[1] < 8:
        return None
    return np.asarray(image.resize((size, size)), dtype=float)


# ---------------------------------------------------------------- the checks

def _check_light(present: list, cfg: dict, a: Analysis) -> None:
    values = [o.quality.get("brightness") for o in present if o.quality]
    a.brightness = round(_median(values), 1) if values else None
    if a.brightness is None:
        return
    limit = float(cfg["low_light_brightness"])
    a.scores["light"] = max(0.0, min(1.0, a.brightness / (2 * limit)))
    if a.brightness < limit:
        a.flags.append("LOW_LIGHT")
        a.hints.append("It is too dark. Turn towards a light or a window.")


def _check_presence(obs: list, a: Analysis) -> list:
    present = [o for o in obs if o.faces == 1]
    several = sum(1 for o in obs if o.faces > 1)
    if several:
        a.flags.append("FACE_SWITCH")
        a.hints.append("Only you should be in the picture.")
    if len(present) < max(3, int(0.6 * len(obs))):
        a.flags.append("NO_FACE")
        a.hints.append("Keep your whole face inside the circle.")
    a.scores["presence"] = len(present) / max(1, len(obs))
    return present


def _check_same_face(present: list, a: Analysis) -> None:
    from app.face import _distance

    emb = [o.embedding for o in present if o.embedding]
    if len(emb) < 2:
        return
    worst = max(_distance(x, y) for x in emb for y in emb)
    a.scores["same_face"] = max(0.0, min(1.0, (0.75 - worst) / 0.35))
    if worst > 0.58:
        a.flags.append("FACE_SWITCH")


def _step_windows(steps: list, times_ms: list) -> list:
    """The window of each step, from identity.timeline(). Frame times are measured from the start of the recording."""
    cfg = identity.config()
    out = []
    for item in identity.timeline(steps):
        out.append((item["step"], item["start_ms"], min(item["end_ms"], item["start_ms"] + int(cfg["max_step_ms"]))))
    return out


def _check_pattern(obs: list, times_ms: list, steps: list, cfg: dict, a: Analysis) -> None:
    """Each turn in its own window, in the right direction, and not before its instruction."""
    turn, front, early = float(cfg["turn_yaw"]), float(cfg["front_yaw"]), float(cfg["early_margin_ms"])
    lead = int(cfg["lead_ms"])
    seen = [(o, t) for o, t in zip(obs, times_ms, strict=False) if o.faces == 1 and o.yaw is not None]
    base = [o.yaw for o, t in seen if t < lead] or [o.yaw for o, _t in seen[:2]]
    centre = _median(base) or 0.0
    wrong = early_move = False
    done = 0
    previous = None
    for index, (step, lo, hi) in enumerate(_step_windows(steps, times_ms)):
        window = [(o, t) for o, t in seen if lo - 150 <= t <= hi + 400]  # a little slack for the camera's own delay
        record = {"step": step, "asked_ms": lo, "until_ms": hi, "seen_ms": None, "ok": False}
        if step in {"left", "right"}:
            # A person turning to their own left moves their nose towards the right of the camera's picture.
            sign = 1 if step == "left" else -1
            hit = next((t for o, t in window if sign * (o.yaw - centre) >= turn), None)
            opposite = next((t for o, t in window if -sign * (o.yaw - centre) >= turn), None)
            if hit is not None:
                record.update(seen_ms=int(hit), ok=True)
            # Turned the other way first. Coming back from the step before takes a moment, so a turn the other way
            # right at the start of the window is allowed when the step before asked for exactly that side.
            settle = lo + 900 if previous == _other(step) else lo - 150
            opposite = next((t for o, t in window if t >= settle and -sign * (o.yaw - centre) >= turn), None)
            if opposite is not None and (hit is None or opposite < hit):
                wrong = True
                record["wrong_direction_ms"] = int(opposite)
            # Already turned before the instruction appeared (and the step before did not ask for the same side).
            before = [o for o, t in seen if lo - 1200 <= t < lo - early and sign * (o.yaw - centre) >= turn]
            if before and previous != step:
                early_move = True
                record["early"] = True
        elif step == "front":
            hit = next((t for o, t in window if abs(o.yaw - centre) <= front), None)
            if hit is not None:
                record.update(seen_ms=int(hit), ok=True)
            else:
                # Asked to look straight, but held a turn well into the window: a different sequence is playing.
                held = next((t for o, t in window if t >= lo + 900 and abs(o.yaw - centre) >= turn), None)
                if held is not None:
                    wrong = True
                    record["wrong_direction_ms"] = int(held)
        elif step == "blink":
            ears = [(o.ear, t) for o, t in window if o.ear is not None]
            if ears:
                top = max(e for e, _t in ears)
                low = next((t for e, t in ears if e < 0.6 * top), None)
                if low is not None:
                    record.update(seen_ms=int(low), ok=True)
        a.moves.append(record)
        if record["ok"]:
            done += 1
        elif a.failed_step is None:
            a.failed_step = index
        previous = step
    a.scores["pattern"] = done / max(1, len(steps))
    if wrong or early_move:
        a.flags.append("WRONG_ORDER_OR_TIMING")
        a.scores["order"] = 0.0
    else:
        a.scores["order"] = 1.0
    if done < len(steps) and not (wrong or early_move):
        a.flags.append("MOVE_NOT_DONE")
        missing = next(m["step"] for m in a.moves if not m["ok"])
        a.hints.append(f"{identity.INSTRUCTIONS[missing]} when the arrow shows.")


def _other(step: str) -> str:
    return {"left": "right", "right": "left"}.get(step, step)


def _check_flat(present: list, cfg: dict, a: Analysis) -> bool:
    """True when the face moved enough to tell, and it moved like a flat picture."""
    pts = [o.landmarks for o in present if o.landmarks]
    yaws = [o.yaw for o in present if o.yaw is not None]
    if len(pts) < 4 or not yaws:
        return False
    centre = _median(yaws)
    ref_index = min(range(len(present)), key=lambda i: abs((present[i].yaw or 0) - centre))
    ref = [present[ref_index].landmarks[i] for i in PLANE_POINTS]
    eye = math.dist(ref[2], ref[3]) or 1.0
    widths = [math.dist(p[0], p[16]) / max(1.0, math.dist(p[27], p[8])) for p in pts]
    width_change = (max(widths) - min(widths)) / max(widths)
    yaw_reach = max(abs(y - centre) for y in yaws)
    moved = width_change >= float(cfg["flat_min_width_change"]) or yaw_reach >= 0.5 * float(cfg["turn_yaw"])
    if not moved:
        return False  # too little movement to judge; the pattern check catches a face that never turns
    residuals = [r for r in (_homography_residual(ref, [p[i] for i in PLANE_POINTS]) for p in pts) if r is not None]
    if not residuals:
        return False
    worst = max(residuals) / eye
    limit = float(cfg["flat_max_residual"])
    a.scores["depth"] = max(0.0, min(1.0, worst / (2 * limit)))
    if worst < limit:
        a.flags.append("FLAT_SURFACE")
        return True
    return False


def _moire(gray) -> float:
    """Share of high-frequency energy in the strongest few spectral peaks. A screen's pixel grid seen through a camera
    makes a few sharp, regular peaks; skin and ordinary backgrounds spread their energy."""
    import numpy as np

    g = gray - gray.mean()
    window = np.outer(np.hanning(g.shape[0]), np.hanning(g.shape[1]))
    spec = np.abs(np.fft.fftshift(np.fft.fft2(g * window))) ** 2
    n = spec.shape[0]
    yy, xx = np.mgrid[:n, :n]
    r = np.hypot(yy - n / 2, xx - n / 2)
    band = spec[(r > n * 0.18) & (r < n * 0.48)]
    if band.size == 0 or band.sum() <= 0:
        return 0.0
    top = np.sort(band)[-8:].sum()
    return float(top / band.sum())


def _edge_lines(gray) -> tuple:
    """Positions (0..1) of the strongest straight vertical and horizontal edges in an area around the face, and how strong
    they are. A phone, tablet or paper edge is a long straight line; a background is rarely that straight next to a face."""
    import numpy as np

    gx = np.abs(np.diff(gray, axis=1))
    gy = np.abs(np.diff(gray, axis=0))
    strong_x = gx > max(25.0, np.percentile(gx, 95))
    strong_y = gy > max(25.0, np.percentile(gy, 95))
    cols = strong_x.mean(axis=0)
    rows = strong_y.mean(axis=1)
    # Only the outer band, outside the face itself (the face is the middle ~45% of the grown crop).
    n = gray.shape[0]
    mask = np.ones(len(cols), bool)
    mask[int(n * 0.28): int(n * 0.72)] = False
    c = np.where(mask, cols, 0)
    r = np.where(mask[: len(rows)], rows, 0)
    ci, ri = int(c.argmax()), int(r.argmax())
    return ci / len(cols), float(c[ci]), ri / len(rows), float(r[ri])


def _check_pixels(present: list, jpegs_present: list, cfg: dict, a: Analysis, flat: bool) -> None:
    import numpy as np

    faces, rings = [], []
    for o, jpeg in zip(present, jpegs_present, strict=False):
        face = _gray(jpeg, o.box)
        ring = _gray(jpeg, o.box, grow=2.2, size=160)
        if face is not None:
            faces.append(face)
        if ring is not None:
            rings.append(ring)
    if len(faces) < 3:
        return  # nothing to look at (not real pictures)
    # moire
    moire = _median([_moire(f) for f in faces]) or 0.0
    a.scores["moire"] = max(0.0, min(1.0, 1 - moire / (2 * float(cfg["moire_threshold"]))))
    # glare: saturated patches on the face, outside the eyes (the top and bottom thirds of the face box)
    glare_frames = 0
    for f in faces:
        band = np.vstack([f[: f.shape[0] // 3], f[2 * f.shape[0] // 3:]])
        if (band >= 250).mean() > float(cfg["glare_max_fraction"]):
            glare_frames += 1
    glare = glare_frames >= 0.6 * len(faces)
    a.scores["glare"] = 1 - glare_frames / len(faces)
    # a straight edge that keeps the same place relative to the face
    border = False
    if len(rings) >= 3:
        lines = [_edge_lines(r) for r in rings]
        strong_v = [(x, s) for x, s, _y, _t in lines if s >= 0.55]
        strong_h = [(y, t) for _x, _s, y, t in lines if t >= 0.55]
        need = float(cfg["screen_border_min_frames"]) * len(rings)
        drift = float(cfg["screen_border_max_drift"])
        for found in (strong_v, strong_h):
            if len(found) >= need:
                positions = [p for p, _s in found]
                if max(positions) - min(positions) <= drift:
                    border = True
        a.scores["border"] = 0.0 if border else 1.0
    # texture change inside the face from frame to frame (skin, small expressions); a print hardly changes
    changes = [float(np.abs(x - y).mean() / 255.0) for x, y in zip(faces, faces[1:], strict=False)]
    still = (_median(changes) or 0.0) < float(cfg["print_min_texture_change"])
    a.scores["texture"] = max(0.0, min(1.0, (_median(changes) or 0.0) / (2 * float(cfg["print_min_texture_change"]))))
    blinked = _blinked(present)
    if moire >= float(cfg["moire_threshold"]) or (border and glare):
        a.flags.append("SCREEN_DETECTED")
    elif (flat or border) and (still or not blinked):
        a.flags.append("PRINT_DETECTED")


def _blinked(present: list) -> bool:
    ears = [o.ear for o in present if o.ear is not None]
    return len(ears) >= 3 and min(ears) < 0.6 * max(ears)


def _check_still(present: list, jpegs: list, a: Analysis) -> None:
    """Many identical frames, or landmarks that never move at all, is a still image fed to the camera."""
    import hashlib

    from app.face import _moves

    unique = len({hashlib.sha256(j).hexdigest() for j in jpegs})
    if unique < 0.6 * len(jpegs) or (len(present) >= 4 and not _moves(present)):
        a.flags.append("PRINT_DETECTED")
        a.scores["still"] = 0.0


# ---------------------------------------------------------------- everything together

def analyse(cap, steps: list) -> Analysis:
    """Run every check on one capture. cap.times are seconds from the start of the recording."""
    cfg = identity.config()
    a = Analysis()
    times_ms = [t * 1000.0 for t in cap.times]
    present = _check_presence(cap.obs, a)
    jpegs_present = [j for o, j in zip(cap.obs, cap.jpegs, strict=False) if o.faces == 1]
    span = (times_ms[-1] - times_ms[0]) if times_ms else 0
    if span > float(cfg["max_total_ms"]) + 1500:
        a.flags.append("TIMEOUT")
    if present:
        _check_light(present, cfg, a)
        _check_same_face(present, a)
        _check_still(present, cap.jpegs, a)
        _check_pattern(cap.obs, times_ms, steps, cfg, a)
        flat = _check_flat(present, cfg, a)
        _check_pixels(present, jpegs_present, cfg, a, flat)
    # In the dark the picture is too noisy to judge texture and screens fairly: a dark capture is retried with more light,
    # not called a spoof, unless the order of moves was wrong (which light does not change).
    if "LOW_LIGHT" in a.flags:
        a.flags = [f for f in a.flags if f not in {"PRINT_DETECTED", "SCREEN_DETECTED", "FLAT_SURFACE"}]
    a.flags = list(dict.fromkeys(sorted(a.flags, key=lambda f: (f not in identity.SPOOF, f))))
    a.liveness_score = min(a.scores.values()) if a.scores else 0.0
    if a.spoof:
        a.liveness_score = min(a.liveness_score, 0.3)
    a.hints = list(dict.fromkeys(a.hints))
    return a


def thumbnails(cap, a: Analysis, steps: list, size: int) -> list:
    """Three small thumbnails (start, middle, end) of the step that failed, or of the whole capture. Only
    kept, encrypted, for a limited time for the analyst."""
    from PIL import Image

    times_ms = [t * 1000.0 for t in cap.times]
    indices = list(range(len(cap.jpegs)))
    if a.failed_step is not None and a.failed_step < len(steps):
        _step, lo, hi = _step_windows(steps, times_ms)[a.failed_step]
        inside = [i for i, t in enumerate(times_ms) if lo - 150 <= t <= hi + 400]
        indices = inside or indices
    picks = sorted({indices[0], indices[len(indices) // 2], indices[-1]}) if indices else []
    out = []
    for i in picks:
        try:
            image = Image.open(io.BytesIO(cap.jpegs[i])).convert("RGB")
        except Exception:  # noqa: S112  (not a picture, as from the test engine: nothing to keep)
            continue
        image.thumbnail((size, size))
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=70)
        out.append(buf.getvalue())
    return out
