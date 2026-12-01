/**
 * Number formatting. The API sends quantities and money as fixed-decimal strings
 * ("150.0000", "200000.00"); these helpers display them with Indian digit grouping
 * without ever doing arithmetic in floating point.
 */

const qtyFormat = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 4 });
const pctFormat = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 1 });

/** "1050.5000" → "1,050.5"; with a unit: "1,050.5 kg". */
export function formatQty(value: string | number | null | undefined, uom?: string): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = typeof value === "string" ? Number(value) : value;
  if (!Number.isFinite(n)) return String(value);
  return uom ? `${qtyFormat.format(n)} ${uom}` : qtyFormat.format(n);
}

/** A 0–1 share ("0.8333") as a percentage ("83.3 %"). */
export function formatShare(value: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `${pctFormat.format(Number(value) * 100)} %`;
}

export function formatDays(value: string | null | undefined): string {
  if (value === null || value === undefined) return "—";
  const n = Number(value);
  return `${pctFormat.format(n)} day${n === 1 ? "" : "s"}`;
}

/** Quantity input: digits with up to 4 decimals. */
export const QTY_PATTERN = /^\d+(\.\d{1,4})?$/;

export function isValidQty(value: string, { allowZero = false } = {}): boolean {
  if (!QTY_PATTERN.test(value.trim())) return false;
  return allowZero || Number(value) > 0;
}

/** Exact sum of two non-negative quantity strings with up to 4 decimals ("1.5" + "0.25" = "1.7500"). */
const SCALE = BigInt(10_000);

export function addQty(a: string, b: string): string {
  const toUnits = (v: string) => {
    const [whole = "0", frac = ""] = v.trim().split(".");
    return BigInt(whole || "0") * SCALE + BigInt((frac + "0000").slice(0, 4));
  };
  const total = toUnits(a) + toUnits(b);
  return `${total / SCALE}.${(total % SCALE).toString().padStart(4, "0")}`;
}

/** Today in the organisation's default time zone (Asia/Kolkata), as YYYY-MM-DD. */
export function todayISO(timeZone = "Asia/Kolkata"): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone }).format(new Date());
}

export function addDaysISO(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}
