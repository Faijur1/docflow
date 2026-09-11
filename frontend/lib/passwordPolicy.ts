/**
 * Password requirements, mirrored from the backend.
 *
 * This is a copy of app/core/password_policy.py, and a copy is a liability: if
 * the two drift, someone sees a green checklist and then a server rejection.
 * The backend remains the authority - this exists only so a person gets an
 * answer as they type. When the Python rules change, change these with them.
 */

export const MIN_LENGTH = 12;
export const MAX_LENGTH = 256;

export interface Requirement {
  key: string;
  label: string;
  met: boolean;
}

// Deliberately broad: a narrow allowlist of "acceptable" symbols rejects
// perfectly good passwords typed on a keyboard layout we did not anticipate.
const SYMBOL = /[^A-Za-z0-9\s]/;

export function evaluatePassword(password: string): Requirement[] {
  return [
    {
      key: "length",
      label: `At least ${MIN_LENGTH} characters`,
      met: password.length >= MIN_LENGTH && password.length <= MAX_LENGTH,
    },
    { key: "upper", label: "An uppercase letter", met: /[A-Z]/.test(password) },
    { key: "lower", label: "A lowercase letter", met: /[a-z]/.test(password) },
    { key: "digit", label: "A number", met: /[0-9]/.test(password) },
    {
      key: "symbol",
      label: "A symbol, such as ! ? @ # or -",
      met: SYMBOL.test(password),
    },
  ];
}

export function passwordIsAcceptable(password: string): boolean {
  return evaluatePassword(password).every((r) => r.met);
}

export function unmetRequirements(password: string): string[] {
  return evaluatePassword(password)
    .filter((r) => !r.met)
    .map((r) => r.label);
}
