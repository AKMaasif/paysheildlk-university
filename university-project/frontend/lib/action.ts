// Shared logic for buttons that submit or trigger something: the spinner stays long enough to be seen, and an
// error is turned into text a person can read.

export const MIN_MS = 650;

/** Runs the work, and makes the whole call take at least minMs, so a very quick action still shows its spinner. */
export async function withMinimum<T>(work: () => Promise<T>, minMs: number = MIN_MS): Promise<T> {
  const started = Date.now();
  let result: T | undefined;
  let failure: unknown;
  let failed = false;
  try {
    result = await work();
  } catch (error) {
    failed = true;
    failure = error;
  }
  const wait = minMs - (Date.now() - started);
  if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
  if (failed) throw failure;
  return result as T;
}

export function errorText(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message) return error.message;
  if (typeof error === "string" && error) return error;
  return fallback;
}

/** What to tell a customer after they answered, scanned or submitted, from the case status the server sent back. */
export function customerOutcome(status: string | undefined, after: "answer-yes" | "answer-no" | "face" | "questions"): { kind: "success" | "info" | "error"; text: string } {
  switch (status) {
    case "closed_released":
      return { kind: "success", text: "Verified. Your payment was released." };
    case "closed_blocked":
      return { kind: "success", text: after === "answer-no" ? "Thank you. The payment was blocked and your account is being protected." : "The payment was blocked to keep your money safe." };
    case "waiting_liveness":
      return after === "answer-yes"
        ? { kind: "info", text: "Thank you. Now confirm it is you with a quick face scan." }
        : { kind: "info", text: "We could not confirm it yet. Please scan your face again." };
    case "waiting_verification":
      return { kind: "info", text: after === "face" ? "Face confirmed. Now answer the security questions." : "Not quite. Please try the next set of questions." };
    case "escalated":
      return { kind: "info", text: "A bank officer will look at this. Your money stays held until then." };
    default:
      return { kind: "success", text: after === "answer-no" ? "Thank you. We are blocking the payment." : "Received. We are checking now." };
  }
}
