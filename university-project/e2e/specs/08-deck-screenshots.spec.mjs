// Takes the registration pictures used in the middle presentation deck (docs/presentation/images).
// Only runs when E2E_DECK_SHOTS names the folder to write into, for example:
//   E2E_DECK_SHOTS=../docs/presentation/images node run.mjs specs/08-deck-screenshots.spec.mjs
import test from "node:test";
import path from "node:path";
import { WEB, PASSWORD, assist, enterCode, fillRegistration, launch, operatorToken, reset, unregister, usernameFor } from "../helpers.mjs";

const dir = process.env.E2E_DECK_SHOTS ? path.resolve(process.env.E2E_DECK_SHOTS) : "";

if (dir) {
  test("registration pictures for the deck", { timeout: 600000 }, async () => {
    const browser = await launch();
    const token = await operatorToken();
    await reset(token);
    await unregister(token, "cus_nimal");
    const rec = await assist(token, "cus_nimal");
    const shot = (page, name, options = {}) => page.screenshot({ path: path.join(dir, name), ...options });

    // Bank side: the console's Add customer form, filled with fictional details (not submitted).
    const desk = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const d = await desk.newPage();
    await d.goto(`${WEB}/signin`);
    await d.getByLabel("Username").fill("analyst@payshield.lk");
    await d.getByLabel("Password").fill("pilot-analyst");
    await d.locator("button[type=submit]").click();
    await d.waitForURL("**/overview", { timeout: 30000 });
    await d.goto(`${WEB}/enrol`);
    await d.waitForLoadState("networkidle");
    const set = async (label, value) => d.locator(`label.field:has(span:text-is("${label}")) input`).fill(value);
    await set("Full name", rec.full_name);
    await set("Email", rec.email);
    await set("NIC number", rec.nic);
    await set("Mobile number", rec.phone);
    await set("Bank account number", rec.account_number);
    await set("Opening balance (Rs)", "645800");
    await set("District", "Colombo");
    await set("Branch", "Kollupitiya");
    await d.waitForTimeout(600);
    await shot(d, "console-add-customer-filled.png");

    // Customer side: the registration steps on a phone-sized screen.
    const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true });
    const page = await phone.newPage();
    await page.goto(`${WEB}/c/register`);
    await page.waitForLoadState("networkidle");
    await fillRegistration(page, rec);
    await shot(page, "phone-1-details.png");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.fill("#u", usernameFor(rec.full_name));
    await page.fill("#p", PASSWORD);
    await page.fill("#c", PASSWORD);
    await shot(page, "phone-2-password.png");
    await page.getByRole("button", { name: "Continue" }).click();
    await page.waitForFunction(() => { const b = [...document.querySelectorAll("button")].find((x) => /start face scan/i.test(x.textContent || "")); return b && !b.disabled; }, null, { timeout: 20000 }).catch(() => undefined);
    await page.waitForTimeout(800);
    await shot(page, "phone-3-face.png");
    await page.getByRole("button", { name: /start face scan/i }).click();
    await page.waitForSelector("#code", { timeout: 60000 });
    await page.waitForSelector(".cs-qr img", { timeout: 20000 });
    await shot(page, "phone-4-authenticator.png");
    await browser.close();
  });
}
