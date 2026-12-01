/**
 * Same-origin API client.
 *
 * - Calls relative /api/v1 paths; Next.js proxies them to FastAPI.
 * - Auth lives in httpOnly cookies, so JS never sees a token.
 * - Mutating requests echo the readable sm_csrf cookie in X-CSRF-Token (double submit).
 * - On 401, one shared refresh is attempted, then the request is retried once.
 */

export interface ApiErrorBody {
  code: string;
  message: string;
  params?: Record<string, unknown>;
  request_id?: string | null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly params: Record<string, unknown>;
  readonly requestId: string | null;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.name = "ApiError";
    this.status = status;
    this.code = body.code;
    this.params = body.params ?? {};
    this.requestId = body.request_id ?? null;
  }

  /** Field-level validation messages keyed by the last path segment. */
  fieldErrors(): Record<string, string> {
    const errors = (this.params.errors as { loc: string[]; msg: string }[] | undefined) ?? [];
    return Object.fromEntries(errors.map((e) => [e.loc[e.loc.length - 1], e.msg]));
  }
}

const BASE = "/api/v1";

/** Endpoints where a 401 means "wrong credentials/token", so refreshing makes no sense. */
const NO_REFRESH_PATHS = ["/auth/login", "/auth/register", "/auth/refresh", "/auth/logout", "/auth/password-reset/"];

export function readCookie(name: string): string | undefined {
  if (typeof document === "undefined") return undefined;
  const match = document.cookie.split("; ").find((c) => c.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : undefined;
}

function csrfHeader(): Record<string, string> {
  const token = readCookie("sm_csrf");
  return token ? { "X-CSRF-Token": token } : {};
}

/*
 * Session refresh across tabs.
 *
 * Every tab shares the same cookies, and the server treats a second use of a rotated
 * refresh token as theft (it revokes the whole session). If two tabs both see a 401 and
 * both refresh, the slower one presents the already-rotated token and signs everyone out.
 *
 * So refreshes are serialised across tabs with the Web Locks API, and each tab records
 * when it last refreshed (localStorage holds only a timestamp, never a token). A tab whose
 * request was sent *before* another tab's successful refresh skips refreshing and simply
 * retries with the cookies the other tab already received.
 */
const REFRESH_LOCK = "stockmind-session-refresh";
const REFRESH_MARK = "sm_refreshed_at";

function lastRefreshAt(): number {
  try {
    return Number(window.localStorage.getItem(REFRESH_MARK) ?? 0) || 0;
  } catch {
    return 0;
  }
}

function markRefreshed(): void {
  try {
    window.localStorage.setItem(REFRESH_MARK, String(Date.now()));
  } catch {
    /* storage unavailable (private mode): the lock alone still prevents most races */
  }
}

function withRefreshLock<T>(fn: () => Promise<T>): Promise<T> {
  const locks = typeof navigator !== "undefined" ? navigator.locks : undefined;
  // The lock resolves with the callback's own (already awaited) result.
  return locks?.request ? (locks.request(REFRESH_LOCK, fn) as Promise<T>) : fn();
}

async function postRefresh(): Promise<boolean> {
  try {
    const res = await fetch(`${BASE}/auth/refresh`, {
      method: "POST",
      credentials: "same-origin",
      headers: csrfHeader(),
    });
    if (res.ok) markRefreshed();
    return res.ok;
  } catch {
    return false;
  }
}

let refreshInFlight: Promise<boolean> | null = null;

/**
 * Refresh the session once for this tab.
 * @param requestSentAt when the request that got a 401 was sent (ms since epoch); if any
 *   tab refreshed after that, the cookies are already new and no refresh is needed.
 */
export function refreshSession(requestSentAt = 0): Promise<boolean> {
  refreshInFlight ??= withRefreshLock(async () =>
    lastRefreshAt() > requestSentAt ? true : postRefresh(),
  ).finally(() => {
    refreshInFlight = null;
  });
  return refreshInFlight;
}

let onSessionExpired: (() => void) | null = null;

/** Registered by the app shell: where to go when the session can't be refreshed. */
export function setSessionExpiredHandler(handler: (() => void) | null): void {
  onSessionExpired = handler;
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  idempotencyKey?: string;
  signal?: AbortSignal;
}

async function toApiError(res: Response): Promise<ApiError> {
  try {
    const data = await res.json();
    if (data?.detail?.code) return new ApiError(res.status, data.detail as ApiErrorBody);
  } catch {
    /* not JSON */
  }
  return new ApiError(res.status, {
    code: res.status >= 500 ? "SERVER_ERROR" : "HTTP_ERROR",
    message:
      res.status >= 500
        ? "The server could not complete the request. Try again shortly."
        : `Request failed (${res.status}).`,
  });
}

export async function api<T>(path: string, options: RequestOptions = {}, retry = true): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  // FormData (file uploads) sets its own multipart Content-Type with the boundary.
  const isForm = typeof FormData !== "undefined" && options.body instanceof FormData;
  if (options.body !== undefined && !isForm) headers["Content-Type"] = "application/json";
  if (method !== "GET") Object.assign(headers, csrfHeader());
  if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey;

  let res: Response;
  const sentAt = Date.now();
  try {
    res = await fetch(`${BASE}${path}`, {
      method,
      headers,
      credentials: "same-origin",
      body:
        options.body === undefined ? undefined : isForm ? (options.body as FormData) : JSON.stringify(options.body),
      signal: options.signal,
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError(0, {
      code: "NETWORK_ERROR",
      message: "Can't reach the server. Check your connection and try again.",
    });
  }

  if (res.status === 401 && retry && !NO_REFRESH_PATHS.some((p) => path.startsWith(p))) {
    if (await refreshSession(sentAt)) return api<T>(path, options, false);
    onSessionExpired?.();
  }
  if (!res.ok) throw await toApiError(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export function newIdempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
}
