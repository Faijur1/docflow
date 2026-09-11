/**
 * Company registration client and validation.
 *
 * The validation here mirrors the CHECK constraints in migration 0002 and the
 * Pydantic rules in app/schemas/auth.py. It exists so a person gets an answer
 * as they type rather than after a round trip - the backend remains the
 * authority, and anything that slips past this is still rejected there.
 */

import { passwordIsAcceptable, unmetRequirements } from "./passwordPolicy";

export interface CompanyRegistrationInput {
  legal_name: string;
  contact_email: string;
  contact_phone?: string;
  cin?: string;
  pan?: string;
  gstin?: string;
  verified_domain?: string;
  // The person registering, who becomes the first company user. Without this,
  // registration produced a company and an API key that nobody could sign in
  // to - the key authenticates a machine, not a person.
  owner_full_name: string;
  owner_email: string;
  owner_password: string;
  owner_password_confirm: string;
}

export interface RegisteredCompany {
  id: string;
  legal_name: string;
  contact_email: string;
  status: string;
  created_at: string;
}

export interface IssuedKey {
  key: { id: string; name: string; key_prefix: string; scopes: string[] };
  plaintext_key: string;
  warning: string;
}

export interface RegisteredOwner {
  id: string;
  email: string;
  full_name: string;
  role: string;
}

export interface RegistrationResult {
  company: RegisteredCompany;
  initial_key: IssuedKey;
  owner: RegisteredOwner;
}

const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/+$/, "");

// Mirrors migration 0002.
const CIN = /^[A-Z0-9]{21}$/;
const PAN = /^[A-Z]{5}[0-9]{4}[A-Z]$/;
const GSTIN = /^[0-9]{2}[A-Z0-9]{13}$/;
const DOMAIN = /^[a-z0-9-]+(\.[a-z0-9-]+)+$/;
const EMAIL = /^[^@\s]+@[^@\s]+\.[a-z]{2,}$/i;
const E164 = /^\+[1-9][0-9]{7,14}$/;

export type FieldErrors = Partial<Record<keyof CompanyRegistrationInput, string>>;

/** Validate a single field. Returns undefined when the value is acceptable. */
export function validateField(
  field: keyof CompanyRegistrationInput,
  raw: string,
): string | undefined {
  const value = raw.trim();

  switch (field) {
    case "legal_name":
      if (!value) return "Enter your company's registered legal name.";
      if (value.length < 2) return "That looks too short to be a legal name.";
      if (value.length > 250) return "Legal name must be 250 characters or fewer.";
      return undefined;

    case "contact_email":
      if (!value) return "Enter an email address we can reach your HR team on.";
      if (!EMAIL.test(value)) return "That doesn't look like an email address.";
      return undefined;

    case "contact_phone":
      if (!value) return undefined; // optional
      if (!E164.test(normalisePhone(value)))
        return "Include the country code, for example +919876543210.";
      return undefined;

    case "cin":
      if (!value) return undefined;
      if (!CIN.test(value.toUpperCase()))
        return "A CIN is 21 letters and digits, e.g. U72900KA2015PTC082988.";
      return undefined;

    case "pan":
      if (!value) return undefined;
      if (!PAN.test(value.toUpperCase()))
        return "A PAN looks like AAAAA9999A.";
      return undefined;

    case "gstin":
      if (!value) return undefined;
      if (!GSTIN.test(value.toUpperCase()))
        return "A GSTIN is 15 characters starting with two digits.";
      return undefined;

    case "owner_full_name":
      if (!value) return "Enter the name of the person who will manage this account.";
      if (value.length > 200) return "Name must be 200 characters or fewer.";
      return undefined;

    case "owner_email":
      if (!value) return "Enter the email address you will sign in with.";
      if (!EMAIL.test(value)) return "That doesn't look like an email address.";
      return undefined;

    case "owner_password": {
      if (!value) return "Choose a password.";
      const missing = unmetRequirements(value);
      // Name every unmet rule, so someone is not fixing one at a time.
      if (missing.length) return `Still needed: ${missing.join(", ").toLowerCase()}.`;
      return undefined;
    }

    case "verified_domain":
      if (!value) return undefined;
      if (!DOMAIN.test(value.toLowerCase().replace(/^www\./, "")))
        return "Enter a domain like example.com, without http:// or a path.";
      return undefined;

    default:
      return undefined;
  }
}

