/** Amounts and dates in French format, because the invoices are French. Ages in English. */

const ZONE = "Europe/Paris";

/** ``amount`` is the API's decimal string; it is never turned into a float. */
export function money(amount: string | null | undefined, currency?: string | null): string {
  if (amount == null) return "not read";
  const options: Intl.NumberFormatOptions = currency
    ? { style: "currency", currency }
    : { minimumFractionDigits: 2 };
  return new Intl.NumberFormat("fr-FR", options).format(amount as Intl.StringNumericLiteral);
}

export function decimal(value: string | null | undefined): string {
  if (value == null) return "";
  return new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 6 }).format(
    value as Intl.StringNumericLiteral,
  );
}

/** A share such as "0.786" as "78,6 %". */
export function percent(share: string): string {
  return new Intl.NumberFormat("fr-FR", { style: "percent", maximumFractionDigits: 1 }).format(
    share as Intl.StringNumericLiteral,
  );
}

/** "2026-02-18" as "18/02/2026". */
export function date(day: string | null | undefined): string {
  if (!day) return "not read";
  return day.split("-").reverse().join("/");
}

export function time(at: string, seconds = false): string {
  return new Intl.DateTimeFormat("fr-FR", {
    hour: "2-digit",
    minute: "2-digit",
    second: seconds ? "2-digit" : undefined,
    day: "2-digit",
    month: "2-digit",
    timeZone: ZONE,
  }).format(new Date(at));
}

export function age(since: string): string {
  const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(since)) / 60_000));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `${hours} h` : `${Math.floor(hours / 24)} d`;
}

export function olderThanADay(since: string): boolean {
  return Date.now() - Date.parse(since) > 24 * 3_600_000;
}

/** One total for each currency, added in whole millionths. */
export function totals(items: { total: string | null; currency: string | null }[]): string[] {
  const sums = new Map<string, bigint>();
  for (const { total, currency } of items) {
    if (total == null) continue;
    const [whole = "0", fraction = ""] = total.replace("-", "").split(".");
    const units = BigInt(whole) * 1_000_000n + BigInt(fraction.padEnd(6, "0").slice(0, 6));
    const key = currency ?? "";
    sums.set(key, (sums.get(key) ?? 0n) + (total.startsWith("-") ? -units : units));
  }
  return [...sums].map(([currency, units]) => {
    const sign = units < 0n ? "-" : "";
    const size = units < 0n ? -units : units;
    const fraction = String(size % 1_000_000n).padStart(6, "0").replace(/0{1,4}$/, "");
    return money(`${sign}${size / 1_000_000n}.${fraction}`, currency || null);
  });
}
