// The phone's own Face ID, fingerprint or passcode, through WebAuthn passkeys. The server sends options as JSON
// (binary fields in base64url); this turns them into what the browser needs and the phone's answer back into JSON.
import { api } from "@/lib/api";

const toBytes = (text: string) => {
  const b64 = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((text.length + 3) % 4);
  return Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
};
const toText = (buf: ArrayBuffer | null) =>
  buf ? btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "") : null;

type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

export function passkeysSupported(): boolean {
  return typeof window !== "undefined" && !!window.PublicKeyCredential && !!navigator.credentials;
}

/** Whether this phone has a built-in authenticator (Face ID, fingerprint) that can verify its owner. */
export async function platformAuthenticator(): Promise<boolean> {
  if (!passkeysSupported()) return false;
  try {
    return await PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable();
  } catch {
    return false;
  }
}

/** What the customer's phone offers, in words. */
export function biometricName(): string {
  const ua = typeof navigator === "undefined" ? "" : navigator.userAgent;
  if (/iPhone|iPad/.test(ua)) return "Face ID";
  if (/Android/.test(ua)) return "your fingerprint";
  return "your device's sign-in";
}

export async function createPasskey(): Promise<Json> {
  const { options, token } = await api<{ options: Json; token: string }>("/api/customer/passkeys/options", { portal: "customer", method: "POST" });
  const publicKey: Json = {
    ...options,
    challenge: toBytes(options.challenge),
    user: { ...options.user, id: toBytes(options.user.id) },
    excludeCredentials: (options.excludeCredentials || []).map((c: Json) => ({ ...c, id: toBytes(c.id) })),
  };
  const cred = (await navigator.credentials.create({ publicKey: publicKey as PublicKeyCredentialCreationOptions })) as PublicKeyCredential | null;
  if (!cred) throw new Error("The phone did not create a passkey.");
  const res = cred.response as AuthenticatorAttestationResponse;
  const credential = {
    id: cred.id,
    rawId: toText(cred.rawId),
    type: cred.type,
    authenticatorAttachment: (cred as Json).authenticatorAttachment || "platform",
    clientExtensionResults: cred.getClientExtensionResults(),
    response: { clientDataJSON: toText(res.clientDataJSON), attestationObject: toText(res.attestationObject), transports: res.getTransports?.() || [] },
  };
  return api("/api/customer/passkeys", { portal: "customer", method: "POST", body: JSON.stringify({ token, credential }) });
}

/** Step 1 of a payment check ("device") or the passcode fallback ("passcode"). Sends the phone's answer, or a cancel. */
export async function answerWithPhone<T>(caseId: string): Promise<T> {
  const { options, token } = await api<{ options: Json; token: string }>(`/api/customer/cases/${caseId}/passkey/options`, { portal: "customer", method: "POST" });
  const publicKey: Json = {
    ...options,
    challenge: toBytes(options.challenge),
    allowCredentials: (options.allowCredentials || []).map((c: Json) => ({ ...c, id: toBytes(c.id) })),
  };
  let credential: Json | null = null;
  try {
    const cred = (await navigator.credentials.get({ publicKey: publicKey as PublicKeyCredentialRequestOptions })) as PublicKeyCredential | null;
    if (cred) {
      const res = cred.response as AuthenticatorAssertionResponse;
      credential = {
        id: cred.id,
        rawId: toText(cred.rawId),
        type: cred.type,
        authenticatorAttachment: (cred as Json).authenticatorAttachment || "platform",
        clientExtensionResults: cred.getClientExtensionResults(),
        response: {
          clientDataJSON: toText(res.clientDataJSON),
          authenticatorData: toText(res.authenticatorData),
          signature: toText(res.signature),
          userHandle: toText(res.userHandle),
        },
      };
    }
  } catch {
    credential = null; // the phone could not verify its owner, or its prompt was closed: counts as one failed try
  }
  return api<T>(`/api/customer/cases/${caseId}/passkey`, {
    portal: "customer",
    method: "POST",
    body: JSON.stringify(credential ? { token, credential } : { token, error: "the phone did not confirm its owner" }),
  });
}

/** The customer chose not to continue (the "Cancel" button): the payment is held for a person to review. */
export async function cancelPhoneStep<T>(caseId: string): Promise<T> {
  return api<T>(`/api/customer/cases/${caseId}/passkey`, { portal: "customer", method: "POST", body: JSON.stringify({ cancelled: true }) });
}
