"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Note, PageHeader } from "@/components/ui";
import { useShell } from "@/components/Shell";
import { ActionButton } from "@/components/ActionButton";
import { api } from "@/lib/api";

type Customer = { id: string; full_name: string; email: string; phone: string; bank: string; district: string };
type Scenario = { id: string; title: string; detail: string };
type Assist = {
  full_name: string;
  email: string;
  nic: string;
  phone: string;
  account_number: string;
  bank: string;
  registered: boolean;
  removable?: boolean;
  username: string | null;
  answers: Record<string, string>;
  authenticator?: { secret: string; otpauth_uri: string; qr_png_base64: string; confirmed: boolean; how: string } | null;
  note: string;
};

const LABELS: Record<string, string> = {
  colour: "Favourite colour",
  food: "Favourite food",
  father: "Father's first name",
  dob: "Date of birth",
  mother: "Mother's maiden name",
  school: "First school",
  city: "Town of birth",
  pet: "First pet",
};

export default function DemoPage() {
  const { refresh, clearEvents } = useShell();
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [customerId, setCustomerId] = useState("cus_nimal");
  const [scenario, setScenario] = useState("sim_swap_transfer");
  const [assist, setAssist] = useState<Assist | null>(null);
  const [assistProblem, setAssistProblem] = useState("");
  const [message, setMessage] = useState("");
  const [caseId, setCaseId] = useState("");
  const [error, setError] = useState("");

  const loadCustomers = () => api<{ customers: Customer[]; scenarios: Scenario[] }>("/api/demo/customers").then((body) => {
    setCustomers(body.customers);
    setScenarios(body.scenarios);
    return body.customers;
  });
  useEffect(() => {
    loadCustomers().catch((err) => setError(err.message));
  }, []);

  useEffect(() => {
    if (!customerId) return;
    let stop = false;
    const load = () => api<Assist>(`/api/demo/assist?customer_id=${customerId}`).then((body) => { if (!stop) { setAssist(body); setAssistProblem(""); } }).catch((err) => { if (!stop) { setAssist(null); setAssistProblem(err instanceof Error ? err.message : "request failed"); } });
    load();
    const timer = setInterval(load, 1000);
    return () => { stop = true; clearInterval(timer); };
  }, [customerId]);

  async function trigger(): Promise<string> {
    setError("");
    const who = customers.find((item) => item.id === customerId)?.full_name || "the customer";
    try {
      const body = await api<{ case_id: string }>("/api/demo/trigger", { method: "POST", body: JSON.stringify({ customer_id: customerId, scenario }) });
      setCaseId(body.case_id);
      setMessage(`Case ${body.case_id} started.`);
      refresh();
      return `Demo triggered for ${who}. Case ${body.case_id} is running.`;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Trigger failed");
      throw err;
    }
  }

  async function reset(): Promise<string> {
    setError("");
    try {
      const result = await api<{ cases_removed: number; refunded_lkr: number }>("/api/demo/reset", { method: "POST" });
      clearEvents(); // the live activity page forgets the cases that no longer exist
      setCaseId("");
      const refunded = result?.refunded_lkr ? ` ${result.refunded_lkr.toLocaleString()} LKR from released demo payments was put back.` : "";
      setMessage("Demo cases removed. Seeded history is still here." + refunded);
      refresh();
      return `Demo state reset. ${result?.cases_removed ?? 0} demo case${result?.cases_removed === 1 ? "" : "s"} removed.${refunded}`;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Reset failed");
      throw err;
    }
  }

  async function nudge(action: "realert" | "escalate"): Promise<string> {
    if (!caseId) throw new Error("Trigger a case first.");
    try {
      await api("/api/demo/nudge", { method: "POST", body: JSON.stringify({ case_id: caseId, action }) });
      const text = action === "realert" ? "Reminder sent to the customer." : "Escalated to the desk. The transfer stays held.";
      setMessage(text);
      refresh();
      return text;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Nudge failed");
      throw err;
    }
  }

  return (
    <>
      <PageHeader crumb="Demo / Controls" title="Demo controls" subtitle="Raise a SIM swap and a payment, then watch the desk." chip="PILOT" />
      <Note>This writes a SIM event and a payment into the mock feeds, then starts the same graph a live feed would start. Reset removes only rows tagged as demo.</Note>
      {error && <Note tone="warn">{error}</Note>}
      {message && <Note>{message} {caseId && <Link href={`/live?case=${encodeURIComponent(caseId)}`}>Watch it live</Link>}</Note>}
      <div className="split">
        <div className="card">
          <h2>Scenario</h2>
          <label className="field">
            <span>Customer</span>
            <select value={customerId} onChange={(event) => setCustomerId(event.target.value)}>
              {customers.map((customer) => (
                <option key={customer.id} value={customer.id}>{customer.full_name} · {customer.bank} · {customer.district}</option>
              ))}
            </select>
          </label>
          <div style={{ marginTop: 10 }}>
            {scenarios.map((item) => (
              <label key={item.id} className={`choice ${scenario === item.id ? "on" : ""}`}>
                <input type="radio" name="scenario" checked={scenario === item.id} onChange={() => setScenario(item.id)} />
                <span><strong>{item.title}</strong><br /><span className="quiet">{item.detail}</span></span>
              </label>
            ))}
          </div>
          <div className="row-actions">
            <ActionButton className="btn primary" onAction={trigger} busyLabel="Starting the case…" failure="The case could not be started.">Trigger case</ActionButton>
            <ActionButton className="btn" onAction={reset} busyLabel="Resetting…" confirm="Click again to remove the demo cases" failure="The reset did not finish.">Reset demo state</ActionButton>
          </div>
          <div className="row-actions">
            <ActionButton className="btn" disabled={!caseId} onAction={() => nudge("realert")} busyLabel="Sending the reminder…">Run the 3-minute re-alert now</ActionButton>
            <ActionButton className="btn" disabled={!caseId} onAction={() => nudge("escalate")} busyLabel="Escalating…">Run the 10-minute escalation now</ActionButton>
          </div>
          <p className="fine">The timers still run on their own at 3 and 10 minutes. These buttons call the same handlers so a room does not have to wait.</p>
          <p className="fine">Emergency drills (models down, SMS and email failing, a fraud spike, an agent crash, a silent customer, the manual block switch) now run on the <Link href="/simulate">Simulate</Link> page, where each one drives the real agents.</p>
        </div>
        <div className="card">
          <h2>Customer registration details</h2>
          {assist ? (
            <div>
              <p className="fine" style={{ marginTop: 0 }}>Type these into the registration form at /c/register. Each one must match the bank record.</p>
              <table className="data" style={{ cursor: "default" }}>
                <tbody>
                  <tr><td>Name</td><td><strong>{assist.full_name}</strong></td></tr>
                  <tr><td>Email</td><td>{assist.email}</td></tr>
                  <tr><td>NIC</td><td>{assist.nic}</td></tr>
                  <tr><td>Mobile</td><td>{assist.phone}</td></tr>
                  <tr><td>Account number</td><td>{assist.account_number}</td></tr>
                  <tr><td>Bank</td><td>{assist.bank}</td></tr>
                  <tr><td>Status</td><td>{assist.registered ? `Registered. Username: ${assist.username}` : "Not registered yet"}</td></tr>
                </tbody>
              </table>
              <p className="fine" style={{ marginBottom: 4 }}>Security answers (each round asks three of these eight, in a random order):</p>
              <table className="data" style={{ cursor: "default" }}>
                <tbody>
                  {Object.entries(assist.answers).map(([code, answer]) => (
                    <tr key={code}><td>{LABELS[code] || code}</td><td>{answer}</td></tr>
                  ))}
                </tbody>
              </table>
              <p className="fine">{assist.note}</p>
              {assist.authenticator && (
                <div style={{ display: "flex", gap: 16, alignItems: "center", margin: "12px 0" }}>
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={`data:image/png;base64,${assist.authenticator.qr_png_base64}`} alt="Authenticator QR code for this customer" width={132} height={132} />
                  <div>
                    <strong>Authenticator (preset)</strong>
                    <p className="fine" style={{ margin: "4px 0" }}>{assist.authenticator.how}</p>
                    <p className="fine" style={{ margin: 0 }}>Key: <code>{assist.authenticator.secret}</code> · {assist.authenticator.confirmed ? "confirmed" : "confirmed at the customer's first code"}</p>
                  </div>
                </div>
              )}
              {assist.removable && (
                <ActionButton
                  className="btn danger"
                  busyLabel="Removing the customer…"
                  confirm="Click again to delete this customer for good"
                  failure="The customer could not be removed."
                  onAction={async () => {
                    const name = assist.full_name;
                    await api(`/api/demo/customers/${encodeURIComponent(customerId)}/remove`, { method: "POST" });
                    const left = await loadCustomers();
                    setAssist(null);
                    setCaseId("");
                    setCustomerId(left[0]?.id || "");
                    setMessage(`${name} was removed, with their cases, payments, messages and registration.`);
                    refresh();
                    return `${name} was removed from the database.`;
                  }}
                >
                  Remove this customer
                </ActionButton>
              )}
              {assist.registered && (
                <ActionButton
                  className="btn"
                  busyLabel="Resetting the customer…"
                  confirm="Click again to remove the registration"
                  onAction={async () => {
                    await api("/api/demo/unregister", { method: "POST", body: JSON.stringify({ customer_id: customerId }) });
                    setMessage("Back to first-time state. The customer can register again.");
                    setAssist({ ...assist, registered: false, username: null });
                    return "Back to the first-time state. The customer can register again.";
                  }}
                >
                  Return to first-time state
                </ActionButton>
              )}
            </div>
          ) : <p className="quiet">{assistProblem ? `Could not load this customer's details: ${assistProblem}. If it says Internal Server Error, look at the backend log (docker compose logs backend).` : "Loading the customer's details, or demo assist is off (DEMO_ASSIST=true turns it on)."}</p>}
          <p className="fine">Customer site: open /c on this host, or on a phone that can reach this machine.</p>
        </div>
      </div>
    </>
  );
}
