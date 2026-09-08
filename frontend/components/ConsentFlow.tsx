"use client";

/**
 * The consent flow as an explicit state machine.
 *
 *   loading -> notice -> verify -> granted | withdrawn | declined
 *                 \                    /
 *                  \-> (decline) -----/
 *                       (still requires the OTP: otherwise anyone holding the
 *                        link could cancel someone else's transfer)
 *
 * Terminal failures - an invalid, expired or already-answered link - replace the
 * whole screen, because there is nothing useful the employee can do on the form
 * underneath. Recoverable failures - a wrong code, a send limit - stay inline on
 * the step where they happened.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { NoticeStep } from "@/components/NoticeStep";
import {
  DeclinedOutcome,
  GrantedOutcome,
  WithdrawnOutcome,
} from "@/components/OutcomeStep";
import { VerifyStep } from "@/components/VerifyStep";
import { Button, Card, Notice, PageTitle, Prose, Skeleton } from "@/components/ui";
import {
  ConsentApiError,
  fetchNotice,
  sendOtp,
  submitDecision,
} from "@/lib/api";
import {
  isConsentRecord,
  type ConsentNotice,
  type ConsentRecord,
  type DocumentType,
} from "@/lib/types";

type Stage =
  | { name: "loading" }
  | { name: "fatal"; error: ConsentApiError }
  | { name: "notice" }
  | { name: "verify" }
  | { name: "granted"; record: ConsentRecord }
  | { name: "withdrawn"; record: ConsentRecord }
  | { name: "declined" };

/** Failures that leave nothing to interact with, so the screen is replaced. */
const FATAL_KINDS = new Set([
  "invalid_link",
  "expired_link",
  "already_answered",
  "otp_locked",
]);

