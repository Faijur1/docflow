"use client";

/**
 * Company registration.
 *
 * Three states: the form, the submission, and a success screen that has to
 * carry two awkward truths at once -
 *
 *   1. Here is an API key, shown exactly once and never retrievable again.
 *   2. It will not work yet, because your company is not verified.
 *
 * Both are stated plainly and up front. A company that does not realise it is
 * gated will wire up the key, get a 401, and file a support ticket; a company
 * that does not realise the key is unrepeatable will close the tab and lose it.
 */

import { useId, useState } from "react";

import {
  Button,
  Card,
  Notice,
  Page,
  PageTitle,
  Prose,
  SectionTitle,
} from "@/components/ui";
import { evaluatePassword } from "@/lib/passwordPolicy";
import {
  RegistrationError,
  canSubmit,
  registerCompany,
  validateAll,
  validateField,
  type CompanyRegistrationInput,
  type FieldErrors,
  type RegistrationResult,
} from "@/lib/registration";

const EMPTY: CompanyRegistrationInput = {
  legal_name: "",
  contact_email: "",
  contact_phone: "",
  cin: "",
  pan: "",
  gstin: "",
  verified_domain: "",
  owner_full_name: "",
  owner_email: "",
  owner_password: "",
  owner_password_confirm: "",
};

export default function RegisterPage() {
  const [values, setValues] = useState<CompanyRegistrationInput>(EMPTY);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<RegistrationResult | null>(null);

  const set = (field: keyof CompanyRegistrationInput, value: string) => {
    setValues((v) => ({ ...v, [field]: value }));
    if (touched[field]) {
      setErrors((e) => ({ ...e, [field]: validateField(field, value) }));
    }
  };

  const blur = (field: keyof CompanyRegistrationInput) => {
    setTouched((t) => ({ ...t, [field]: true }));
    setErrors((e) => ({ ...e, [field]: validateField(field, values[field] ?? "") }));
  };

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setFormError(null);

    const found = validateAll(values);
    const hasErrors = Object.values(found).some(Boolean);
    if (hasErrors) {
      setErrors(found);
      setTouched(Object.fromEntries(Object.keys(values).map((k) => [k, true])));
      setFormError("Please correct the highlighted fields.");
      return;
    }

    setBusy(true);
    try {
      setResult(await registerCompany(values));
    } catch (caught) {
      if (caught instanceof RegistrationError) {
        setFormError(caught.message);
        if (Object.keys(caught.fieldErrors).length) {
          setErrors((e) => ({ ...e, ...caught.fieldErrors }));
        }
      } else {
        setFormError("Registration failed. Please try again.");
      }
    } finally {
      setBusy(false);
    }
  };

  if (result) {
    return <RegistrationComplete result={result} />;
  }

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>Register your company</PageTitle>
          <Prose>
            DocFlow moves employment documents between employers with the
            employee&rsquo;s consent. Registration takes a minute; we verify each
            company before it can send or receive anything.
          </Prose>
        </div>

        <Card>
          <form onSubmit={submit} noValidate>
            <SectionTitle>Company details</SectionTitle>

            <Field
              label="Registered legal name"
              hint="Exactly as it appears on your incorporation certificate."
              value={values.legal_name}
              error={touched.legal_name ? errors.legal_name : undefined}
              onChange={(v) => set("legal_name", v)}
              onBlur={() => blur("legal_name")}
              required
              autoComplete="organization"
            />

            <Field
              label="HR contact email"
              hint="Where we send verification updates and transfer notifications."
              type="email"
              value={values.contact_email}
              error={touched.contact_email ? errors.contact_email : undefined}
              onChange={(v) => set("contact_email", v)}
              onBlur={() => blur("contact_email")}
              required
              autoComplete="email"
            />

            <Field
              label="HR contact phone"
              hint="Optional. Include the country code, e.g. +919876543210."
              type="tel"
              value={values.contact_phone ?? ""}
              error={touched.contact_phone ? errors.contact_phone : undefined}
              onChange={(v) => set("contact_phone", v)}
              onBlur={() => blur("contact_phone")}
              autoComplete="tel"
            />

            <Field
              label="Company domain"
              hint="Optional. Used to recognise colleagues signing up with a work email."
              value={values.verified_domain ?? ""}
              error={touched.verified_domain ? errors.verified_domain : undefined}
              onChange={(v) => set("verified_domain", v)}
              onBlur={() => blur("verified_domain")}
              placeholder="example.com"
            />

            <div className="mt-7 border-t border-line pt-6">
              <SectionTitle>Your account</SectionTitle>
              <p className="mt-1.5 text-[14px] leading-relaxed text-ink-muted">
                This is the account you will sign in with. You become the owner
                and can add colleagues later.
              </p>

              <Field
                label="Your full name"
                value={values.owner_full_name}
                error={touched.owner_full_name ? errors.owner_full_name : undefined}
                onChange={(v) => set("owner_full_name", v)}
                onBlur={() => blur("owner_full_name")}
                required
                autoComplete="name"
              />

              <Field
                label="Your email"
                hint="You will sign in with this address."
                type="email"
                value={values.owner_email}
                error={touched.owner_email ? errors.owner_email : undefined}
                onChange={(v) => set("owner_email", v)}
                onBlur={() => blur("owner_email")}
                required
                autoComplete="username"
              />

              <PasswordField
                value={values.owner_password}
                confirmValue={values.owner_password_confirm}
                onChange={(v) => set("owner_password", v)}
                onConfirmChange={(v) => set("owner_password_confirm", v)}
                confirmError={
                  touched.owner_password_confirm
                    ? errors.owner_password_confirm
                    : undefined
                }
                onConfirmBlur={() => blur("owner_password_confirm")}
              />
            </div>

            <div className="mt-7 border-t border-line pt-6">
              <SectionTitle>Registration identifiers</SectionTitle>
              <p className="mt-1.5 text-[14px] leading-relaxed text-ink-muted">
                All optional here, but we cannot verify your company without at
                least one. Providing them now avoids a delay.
              </p>

              <Field
                label="CIN"
                hint="Corporate Identification Number, 21 characters."
                value={values.cin ?? ""}
                error={touched.cin ? errors.cin : undefined}
                onChange={(v) => set("cin", v.toUpperCase())}
                onBlur={() => blur("cin")}
                placeholder="U72900KA2015PTC082988"
                mono
              />

              <Field
                label="PAN"
                hint="Permanent Account Number."
                value={values.pan ?? ""}
                error={touched.pan ? errors.pan : undefined}
                onChange={(v) => set("pan", v.toUpperCase())}
                onBlur={() => blur("pan")}
                placeholder="AAAAA9999A"
                mono
              />

              <Field
                label="GSTIN"
                hint="GST Identification Number, 15 characters."
                value={values.gstin ?? ""}
                error={touched.gstin ? errors.gstin : undefined}
                onChange={(v) => set("gstin", v.toUpperCase())}
                onBlur={() => blur("gstin")}
                placeholder="29AAAAA9999A1Z5"
                mono
              />
            </div>

            {formError && (
              <div className="mt-5">
                <Notice tone="error" live>
                  {formError}
                </Notice>
              </div>
            )}

            <div className="mt-6">
              <Button type="submit" busy={busy} disabled={!canSubmit(values)}>
                Register company
              </Button>
            </div>
          </form>
        </Card>

        <Notice tone="info" title="What happens next">
          We review each registration before enabling it. Until then you can sign
          in, but no transfers can be created or received.
        </Notice>
      </div>
    </Page>
  );
}

