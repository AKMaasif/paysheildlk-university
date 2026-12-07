import assert from "node:assert/strict";
import test from "node:test";
const action = await import("../lib/action.ts");

test("a quick action still takes at least the minimum time, so its spinner can be seen", async () => {
  const started = Date.now();
  const value = await action.withMinimum(async () => "done", 120);
  assert.equal(value, "done");
  assert.ok(Date.now() - started >= 110);
});

test("a slow action is not delayed any further", async () => {
  const started = Date.now();
  await action.withMinimum(() => new Promise<void>((resolve) => setTimeout(resolve, 150)), 50);
  const took = Date.now() - started;
  assert.ok(took >= 140 && took < 400);
});

test("a failure is rethrown, after the minimum time", async () => {
  const started = Date.now();
  await assert.rejects(() => action.withMinimum(async () => { throw new Error("nope"); }, 120), /nope/);
  assert.ok(Date.now() - started >= 110);
});

test("error text uses the message, then a string, then the fallback", () => {
  assert.equal(action.errorText(new Error("bad"), "x"), "bad");
  assert.equal(action.errorText("plain", "x"), "plain");
  assert.equal(action.errorText({}, "fallback"), "fallback");
});

test("what a customer is told after each step", () => {
  assert.match(action.customerOutcome("closed_released", "face").text, /released/);
  assert.match(action.customerOutcome("waiting_liveness", "answer-yes").text, /confirm it is you/);
  assert.match(action.customerOutcome("waiting_liveness", "face").text, /again/);
  assert.match(action.customerOutcome("closed_blocked", "answer-no").text, /blocked/);
  assert.match(action.customerOutcome("escalated", "face").text, /bank officer/);
  assert.equal(action.customerOutcome("waiting_verification", "face").kind, "info");
});
