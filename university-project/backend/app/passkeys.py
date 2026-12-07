"""Device biometrics through WebAuthn passkeys (the phone's own Face ID, fingerprint or passcode).

At registration the phone makes a key pair inside its secure hardware. The private key never leaves the phone; we keep
only the public key. Every later check is the phone signing a fresh random challenge from us, after the phone itself
has confirmed the person (Face ID, fingerprint, or the device passcode when the biometric fails). The bank never sees a
fingerprint or a face from this step: only "the phone that registered, unlocked by its owner, signed this".

This is also why the passcode fallback is safe for a SIM-swap case: a fraudster who moved the number to a new SIM does
not have the customer's phone, so cannot produce this signature.

What WebAuthn cannot do: tell us whether the phone used the face, the finger or the passcode. "user verified" means one of
them. The biometric type shown to the analyst is what the platform offers (iPhone: Face ID; Android: fingerprint), not a
measurement.

Passkeys are tied to the web address (the "relying party"). A demo reached through a temporary tunnel address gets a new
address each time, and passkeys made on the old address no longer work there: register again on the new address.
"""
import base64
import hashlib
import hmac
import json
import os
import threading
import time
from urllib.parse import urlparse

TTL_S = 180
_used: dict[str, float] = {}
_lock = threading.Lock()


class PasskeyError(ValueError):
    """The passkey answer was not accepted (wrong challenge, wrong site, bad signature, not verified by the owner)."""


def _key() -> bytes:
    from app.runtime import runtime

    return hashlib.sha256(b"passkey|" + runtime.settings.hmac_key.encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def platform_of(user_agent: str | None) -> tuple[str, str]:
    """(platform, biometric type) from the browser's description of itself."""
    ua = (user_agent or "").lower()
    if "iphone" in ua or "ipad" in ua:
        return "ios", "face_id"
    if "android" in ua:
        return "android", "fingerprint"
    return "other", "biometric"


def site(origin: str | None, host: str | None) -> tuple[str, str]:
    """(expected origin, relying-party id) for this request. The origin must be one the API already allows, or the same
    host the request came through (a proxy or tunnel serving both the site and the API)."""
    from app.runtime import runtime

    origin = (origin or "").rstrip("/")
    parsed = urlparse(origin)
    if not parsed.scheme or not parsed.hostname:
        raise PasskeyError("The request did not say which site it came from.")
    allowed = set(runtime.settings.allowed_origins or ())
    same_host = host and parsed.netloc.split(":")[0] == host.split(":")[0]
    local = parsed.hostname in {"localhost", "127.0.0.1"}
    if origin not in allowed and not same_host and not local:
        raise PasskeyError("Passkeys are not accepted from this site.")
    if parsed.scheme != "https" and not local:
        raise PasskeyError("Passkeys need a secure (https) address.")
    return origin, parsed.hostname


def _token(user_id: str, purpose: str, binding: str, challenge: bytes) -> str:
    body = json.dumps({"c": _b64(challenge), "u": user_id, "p": purpose, "b": binding, "t": int(time.time()), "n": os.urandom(6).hex()}, separators=(",", ":"))
    packed = base64.urlsafe_b64encode(body.encode()).decode()
    return packed + "." + hmac.new(_key(), packed.encode(), hashlib.sha256).hexdigest()


def _redeem(token: str, user_id: str, purpose: str, binding: str) -> bytes:
    try:
        packed, sig = (token or "").rsplit(".", 1)
        if not hmac.compare_digest(hmac.new(_key(), packed.encode(), hashlib.sha256).hexdigest(), sig):
            raise PasskeyError("The passkey challenge was altered.")
        body = json.loads(base64.urlsafe_b64decode(packed.encode()))
    except PasskeyError:
        raise
    except Exception as exc:
        raise PasskeyError("The passkey challenge is not valid.") from exc
    if body.get("u") != user_id or body.get("p") != purpose or body.get("b") != binding:
        raise PasskeyError("The passkey challenge belongs to something else.")
    if time.time() - int(body.get("t", 0)) > TTL_S:
        raise PasskeyError("The passkey request expired. Please try again.")
    with _lock:
        now = time.time()
        for stale in [n for n, at in _used.items() if now - at > TTL_S * 2]:
            _used.pop(stale, None)
        if body["n"] in _used:
            raise PasskeyError("That passkey request was already used.")
        _used[body["n"]] = now
    return _unb64(body["c"])


# ---------------------------------------------------------------- registration

def registration_options(user, rp_id: str) -> dict:
    """Ask the phone to make a passkey. Platform authenticator only (the phone itself, not a USB key), and the phone must
    verify its owner, which also proves a screen lock (passcode) is set."""
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (
        AuthenticatorAttachment,
        AuthenticatorSelectionCriteria,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    from app.db import session_scope
    from app.models import Passkey

    with session_scope() as session:
        existing = [row.credential_id for row in session.query(Passkey).filter(Passkey.user_id == user.id, Passkey.rp_id == rp_id)]
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name="PayShield.lk",
        user_id=user.id.encode(),
        user_name=user.username or user.id,
        user_display_name=user.full_name,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=_unb64(c)) for c in existing],
        timeout=60000,
    )
    return {"options": json.loads(options_to_json(options)), "token": _token(user.id, "register", rp_id, options.challenge)}


