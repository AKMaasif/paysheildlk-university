import test, { before, after } from "node:test";
import assert from "node:assert/strict";
import { API, WEB, call, launch, operatorToken, reset, trigger, watch } from "../helpers.mjs";

const USERS = {
  fraud_analyst: ["analyst@payshield.lk", "pilot-analyst"],
  telecom_operator: ["telco@payshield.lk", "pilot-telco"],
  bank_supervisor: ["supervisor@payshield.lk", "pilot-supervisor"],
  auditor: ["auditor@payshield.lk", "pilot-auditor"],
  super_admin: ["admin@payshield.lk", "pilot-admin"],
};
const PAGES = ["overview", "cases", "holds", "live", "map", "analytics", "agents", "reports", "calibration", "simulate", "demo", "sim-events", "security", "settings", "enrol", "admin"];

let browser, token;
before(async () => {
  browser = await launch();
  token = await operatorToken();
  await reset(token);
});
after(async () => browser.close());

async function signIn(page, email, password) {
  await page.goto(`${WEB}/signin`);
  await page.getByLabel("Username").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.locator("button[type=submit]").click();
}

async function session(role, viewport = { width: 1440, height: 900 }) {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  const problems = watch(page);
  await signIn(page, ...USERS[role]);
  await page.waitForURL("**/overview", { timeout: 30000 });
  return { context, page, problems };
}

test("a wrong operator password is refused and a right one opens the console", async () => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await signIn(page, "analyst@payshield.lk", "wrong-password");
  await page.locator(".form-error").first().waitFor();
  assert.ok(page.url().includes("/signin"));
  await signIn(page, ...USERS.fraud_analyst);
  await page.waitForURL("**/overview");
  await context.close();
});

for (const role of Object.keys(USERS)) {
  test(`${role} can sign in and sees the overview`, async () => {
    const { context, page, problems } = await session(role);
    await page.locator("h1").first().waitFor();
    assert.ok((await page.locator("body").innerText()).length > 200);
    assert.deepEqual(problems, []);
    await context.close();
  });
}

test("the console pages all load for a super admin without script errors or server errors", async () => {
  const { context, page, problems } = await session("super_admin");
  for (const name of PAGES) {
    await page.goto(`${WEB}/${name}`);
    await page.locator("h1").first().waitFor({ timeout: 20000 });
    await page.waitForTimeout(400);
  }
  assert.deepEqual(problems, []);
  await context.close();
});

test("a signed-out visitor to a console page is sent to sign in", async () => {
  const context = await browser.newContext();
  const page = await context.newPage();
  await page.goto(`${WEB}/cases`);
  await page.waitForURL("**/signin");
  await context.close();
});

test("an auditor can read but cannot run a drill", async () => {
  const { context, page } = await session("auditor");
  await page.goto(`${WEB}/simulate`);
  await page.getByRole("button", { name: "Run" }).first().waitFor();
  for (const button of await page.getByRole("button", { name: "Run" }).all()) assert.ok(await button.isDisabled());
  await context.close();
});

test("an analyst runs a scenario, watches it live, and finds the case file", async () => {
  const { context, page, problems } = await session("fraud_analyst");
  await page.goto(`${WEB}/simulate`);
  await page.getByRole("button", { name: "Run" }).first().click();
  const started = page.getByRole("heading", { name: /Started PS-/ });
  await started.waitFor({ timeout: 30000 });
  const caseId = (await started.innerText()).match(/PS-[\d-]+/)[0];
  await page.getByRole("link", { name: "Watch it live" }).click();
  await page.waitForURL(/\/live/);
  await page.locator("select").first().waitFor();
  await page.waitForFunction((id) => document.querySelector("select")?.value === id, caseId, { timeout: 20000 });
  await page.goto(`${WEB}/cases/${caseId}`);
  await page.getByText(caseId).first().waitFor();
  await page.goto(`${WEB}/cases`);
  await page.getByText(caseId).first().waitFor();
  assert.deepEqual(problems, []);
  await context.close();
});

