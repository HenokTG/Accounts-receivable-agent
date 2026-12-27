import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { App } from "../src/App";
import type { Shapes } from "../src/api/client";
import { ToastProvider } from "../src/components/Toast";
import { answer } from "./server";

export const session: Shapes["SessionView"] = {
  signed_in: true,
  login_needed: false,
  agency_name: "Fernhill Studio",
  stand_ins: ["Stripe", "AgentMail", "Harvest", "Gemini"],
  now: "2027-01-13T15:00:00Z",
  clock_moved: true,
  timezone: "America/New_York",
};

export const today: Shapes["TodayView"] = {
  now: session.now,
  paused: false,
  has_invoices: true,
  goal: null,
  decisions: [],
  open: { cents: 1_650_000, count: 4 },
  late: { cents: 1_650_000, count: 4 },
  waiting_for_you: { cents: 0, count: 0 },
  seen_until: null,
  news: [],
  trust_offers: [],
  alarms: [],
  last_run: null,
};

const demo: Shapes["DemoView"] = {
  started: false,
  step: 0,
  scenes: [],
  next: null,
  real_inbox: false,
};

const facts: Shapes["FactsView"] = {
  said: [],
  letter: null,
  findings: [],
  records: [],
  credit_cents: 0,
  offer: null,
  transfer: null,
  draft: null,
  order_number: "",
  contact: "",
};

type More = {
  facts?: Partial<Shapes["FactsView"]>;
  question?: Partial<Shapes["QuestionView"]>;
} & Partial<Omit<Shapes["CaseView"], "facts" | "question">>;

/** A question for the owner. Atlas disputes 10 hours of a landing page, unless a test says more. */
export function question(more: More = {}): Shapes["CaseView"] {
  return {
    id: "0b0c7a52-6a44-4a30-8d0e-5a1f3c0d0001",
    version: 3,
    kind: "dispute",
    state: "owner",
    title: "Question about ATLAS-0002",
    customer_id: "0b0c7a52-6a44-4a30-8d0e-5a1f3c0d0002",
    customer_name: "Atlas Freight",
    invoice_numbers: ["ATLAS-0002"],
    held_cents: 320_000,
    opened_at: session.now,
    changed_at: session.now,
    next_step: "Waits for you",
    latest: "I looked into it",
    invoices: [],
    ...more,
    facts: { ...facts, ...more.facts },
    question: {
      kind: "credit",
      title: "Give Atlas Freight a credit of $400?",
      why: "The records support $2,800 of the $3,200.",
      asked_at: session.now,
      answer_by: "2027-01-15",
      lift: null,
      choices: [
        { choice: "approve", label: "Give the credit", needs: "nothing" },
        { choice: "change", label: "Another amount", needs: "amount" },
        { choice: "reply", label: "Write to them", needs: "text" },
      ],
      ...more.question,
    },
  };
}

/** Opens the whole app at one address, the way a browser would. */
export function open(path = "/", as = session) {
  answer("GET /api/session", as);
  answer("GET /api/demo", demo);
  const queries = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queries}>
      <ToastProvider>
        <MemoryRouter initialEntries={[path]}>
          <App />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}
