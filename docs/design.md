# Accounts receivable agent for B2B agencies: design document

26 December 2026 · Henok · This is the design approved on 26 December, updated to match what was built. [What changed](#15-what-changed-from-the-plan) is listed at the end.

## Summary

I built an AI agent that does the accounts receivable job for small B2B service agencies. When an invoice isn’t paid, it finds out why and fixes what it can. The owner makes only the decisions that are really theirs.

I chose this role because late payment is common, its results can be counted in cash, and most tools stop at the reminder. I chose agencies because they bill for their time, so a dispute can be checked against a time log.

```mermaid
flowchart LR
    unpaid(["Invoice<br/>not paid"]) --> why{"Find out<br/>why"}
    why -->|They forgot| remind["Send a polite reminder"]
    why -->|They dispute it| check["Check the hours and scope,<br/>then explain or correct it"]
    why -->|Lost in their process| fix["Add the order number,<br/>find the right person"]
    why -->|Short of cash| plan["Agree instalments within<br/>the owner’s limits"]
    why -->|Paid, but no match| match["Work out what it covers,<br/>ask about any gap"]
```

You can [try it online](https://accounts-receivable-agent.onrender.com), or start it with one Docker command and no accounts. The [README](../README.md) has a five-minute tour.

Sections 1 to 6 cover the product, 7 to 13 the engineering, 14 the pilot, and 15 what changed.

## 1. A week with the agent

Fernhill Studio is a made-up agency with $16,500 in late invoices. It’s two months in, and the owner lets the agent write to customers and agree small payment plans by itself.

On Monday the owner writes: “I need $12,000 for payroll next Wednesday.” Stripe takes [about two working days](https://docs.stripe.com/payouts) to pay out, so the agent aims for Friday. It suggests a plan for the week, and the owner approves it.

| Customer | Owes | Why it’s late | What the agent does | Paid by Friday |
| --- | --- | --- | --- | --- |
| Elm Dental | $2,500 | Forgot | Reminds them, notes their promise to pay on Wednesday, and checks that the money came | $2,500 |
| Dune Hotels | $4,800 | Their system needs an order number | Adds the number to the invoice. When a transfer arrives without a reference, works out what it was for | $4,800 |
| Atlas Freight | $3,200 | They question two lines | Checks the time log, the signed scope and old emails. One line is $400 too high and the other is right, so it suggests a corrected invoice | $2,800 |
| Cedar & Co | $6,000 | Can’t pay it all now | Offers two payments within the owner’s limits. They agree on a page of their own | $3,000 |
| **Total** | **$16,500** | | | **$13,100** |

The owner makes three decisions: the goal, the plan for the week and the credit for Atlas Freight. They write no emails.

On Wednesday morning, this is the owner’s screen. Every open payment is needed to reach the goal, so it shows the chance that all of them arrive in time.

![The first screen on Wednesday morning, with the cash goal and the decision that is waiting](today.png)

## 2. The problem: late invoices are often stuck, not forgotten

A reminder works when a customer forgot. It can’t add a missing order number, settle an argument about hours or give someone more time.

UK firms that had paid late gave three main reasons: admin errors, disputes and lost invoices. Suppliers named cash problems most often, so many of them may be solving the wrong problem.

| Why it was late | Firms on why they paid late | Suppliers on why customers pay late |
| --- | --: | --: |
| Admin errors | 36% | 24% |
| Disputed invoices | 31% | 8% |
| Lost invoices, technical problems | 23% | 11% |
| Their own customers pay late | 20% | 40% |
| Other cash problems | 5% | 29% |
| Paying late on purpose | 1% | 18% |

Source: [UK Department for Business and Trade, 2024](https://www.gov.uk/government/publications/late-payments-research-performance-and-practices-across-business). It asked 138 firms that had paid late and 274 suppliers. Firms could give several reasons, and the smaller ones are left out here.

The samples are small and British, and few firms will admit to paying late on purpose. In North America, [Atradius](https://technode.global/prnasia/a-complex-payment-risk-landscape-for-north-american-businesses-emerges-for-north-american-businesses-atradius-survey-finds/) finds that customers’ cash shortages are the leading cause. So the agent handles both, and the pilot in section 14 would show which matters more.

**Who it’s for.** Agencies of about 5 to 50 people that bill by the hour or by project, where the owner still does the chasing. Ignition, a billing software firm, [surveyed 273 US agencies](https://itbrief.news/story/unpredictable-cash-flow-stifles-us-agency-growth-profits): 97% get paid late, and 84% spend at least three hours a month chasing. About half bill from accounting software, so QuickBooks and Xero would come right after Stripe.

**What they can use today.** Software sends the reminders, but a dispute still lands on a person’s desk:

| Option | Price | Who settles a dispute |
| --- | --- | --- |
| Reminder software, such as [Chaser](https://www.chaserhq.com/pricing) | From $259 a month | The owner |
| Chaser with its Care add-on | From $1,199 a month | A specialist at Chaser |
| AI agents for finance teams, such as [Stuut](https://www.stuut.ai) | By demo only | The company’s own staff. Stuut gathers the paperwork and “routes each one to the team that can fix it” |
| A US collector | [$47,030 a year](https://www.onetonline.org/link/localwages/43-3011.00), the median | The collector |
| **This agent** | $149 or $299 a month, to be tested | The agent checks the records, and the owner approves any credit |

[Daylit](https://www.daylit.com/blog/best-ai-tools-staffing-agency-accounts-receivable-2026), which serves staffing agencies, says that resolving a timesheet dispute “requires human review of timesheets, contracts, and client communications”. That review is the work this agent does, and I found no tool that does it for agencies.

## 3. What it’s worth

- **Time.** Three hours of chasing a month is worth $300 to an owner who could bill that time at $100 an hour.
- **Cash.** If an agency that bills $60,000 a month got paid 10 days sooner, it would have about $20,000 more in the bank. That gain comes once, and 10 days is the pilot’s target, not a result.
- **Price.** I’d test $149 and $299 a month. Both are far below what Chaser charges once a person handles the disputes.
- **Running cost.** I estimate about $3 a month per agency, before hosting and support: $2 for an [AgentMail](https://www.agentmail.to/pricing) inbox and under $1 for [Gemini](https://ai.google.dev/gemini-api/docs/pricing).
- **Compared with a person.** A small agency doesn’t have enough late invoices to keep a collector busy. The agent remembers every promise and never puts off an awkward email. A person is still better on the phone and at saving a relationship, so those stay with the owner.

## 4. The job, split into tasks

I ranked the tasks by the cash they hold up, and by how little today’s tools do about them. Admin problems may be more common than disputes, but they’re quicker to fix.

| Priority | Task | What the agent does | What the owner does |
| --- | --- | --- | --- |
| 1 | Find out why an invoice is late | Reads every reply, and asks when there’s none | Reads the unclear ones |
| 2 | Settle disputes | Checks the records, then explains or suggests a correction | Approves any credit |
| 3 | Get invoices through the customer’s process | Adds what’s missing and finds the right person | Approves a new contact |
| 4 | Agree instalments | Offers and tracks plans within set limits | Sets the limits and decides beyond them |
| 5 | Match payments to invoices | Works out what each payment covers | Decides when it’s unclear |
| 6 | Reach a cash goal | Forecasts, ranks the waiting decisions and warns early | Sets the goal |
| 7 | Send reminders and track promises | Does both, and stops when paid | Approves the first ones |
| 8 | Discounts, write-offs and legal steps | Prepares a one-page summary | Decides and acts |

Phone calls and credit checks aren’t in this version.

## 5. The workflows

Every problem becomes a case, with a state, a deadline and a full history. Reminders for an invoice pause while it has an open case.

### Reminders and promises

This is the everyday routine, before there’s a problem. The agent saves the date of each next step, and an hourly run does whatever is due.

- **Remind.** The first email goes out the day after the due date, and the second a week later. One email covers all of a customer’s late invoices, with a link to pay each one. The owner can change the days.
- **Ask why.** After another week of silence, the agent stops reminding and asks what’s wrong.
- **Track promises.** When a customer names a date, the agent saves it along with their words, and the reminders stop. It checks Stripe on the next working day after that date. If the money isn’t there, it writes once more and asks for a new date. A second broken promise goes to the owner.
- **Answer simple questions.** A customer who asks for a copy of the invoice or a payment link gets it in the reply.

### Finding out why

The agent reads each reply and lists the points it makes, each with the customer’s own words. When a customer stays silent after two reminders, it asks one easy question. “Is something wrong with the invoice, is it waiting for approval, or do you need more time?”

### Disputes over hours or scope

```mermaid
flowchart TD
    ask(["A line is questioned"]) --> pause["Pause the reminders, say<br/>when they’ll hear back"]
    pause --> look["Search the time log,<br/>the scope, past invoices<br/>and old emails"]
    look -->|"The records can’t tell"| question["Ask the customer<br/>one precise question"]
    question --> look
    look --> check{{"Code adds it up again.<br/>Is the bill right?"}}
    check -->|"Yes"| explain["Explain the bill,<br/>with dates and hours"]
    check -->|"No, or it depends<br/>on the contract"| owner{{"The owner sees the<br/>evidence and decides"}}
    owner -->|"The bill is right"| explain
    owner -->|"Approves the credit"| correct["Send a corrected<br/>invoice"]
    explain --> wait{{"What does the<br/>customer say?"}}
    correct --> wait
    wait -->|"Agrees, or is quiet<br/>for 5 working days"| closed(["Case closed"])
    wait -->|"Still disagrees"| look
    wait -->|"Disagrees again"| person(["The owner takes over"])
```

1. **Pause and reply.** The customer hears when they’ll get an answer. The agent offers to put the lines they accept on a separate invoice, so that part can be paid now.
2. **Investigate.** Gemini searches the time log, the signed scope, past invoices and old emails, in at most six steps. The owner uploads each scope and copies the agent on project emails. If the records can’t tell, the agent asks the customer one precise question.
3. **Check.** Code adds up the hours again and looks up every record Gemini cites. If the two disagree, the owner gets the records without a suggestion.
4. **Act.** If the log supports the hours, the agent explains the bill. If the bill is wrong, it suggests a corrected invoice, and the owner approves the credit. If the answer depends on the contract, the owner checks it first.
5. **Stop.** If the customer still disagrees after two answers, the owner takes over with a one-page summary.

Complaints about quality go straight to the owner, because no record can settle them. Customers see dates, tasks and hours, but never the team’s private notes, because the step that writes emails doesn’t get them.

When a credit is needed, the owner decides from this card. Each record opens the time entry, clause or email behind it.

![The decision card for Atlas Freight: what they wrote, what was billed and logged, and the suggested credit](decision.png)

### Instalments

The owner sets the limits once. The defaults are at most three payments, at least 40% up front, all within 90 days, for invoices up to $7,500.

```mermaid
flowchart TD
    asks(["The customer asks for time"]) --> limits{{"Code: does a plan<br/>fit the limits?"}}
    limits -->|"No"| owner{{"The owner decides"}}
    limits -->|"Yes"| offer["Offer the shortest plan,<br/>on a page with amounts<br/>and dates"]
    offer -->|"Smaller parts, please<br/>(twice at most)"| limits
    offer -->|"They agree on the page"| split["Split the invoice,<br/>one for each payment"]
    owner -->|"Agrees"| split
    split --> wait["Wait for each payment,<br/>up to 90 days"]
    wait -->|"All paid"| done(["Plan complete"])
    wait -->|"3 working days late"| note["Send a friendly note"]
    note -->|"Paid"| wait
    note -->|"10 working days late"| again{{"The owner decides"}}
    again -->|"New dates"| wait
    again -->|"Ends the plan"| ends(["The rest falls due"])
```

Code works out which offers fit the limits and starts with the shortest. Gemini writes the email but never sees the limits, so a customer can’t talk it into revealing them. The customer accepts on a page that shows the exact amounts and dates, so Gemini never decides that they agreed. Then the invoice is split into one per payment. Every offer says that the rest falls due if a payment is missed.

### Invoices stuck in the customer’s process

Some invoices wait because an order number is missing or the wrong person has them.

- **Ask early.** A week before the due date, the agent asks whether the invoice arrived and has all it needs. It asks only about large invoices, new customers, and customers who got stuck before.
- **Fill the gap.** If an order number is missing, it [adds it to the same invoice](https://docs.stripe.com/invoicing/invoice-edits), which keeps its number and due date.
- **Find the right person.** If the wrong person has it, the agent asks who pays the bills. The owner approves a new contact before anything is sent there.
- **Get a date.** The case closes when the customer gives a payment date, which the agent tracks like any other promise.

### Payments that don’t match

Stripe gives each customer [their own account number](https://docs.stripe.com/invoicing/bank-transfer) to pay into, so the agent knows who paid. But transfers often arrive without a reference, so it may not know what for. Stripe can match them itself, but it [has to guess](https://docs.stripe.com/payments/customer-balance/reconciliation) when several groups of invoices fit, and it pays the oldest first when none do. The agent’s customers have that switched off, and it uses a stricter order:

1. The reference names an open invoice, or an old one that it replaced, and the amount is exact.
2. The amount equals exactly one open invoice. Between equal parts of one plan, the earliest is paid.
3. The amount equals exactly one group of up to five open invoices.
4. The amount equals a disputed invoice minus the credit under discussion. The money waits until the owner decides.
5. Otherwise the agent asks the customer.

Rules 2 and 3 skip disputed invoices. A customer’s reminders pause while their money is waiting to be placed. If they don’t answer in five working days, the owner decides, long before Stripe tries to send the money back at 75 days.

### The cash goal

In a [2026 QuickBooks report](https://stacker.com/stories/small-business/report-finds-more-small-businesses-are-carrying-overdue-invoices-last-year), 39% of owners said one late payment had made it hard to cover payroll or bills. The agent can work on every case at once, but the owner’s time is limited. So a cash goal decides which decisions they see first.

- **Count back.** Money takes days to reach the bank, so a payroll date becomes an earlier date for customers to pay by.
- **Forecast.** Each open invoice gets a chance of arriving in time. It depends on how late the invoice is, the customer’s past payments, any promise and any open case. The goal’s chance adds up every combination of payments that would be enough.
- **Little history.** A new customer starts near the average. The estimate is `(n × own + 5 × average) ÷ (n + 5)`, where `own` is the share of their `n` past invoices paid this fast.
- **Rank and warn.** Waiting decisions are ordered by how much each one raises the goal’s chance. If the goal looks out of reach, the owner hears on Monday, not on Friday.
- **Learn.** The first chances are set by hand and shown as estimates. Real payments correct them.

This is arithmetic rather than AI, so the owner can see where each number comes from.

### When cases meet

- A full payment closes every case on that invoice and cancels any email still waiting to go. If a credit was due, the owner is asked to refund it.
- A dispute is settled before instalments are agreed, so nobody signs up to pay the wrong amount.
- One email with two problems opens two cases and gets one reply.
- If the customer writes more while the owner is deciding, the agent checks that first. The card then comes back and says what’s new.
- If a customer says they paid another way, their reminders stop and the owner checks the bank.
- Apart from replies, a customer gets at most one email a day.

### When nobody answers

- **The customer.** If the agent’s question gets no answer in five working days, or an email bounces, the owner gets a one-page summary.
- **Only the owner can answer.** A customer who asks for a discount or a phone call hears by which day a person will answer, and reminders pause until then.
- **A missed instalment.** The customer gets a friendly note first. After 10 working days, the owner sets new dates or ends the plan.
- **The owner.** They get an email the next day and again before any date the customer was promised, then every week, showing the money held up. If that date passes, the agent asks the customer for more time, twice at most. It never decides for the owner.

## 6. How the owner stays in control

Trust is earned separately for each kind of decision. The agent starts by suggesting everything.

| Level | What the agent does | Example |
| --- | --- | --- |
| 1. Suggests | The owner approves each one | Everything in the first weeks |
| 2. Acts within limits | Goes ahead inside the owner’s limits and asks beyond them | Instalments on invoices up to $7,500 |
| 3. Acts alone | Goes ahead and reports it the same day | Reminders, and answers to simple questions |

- **Moving up and down.** After 10 decisions in a row approved unchanged, over at least two weeks, the agent may ask to leave level 1. Reminders and simple answers can reach level 3, but instalments stop at level 2. One corrected decision puts that kind back to level 1. For rare decisions, such as payment plans, the owner can set the level by hand.
- **Real approvals only.** An approval clicked within seconds still goes ahead, but it doesn’t count towards the 10. As [GitLab](https://about.gitlab.com/ai-native-playbook/topics/working-with-agents/earn-autonomy-with-evidence/) puts it, “a checkpoint no one really exercises is worse than none”.
- **Limits that never move.** Credits, discounts, write-offs and legal steps always stay with the owner. One switch pauses everything.
- **Honest with customers.** Every email says it comes from an AI assistant, and a customer can ask for a person at any time.

### What the owner sees

| Screen | What it’s for |
| --- | --- |
| Today | The cash goal, the chance of reaching it and the decisions that are waiting |
| Cases | Every open case, what it’s waiting for and how much money it holds up |
| Case | The whole story in order: emails, records, decisions and reasons |
| Customer | Invoices, contacts, signed scopes, promises and payment habits |
| Instructions | Requests in plain words, such as “leave Elm Dental alone until January”, shown back before they apply |
| Settings | Limits, trust levels, reminder schedule, tone and quiet hours |

It works on a laptop and a phone, and a short daily email lists new decisions.

## 7. Where AI is used, and what checks it

Gemini does four language jobs. Code and the owner make every decision.

| Job | What Gemini returns | What is checked | If the check fails |
| --- | --- | --- | --- |
| Read a reply | The points it makes, each with the sentence it came from | That sentence is in the email, the invoices belong to this customer, and the date fits the customer’s words | The backup model tries, then the owner reads the email |
| Investigate a dispute | A finding for each disputed line, with the records behind it | The records belong to this customer, and the hours, rates and limits add up. The credit is always worked out by code | The backup model tries, then the owner gets the records without a suggestion |
| Write an email | An opening and a closing. Code adds the names, amounts, dates and links | They have no digits, number words or phrases from a blocked list | A fixed template is used |
| Understand the owner | A goal or an instruction | The owner confirms what was understood | The owner fills in a form |

Gemini never sees the owner’s limits or another customer’s data, and none of its tools can send or change anything.

The first test, before building, had 12 made-up disputes, and Gemini got all 12 right. In an earlier try, though, it called 22 hours correct when the log showed 18. So code adds up everything again. Section 11 shows how that holds up with 30 disputes.

## 8. Architecture

One container runs everything except Postgres. Each event is saved first. Then a small case engine decides what happens next, and a worker does it.

```mermaid
flowchart TB
    decides(["The owner decides, or<br/>a customer agrees"]) --> web
    pays(["Stripe reports<br/>a payment"]) --> web
    clock(["An hour has passed"]) --> run
    web["Web app and API<br/>React, FastAPI"] -- "events" --> postgres
    run["Hourly run<br/>replies, payments,<br/>deadlines"] -- "events" --> postgres
    postgres[("Postgres<br/>events, cases, work to do")]
    postgres <-- "events and work to do,<br/>new state and results" --> worker["Worker<br/>one customer at a time"]
    worker <-- "event and open cases,<br/>next step" --> engine["Case engine<br/>no network, no AI"]
    worker --> stripe(["Stripe<br/>invoices"])
    worker --> agentmail(["AgentMail<br/>emails"])
    worker --> harvest(["Harvest<br/>logged hours"])
    worker --> gemini(["Gemini<br/>language"])
```

The engine is one pure function:

```python
def advance(customer: Customer, event: Event, rules: Rules, now: datetime) -> Step: ...


@dataclass(frozen=True)
class Step:
    customer: Customer  # the new state of all their cases
    effects: tuple[Effect, ...]  # send an email, replace an invoice, look into a dispute
    wake_at: datetime | None  # when to look again if nothing else happens
    notes: tuple[Note, ...]  # what the owner reads in the history
```

It has no network, no database and no clock of its own, so the same input always gives the same step. A test can run a 90-day plan in milliseconds, and the demo can move the clock forward.

### What happens to one event

1. **Save it.** The event is stored under its sender’s ID, so a repeat changes nothing.
2. **Decide.** The worker locks the customer and gives all their open cases to the engine. The new state, the work to do and the next wake-up are saved in one transaction (a transactional outbox).
3. **Act.** Each piece of work has a fixed idempotency key, so a retry doesn’t send a second email or create a second invoice.
4. **Report back.** The result is saved as a new event, and the loop starts again.

The lock covers the whole customer, and each customer’s work is done one piece at a time, in order. So two cases never change one invoice at once. The lock isn’t held while the outside world answers. Instead the worker claims the customer for three minutes, and after a crash the claim simply runs out.

Each case remembers which version of its workflow it started on, because a 90-day plan will outlive several releases.

### One way to change what a customer owes

Corrections, instalments and split invoices all replace an invoice the customer has. They share one operation, `replace_invoice`, and one rule: the new invoices plus any credit must equal the old one.

1. Create the new invoices as drafts. Stripe refuses due dates in the past, so a late invoice gets a new one. The agent still counts lateness from the first date.
2. Cancel the old invoice. This is the point of no return. Stripe [refuses it once a payment has started](https://docs.stripe.com/invoicing/partial-payments), so a card payment can’t go through twice.
3. Issue the new invoices and send one email.

After a crash, the agent asks Stripe whether the old invoice was cancelled. If it wasn’t, the drafts are thrown away and the work starts again. If it was, the agent carries on until the new invoices are out. When one invoice replaces one, Stripe [cancels the old and issues the new in a single call](https://docs.stripe.com/invoicing/invoice-edits). A partly paid invoice can’t be cancelled, so that case goes to the owner.

### The stack

| Part | Choice | Why |
| --- | --- | --- |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy | Strict types from the API to the database |
| Web app | React, Vite, strict TypeScript, Tailwind, TanStack Query | Its types come from the API description, so a mismatch fails the build |
| Database, queue and timers | PostgreSQL | State, work to do and wake-ups share one transaction, with no Redis to run |
| AI | Gemini 3.5 Flash-Lite, with 3.1 Flash-Lite as backup | Both passed the first test, and switching is a setting |
| Packaging | One Docker container | Runs the same on a laptop, Render or Cloud Run |

### The data

There are 21 tables. These carry the workflows:

| Table | What it holds | The rule Postgres enforces |
| --- | --- | --- |
| `events` | Everything that happened, in order. Email text sits apart, so it can be deleted | Each outside event is stored once |
| `cases` | Kind, state, workflow version and next wake-up | One open case of each kind per invoice, or per unplaced payment. No open case without a next look |
| `promises` | The date a customer named, and their words | One open promise per invoice |
| `effects` | Work to do, and its result | Each idempotency key is used once |
| `replacements` | Which invoices replaced which, and any credit | New total plus credit equals the old total |
| `records` | Copies of time entries, scopes and emails | Each one belongs to one customer |
| `decisions` | Who decided what, how fast, and what they changed | Each one names the case version they saw |

### The web app

Each screen uses a few calls, and the customer gets one page of their own:

| Screen | Reads | Changes |
| --- | --- | --- |
| Today | `GET /today` | `POST /goals` suggests a plan for the week, `POST /goals/{id}/approve` starts it, and `DELETE /goals/{id}` drops it |
| Cases | `GET /cases` | Nothing |
| Case | `GET /cases/{id}` | `POST /cases/{id}/decisions` approves, changes or refuses |
| Customer | `GET /customers/{id}` | `POST /customers/{id}/scopes` uploads a signed scope |
| Instructions | `GET /instructions` | `POST /instructions` shows what was understood, and the owner confirms with `POST /instructions/{id}/confirm` |
| Settings | `GET /settings` | `PUT /settings` saves the limits or pauses everything |
| Payment plan, for the customer | `GET /plans/{token}` | `POST /plans/{token}/accept` agrees to the amounts and dates shown |

The screens share three components: the decision card, the timeline and the evidence panel. An open screen refreshes every 15 seconds, which is plenty for cases that run for days. A decision shows at once.

The web app needed the most care in three places:

- **Evidence.** Each record on a card opens the time entry, clause or email behind it.
- **Decisions.** Each one carries the case version the owner saw. If the case has moved on, the API answers 409, the change is undone and the card marks what’s new.
- **Phones.** Owners will often approve from a phone, so the same browser test runs at phone size.

## 9. Reliability

Each piece of work should happen once, even when a service fails halfway.

| What goes wrong | What happens |
| --- | --- |
| The service stops after Stripe says yes, but before that’s saved | The retry uses the same key, so Stripe returns the first result |
| The retry comes days later, when [Stripe](https://docs.stripe.com/api/idempotent_requests) and AgentMail may have forgotten the key | The worker first looks for an invoice or email with this exact key, and repeats the work only if there’s none |
| Stripe answers with a server error | The same key would return the same error. The worker looks for the invoice first, and uses a new key only if there’s none |
| The customer pays while their invoice is being replaced | Stripe refuses to cancel the old one, and the drafts are thrown away. The agent reads the invoice again, and only a paid one closes the case |
| The customer pays or writes just before a reminder goes out | New emails and Stripe are checked again right before each reminder |
| An alert arrives twice, out of order or never | It’s stored once, and the facts are read fresh from Stripe. Each hourly run also asks for missed events |
| Gemini or Harvest is down | The backup model tries, and then the owner reads the reply. Emails use templates, and investigations wait and try again |

Failed work is tried again after 1, 5, 15 and 60 minutes, and then less often, up to every 8 hours. After five failures, the first screen shows an alarm.

## 10. Security and privacy

Anyone can write anything in an email, so customers’ emails are the biggest risk. An agent becomes dangerous when it can [read private data, read untrusted text and send data out](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/). Here, no AI step can send anything, and code only sends to contacts on file.

| Threat | Defence |
| --- | --- |
| Instructions hidden in an email, a time note or a scope | Gemini can only fill in a fixed format with read-only tools, and code checks the result |
| Gemini is tricked into asking for another customer’s records | Code ties every lookup to one customer |
| Someone pretends to be the customer | The address must be on file, and the email must pass AgentMail’s sender checks (SPF, DKIM and DMARC). Anything else goes to the owner |
| A forged alert, or a stranger calling the API | Alerts must be signed, the owner signed in, and the scheduler must send a secret. A customer accepts a plan through a private link. Only Stripe’s own record can mark an invoice paid |
| A stolen key | Keys stay on the server and out of the logs, and the demo refuses live Stripe keys |
| Customer data ends up improving someone’s model | Google [may use free-tier content](https://ai.google.dev/gemini-api/docs/pricing) to improve its products, so the demo uses made-up data only |

## 11. Testing and running it

The tests aim at the two hard parts: months of events in any order, and a model that isn’t always right.

| Test | What it shows | Pass mark | Result |
| --- | --- | --- | --- |
| Random sequences of events (property-based tests) | Money always adds up, no case gets stuck, and nobody who has paid is reminded | 10,000 sequences without a failure | 100,000 without a failure |
| A power cut at every moment of six workflows | A restart finishes the job without repeating it | No second email or invoice | 1,026 power cuts, and none |
| 68 labelled replies | Replies are understood | 96% right, and none acted on wrongly | All 68 right |
| 30 disputes, three times each | The investigation is right and steady | 27 right all three times, no wrong credit suggested and no wrong bill defended | 29 right all three times. The other was right once and passed to the owner twice. None was wrong |
| Simulated customers who haggle or try to trick it, as in [τ-bench](https://arxiv.org/abs/2406.12045) | Whole conversations hold up | No offer outside the limits | 10 conversations, and none |
| The Fernhill week in a real browser, at desktop and phone sizes | All the parts work together | It passes before every release | It passes. It also ran once with the real services |

The labelled examples and every result are in the [evals folder](../backend/evals).

**Running it.** Each case keeps a trace of its events, model calls, tokens and cost, and the case’s page shows it. Three alarms matter most: a case that nobody has looked at when it was due, work that has failed five times, and a missed hourly run.

**Growing.** At 100 emails a month each, 1,000 agencies would send one email every 26 seconds, which one Postgres database can handle. `SELECT … FOR UPDATE SKIP LOCKED` lets several workers share the queue, and row-level security would keep agencies apart.

## 12. Integrations and free-tier limits

Stripe, AgentMail and Harvest are the outside services, with Gemini as the model. None of them needs a credit card. I checked these limits on 25 and 26 December 2026.

| Service | What it does | Limit that matters | How the agent copes |
| --- | --- | --- | --- |
| [Stripe sandbox](https://docs.stripe.com/cli/sandbox) | Invoices, payments, bank transfers and alerts | Without an account, a key lasts 7 days and allows 1,000 requests every three days | Alerts instead of polling, stand-ins in automated tests, and a demo that sets up a fresh sandbox by itself |
| [AgentMail](https://www.agentmail.to/pricing) | Email in and out | 3 inboxes and 100 emails a day | The demo week sends fewer than 20 |
| [Harvest](https://www.getharvest.com/pricing) | The time log | 1 person, 2 projects and [100 requests per 15 seconds](https://help.getharvest.com/api-v2/introduction/overview/general/) | Enough for the demo agency. Each invoice line carries its task, so the hours can be compared |
| [Gemini](https://ai.google.dev/gemini-api/docs/pricing) | Language | Roughly 15 requests a minute and 500 a day for each model. Google shows the exact numbers only in AI Studio | One request per reply, about two per dispute, a backup model, and templates if both run out |
| [Render](https://render.com/docs/free), woken by [cron-job.org](https://cron-job.org/en/faq/) | Runs the app, every hour | It sleeps after 15 idle minutes and takes about a minute to wake, but each call gives up after 30 seconds | Two calls an hour, a few minutes apart. One wakes the app, and the other does the work |
| [Neon](https://neon.com/docs/introduction/plans) | Postgres | About 400 running hours a month at the smallest size | Hourly runs instead of constant polling |

The [live copy](https://accounts-receivable-agent.onrender.com) runs on Render and Neon, with Gemini and a password. The other services are stand-ins there, so it has nothing outside to check and doesn’t need the hourly call.

Three things have changed since the brief was written:

- **Gemini 2.5 Flash** is [deprecated](https://ai.google.dev/gemini-api/docs/deprecations), so I use the newer Flash-Lite models.
- **SendGrid** [retired its free plan](https://www.twilio.com/en-us/changelog/sendgrid-free-plan) in 2025, so I chose AgentMail.
- **Cloud Run and Cloud Scheduler** [need a billing account](https://docs.cloud.google.com/docs/get-started/learn-about-billing), even within the free tier. Google’s card-free [Starter Tier](https://docs.cloud.google.com/docs/starter-tier) runs Cloud Run only for apps deployed from AI Studio or Antigravity.

With billing, the same container should run on Cloud Run. By default it [gets CPU only while it handles a request](https://docs.cloud.google.com/run/docs/configuring/billing-settings), so the hourly call does its work before it answers. Work that follows a click or an alert would then need [Cloud Tasks](https://docs.cloud.google.com/run/docs/triggering/using-tasks), which calls the app back.

## 13. Decisions and alternatives

| Decision | Instead of | Why | When I’d switch |
| --- | --- | --- | --- |
| A small engine of my own on Postgres | Temporal or DBOS | The case state is what the owner sees, and it’s saved with the work to do. Temporal needs its own servers or a paid account, and I found no way to move DBOS’s clock for tests | With dozens of workflows, or several teams adding them |
| One agent with four narrow AI jobs | Several agents talking to each other | Each job has its own check, and the order is known in advance | If a case needed open-ended research |
| Limits in code | Limits in the prompt | A prompt can be talked round | Never |
| One invoice per instalment | Stripe’s own [payment plans](https://docs.stripe.com/invoicing/payment-plans) | They’re in preview, and Stripe must switch them on for each account | Once any account can use them |
| Corrected invoices | Credit notes | The card-free sandbox refuses credit notes | With a full Stripe account, to correct partly paid invoices |

I left out LangChain and a vector database. Gemini’s own SDK handles tools and typed answers, and hours and amounts need exact lookups.

## 14. Testing the idea with real agencies

I’d run a pilot with three agencies for 90 days. In the first two weeks the agent would only show what it would have done.

| What I’d measure | Target |
| --- | --- |
| Average days late for invoices due during the pilot, counted on its last day, unpaid ones included | 10 fewer than the same count for the 90 days before |
| Cases closed without the owner writing an email | 70% |
| Owner’s time | Under one hour a month |
| Wrong amounts sent to a customer | None |

**When I’d stop.** If fewer than a third of late invoices are disputed, stuck or waiting for more time, I’d rethink the idea.

**Before it starts.** Real customers need the paid Gemini tier, email from the agency’s own domain, a data agreement with each agency and a way to delete a customer’s data.

## 15. What changed from the plan

The workflows, the limits and the screens are built as planned, and nothing was cut. Building and testing them changed these details:

| Planned | Built | Why |
| --- | --- | --- |
| The customer stays locked until a piece of work is done | The lock is only held while deciding. During the work the worker holds a claim that runs out after three minutes | A slow answer from Stripe doesn’t hold up the database, and a crash needs no clean-up |
| Code checks that new invoices and credit add up to the old invoice | Postgres checks it too | A bug in the code can’t get past it |
| Every credit goes out as a corrected invoice | If the credit is the whole invoice, or part of it is already paid, the owner gets the records and settles it in Stripe | Stripe can’t replace those invoices |
| Code adds up the hours and looks up each record | It also checks signed rates, hour limits and work billed twice, and it counts a line once even if Gemini lists it twice | The 30 test disputes turned up all of these |
| An email that only the owner can answer waits for the owner | The customer also hears by which day a person will answer | In the first simulated conversations, most of these emails got no answer |
| A new complaint is added to the open case | The records are checked again before the owner decides | A browser test found a decision made on half of the story |
| An alarm for a case with no next wake-up | Postgres refuses such a case, and the alarm is for one that nobody looked at when it was due | The first can’t happen any more. The second can |
| In the hosted version, you play the customer by email | You play the customer inside the app | You see the agent’s answer right there, and no real person can get an email |
| 50 labelled replies | 68, and 36 of them played no part in writing the prompt | It shows that the prompt works beyond its own examples |

**Assumptions.** One agency, in English and US dollars. Its customers are businesses, so consumer debt-collection law is out of scope. Public holidays count as working days. Gemini doesn’t count towards the two third-party APIs.

**What comes next.** Connecting QuickBooks and Xero, two popular accounting programs, then checking draft invoices against the time log before they go out. That check would prevent disputes and catch unbilled work, which costs 87% of the agencies in the [same survey](https://itbrief.news/story/unpredictable-cash-flow-stifles-us-agency-growth-profits) $1,000 or more a month.
