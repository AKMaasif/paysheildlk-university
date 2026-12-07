"use client";

import { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";

type Kind = "success" | "error" | "info";
type Item = { id: number; kind: Kind; text: string };
type Api = { success: (text: string) => void; error: (text: string) => void; info: (text: string) => void };

const Ctx = createContext<Api>({ success: () => undefined, error: () => undefined, info: () => undefined });

/** Small messages that slide in, say what happened, and fade away. Mounted once, in the root layout. */
export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<Item[]>([]);
  const next = useRef(1);

  const push = useCallback((kind: Kind, text: string) => {
    const id = next.current++;
    setItems((current) => [...current.slice(-3), { id, kind, text }]);
    window.setTimeout(() => setItems((current) => current.filter((item) => item.id !== id)), kind === "error" ? 8000 : 4800);
  }, []);

  const api = useMemo<Api>(() => ({ success: (t) => push("success", t), error: (t) => push("error", t), info: (t) => push("info", t) }), [push]);

  return (
    <Ctx.Provider value={api}>
      {children}
      <div className="toaster" role="status" aria-live="polite">
        {items.map((item) => (
          <div key={item.id} className={`toast ${item.kind}`}>
            <span className="toast-mark" aria-hidden="true">{item.kind === "success" ? "✓" : item.kind === "error" ? "!" : "i"}</span>
            <span className="toast-text">{item.text}</span>
            <button type="button" className="toast-x" aria-label="Dismiss" onClick={() => setItems((current) => current.filter((x) => x.id !== item.id))}>×</button>
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}

export const useToast = () => useContext(Ctx);
