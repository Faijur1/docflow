/**
 * Authenticated client for the company portal and the admin console.
 *
 * TWO THINGS EVERY REQUEST HERE MUST DO
 * -------------------------------------
 * 1. credentials: "include" - the session lives in an HttpOnly cookie, which
 *    the browser will not attach to a cross-origin request unless asked. The
 *    API must also name this exact origin in its CORS allowlist; a wildcard is
 *    rejected by browsers when credentials are included, which is a useful
 *    accident.
 *
 * 2. The CSRF header on writes. The backend refuses a cookie-authenticated
 *    POST, PUT, PATCH or DELETE without it. That is what makes a cross-site
 *    form post useless even if SameSite were somehow bypassed.
 *
 * No token is ever read or stored by this code. There is nothing here for an
 * XSS to steal, which is the whole reason for using a cookie.
 */

const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/+$/, "");

const CSRF_HEADER = "X-Requested-With";
const CSRF_VALUE = "DocFlowPortal";

export class PortalError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "PortalError";
    this.status = status;
  }

  /** True when the caller should be sent back to sign in. */
  get isUnauthenticated(): boolean {
    return this.status === 401;
  }
}

async function call<T>(
  path: string,
  init: RequestInit & { method?: string } = {},
): Promise<T> {
  if (!API_BASE) {
    throw new PortalError("This portal is not configured correctly.", 0);
  }

  const method = init.method ?? "GET";
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string> | undefined),
  };

  // Only writes need it, but sending it always is harmless and removes a way
  // to forget it on a new endpoint.
  headers[CSRF_HEADER] = CSRF_VALUE;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      method,
      headers,
      // Send and accept the session cookie.
      credentials: "include",
      cache: "no-store",
    });
  } catch {
    throw new PortalError(
      "We couldn't reach the service. Check your connection and try again.",
      0,
    );
  }

  if (response.status === 204) return undefined as T;

  const body = await response.json().catch(() => null);

  if (!response.ok) {
    const message =
      (body as { error?: { message?: string } })?.error?.message ??
      "Something went wrong.";
    throw new PortalError(message, response.status);
  }

  return body as T;
}

// -----------------------------------------------------------------------------
// Types
// -----------------------------------------------------------------------------

export interface SessionUser {
  id: string | null;
  email: string;
  full_name: string;
  role: string;
}

export interface Session {
  user: SessionUser | null;
  company_id: string;
  company_name: string;
  company_status: string;
  expires_at: string | null;
}

export interface AdminSession {
  id: string;
  email: string;
  full_name: string;
  expires_at: string | null;
}

export interface VerificationDecision {
  id: string;
  decision: string;
  reason: string | null;
  evidence: Record<string, unknown>;
  decided_at: string;
  admin_id: string;
}

export interface CompanyReview {
  id: string;
  legal_name: string;
  cin: string | null;
  pan: string | null;
  gstin: string | null;
  contact_email: string;
  contact_phone: string | null;
  verified_domain: string | null;
  status: string;
  status_reason: string | null;
  verified_at: string | null;
  created_at: string;
  decisions: VerificationDecision[];
}

export interface CompanyReviewPage {
  companies: CompanyReview[];
  total: number;
  limit: number;
  offset: number;
}

// -----------------------------------------------------------------------------
// Company portal
// -----------------------------------------------------------------------------

export function login(email: string, password: string): Promise<Session> {
  return call<Session>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function logout(): Promise<void> {
  return call<void>("/api/v1/auth/logout", { method: "POST" });
}

export function currentSession(): Promise<Session> {
  return call<Session>("/api/v1/auth/session");
}

// -----------------------------------------------------------------------------
// Admin console
// -----------------------------------------------------------------------------

export function adminLogin(email: string, password: string): Promise<AdminSession> {
  return call<AdminSession>("/api/v1/admin/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function adminLogout(): Promise<void> {
  return call<void>("/api/v1/admin/logout", { method: "POST" });
}

export function adminSession(): Promise<AdminSession> {
  return call<AdminSession>("/api/v1/admin/session");
}

export function listCompanies(
  status = "pending_verification",
): Promise<CompanyReviewPage> {
  return call<CompanyReviewPage>(
    `/api/v1/admin/companies?status=${encodeURIComponent(status)}`,
  );
}

export function reviewCompany(companyId: string): Promise<CompanyReview> {
  return call<CompanyReview>(
    `/api/v1/admin/companies/${encodeURIComponent(companyId)}`,
  );
}

export function decideCompany(
  companyId: string,
  input: {
    decision: "approved" | "rejected" | "suspended" | "reinstated";
    reason?: string;
    evidence?: Record<string, unknown>;
  },
): Promise<{ company_id: string; decision: string; status: string }> {
  return call(`/api/v1/admin/companies/${encodeURIComponent(companyId)}/decision`, {
    method: "POST",
    body: JSON.stringify({
      decision: input.decision,
      ...(input.reason ? { reason: input.reason } : {}),
      evidence: input.evidence ?? {},
    }),
  });
}

// -----------------------------------------------------------------------------
// Password reset
// -----------------------------------------------------------------------------
// Shared by company users and platform admins: one flow, so the form cannot
// reveal which kind of account an address belongs to.

export interface ResetTokenStatus {
  valid: boolean;
  account_type: "company_user" | "platform_admin";
}

/**
 * Ask for a reset link.
 *
 * Resolves the same way whether or not the address has an account - the API
 * answers identically on purpose, and this must not add a difference.
 */
export function requestPasswordReset(email: string): Promise<{ message: string }> {
  return call<{ message: string }>("/api/v1/auth/password-reset/request", {
    method: "POST",
    body: JSON.stringify({ email }),
  });
}

/** Check a link before showing the form, so an expired one says so up front. */
export function checkResetToken(token: string): Promise<ResetTokenStatus> {
  return call<ResetTokenStatus>(
    `/api/v1/auth/password-reset/${encodeURIComponent(token)}`,
  );
}

export function completePasswordReset(
  token: string,
  password: string,
): Promise<void> {
  return call<void>(`/api/v1/auth/password-reset/${encodeURIComponent(token)}`, {
    method: "POST",
    body: JSON.stringify({ password }),
  });
}
