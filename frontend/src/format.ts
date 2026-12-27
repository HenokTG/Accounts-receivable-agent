export function money(cents: number, currency = "usd"): string {
  const whole = cents % 100 === 0; // "$2,800" reads faster than "$2,800.00"
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: currency.toUpperCase(),
    minimumFractionDigits: whole ? 0 : 2,
  }).format(cents / 100);
}

/** Dates are written day first, the same way as in the emails: "Friday 15 January". */
const LONG = { weekday: "long", day: "numeric", month: "long" } as const;

export function longDay(moment: string, timeZone: string): string {
  const text = new Intl.DateTimeFormat("en-GB", { ...LONG, timeZone }).format(new Date(moment));
  return text.replace(",", "");
}

export function time(moment: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone }).format(
    new Date(moment),
  );
}

/** A plain date such as "2027-01-05" has no time zone, so none may shift it. */
const plainDate = (date: string, options: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat("en-GB", { ...options, timeZone: "UTC" })
    .format(new Date(`${date}T00:00:00Z`))
    .replace(",", "");

/** "Friday 15 January" */
export const weekday = (date: string) => plainDate(date, LONG);

/** "15 January" */
export const dayAndMonth = (date: string) => plainDate(date, { day: "numeric", month: "long" });

/** "15 Jan 2027" */
export const shortDate = (date: string) =>
  plainDate(date, { day: "numeric", month: "short", year: "numeric" });

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** 4 or 4.5, but never 4.0 */
export const hours = (count: number) => `${Number(count.toFixed(2))} h`;

/** "$1,500" as someone types it, in cents. Null if it isn't an amount. */
export function toCents(text: string): number | null {
  const plain = text.replace(/[$,\s]/g, "");
  return /^\d+(\.\d{1,2})?$/.test(plain) ? Math.round(Number(plain) * 100) : null;
}

export function ago(moment: string, now = Date.now()): string {
  const minutes = Math.round((now - new Date(moment).getTime()) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${plural(minutes, "minute")} ago`;
  if (minutes < 60 * 24) return `${plural(Math.round(minutes / 60), "hour")} ago`;
  return `${plural(Math.round(minutes / 60 / 24), "day")} ago`;
}