def finish_registration(user, token: str, credential: dict, origin: str, rp_id: str, user_agent: str | None) -> dict:
    from webauthn import verify_registration_response

    from app.db import session_scope
    from app.models import Passkey, User
    from app.util import nid, utcnow

    challenge = _redeem(token, user.id, "register", rp_id)
    try:
        verified = verify_registration_response(
            credential=credential, expected_challenge=challenge, expected_origin=origin, expected_rp_id=rp_id, require_user_verification=True,
        )
    except Exception as exc:
        raise PasskeyError("The phone's answer could not be verified.") from exc
    platform, biometric = platform_of(user_agent)
    with session_scope() as session:
        session.add(Passkey(
            id=nid("pk"), user_id=user.id, credential_id=_b64(verified.credential_id), public_key=_b64(verified.credential_public_key),
            sign_count=verified.sign_count, rp_id=rp_id, platform=platform, biometric_type=biometric, user_verified=True,
        ))
        row = session.get(User, user.id)
        row.biometric_type = biometric
        row.passcode_confirmed = True  # a platform authenticator only verifies a user when the phone has a screen lock
        row.enrolled_at = row.enrolled_at or utcnow()
    return {"platform": platform, "biometric_type": biometric}


# ---------------------------------------------------------------- a check

def has_passkey(user_id: str) -> bool:
    from app.db import session_scope
    from app.models import Passkey

    with session_scope() as session:
        return session.query(Passkey).filter(Passkey.user_id == user_id).first() is not None


def authentication_options(user_id: str, purpose: str, binding: str, rp_id: str) -> dict:
    """Ask the phone to sign a fresh challenge after checking its owner. purpose is "device" (step 1 of the payment check)
    or "passcode" (the fallback after the face check, where the phone may use its passcode)."""
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import (
        PublicKeyCredentialDescriptor,
        UserVerificationRequirement,
    )

    from app.db import session_scope
    from app.models import Passkey

    with session_scope() as session:
        creds = [row.credential_id for row in session.query(Passkey).filter(Passkey.user_id == user_id, Passkey.rp_id == rp_id)]
    if not creds:
        raise PasskeyError("No passkey on this phone for this site. Register this phone again from your profile.")
    options = generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=[PublicKeyCredentialDescriptor(id=_unb64(c)) for c in creds],
        user_verification=UserVerificationRequirement.REQUIRED,
        timeout=60000,
    )
    return {"options": json.loads(options_to_json(options)), "token": _token(user_id, purpose, binding + "|" + rp_id, options.challenge)}


def verify_authentication(user_id: str, purpose: str, binding: str, token: str, credential: dict, origin: str, rp_id: str) -> dict:
    from webauthn import verify_authentication_response

    from app.db import session_scope
    from app.models import Passkey
    from app.util import utcnow

    challenge = _redeem(token, user_id, purpose, binding + "|" + rp_id)
    raw_id = (credential or {}).get("rawId") or (credential or {}).get("id") or ""
    with session_scope() as session:
        row = session.query(Passkey).filter(Passkey.user_id == user_id, Passkey.credential_id == raw_id.rstrip("=")).one_or_none()
        if row is None:
            raise PasskeyError("That passkey does not belong to this account.")
        try:
            verified = verify_authentication_response(
                credential=credential, expected_challenge=challenge, expected_origin=origin, expected_rp_id=rp_id,
                credential_public_key=_unb64(row.public_key), credential_current_sign_count=row.sign_count, require_user_verification=True,
            )
        except Exception as exc:
            raise PasskeyError("The phone's answer could not be verified.") from exc
        row.sign_count = verified.new_sign_count
        row.last_used_at = utcnow()
        return {"ok": True, "platform": row.platform, "biometric_type": row.biometric_type}
