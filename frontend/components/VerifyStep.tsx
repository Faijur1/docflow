"use client";

/**
 * Step 2 - prove it is really the employee, then record the decision.
 *
 * A single text input rather than six separate boxes. Split-box OTP inputs are
 * a common pattern and a poor one for accessibility: they announce as six
 * unrelated fields, break paste, and confuse screen reader users about where
 * they are. One input with inputMode="numeric" and autoComplete="one-time-code"
 * lets iOS and Android offer the code from the message automatically.
 */

import { useEffect, useId, useRef, useState } from "react";

import { Button, Card, Notice, PageTitle, Prose } from "@/components/ui";
import type { DocumentType } from "@/lib/types";
import { DOCUMENT_LABELS } from "@/lib/types";

const OTP_LENGTH = 6;

/**
 * The confirm button must say what the employee actually chose. Labelling the
 * refusal path "Approve and share" would show someone declining a button that
 * claims they are approving - unacceptable on a consent interface.
 */
function confirmLabel(intent: "grant" | "decline", isWithdrawal: boolean): string {
  if (intent === "decline") {
    return isWithdrawal ? "Keep my consent" : "Confirm refusal";
  }
  return isWithdrawal ? "Withdraw consent" : "Approve and share";
}

function actionSummary(intent: "grant" | "decline", isWithdrawal: boolean): string {
  if (intent === "decline") {
    return isWithdrawal
      ? "Your existing consent will be left unchanged."
      : "No documents will be shared.";
  }
  return isWithdrawal
    ? "Your consent will be withdrawn."
    : "Only the documents you selected will be shared.";
}

export function VerifyStep({
  destination,
  scope,
  intent,
  isWithdrawal,
  sendsRemaining,
  error,
  busy,
  resending,
  onSubmit,
  onResend,
  onBack,
}: {
  destination: string;
  scope: DocumentType[];
  /** What the employee chose on the previous step. */
  intent: "grant" | "decline";
  isWithdrawal: boolean;
  sendsRemaining: number | null;
  error: string | null;
  busy: boolean;
  resending: boolean;
  onSubmit: (otp: string) => void;
  onResend: () => void;
  onBack: () => void;
}) {
  const [otp, setOtp] = useState("");
  const inputId = useId();
  const inputRef = useRef<HTMLInputElement>(null);

  // Move focus to the code field as the step appears, so a keyboard or screen
  // reader user lands on the thing they need to do next.
  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  const complete = otp.length === OTP_LENGTH;

  const handleChange = (value: string) => {
    // Accept only digits, and tolerate spaces or hyphens from a paste.
    setOtp(value.replace(/\D/g, "").slice(0, OTP_LENGTH));
  };

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <PageTitle>Confirm it&rsquo;s you</PageTitle>
        <Prose>
          We&rsquo;ve emailed a {OTP_LENGTH}-digit code to {destination}. Enter it
          below to confirm. {actionSummary(intent, isWithdrawal)}
        </Prose>
      </div>

      {!isWithdrawal && scope.length > 0 && (
        <Card>
          <h2 className="text-[15px] font-semibold tracking-tight">
            You are about to share
          </h2>
          <ul className="mt-2.5 space-y-1.5">
            {scope.map((doc) => (
              <li key={doc} className="flex items-start gap-2 text-[15px]">
                <span aria-hidden="true" className="mt-[3px] text-success">
                  &#10003;
                </span>
                <span>{DOCUMENT_LABELS[doc] ?? doc}</span>
              </li>
            ))}
          </ul>
          <button
            type="button"
            onClick={onBack}
            className="mt-3 text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
          >
            Change what you share
          </button>
        </Card>
      )}

      <Card>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (complete && !busy) onSubmit(otp);
          }}
        >
          <label htmlFor={inputId} className="block text-[15px] font-medium">
            {OTP_LENGTH}-digit code
          </label>
          <p id={`${inputId}-hint`} className="mt-1 text-[13px] text-ink-muted">
            Check your email. The code expires shortly after it is sent.
          </p>

          <input
            ref={inputRef}
            id={inputId}
            name="otp"
            type="text"
            inputMode="numeric"
            autoComplete="one-time-code"
            // Browsers and password managers must not retain a second factor.
            autoCorrect="off"
            spellCheck={false}
            maxLength={OTP_LENGTH}
            value={otp}
            onChange={(event) => handleChange(event.target.value)}
            aria-describedby={`${inputId}-hint`}
            aria-invalid={error ? true : undefined}
            className="mt-3 w-full rounded-md border border-line bg-surface px-4 py-3 text-center font-mono text-[26px] tracking-[0.4em] text-ink placeholder:tracking-normal placeholder:font-sans placeholder:text-[15px] placeholder:text-ink-faint"
            placeholder="Enter the code"
          />

          {error && (
            <div className="mt-3">
              <Notice tone="error" live>
                {error}
              </Notice>
            </div>
          )}

          <div className="mt-5 flex flex-col gap-3 sm:flex-row">
            <Button type="submit" disabled={!complete} busy={busy}>
              {confirmLabel(intent, isWithdrawal)}
            </Button>
            <Button variant="secondary" onClick={onBack} disabled={busy}>
              Go back
            </Button>
          </div>
        </form>
      </Card>

      <Card>
        <h2 className="text-[15px] font-semibold tracking-tight">
          Didn&rsquo;t get the code?
        </h2>
        <p className="mt-1.5 text-[14px] leading-relaxed text-ink-muted">
          Check your spam folder. If it still hasn&rsquo;t arrived, you can send a
          new one
          {sendsRemaining !== null && sendsRemaining >= 0 && (
            <>
              {" "}&mdash;{" "}
              {sendsRemaining === 0
                ? "you have used all your attempts for this request"
                : `${sendsRemaining} ${sendsRemaining === 1 ? "attempt" : "attempts"} remaining`}
            </>
          )}
          .
        </p>
        <div className="mt-3">
          <Button
            variant="secondary"
            onClick={onResend}
            busy={resending}
            disabled={sendsRemaining === 0 || busy}
          >
            Send a new code
          </Button>
        </div>
      </Card>

      <p className="text-[13px] leading-relaxed text-ink-faint">
        Nobody from DocFlow or from either employer will ever ask you for this
        code. If you did not expect this request, close this page &mdash; nothing
        is shared without the code.
      </p>
    </div>
  );
}
