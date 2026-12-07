"use client";

import { useEffect, useRef, useState } from "react";
import { errorText, withMinimum } from "@/lib/action";
import { useToast } from "@/components/Toaster";

/** A button for something that submits or triggers. While it works it shows a spinner and cannot be pressed again, and
 * when it finishes a message says what happened. With `confirm`, the first press asks "are you sure?" and the second,
 * within a few seconds, does it. onAction may return the success message. */
export function ActionButton({
  onAction,
  children,
  busyLabel = "Working…",
  success = "Done.",
  failure = "That did not work.",
  confirm,
  className = "btn",
  disabled,
  minMs,
  type = "button",
  title,
  style,
}: {
  onAction: () => Promise<string | void>;
  children: React.ReactNode;
  busyLabel?: string;
  success?: string;
  failure?: string;
  confirm?: string;
  className?: string;
  disabled?: boolean;
  minMs?: number;
  type?: "button" | "submit";
  title?: string;
  style?: React.CSSProperties;
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const alive = useRef(true);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => { alive.current = false; window.clearTimeout(timer.current); }, []);

  async function press(event: React.MouseEvent) {
    if (type === "button") event.preventDefault();
    if (busy) return;
    if (confirm && !asking) {
      setAsking(true);
      timer.current = window.setTimeout(() => alive.current && setAsking(false), 4000);
      return;
    }
    window.clearTimeout(timer.current);
    setAsking(false);
    setBusy(true);
    try {
      const message = await withMinimum(onAction, minMs);
      toast.success(typeof message === "string" && message ? message : success);
    } catch (error) {
      toast.error(errorText(error, failure));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  return (
    <button type={type} className={`${className}${busy ? " is-busy" : ""}${asking ? " is-asking" : ""}`} disabled={disabled || busy} aria-busy={busy} title={title} style={style} onClick={press}>
      {busy ? (<><span className="spin" aria-hidden="true" />{busyLabel}</>) : asking ? confirm : children}
    </button>
  );
}