export function validateAll(input: CompanyRegistrationInput): FieldErrors {
  const errors: FieldErrors = {};
  (Object.keys(input) as (keyof CompanyRegistrationInput)[]).forEach((field) => {
    const message = validateField(field, input[field] ?? "");
    if (message) errors[field] = message;
  });

  // Checked across two fields, so it cannot live in validateField.
  if (input.owner_password && input.owner_password !== input.owner_password_confirm) {
    errors.owner_password_confirm = "Both passwords must match.";
  }
  return errors;
}

/** True when the form may be submitted. */
export function canSubmit(input: CompanyRegistrationInput): boolean {
  return (
    Boolean(input.legal_name.trim()) &&
    Boolean(input.contact_email.trim()) &&
    Boolean(input.owner_full_name.trim()) &&
    Boolean(input.owner_email.trim()) &&
    passwordIsAcceptable(input.owner_password) &&
    input.owner_password === input.owner_password_confirm
  );
}

export function normalisePhone(value: string): string {
  return value.replace(/[^\d+]/g, "");
}

export class RegistrationError extends Error {
  readonly status: number;
  readonly fieldErrors: FieldErrors;

  constructor(message: string, status: number, fieldErrors: FieldErrors = {}) {
    super(message);
    this.name = "RegistrationError";
    this.status = status;
    this.fieldErrors = fieldErrors;
  }
}

export async function registerCompany(
  input: CompanyRegistrationInput,
): Promise<RegistrationResult> {
  if (!API_BASE) {
    throw new RegistrationError("This page is not configured correctly.", 0);
  }

  // Send only fields the caller actually filled in; the API rejects unknown or
  // empty-string values for optional identifiers.
  const body: Record<string, unknown> = {
    legal_name: input.legal_name.trim(),
    contact_email: input.contact_email.trim().toLowerCase(),
    owner: {
      full_name: input.owner_full_name.trim(),
      email: input.owner_email.trim().toLowerCase(),
      // Sent once, over HTTPS, and stored server-side only as an Argon2 digest.
      // Never placed in a URL, a log, or browser storage.
      password: input.owner_password,
    },
  };
  if (input.contact_phone?.trim()) body.contact_phone = normalisePhone(input.contact_phone);
  if (input.cin?.trim()) body.cin = input.cin.trim().toUpperCase();
  if (input.pan?.trim()) body.pan = input.pan.trim().toUpperCase();
  if (input.gstin?.trim()) body.gstin = input.gstin.trim().toUpperCase();
  if (input.verified_domain?.trim())
    body.verified_domain = input.verified_domain.trim().toLowerCase().replace(/^www\./, "");

  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/v1/auth/register`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      cache: "no-store",
      credentials: "omit",
    });
  } catch {
    throw new RegistrationError(
      "We couldn't reach the service. Check your connection and try again.",
      0,
    );
  }

  const payload = await response.json().catch(() => null);

  if (!response.ok) {
    const error = (payload as { error?: { message?: string; details?: unknown } })?.error;

    if (response.status === 409) {
      // The API deliberately does not say WHICH identifier collided, so that
      // registration cannot be used to test whether a company is a customer.
      throw new RegistrationError(
        "A company with these details is already registered. If that's your " +
          "company, ask whoever registered it to invite you.",
        409,
      );
    }

    if (response.status === 429) {
      throw new RegistrationError(
        "Too many registration attempts from this network. Please try again later.",
        429,
      );
    }

    if (response.status === 422 && Array.isArray(error?.details)) {
      const fieldErrors: FieldErrors = {};
      // The API reports nested locations as "owner.password"; the form uses
      // flat keys, so they are mapped rather than silently dropped - an
      // unmapped error would leave the field unmarked and the person stuck.
      const FIELD_MAP: Record<string, keyof CompanyRegistrationInput> = {
        "owner.password": "owner_password",
        "owner.email": "owner_email",
        "owner.full_name": "owner_full_name",
      };
      for (const detail of error.details as { field?: string; reason?: string }[]) {
        if (!detail.field || !detail.reason) continue;
        const key =
          FIELD_MAP[detail.field] ??
          (detail.field as keyof CompanyRegistrationInput);
        fieldErrors[key] = detail.reason;
      }
      throw new RegistrationError(
        "Please check the highlighted fields.",
        422,
        fieldErrors,
      );
    }

    throw new RegistrationError(
      error?.message || "Registration failed. Please try again.",
      response.status,
    );
  }

  return payload as RegistrationResult;
}
