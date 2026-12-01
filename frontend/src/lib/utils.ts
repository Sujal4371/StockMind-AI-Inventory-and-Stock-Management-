import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/*
 * Dates and times are shown in the organisation's time zone (Settings → timezone, default
 * Asia/Kolkata), not the browser's, so everyone sees the same plant clock. Date-only values
 * ("2026-10-20") have no time zone and are shown as written.
 */
let displayTimeZone = "Asia/Kolkata";
const formatters = new Map<string, Intl.DateTimeFormat>();

export function setDisplayTimeZone(timeZone: string): void {
  if (timeZone && timeZone !== displayTimeZone) {
    displayTimeZone = timeZone;
    formatters.clear();
  }
}

function formatter(kind: "date" | "datetime", timeZone: string): Intl.DateTimeFormat {
  const key = `${kind}:${timeZone}`;
  let f = formatters.get(key);
  if (!f) {
    f = new Intl.DateTimeFormat("en-IN", {
      day: "numeric",
      month: "short",
      year: "numeric",
      ...(kind === "datetime" ? { hour: "2-digit", minute: "2-digit" } : {}),
      timeZone,
    });
    formatters.set(key, f);
  }
  return f;
}

const DATE_ONLY = /^\d{4}-\d{2}-\d{2}$/;

export function formatDate(value: string | Date | null | undefined): string {
  if (!value) return "—";
  if (typeof value === "string" && DATE_ONLY.test(value)) {
    return formatter("date", "UTC").format(new Date(`${value}T00:00:00Z`));
  }
  return formatter("date", displayTimeZone).format(typeof value === "string" ? new Date(value) : value);
}

export function formatDateTime(value: string | Date | null | undefined): string {
  if (!value) return "—";
  return formatter("datetime", displayTimeZone).format(typeof value === "string" ? new Date(value) : value);
}

/** INR with Indian digit grouping: ₹5,00,000.00 */
export function formatINR(value: number | string, fractionDigits = 2): string {
  const amount = typeof value === "string" ? Number(value) : value;
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: fractionDigits,
    maximumFractionDigits: fractionDigits,
  }).format(amount);
}

export const formatCurrency = formatINR;

export function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]!.toUpperCase())
    .join("");
}
