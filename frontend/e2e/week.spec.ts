import { expect, test } from "./app";

/** The week from the design document: three decisions, and $13,100 by Friday. */
test("the Fernhill week", async ({ app, page }) => {
  await app.startOver();
  await expect(page.getByText("$16,500").first()).toBeVisible();
  await app.setGoal();
  await expect(page.getByText("31%")).toBeVisible();

  await app.play("Monday afternoon");
  await expect(app.seen("Promised for Wednesday 13 January")).toBeVisible();
  await expect(page.getByText("Added order number PO-7741 to DUNE-0002")).toBeVisible();

  await app.play("Tuesday morning");
  const atlas = app.card("Take $400 off ATLAS-0002?");
  await expect(atlas.getByText("Too many hours")).toBeVisible();
  await expect(atlas.getByText("Billed correctly")).toBeVisible();

  await app.play("Tuesday afternoon");
  await app.play("Wednesday morning");
  await expect(page.getByText("27%", { exact: true })).toBeVisible();
  await expect(atlas.getByText(/lifts your goal’s chance from 27% to 72%/)).toBeVisible();

  // Every piece of evidence opens the record behind it.
  await atlas.getByText("3 time entries, 18 h").click();
  await expect(atlas.getByText("3 Nov 2026, Priya Shah")).toBeVisible();
  await atlas.getByText("1 clause · 2 time entries, 10 h · 1 email").click();
  await expect(atlas.getByText(/Happy to pay for the extra time/)).toBeVisible();

  await atlas.getByRole("button", { name: "Send corrected invoice" }).click();
  await expect(page.getByText("Nothing needs you right now")).toBeVisible();
  await expect(page.getByText("72%", { exact: true })).toBeVisible();
  await expect(page.getByText("Sent: Your corrected invoice ATLAS-0003")).toBeVisible();

  await app.play("Thursday");
  await expect(page.getByText("Matched $4,800 to DUNE-0002")).toBeVisible();
  await app.play("Friday");
  await expect(page.getByText("You have the $12,000", { exact: true })).toBeVisible();
  await expect(page.getByText("Paid so far: $13,100")).toBeVisible();

  await app.play("A month later");
  await expect(page.getByText("The plan is complete")).toBeVisible();
  await expect(page.getByText("0 invoices").first()).toBeVisible();
});

test("the customer agrees to a plan on their own page", async ({ app, page, context }) => {
  await app.startOver();
  await app.play("Monday afternoon");
  await app.play("Tuesday morning");
  await app.openDemo();
  await page.getByRole("link", { name: "Play a customer yourself" }).click();
  await page.getByRole("button", { name: "Cedar & Co", exact: true }).click();
  const opens = context.waitForEvent("page");
  await page.getByRole("link", { name: "See the plan and agree to it" }).last().click();
  const plan = await opens;
  await expect(plan.getByText("Friday 15 January")).toBeVisible();
  await expect(plan.getByText("$3,000")).toHaveCount(2);
  await plan.getByRole("button", { name: "Agree to 2 payments" }).click();
  await expect(plan.getByText(/^Thank you\. You agreed on/)).toBeVisible();

  // Their first payment has an invoice of its own by now.
  await plan.getByRole("link", { name: "Pay" }).first().click();
  await plan.getByRole("button", { name: "Pay $3,000" }).click();
  await expect(plan.getByText("Paid. Thank you.")).toBeVisible();
  await plan.close();

  await app.go("Cases");
  await expect(page.getByText("$3,000 is due on Monday 15 February")).toBeVisible();
});

test("an old tab can’t overwrite what happened since", async ({ app, page, context, expected }) => {
  expected.errors.push(/409/);
  await app.startOver();
  await app.play("Monday afternoon");
  await app.play("Tuesday morning");
  const card = app.card("Take $400 off ATLAS-0002?");
  await card.waitFor();
  await page.route("**/api/today", (route) => route.abort()); // this tab stops hearing anything

  const other = await context.newPage();
  await other.goto("/customer-side");
  await other.getByRole("button", { name: "Atlas Freight", exact: true }).click();
  await other
    .getByLabel("Answer as Atlas Freight")
    .fill("The landing page didn’t take 10 hours either.");
  const checked = other.waitForResponse("**/api/demo/reply"); // the agent has read it by then
  await other.getByRole("button", { name: "Send" }).click();
  await checked;
  await other.close();

  expected.errors.push(/Failed to load resource/);
  await card.getByRole("button", { name: "Send corrected invoice" }).click();
  await expect(page.getByText(/changed/).first()).toBeVisible();
  await page.unroute("**/api/today");
  await expect(card.getByText("New since you opened this:")).toBeVisible();
  await expect(card.getByText("Checked it again, because they wrote more")).toBeVisible();
});

test("a decision fits on one screen", async ({ app, page }) => {
  await app.startOver();
  await app.play("Monday afternoon");
  await app.play("Tuesday morning");
  const box = await app.card("Take $400 off ATLAS-0002?").boundingBox();
  const size = page.viewportSize();
  const menu = await page.getByRole("navigation", { name: "Screens" }).boundingBox();
  const bottomMenu = menu && menu.y > 0 && size && size.width < 1024 ? menu.height : 0;
  expect(box?.height).toBeLessThanOrEqual((size?.height ?? 0) - bottomMenu);
  // Nothing is wider than the screen either.
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBe(0);
});
