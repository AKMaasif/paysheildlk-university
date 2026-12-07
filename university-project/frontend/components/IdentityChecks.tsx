"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { colombo } from "@/lib/format";

type Move = { step: string; asked_ms: number; until_ms: number; seen_ms: number | null; ok: boolean; early?: boolean; wrong_direction_ms?: number };
type Attempt = {
  id: string;
  attempt: number;
  kind: string;
  time: string;
  platform: string | null;
  biometric_type: string | null;
  pattern: string | null;
  steps: string[];
  moves: Move[];
  liveness_score: number | null;
  match_score: number | null;
  brightness: number | null;
  scores: Record<string, number>;
  flags: string[];
  result: string;
  reason: string;
  thumbnails: string[];
  thumbnails_until: string | null;
};
type Body = { summary: { payment_id: string | null; customer_id: string; amount_lkr: number; outcome: string | null; flag: string | null; biometric_type: string | null }; attempts: Attempt[] };

const SPOOF = new Set(["FLAT_SURFACE", "SCREEN_DETECTED", "PRINT_DETECTED", "WRONG_ORDER_OR_TIMING", "FACE_SWITCH", "FACE_MISMATCH"]);
const num = (v: number | null, digits = 2) => (v === null || v === undefined ? "—" : v.toFixed(digits));
const secs = (ms: number | null | undefined) => (ms === null || ms === undefined ? "—" : `${(ms / 1000).toFixed(1)} s`);

/** The analyst's record of the identity check before release: every attempt with its scores, codes, moves and, for a
 * failed face step, three small thumbnails kept for a limited time. */
export function IdentityChecks({ caseId, refreshKey }: { caseId: string; refreshKey?: number }) {
  const [data, setData] = useState<Body | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    api<Body>(`/api/cases/${caseId}/identity`)
      .then((b) => { setData(b); setError(""); })
      .catch((err) => setError(err.message));
  }, [caseId, refreshKey]);

  if (error) return <p className="fine">Identity check: {error}</p>;
  if (!data || data.attempts.length === 0) return null;
  const s = data.summary;
  return (
    <div className="card" style={{ marginTop: 16 }}>
      <h2>Identity check before release</h2>
      <p>
        <strong>Outcome: </strong>{s.outcome || "in progress"}
        {s.flag && <span className="chip" style={{ marginLeft: 8, background: "#b91c1c", color: "#fff" }}>{s.flag.replace("_", " ")}</span>}
        <span className="fine"> · payment {s.payment_id || "—"} · customer {s.customer_id} · device {s.biometric_type || "no passkey"}</span>
      </p>
      <div style={{ overflowX: "auto" }}>
        <table className="table">
          <thead>
            <tr><th>#</th><th>Time</th><th>Step</th><th>Pattern</th><th>Liveness</th><th>Match</th><th>Light</th><th>Codes</th><th>Result</th></tr>
          </thead>
          <tbody>
            {data.attempts.map((a) => (
              <tr key={a.id}>
                <td>{a.attempt}</td>
                <td>{colombo(a.time)}</td>
                <td>{a.kind}{a.platform ? ` (${a.platform}${a.biometric_type ? `, ${a.biometric_type}` : ""})` : ""}</td>
                <td>{a.pattern ? `${a.pattern}: ${a.steps.join(" → ")}` : "—"}</td>
                <td>{num(a.liveness_score)}</td>
                <td>{num(a.match_score)}</td>
                <td>{a.brightness === null ? "—" : Math.round(a.brightness)}</td>
                <td>
                  {a.flags.length === 0 ? "—" : a.flags.map((f) => (
                    <span key={f} className="chip" style={{ marginRight: 4, background: SPOOF.has(f) ? "#fee2e2" : "#fef3c7" }}>{f}</span>
                  ))}
                </td>
                <td>{a.result}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data.attempts.filter((a) => a.kind === "face" || a.reason).map((a) => (
        <details key={a.id + "-d"} style={{ marginTop: 8 }}>
          <summary>Attempt {a.attempt} ({a.kind}): {a.reason}</summary>
          {a.moves.length > 0 && (
            <ul className="fine">
              {a.moves.map((m, i) => (
                <li key={i}>
                  {m.step.toUpperCase()}: asked {secs(m.asked_ms)} to {secs(m.until_ms)}, {m.ok ? `seen at ${secs(m.seen_ms)}` : "not seen"}
                  {m.early ? ", started before the instruction" : ""}
                  {m.wrong_direction_ms !== undefined ? `, wrong direction at ${secs(m.wrong_direction_ms)}` : ""}
                </li>
              ))}
            </ul>
          )}
          {Object.keys(a.scores || {}).length > 0 && (
            <p className="fine">Check scores (1 = looks live): {Object.entries(a.scores).map(([k, v]) => `${k} ${num(v)}`).join(" · ")}</p>
          )}
          {a.thumbnails.length > 0 && (
            <div style={{ display: "flex", gap: 8 }}>
              {a.thumbnails.map((t, i) => (
                // eslint-disable-next-line @next/next/no-img-element
                <img key={i} src={t} alt={["Start", "Middle", "End"][i] + " of the failed step"} width={120} style={{ borderRadius: 6 }} />
              ))}
              <span className="fine">Kept until {a.thumbnails_until ? colombo(a.thumbnails_until) : "—"}, then deleted.</span>
            </div>
          )}
        </details>
      ))}
    </div>
  );
}
