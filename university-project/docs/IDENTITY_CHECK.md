# Live identity check before a payment is released

When a payment is held and the customer answers **"Yes, this was me"**, the app checks that it is really the customer, on their own phone, before the money moves. When they answer **"No, this wasn't me"**, the payment is blocked at once.

All thresholds, time limits, patterns and the fallback limit are in one file: `backend/app/identity_config.json`.

## The flow

| Step | What happens | Where in the code |
|---|---|---|
| "No, this wasn't me" | The payment is blocked at once, the account is locked (further payments frozen), a SIM freeze request is recorded, the customer is told, and the analyst's record says *customer denied* (`BLOCKED`) | `app/agents/nodes/response.py` |
| Step 1: device biometric | The phone registered as a **passkey** signs a fresh challenge after Face ID (iPhone) or the fingerprint (Android) confirms its owner. Skipped when the customer has not set up a passkey yet; the face check then decides alone | `app/passkeys.py`, `app/routes/identity.py` |
| Step 2: live face check | A **random pattern** of head moves (P1 to P4), never the same as the last one, one instruction at a time with an arrow. Each step is at most 4 s and the whole check at most 15 s | `app/identity.py`, `app/antispoof.py`, `app/face.py` |
| Both pass | The payment goes on to the usual last re-check and is released (`RELEASED`) | `app/agents/nodes/identity_flow.py` |
| First spoof signal | A friendly message and one more try with a new pattern | same |
| Second spoof signal | **Stop.** Held for an analyst and marked **HIGH RISK**. No passcode is offered | same |
| Genuine problem (dark, a move not finished, an unsure match) | Up to three tries in all, each with a new pattern. In the dark the screen flashes white and the app asks the camera for more exposure | same, and `frontend/components/FaceCapture.tsx` |
| Still not passed, no spoof signal | The phone's **passcode** (through the same passkey: the phone may offer Face ID or the fingerprint first) | same |
| Passcode right, amount ≤ LKR 50,000 | Released, logged `released_via_passcode_fallback` (`RELEASED_VIA_FALLBACK`) | same |
| Passcode right, amount over the limit | A short hold until an analyst approves; the customer is told why (`HELD_FOR_ANALYST`) | same |
| Passcode wrong 3 times, or cancelled | Held for an analyst | same |

There is **no SMS one-time code** anywhere. Every end of the flow is a release or a hold with a person and a plain reason; the customer never just sees "Verification failed".

**Why the passcode fallback is safe here.** A passkey lives in the phone's secure hardware. A fraudster who has moved the customer's number to a new SIM does not have the customer's phone, so cannot produce the signature, whatever they know.

## Registration

1. Details, password and a live face scan with the fixed pattern **FRONT, LEFT, RIGHT**, with the same spoof checks as at payment time.
2. Only **encrypted face embeddings** are stored (128 numbers per frame, which cannot be turned back into a photo). No photo is stored. Older records that still hold images stay readable.
3. After the first sign-in the home screen asks to **set up Face ID / fingerprint**. This makes the passkey (platform authenticator, user verification required). A phone can only verify its owner when a screen lock is set, so a successful passkey also confirms that a device passcode exists.
4. Saved: `biometric_type` (`face_id` on iPhone, `fingerprint` on Android), `face_enrolled`, `enrolled_at`, `passcode_confirmed`.

What WebAuthn cannot tell us: whether the phone used the face, the finger or the passcode. "User verified" means one of them. The biometric type is what the platform offers, not a measurement.

## The spoof checks and their codes

Each check gives a score from 0 to 1 (1 = looks live) and, when it fails, a reason code. `liveness_score` is the lowest of them; `match_score` is the face match (0 to 1). Customers see friendly words; analysts see the codes.

