import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import { ask, describeRun } from "../src/api/client";
import { EmailBody } from "../src/components/EmailBody";
import { ago, hours, longDay, money, shortDate, time, toCents, weekday } from "../src/format";

describe("money and dates", () => {
  test("cents become dollars, without zeros nobody needs", () => {
    expect(money(1_248_050)).toBe("$12,480.50");
    expect(money(1_248_000)).toBe("$12,480");
  });

  test("an amount is read the way people type it", () => {
    expect(["$1,500", "1500.5", "0.99"].map(toCents)).toEqual([150_000, 150_050, 99]);
    expect(["", "abc", "-5", "1.999", "1e3"].map(toCents)).toEqual(Array(5).fill(null));
  });

  test("a due date is the same day everywhere", () => {
    expect(shortDate("2027-01-05")).toBe("5 Jan 2027");
    expect(weekday("2027-01-15")).toBe("Friday 15 January");
  });

  test("moments are shown in the agency’s time zone", () => {
    expect(longDay("2027-01-19T03:30:00Z", "America/New_York")).toBe("Monday 18 January");
    expect(time("2027-01-19T03:30:00Z", "America/New_York")).toBe("22:30");
  });

  test("ago counts in the unit people would use", () => {
    const now = Date.parse("2027-01-18T12:00:00Z");
    expect(ago("2027-01-18T11:59:50Z", now)).toBe("just now");
    expect(ago("2027-01-18T11:59:00Z", now)).toBe("1 minute ago");
    expect(ago("2027-01-18T09:00:00Z", now)).toBe("3 hours ago");
    expect(ago("2027-01-16T12:00:00Z", now)).toBe("2 days ago");
  });

  test("hours never end in .0", () => {
    expect([hours(4), hours(4.5)]).toEqual(["4 h", "4.5 h"]);
  });
});

test("a run is summed up in one sentence", () => {
  expect(describeRun({ emails: 1, payments: 2, work: 0 })).toBe(
    "Done: 1 new email, 2 new payments.",
  );
  expect(describeRun({})).toBe("Checked everything. Nothing to do right now.");
});

describe("errors people can read", () => {
  const failed = (status: number, error: unknown) =>
    ask(Promise.resolve({ error, response: new Response(null, { status }) }));

  test("the server’s own words are used", async () => {
    await expect(failed(409, { detail: "Something has just changed here." })).rejects.toThrow(
      "Something has just changed here.",
    );
    await expect(
      failed(422, { detail: [{ msg: "Value error, Days must go up" }] }),
    ).rejects.toThrow(/^Days must go up$/);
  });

  test("anything else gets a plain sentence", async () => {
    await expect(failed(500, "<html>")).rejects.toThrow("Something went wrong. Please try again.");
    await expect(ask(Promise.reject(new TypeError("fetch failed")))).rejects.toThrow(
      "I can’t reach the server.",
    );
  });
});

describe("an email’s text", () => {
  test("the payment address becomes a named link", () => {
    render(<EmailBody text={"Hello,\n\nView and pay: https://pay.example/1"} />);
    const link = screen.getByRole("link", { name: "View and pay" });
    expect(link.getAttribute("href")).toBe("https://pay.example/1");
    expect(link.getAttribute("rel")).toContain("noreferrer");
  });

  test("nothing a customer writes can run as code", () => {
    const { container } = render(
      <EmailBody text={"<img src=x onerror=alert(1)>\n\nPay here: javascript:alert(1)"} />,
    );
    expect(container.querySelector("img, a")).toBeNull();
    expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
  });
});
