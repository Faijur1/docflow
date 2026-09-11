"use client";

/**
 * Request a password reset link.
 *
 * The confirmation screen deliberately does NOT say whether an account was
 * found. It cannot: the API answers identically either way, so that this form
 * cannot be used to test who has an account here. The wording is written to be
 * genuinely useful under that constraint - it tells someone what to check if no
 * email arrives, rather than leaving them waiting.
 *
 * Works for company users and platform admins alike; one flow means the form
 * also cannot reveal which kind an address is.
 */

import { useId, useState } from "react";

import { Button, Card, Notice, Page, PageTitle, Prose } from "@/components/ui";
import { PortalError, requestPasswordReset } from "@/lib/portal";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const emailId = useId();

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await requestPasswordReset(email.trim());
      setSent(true);
    } catch (caught) {
      // A rate limit is the one failure worth distinguishing: it is actionable
      // ("wait"), where anything else would only hint at whether the address
      // exists.
      setError(
        caught instanceof PortalError && caught.status === 429
          ? caught.message
          : "We could not send the email just now. Please try again shortly.",
      );
    } finally {
      setBusy(false);
    }
  };

  if (sent) {
    return (
      <Page>
        <div className="space-y-5">
          <PageTitle>Check your email</PageTitle>
          <Prose>
            If that address has an account, we have sent a link to choose a new
            password. The link works once and expires shortly.
          </Prose>

          <Notice tone="info" title="If nothing arrives">
            Check your spam folder first. If it still has not appeared, the
            address may not have an account &mdash; for security we do not
            confirm either way. Try the address you signed up with.
          </Notice>

          <Card>
            <p className="text-[14px] leading-relaxed text-ink-muted">
              Choosing a new password also signs you out on every device.
            </p>
          </Card>

          <a
            href="/login"
            className="inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
          >
            Back to sign in
          </a>
        </div>
      </Page>
    );
  }

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>Reset your password</PageTitle>
          <Prose>
            Enter the address you sign in with and we will email you a link to
            choose a new password.
          </Prose>
        </div>

        <Card>
          <form onSubmit={submit} noValidate>
            <label htmlFor={emailId} className="block text-[15px] font-medium">
              Email address
            </label>
            <input
              id={emailId}
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              autoComplete="username"
              spellCheck={false}
              required
              className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
            />

            {error && (
              <div className="mt-4">
                <Notice tone="error" live>
                  {error}
                </Notice>
              </div>
            )}

            <div className="mt-6">
              <Button type="submit" busy={busy} disabled={!email.trim()}>
                Email me a reset link
              </Button>
            </div>
          </form>
        </Card>

        <a
          href="/login"
          className="inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
        >
          Back to sign in
        </a>
      </div>
    </Page>
  );
}