test("the demo buttons show a spinner, then a message, and the reset asks to be pressed twice", async () => {
  const { context, page } = await session("fraud_analyst");
  await page.goto(`${WEB}/demo`);
  await page.getByRole("button", { name: "Trigger case" }).waitFor({ timeout: 20000 });
  await page.getByRole("button", { name: "Trigger case" }).click();
  await page.getByRole("button", { name: /starting the case/i }).waitFor({ timeout: 5000 }); // the spinner state
  await page.getByText(/demo triggered for/i).waitFor({ timeout: 20000 }); // the success message
  const reset = page.getByRole("button", { name: "Reset demo state" });
  await reset.click();
  await page.getByRole("button", { name: /click again to remove the demo cases/i }).waitFor({ timeout: 3000 }); // asks first
  assert.equal(await page.getByText(/demo state reset/i).count(), 0, "nothing is reset by the first press");
  await page.getByRole("button", { name: /click again to remove the demo cases/i }).click();
  await page.getByText(/demo state reset/i).waitFor({ timeout: 20000 });
  await context.close();
});

test("the Remove customer button deletes a customer that was added, and only after a second press", async () => {
  const questions = (await call(token, "GET", "/api/questions")).json.questions.slice(0, 6).map((q, i) => ({ code: q.code, answer: `answer-${i}` }));
  const made = await call(token, "POST", "/api/enrol", { full_name: "Remove Me Please", phone: "+94771119999", email: "remove.me@example.lk", nic: "199512345678", account_number: "9100009999", district: "Colombo", branch: "Kollupitiya", balance_lkr: 1000, answers: questions });
  assert.equal(made.status, 200, JSON.stringify(made.json));
  const list = (await call(token, "GET", "/api/demo/customers")).json.customers;
  const mine = list.find((c) => c.full_name === "Remove Me Please");
  assert.ok(mine, "the added customer is listed");
  const { context, page } = await session("fraud_analyst");
  await page.goto(`${WEB}/demo`);
  await page.locator("select").first().waitFor({ timeout: 20000 });
  await page.selectOption("select", mine.id);
  const remove = page.getByRole("button", { name: "Remove this customer" });
  await remove.waitFor({ timeout: 20000 });
  await remove.click();
  await page.getByRole("button", { name: /click again to delete this customer for good/i }).waitFor({ timeout: 3000 });
  assert.ok((await call(token, "GET", "/api/demo/customers")).json.customers.some((c) => c.id === mine.id), "the first press deletes nothing");
  await page.getByRole("button", { name: /click again to delete this customer for good/i }).click();
  await page.getByText(/was removed from the database/i).waitFor({ timeout: 20000 });
  assert.equal((await call(token, "GET", "/api/demo/customers")).json.customers.some((c) => c.id === mine.id), false, "the customer is gone");
  // One of the ten fictional customers has no such button.
  await page.selectOption("select", "cus_nimal");
  await page.getByText("Customer registration details").waitFor();
  await page.waitForTimeout(1500);
  assert.equal(await page.getByRole("button", { name: "Remove this customer" }).count(), 0);
  await context.close();
});

test("a supervisor blocks a held payment from the holds page and the ledger agrees", async () => {
  const caseId = await trigger(token, "cus_dilani", "sim_swap_transfer");
  let held;
  for (let i = 0; i < 40; i++) {
    held = (await call(token, "GET", `/api/cases/${caseId}`)).json;
    if (held.transaction?.status === "held" && held.case.status.includes("waiting")) break;
    await new Promise((r) => setTimeout(r, 750));
  }
  const { context, page } = await session("bank_supervisor");
  await page.goto(`${WEB}/holds`);
  const row = page.locator("tr", { hasText: "Dilani" });
  await row.first().waitFor({ timeout: 20000 });
  await row.first().click();
  await page.getByLabel("Reason").fill("Customer could not be reached and the payee is new");
  await page.getByRole("button", { name: "Block", exact: true }).click();
  await page.getByRole("button", { name: /click again to block/i }).click(); // money actions ask for a second press
  for (let i = 0; i < 30; i++) {
    const now = (await call(token, "GET", `/api/cases/${caseId}`)).json;
    if (now.transaction?.status === "blocked") return context.close();
    await new Promise((r) => setTimeout(r, 750));
  }
  assert.fail("the payment was not blocked");
});

test("the audit log records what the analyst did", async () => {
  const admin = await operatorToken("admin@payshield.lk", "pilot-admin");
  const log = await call(admin, "GET", "/api/admin/audit");
  assert.equal(log.status, 200);
  assert.ok(JSON.stringify(log.json).includes("sign_in"));
});
