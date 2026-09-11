"use client";

/**
 * Password entry with a live requirement checklist and a confirm field.
 *
 * Shared by registration and password reset. The rules are identical in both
 * places, and a second copy would eventually disagree with the first.
 *
 * The checklist is the point: showing which rule is unmet lets someone fix it,
 * where a single "invalid password" leaves them guessing and retrying.
 */

import { useId, useState } from "react";

import { evaluatePassword } from "@/lib/passwordPolicy";

export function PasswordField({
  label = "Password",
  value,
  confirmValue,
  onChange,
  onConfirmChange,
  confirmError,
  onConfirmBlur,
  autoComplete = "new-password",
}: {
  label?: string;
  value: string;
  confirmValue: string;
  onChange: (value: string) => void;
  onConfirmChange: (value: string) => void;
  confirmError?: string;
  onConfirmBlur?: () => void;
  autoComplete?: string;
}) {
  const id = useId();
  const confirmId = useId();
  const [reveal, setReveal] = useState(false);

  const requirements = evaluatePassword(value);
  const allMet = requirements.every((r) => r.met);
  const matches = value.length > 0 && value === confirmValue;

  return (
    <div className="mt-5">
      <div className="flex items-baseline justify-between gap-3">
        <label htmlFor={id} className="block text-[15px] font-medium">
          {label}
        </label>
        <button
          type="button"
          onClick={() => setReveal((v) => !v)}
          className="text-[13px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
        >
          {reveal ? "Hide" : "Show"}
        </button>
      </div>

      <input
        id={id}
        type={reveal ? "text" : "password"}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        autoComplete={autoComplete}
        spellCheck={false}
        required
        aria-describedby={`${id}-requirements`}
        className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
      />

      <ul
        id={`${id}-requirements`}
        aria-live="polite"
        className="mt-3 space-y-1.5 rounded-md border border-line bg-canvas p-3"
      >
        {requirements.map((requirement) => (
          <li
            key={requirement.key}
            className={`flex items-start gap-2 text-[13px] leading-relaxed ${
              requirement.met ? "text-success" : "text-ink-muted"
            }`}
          >
            <span aria-hidden="true" className="mt-[1px] w-3.5 shrink-0">
              {requirement.met ? "✓" : "•"}
            </span>
            <span>
              {requirement.label}
              {/* Colour alone cannot carry the met/unmet distinction. */}
              <span className="sr-only">
                {requirement.met ? " - met" : " - still needed"}
              </span>
            </span>
          </li>
        ))}
      </ul>

      <div className="mt-4">
        <label htmlFor={confirmId} className="block text-[15px] font-medium">
          Confirm password
        </label>
        <input
          id={confirmId}
          type={reveal ? "text" : "password"}
          value={confirmValue}
          onChange={(event) => onConfirmChange(event.target.value)}
          onBlur={onConfirmBlur}
          autoComplete={autoComplete}
          spellCheck={false}
          required
          aria-invalid={confirmError ? true : undefined}
          aria-describedby={`${confirmId}-state`}
          className={`mt-2 w-full rounded-md border bg-surface px-3.5 py-2.5 text-[15px] ${
            confirmError ? "border-danger" : "border-line"
          }`}
        />
        <p
          id={`${confirmId}-state`}
          aria-live="polite"
          className={`mt-1.5 text-[13px] ${
            confirmError ? "text-danger" : matches ? "text-success" : "text-ink-faint"
          }`}
        >
          {confirmError
            ? confirmError
            : matches && allMet
              ? "Passwords match."
              : confirmValue.length > 0 && !matches
                ? "Both passwords must match."
                : ""}
        </p>
      </div>
    </div>
  );
}