// -----------------------------------------------------------------------------

function RegistrationComplete({ result }: { result: RegistrationResult }) {
  const [copied, setCopied] = useState(false);
  const key = result.initial_key.plaintext_key;

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(key);
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch {
      setCopied(false);
    }
  };

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>{result.company.legal_name} is registered</PageTitle>
          <Prose>
            Two things to deal with before you close this page.
          </Prose>
        </div>

        <Notice tone="warning" title="1. Save this API key now">
          This is the only time it is shown. We store only a hash of it, so it
          cannot be recovered or re-sent &mdash; if you lose it, you will need to
          issue a new one.
        </Notice>

        <Card>
          <SectionTitle>Your API key</SectionTitle>
          <p className="mt-1.5 text-[14px] leading-relaxed text-ink-muted">
            For your HR system integration. Treat it like a password: store it in
            a secrets manager, never in source control.
          </p>
          <div className="mt-3 rounded-md border border-line bg-canvas p-3">
            <code className="block break-all font-mono text-[13px] leading-relaxed">
              {key}
            </code>
          </div>
          <div className="mt-3">
            <Button variant="secondary" onClick={copy}>
              {copied ? "Copied" : "Copy key"}
            </Button>
          </div>
          <p className="mt-3 text-[13px] text-ink-faint" aria-live="polite">
            {copied ? "Key copied to your clipboard." : ""}
          </p>
        </Card>

        <Notice tone="info" title="2. This key will not work yet">
          Your company is <strong>pending verification</strong>. Until we approve
          it, the key returns an authentication error by design &mdash; that gate
          is what stops an unvetted company from receiving anyone&rsquo;s
          documents.
        </Notice>

        <Card>
          <SectionTitle>What we do next</SectionTitle>
          <ol className="mt-3 space-y-3 text-[15px] leading-relaxed text-ink-muted">
            <li className="flex gap-3">
              <span className="font-semibold text-ink">1.</span>
              <span>
                We check your registration identifiers against public records.
              </span>
            </li>
            <li className="flex gap-3">
              <span className="font-semibold text-ink">2.</span>
              <span>
                We email {result.company.contact_email} with the outcome. If we
                cannot verify your company, we say why and what to send.
              </span>
            </li>
            <li className="flex gap-3">
              <span className="font-semibold text-ink">3.</span>
              <span>
                Once approved, the same key starts working. Nothing to re-issue.
              </span>
            </li>
          </ol>
        </Card>

        <Card>
          <SectionTitle>Your sign-in account</SectionTitle>
          <p className="mt-1.5 text-[14px] leading-relaxed text-ink-muted">
            You can sign in now with the password you just chose, though there
            is little to do until your company is verified.
          </p>
          <dl className="mt-3 space-y-2">
            <div className="flex flex-col gap-0.5 sm:flex-row sm:gap-4">
              <dt className="w-32 shrink-0 text-[13px] font-medium uppercase tracking-wide text-ink-faint">
                Email
              </dt>
              <dd className="text-[14px]">{result.owner.email}</dd>
            </div>
            <div className="flex flex-col gap-0.5 sm:flex-row sm:gap-4">
              <dt className="w-32 shrink-0 text-[13px] font-medium uppercase tracking-wide text-ink-faint">
                Role
              </dt>
              <dd className="text-[14px]">{result.owner.role}</dd>
            </div>
          </dl>
          <a
            href="/login"
            className="mt-4 inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
          >
            Go to sign in
          </a>
        </Card>

        <Card>
          <SectionTitle>Your company reference</SectionTitle>
          <p className="mt-1.5 text-[14px] text-ink-muted">
            Quote this if you contact us about your registration.
          </p>
          <code className="mt-2 block break-all font-mono text-[14px]">
            {result.company.id}
          </code>
        </Card>
      </div>
    </Page>
  );
}

