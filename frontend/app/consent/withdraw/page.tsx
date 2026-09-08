"use client";

/**
 * Employee-initiated withdrawal.
 *
 * DPDP s.6(6) requires withdrawal to be as easy as giving consent, so this is a
 * two-field form reachable without a link, not a support request. It issues a
 * fresh withdrawal token by email; the employee then completes it through the
 * same consent page they already know.
 *
 * The response is deliberately identical whether or not the details match, so
 * this form cannot be used to test whether a given person had a transfer with a
 * given employer. The backend enforces that too - this mirrors it in the UI.
 */

import { useId, useState } from "react";

import { Button, Card, Notice, Page, PageTitle, Prose, SectionTitle } from "@/components/ui";
import { ConsentApiError, requestWithdrawal } from "@/lib/api";

export default function WithdrawPage() {
  const [transferId, setTransferId] = useState("");
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);

  const transferFieldId = useId();
  const emailFieldId = useId();

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await requestWithdrawal({ transferId: transferId.trim(), email: email.trim() });
      setSent(true);
    } catch (caught) {
      const apiError =
        caught instanceof ConsentApiError
          ? caught
          : new ConsentApiError("Something went wrong. Please try again.", 0, "server");

      // A "not found" here must not confirm or deny that the transfer exists,
      // so it is reported the same way as a successful request.
      if (apiError.kind === "invalid_link") {
        setSent(true);
      } else {
        setError(apiError.message);
      }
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
            If those details match an active consent, we have emailed you a link
            to confirm the withdrawal. Open it and enter the code we send to
            finish.
          </Prose>
          <Notice tone="info">
            For your security we do not confirm whether a matching record exists.
            If no email arrives within a few minutes, check the details and your
            spam folder.
          </Notice>
        </div>
      </Page>
    );
  }

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>Withdraw your consent</PageTitle>
          <Prose>
            You can withdraw consent at any time, without giving a reason. We
            will email you a link to confirm it is really you.
          </Prose>
        </div>

        <Notice tone="warning" title="What withdrawing does">
          Withdrawing stops any transfer that has not already completed. It
          cannot recall documents that have already been delivered.
        </Notice>

        <Card>
          <form onSubmit={submit} noValidate>
            <SectionTitle>Your details</SectionTitle>

            <div className="mt-4">
              <label htmlFor={transferFieldId} className="block text-[15px] font-medium">
                Request reference
              </label>
              <p id={`${transferFieldId}-hint`} className="mt-1 text-[13px] text-ink-muted">
                The reference from the email you received about this transfer.
              </p>
              <input
                id={transferFieldId}
                name="transfer_id"
                type="text"
                required
                value={transferId}
                onChange={(event) => setTransferId(event.target.value)}
                aria-describedby={`${transferFieldId}-hint`}
                autoComplete="off"
                spellCheck={false}
                className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 font-mono text-[14px]"
                placeholder="00000000-0000-0000-0000-000000000000"
              />
            </div>

            <div className="mt-5">
              <label htmlFor={emailFieldId} className="block text-[15px] font-medium">
                Your email address
              </label>
              <p id={`${emailFieldId}-hint`} className="mt-1 text-[13px] text-ink-muted">
                The address the original consent request was sent to.
              </p>
              <input
                id={emailFieldId}
                name="email"
                type="email"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                aria-describedby={`${emailFieldId}-hint`}
                autoComplete="email"
                spellCheck={false}
                className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
                placeholder="you@example.com"
              />
            </div>

            {error && (
              <div className="mt-4">
                <Notice tone="error" live>
                  {error}
                </Notice>
              </div>
            )}

            <div className="mt-6">
              <Button
                type="submit"
                busy={busy}
                disabled={!transferId.trim() || !email.trim()}
              >
                Email me a withdrawal link
              </Button>
            </div>
          </form>
        </Card>

        <a
          href="/"
          className="inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
        >
          Back to the start
        </a>
      </div>
    </Page>
  );
}
