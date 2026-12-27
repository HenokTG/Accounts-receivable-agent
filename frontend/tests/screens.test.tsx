import { screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, test, vi } from "vitest";
import type { Shapes } from "../src/api/client";
import { open, question, session, today } from "./app";
import { answer, answerLater, sent } from "./server";

type User = ReturnType<typeof open>;
const click = async (user: User, name: string) =>
  user.click(await screen.findByRole("button", { name }));

const wait = (...cards: Shapes["CaseView"][]) =>
  answer("GET /api/today", {
    ...today,
    decisions: cards,
    waiting_for_you: { count: cards.length, cents: 320_000 },
  });

beforeEach(() => answer("GET /api/today", today));

describe("signing in", () => {
  test("a wrong password is refused, the right one opens the app", async () => {
    answer("POST /api/session", { detail: "That password isn’t right." }, 401);
    const user = open("/", { ...session, signed_in: false, login_needed: true });
    await user.type(await screen.findByLabelText("Password"), "wrong");
    await click(user, "Sign in");
    await screen.findByText("That password isn’t right.");
    expect(screen.queryByText("Today")).toBeNull();

    answer("GET /api/session", { ...session, login_needed: true });
    answer("POST /api/session", null, 204);
    await click(user, "Sign in");
    await screen.findByRole("heading", { name: "Today" });
    expect(screen.queryByText("That password isn’t right.")).toBeNull(); // no longer true
  });
});

describe("today", () => {
  test("shows what is late and says so when nothing needs the owner", async () => {
    open();
    await screen.findByText("Nothing needs you right now");
    expect(screen.getAllByText("$16,500")).toHaveLength(2);
  });

  test("alarms, a failed run and the pause switch can’t be missed", async () => {
    answer("GET /api/today", {
      ...today,
      paused: true,
      alarms: ["One case should have been looked at since yesterday."],
      last_run: { started_at: session.now, finished_at: session.now, problems: "Stripe is busy" },
    });
    open();
    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(3));
    screen.getByText("Stripe is busy. The next run will try again.");
  });

  test("a goal is typed in plain words and confirmed before anything changes", async () => {
    const wish: Shapes["InstructionView"] = {
      id: "0b0c7a52-6a44-4a30-8d0e-5a1f3c0d0004",
      text: "I need $12,000 by Wednesday",
      summary: "Work towards $12,000 by Wednesday 20 January",
      understood: true,
      created_at: session.now,
      applied_at: null,
      dismissed_at: null,
    };
    const confirm = `POST /api/instructions/${wish.id}/confirm` as const;
    answer("GET /api/instructions", []);
    answer("POST /api/instructions", wish);
    answer(confirm, null, 204);
    const user = open();
    const label = "Do you need money by a certain day?";
    await user.type(await screen.findByLabelText(label), wish.text);
    answer("GET /api/instructions", [wish]);
    await click(user, "Ask");
    await screen.findByText(wish.summary);
    expect(sent.map(({ route }) => route)).toEqual(["POST /api/instructions"]);
    await click(user, "Yes, do that");
    await waitFor(() => expect(sent.at(-1)).toEqual({ route: confirm, body: { apply: true } }));
  });

  test("the chance of a goal comes with where it comes from", async () => {
    const goal: Shapes["GoalView"] = {
      id: "0b0c7a52-6a44-4a30-8d0e-5a1f3c0d0005",
      cents: 1_200_000,
      needed_on: "2027-01-20",
      collect_by: "2027-01-15",
      approved: false,
      paid_cents: 250_000,
      still_needed_cents: 950_000,
      percent: 27,
      reached: false,
      warning: null,
      plan: [
        {
          customer_id: question().customer_id,
          customer_name: "Dune Hotels",
          cents: 480_000,
          percent: 80,
          because: "They promised a day.",
          next_step: "Check on Friday",
        },
      ],
    };
    answer("GET /api/today", { ...today, goal });
    const start = `POST /api/goals/${goal.id}/approve` as const;
    answer(start, null, 204);
    const user = open();
    await screen.findByText("27%");
    screen.getByText(/You need it on Wednesday 20 January/);
    screen.getByText("They promised a day.");
    await click(user, "Start this plan");
    await waitFor(() => expect(sent.map(({ route }) => route)).toEqual([start]));
  });

  test("more freedom is offered, never taken", async () => {
    const settings = { trust: { reminders: 1, answers: 1 }, name: "Fernhill Studio" };
    answer("GET /api/settings", { settings, areas: [] });
    answer("PUT /api/settings", null, 204);
    answer("GET /api/today", {
      ...today,
      trust_offers: [
        { area: "reminders", name: "reminders", approvals: 10, ready: true, highest: 3 },
      ],
    });
    const user = open();
    await screen.findByText(/approved my last 10 reminders without a change/);
    expect(sent).toEqual([]);
    await click(user, "Yes, go ahead");
    await waitFor(() =>
      expect(sent).toEqual([
        {
          route: "PUT /api/settings",
          body: { ...settings, trust: { reminders: 3, answers: 1 } },
        },
      ]),
    );
  });
});