| Code | Class | How it is detected |
|---|---|---|
| `FLAT_SURFACE` | spoof | A photo or a screen is a flat plane: every view of it is one projective transform of every other. A real head is not. A homography is fitted to nine landmarks between a frontal and each turned frame; a small error means flat. Measured: a photo tilted up to 35° leaves 0.04 to 0.06 of the eye distance, a 3D head model turned 20° leaves 0.27 or more (threshold 0.12) |
| `SCREEN_DETECTED` | spoof | Moire (sharp peaks in the image spectrum from a screen's pixel grid), or a straight bezel edge that moves with the face together with glare |
| `PRINT_DETECTED` | spoof | Flat (or a moving edge) and no blink or texture change; or many identical frames / landmarks that never move (a still image) |
| `WRONG_ORDER_OR_TIMING` | spoof | A turn the wrong way, a turn before its arrow appeared, or a turn held while "look straight" is asked: what a replayed recording does |
| `FACE_SWITCH` | spoof | More than one face, or the face changing person part way through |
| `FACE_MISMATCH` | spoof | Match score under 0.30 against the enrolled face |
| `LOW_LIGHT` | genuine | Face brightness under `low_light_brightness` |
| `MOVE_NOT_DONE` | genuine | A move never happened in its window |
| `FACE_UNCERTAIN` | genuine | Match score 0.30 to 0.80 |
| `POOR_QUALITY`, `NO_FACE`, `TIMEOUT` | genuine | Blurry or partial pictures, no face, too slow |

Not implemented: screen refresh flicker (about two frames a second is too slow to see it). Not reliably caught: a 3D mask, a live deepfake, or a good replay that happens to match the new random pattern.

## What the analyst sees

The case page in the console has an **Identity check before release** section. For every attempt it shows: payment and customer, time, platform and biometric type, the pattern asked, each move with when it was asked and when it was seen, liveness and match scores, brightness, reason codes (including `LOW_LIGHT`), and the outcome (`RELEASED`, `RELEASED_VIA_FALLBACK`, `HELD_FOR_ANALYST`, `BLOCKED`) with a one-line plain reason. For a failed face step, three small thumbnails (start, middle, end of that step) are kept **encrypted** and deleted after `thumbnail_days` (7). API: `GET /api/cases/{id}/identity` (operators only).

## Trials and the report

```bash
docker compose run --rm -v ./backend/evaluation:/app/evaluation -v ./reports:/reports backend python -m evaluation.liveness_trials
```

This runs the eight cases through the real payment flow and writes `reports/liveness_results.pdf` (and `.json`). Cases 3 to 5 (printed photo, phone screen, laptop screen) use the real face engine on real image frames; cases 1, 2, 6 and 8 use the stand-in engine because a live head and a second person cannot be synthesised from one photo; the phone's passkey answers are simulated. The report says so on its first page.

**The physical trials still need a person, a phone, a printed photo and a laptop.** Run the eight cases in the app, note each case id in a copy of `reports/physical_trials.example.json`, then:

```bash
docker compose exec backend python -m evaluation.liveness_trials --physical /reports/physical_trials.json
```

This builds `reports/liveness_results_physical.pdf` from what the app recorded (the backend container needs `./reports` mounted at `/reports`, or copy the file in).

## Demo caveats

- Passkeys belong to a web address. A temporary tunnel address changes daily, and passkeys made on yesterday's address do not work on today's: set up the phone again from the home screen. Passkeys need `https` (or `localhost`).
- The address must be in `ALLOWED_ORIGINS`, or be the same host the API is reached through.
- The thresholds are demo starting points, not measured on real customers. Tune them in `identity_config.json`.

## Tests

`backend/tests/test_identity_check.py`: patterns and limits, each spoof code on synthetic scans (all four patterns), the whole payment flow (device, face, spoof retry, high-risk hold, low light, passcode under and over the limit, wrong and cancelled passcode, no passkey, "this wasn't me"), thumbnail expiry, and real WebAuthn verification with a software passkey (`tests/softkey.py`): registration, a key that does not verify its user, another site, another phone, and a replayed answer.