export function ConsentFlow({ token }: { token: string }) {
  const [stage, setStage] = useState<Stage>({ name: "loading" });
  const [notice, setNotice] = useState<ConsentNotice | null>(null);
  const [scope, setScope] = useState<DocumentType[]>([]);
  const [decision, setDecision] = useState<"grant" | "decline">("grant");
  const [inlineError, setInlineError] = useState<string | null>(null);
  const [sendsRemaining, setSendsRemaining] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [resending, setResending] = useState(false);

  // Focus lands on the heading whenever the stage changes, so a screen reader
  // user is told where they now are instead of being left on a stale control.
  const headingAnchor = useRef<HTMLDivElement>(null);

  const isWithdrawal = notice?.purpose === "withdrawal";

  const handleFailure = useCallback((error: unknown) => {
    const apiError =
      error instanceof ConsentApiError
        ? error
        : new ConsentApiError("Something went wrong. Please try again.", 0, "server", true);

    if (FATAL_KINDS.has(apiError.kind)) {
      setStage({ name: "fatal", error: apiError });
      setInlineError(null);
    } else {
      setInlineError(apiError.message);
    }
  }, []);

  // --- load the notice ----------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const data = await fetchNotice(token);
        if (cancelled) return;
        setNotice(data);
        setStage({ name: "notice" });
      } catch (error) {
        if (!cancelled) handleFailure(error);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [token, handleFailure]);

  useEffect(() => {
    headingAnchor.current?.focus();
  }, [stage.name]);

  // --- actions ------------------------------------------------------------

  const goToVerify = async (chosen: DocumentType[], intent: "grant" | "decline") => {
    setBusy(true);
    setInlineError(null);
    setScope(chosen);
    setDecision(intent);
    try {
      const result = await sendOtp(token);
      setSendsRemaining(result.sends_remaining);
      setStage({ name: "verify" });
    } catch (error) {
      handleFailure(error);
    } finally {
      setBusy(false);
    }
  };

  const resendOtp = async () => {
    setResending(true);
    setInlineError(null);
    try {
      const result = await sendOtp(token);
      setSendsRemaining(result.sends_remaining);
    } catch (error) {
      handleFailure(error);
    } finally {
      setResending(false);
    }
  };

  const confirm = async (otp: string) => {
    setBusy(true);
    setInlineError(null);
    try {
      const result = await submitDecision(token, {
        otp,
        decision,
        // A refusal sends no scope at all; the backend reads an absent
        // selection as "nothing agreed", which is what a refusal means.
        scopeDocuments: decision === "grant" && !isWithdrawal ? scope : undefined,
      });

      if (isConsentRecord(result)) {
        setStage(
          result.kind === "withdrawal"
            ? { name: "withdrawn", record: result }
            : { name: "granted", record: result },
        );
      } else {
        setStage({ name: "declined" });
      }
    } catch (error) {
      handleFailure(error);
    } finally {
      setBusy(false);
    }
  };

  // --- render -------------------------------------------------------------

  const anchor = (
    <div ref={headingAnchor} tabIndex={-1} className="outline-none" aria-hidden="true" />
  );

  if (stage.name === "loading") {
    return (
      <>
        {anchor}
        <Skeleton />
      </>
    );
  }

  if (stage.name === "fatal") {
    return (
      <>
        {anchor}
        <FatalScreen error={stage.error} />
      </>
    );
  }

  if (!notice) {
    return (
      <>
        {anchor}
        <Skeleton />
      </>
    );
  }

  return (
    <>
      {anchor}

      {stage.name === "notice" && (
        <>
          {inlineError && (
            <div className="mb-5">
              <Notice tone="error" live>
                {inlineError}
              </Notice>
            </div>
          )}
          <NoticeStep
            notice={notice}
            busy={busy}
            onContinue={(chosen) => goToVerify(chosen, "grant")}
            onDecline={() => goToVerify([], "decline")}
          />
        </>
      )}

      {stage.name === "verify" && (
        <VerifyStep
          destination={notice.otp_destination}
          scope={decision === "grant" ? scope : []}
          intent={decision}
          isWithdrawal={Boolean(isWithdrawal)}
          sendsRemaining={sendsRemaining}
          error={inlineError}
          busy={busy}
          resending={resending}
          onSubmit={confirm}
          onResend={resendOtp}
          onBack={() => {
            setInlineError(null);
            setStage({ name: "notice" });
          }}
        />
      )}

      {stage.name === "granted" && (
        <GrantedOutcome
          record={stage.record}
          fromCompany={notice.from_company}
          toCompany={notice.to_company}
        />
      )}

      {stage.name === "withdrawn" && (
        <WithdrawnOutcome
          record={stage.record}
          fromCompany={notice.from_company}
          toCompany={notice.to_company}
        />
      )}

      {stage.name === "declined" && (
        <DeclinedOutcome
          fromCompany={notice.from_company}
          toCompany={notice.to_company}
          isWithdrawalAbandoned={Boolean(isWithdrawal)}
        />
      )}
    </>
  );
}

function FatalScreen({ error }: { error: ConsentApiError }) {
  const guidance: Record<string, string> = {
    invalid_link:
      "If you followed a link from an email, it may have been replaced by a newer request. Check for a more recent message.",
    expired_link:
      "Consent links are short-lived for your security. Ask the employer who contacted you to send a new request.",
    already_answered:
      "Your earlier answer has been recorded and cannot be changed here. If you want to withdraw consent you previously gave, you can start a withdrawal.",
    otp_locked:
      "This link has been disabled after too many incorrect codes. Ask the employer who contacted you to send a new request.",
  };

  return (
    <div className="space-y-5">
      <PageTitle>{error.message}</PageTitle>
      <Prose>{guidance[error.kind] ?? "Please try again later."}</Prose>

      <Card>
        <p className="text-[14px] leading-relaxed text-ink-muted">
          Nothing has been shared. No documents are transferred unless you
          approve a request and confirm it with a code sent to you.
        </p>
      </Card>

      {error.kind === "already_answered" && (
        <a
          href="/consent/withdraw"
          className="inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
        >
          Withdraw consent you gave earlier
        </a>
      )}

      {error.canRetry && (
        <Button variant="secondary" onClick={() => window.location.reload()}>
          Try again
        </Button>
      )}
    </div>
  );
}