describe("a decision", () => {
  const card = question();
  const decide = `POST /api/cases/${card.id}/decisions` as const;

  test("shows at once, with the version the owner was looking at", async () => {
    wait(card);
    const letItThrough = answerLater(decide, null, 204);
    const user = open();
    await click(user, "Give the credit");
    await screen.findByText("Nothing needs you right now"); // the server hasn’t answered yet
    wait();
    letItThrough();
    await screen.findByText("Done: Give the credit");
    expect(sent).toEqual([
      {
        route: decide,
        body: { version: 3, choice: "approve", text: "", seconds: expect.any(Number) },
      },
    ]);
  });

  test("comes back when the case has moved on, and says what is new", async () => {
    wait(card);
    const letItThrough = answerLater(decide, { detail: "Something has just changed here." }, 409);
    const user = open();
    await click(user, "Give the credit");
    wait({ ...card, version: 4, latest: "Atlas Freight wrote again" });
    letItThrough();
    await screen.findByText("Something has just changed here.");
    const news = await screen.findByText("New since you opened this:");
    expect(news.parentElement?.textContent).toContain("Atlas Freight wrote again");
    screen.getByRole("button", { name: "Give the credit" });
  });

  test("another amount has to be an amount", async () => {
    wait(question({ facts: { credit_cents: 40_000 } }));
    answer(decide, null, 204);
    const user = open();
    await click(user, "Another amount");
    const amount = screen.getByLabelText<HTMLInputElement>(/^Credit on ATLAS-0002/);
    expect(amount.value).toBe("400");
    await user.clear(amount);
    await user.type(amount, "abc");
    expect(screen.getByRole<HTMLButtonElement>("button", { name: "Another amount" }).disabled).toBe(
      true,
    );
    await user.clear(amount);
    await user.type(amount, "$1,250.50");
    await click(user, "Another amount");
    await waitFor(() => expect(sent[0]?.body).toMatchObject({ choice: "change", cents: 125_050 }));
  });

  test("a customer who can’t be helped by the agent gets the owner’s own words", async () => {
    wait(question({ facts: { said: ["Can we have 10% off? <b>Please</b>"] } }));
    answer(decide, null, 204);
    const user = open();
    await screen.findByText("Can we have 10% off? <b>Please</b>"); // shown as text, never as code
    await click(user, "Write to them");
    await user.type(screen.getByLabelText("Your words to Atlas Freight"), "Not this time.");
    await click(user, "Write to them");
    await waitFor(() =>
      expect(sent[0]?.body).toMatchObject({ choice: "reply", text: "Not this time." }),
    );
  });

  test("a transfer starts with the invoice that fits exactly", async () => {
    const invoice = (number: string, owed_cents: number) =>
      ({ id: number, number, owed_cents, due_on: "2027-01-05" }) as Shapes["InvoiceView"];
    wait(
      question({
        invoices: [invoice("DUNE-0001", 120_000), invoice("DUNE-0002", 480_000)],
        facts: {
          transfer: { cents: 480_000, currency: "usd", reference: "", arrived_on: "2027-01-14" },
        },
        question: { choices: [{ choice: "place", label: "Place it", needs: "invoices" }] },
      }),
    );
    answer(decide, null, 204);
    const user = open();
    await click(user, "Place it");
    screen.getByText("Chosen: $4,800 of $4,800");
    await click(user, "Place it");
    await waitFor(() =>
      expect(sent[0]?.body).toMatchObject({ choice: "place", invoice_ids: ["DUNE-0002"] }),
    );
  });

  test("every record behind a finding can be opened", async () => {
    const record: Shapes["RecordView"] = {
      ref: "T1",
      kind: "time",
      title: "Landing page",
      day: "2026-12-08",
      person: "Priya Shah",
      hours: 8,
      text: "",
      from_customer: false,
      private_note: "Client kept changing the header",
    };
    wait(
      question({
        facts: {
          records: [record],
          findings: [
            {
              line_text: "Landing page",
              verdict: "hours_too_high",
              reason: "8 hours were logged, and 10 were billed.",
              credit_cents: 40_000,
              contract: false,
              noticed: false,
              refs: ["T1"],
            },
          ],
        },
      }),
    );
    open();
    const line = (await screen.findByText("Too many hours")).closest("li") as HTMLElement;
    within(line).getByText("−$400");
    within(line).getByText("1 time entry, 8 h");
    within(line).getByText(/your team’s note, which customers never see/);
  });
});

