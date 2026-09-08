/**
 * Client for the DocFlow consent API.
 *
 * WHY THE BROWSER CALLS THE BACKEND DIRECTLY
 * ------------------------------------------
 * The consents table records ip_address as evidence of the circumstances in
 * which consent was given. If these calls were proxied through a Next.js route
 * handler, the backend would record the hosting platform's address instead of
 * the employee's, and that evidence column would attest to a data centre rather
 * than to a person. Forwarding X-Forwarded-For would fix the address but
 * require the backend to trust a spoofable header from any caller.
 *
 * Calling directly also lets the backend's rate limiter see real clients rather
 * than counting every employee as a single proxy address.
 *
 * The token is in the URL the employee opened, so it is already in the browser;
 * proxying would protect nothing.
 *
 * NOTHING HERE IS LOGGED. The token is a bearer capability and the OTP is a
 * second factor; neither is written to the console, even on error.
 */

import type {
  ConsentDeclined,
  ConsentNotice,
  ConsentRecord,
  DocumentType,
  OtpSent,
  WithdrawalRequested,
} from "./types";

const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/+$/, "");

/**
 * A failure the employee needs to understand, carrying a message written for a
 * person rather than for a developer.
 */
export class ConsentApiError extends Error {
  readonly status: number;
  readonly kind: ErrorKind;
  readonly canRetry: boolean;

  constructor(message: string, status: number, kind: ErrorKind, canRetry = false) {
    super(message);
    this.name = "ConsentApiError";
    this.status = status;
    this.kind = kind;
    this.canRetry = canRetry;
  }
}

export type ErrorKind =
  | "invalid_link"
  | "expired_link"
  | "already_answered"
  | "otp_required"
  | "otp_expired"
  | "otp_wrong"
  | "otp_locked"
  | "too_many_requests"
  | "scope"
  | "network"
  | "server";

/**
 * Map an HTTP failure onto a sentence an employee can act on.
 *
 * The backend's own messages are already written for people, so they are
 * preferred where present; these are the fallback and the classification.
 */
function classify(status: number, backendMessage?: string): ConsentApiError {
  const message = (fallback: string) => backendMessage?.trim() || fallback;

  switch (status) {
    case 404:
      return new ConsentApiError(
        message("This link isn't valid. It may have been mistyped or replaced by a newer request."),
        status,
        "invalid_link",
      );
    case 410:
      return new ConsentApiError(
        message("This link has expired. Ask the employer who contacted you to send a new one."),
        status,
        "expired_link",
      );
    case 409:
      return new ConsentApiError(
        message("You have already answered this request."),
        status,
        "already_answered",
      );
    case 429:
      return new ConsentApiError(
        message("Too many attempts. Please wait a little while before trying again."),
        status,
        "too_many_requests",
      );
    case 400:
      return new ConsentApiError(message("Something in that request wasn't right."), status, "otp_wrong");
    case 422:
      return new ConsentApiError(
        message("Please check the details you entered."),
        status,
        "scope",
      );
    default:
      if (status >= 500) {
        return new ConsentApiError(
          "The service is temporarily unavailable. Please try again in a moment.",
          status,
          "server",
          true,
        );
      }
      return new ConsentApiError(message("Something went wrong."), status, "server", true);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  if (!API_BASE) {
    throw new ConsentApiError(
      "This portal is not configured correctly. Please contact support.",
      0,
      "server",
    );
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
      // Consent pages must never be served from a cache.
      cache: "no-store",
      credentials: "omit",
    });
  } catch {
    // Network-level failure: no response at all.
    throw new ConsentApiError(
      "We couldn't reach the service. Check your connection and try again.",
      0,
      "network",
      true,
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }

  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }

  if (!response.ok) {
    const backendMessage =
      body && typeof body === "object" && "error" in body
        ? ((body as { error?: { message?: string } }).error?.message ?? undefined)
        : undefined;

    const error = classify(response.status, backendMessage);
    throw refineOtpError(error, backendMessage);
  }

  return body as T;
}

/**
 * The backend returns several distinct 400s for OTP problems. They share a
 * status code but need different guidance, so the message text disambiguates.
 */
function refineOtpError(error: ConsentApiError, backendMessage?: string): ConsentApiError {
  if (!backendMessage) return error;
  const text = backendMessage.toLowerCase();

  if (text.includes("expired")) {
    return new ConsentApiError(backendMessage, error.status, "otp_expired");
  }
  if (text.includes("incorrect")) {
    return new ConsentApiError(backendMessage, error.status, "otp_wrong");
  }
  if (text.includes("disabled") || text.includes("too many incorrect")) {
    return new ConsentApiError(backendMessage, error.status, "otp_locked");
  }
  if (text.includes("request a one-time password")) {
    return new ConsentApiError(backendMessage, error.status, "otp_required");
  }
  if (text.includes("select which documents")) {
    return new ConsentApiError(backendMessage, error.status, "scope");
  }
  return error;
}

// -----------------------------------------------------------------------------
// Endpoints
// -----------------------------------------------------------------------------

export function fetchNotice(token: string): Promise<ConsentNotice> {
  return request<ConsentNotice>(`/api/v1/consent/${encodeURIComponent(token)}`);
}

export function sendOtp(token: string): Promise<OtpSent> {
  return request<OtpSent>(`/api/v1/consent/${encodeURIComponent(token)}/otp`, {
    method: "POST",
  });
}

export function submitDecision(
  token: string,
  input: {
    otp: string;
    decision: "grant" | "decline";
    scopeDocuments?: DocumentType[];
  },
): Promise<ConsentRecord | ConsentDeclined> {
  return request<ConsentRecord | ConsentDeclined>(
    `/api/v1/consent/${encodeURIComponent(token)}/decision`,
    {
      method: "POST",
      body: JSON.stringify({
        otp: input.otp,
        decision: input.decision,
        // Omitted entirely for a decline: the backend treats an absent scope as
        // "no selection", which is exactly right for a refusal.
        ...(input.scopeDocuments ? { scope_documents: input.scopeDocuments } : {}),
      }),
    },
  );
}

export function requestWithdrawal(input: {
  transferId: string;
  email: string;
}): Promise<WithdrawalRequested> {
  return request<WithdrawalRequested>("/api/v1/consent/withdrawals", {
    method: "POST",
    body: JSON.stringify({ transfer_id: input.transferId, email: input.email }),
  });
}