function PasswordField({
  value,
  confirmValue,
  onChange,
  onConfirmChange,
  confirmError,
  onConfirmBlur,
}: {
  value: string;
  confirmValue: string;
  onChange: (value: string) => void;
  onConfirmChange: (value: string) => void;
  confirmError?: string;
  onConfirmBlur: () => void;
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
          Password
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
        autoComplete="new-password"
        spellCheck={false}
        required
        aria-describedby={`${id}-requirements`}
        className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
      />

      {/* The checklist is the point: show which rule is unmet, rather than a
          single "invalid password" nobody can act on. */}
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
          autoComplete="new-password"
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

function Field({
  label,
  hint,
  value,
  error,
  onChange,
  onBlur,
  type = "text",
  required = false,
  placeholder,
  autoComplete,
  mono = false,
}: {
  label: string;
  hint?: string;
  value: string;
  error?: string;
  onChange: (value: string) => void;
  onBlur: () => void;
  type?: string;
  required?: boolean;
  placeholder?: string;
  autoComplete?: string;
  mono?: boolean;
}) {
  const id = useId();

  return (
    <div className="mt-5">
      <label htmlFor={id} className="block text-[15px] font-medium">
        {label}
        {!required && <span className="ml-1.5 text-[13px] font-normal text-ink-faint">optional</span>}
      </label>
      {hint && (
        <p id={`${id}-hint`} className="mt-1 text-[13px] leading-relaxed text-ink-muted">
          {hint}
        </p>
      )}
      <input
        id={id}
        type={type}
        value={value}
        required={required}
        placeholder={placeholder}
        autoComplete={autoComplete}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
        onBlur={onBlur}
        aria-describedby={[hint ? `${id}-hint` : null, error ? `${id}-error` : null]
          .filter(Boolean)
          .join(" ") || undefined}
        aria-invalid={error ? true : undefined}
        className={`mt-2 w-full rounded-md border bg-surface px-3.5 py-2.5 text-[15px] ${
          mono ? "font-mono text-[14px]" : ""
        } ${error ? "border-danger" : "border-line"}`}
      />
      {error && (
        <p id={`${id}-error`} role="alert" className="mt-1.5 text-[13px] text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