describe("the customer’s own page", () => {
  const plan: Shapes["PlanPageView"] = {
    agency_name: "Fernhill Studio",
    customer_name: "Cedar & Co",
    invoice_number: "CEDAR-0002",
    description: "Brand refresh",
    total_cents: 600_000,
    currency: "usd",
    offer_number: 1,
    offer: {
      payments: [
        { due_on: "2027-01-15", cents: 300_000 },
        { due_on: "2027-02-15", cents: 300_000 },
      ],
    },
    can_agree: true,
    agreed_on: null,
    parts: [],
  };

  test("needs no password and agrees to the offer it shows", async () => {
    answer("GET /api/plans/t0ken", plan);
    answer("POST /api/plans/t0ken/accept", null, 204);
    const user = open("/plan/t0ken", { ...session, signed_in: false });
    await screen.findByText("Friday 15 January");
    screen.getByText(/If a payment is missed, the rest falls due at once/);
    answer("GET /api/plans/t0ken", { ...plan, can_agree: false, agreed_on: "2027-01-12" });
    await click(user, "Agree to 2 payments");
    await screen.findByText("Thank you. You agreed on Tuesday 12 January.");
    expect(sent).toEqual([{ route: "POST /api/plans/t0ken/accept", body: { offer_number: 1 } }]);
  });

  test("an old offer can’t be agreed to", async () => {
    answer("GET /api/plans/t0ken", { ...plan, can_agree: false });
    open("/plan/t0ken");
    await screen.findByText("This offer isn’t open any more.");
    expect(screen.queryByRole("button", { name: /Agree/ })).toBeNull();
  });
});

describe("the demo with a real inbox", () => {
  test("says what to answer from it", async () => {
    const copy = vi.fn(() => Promise.resolve());
    const user = open("/", { ...session, stand_ins: ["Harvest"] });
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText: copy } });
    const scene = {
      title: "Monday afternoon: Elm pays",
      day: "2027-01-11",
      writes: [{ customer_name: "Elm Bakery", text: "Paid just now." }],
    };
    answer("GET /api/demo", {
      started: true,
      step: 0,
      scenes: [scene],
      next: scene,
      real_inbox: true,
    });
    await screen.findByText(/Simulated here: Harvest\. The rest is real\./);
    expect(screen.queryByRole("link", { name: "Play a customer yourself" })).toBeNull();
    await click(user, "Copy");
    expect(copy).toHaveBeenCalledWith("Paid just now.");
    vi.unstubAllGlobals();
  });
});
