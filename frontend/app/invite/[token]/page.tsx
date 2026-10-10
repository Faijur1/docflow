"use client";

/**
 * Accepting an invitation.
 *
 * THE PERSON HERE HAS NO ACCOUNT
 * ------------------------------
 * Everything on this page is driven by a token from an email. There is no
 * session, and finishing does not create one - accepting proves the address is
 * theirs, which is a smaller claim than being signed in. They sign in normally
 * afterwards, with the password they just chose.
 *
 * TWO STEPS, AND THE SECOND IS THE REAL ONE
 * -----------------------------------------
 * The link shows somebody opened an email that was sent to that address. The
 * code shows the mailbox is still theirs at the moment a credential is created.
 * The account does not exist until the code is accepted, so abandoning this
 * page halfway leaves nothing behind and the address can be invited again.
 *
 * WHY A RELOAD DOES NOT START OVER
 * --------------------------------
 * `awaiting_code` tells us a password was already set and a code already sent.
 * Without it, someone who refreshed after receiving the code would be asked for
 * a password again, and setting one would send a second code - making the first
 * one they are holding stop working.
 */

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { PasswordField } from "@/components/PasswordField";
import {
  Button,
  Card,
  DetailRow,
  Notice,
  Page,
  PageTitle,
  Prose,
  SectionTitle,
  Skeleton,
} from "@/components/ui";
import {
  PortalError,
  confirmInvite,
  describeInvite,
  setInvitePassword,
  type InviteDetails,
} from "@/lib/portal";

type Stage = "loading" | "password" | "code" | "done" | "unusable";

export default function AcceptInvitePage() {
  const params = useParams<{ token: string }>();
  const token = params.token;

  const [stage, setStage] = useState<Stage>("loading");
  const [invite, setInvite] = useState<InviteDetails | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [otp, setOtp] = useState("");

  const load = useCallback(async () => {
    try {
      const details = await describeInvite(token);
      setInvite(details);
      setStage(details.awaiting_code ? "code" : "password");
    } catch (caught) {
      // One message for expired, used, superseded and never-existed. The API
      // answers the same way for all of them on purpose, and the page must
      // not invent a distinction the API refused to make.
      setError(
        caught instanceof PortalError
          ? caught.message
          : "That invitation link could not be checked.",
      );
      setStage("unusable");
    }
  }, [token]);

  useEffect(() => {
    void load();
  }, [load]);

  async function submitPassword() {
    if (password !== confirm) {
      setError("Those passwords do not match.");
      return;
    }
    setError(null);
    setBusy(true);
    try {
      await setInvitePassword(token, password);
      setStage("code");
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "That password could not be set.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function submitCode() {
    setError(null);
    setBusy(true);
    try {
      await confirmInvite(token, otp.trim());
      setStage("done");
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "That code could not be checked.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (stage === "loading") {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  if (stage === "unusable") {
    return (
      <Page>
        <div className="space-y-4">
          <PageTitle>This invitation cannot be used</PageTitle>
          <Notice tone="error">{error}</Notice>
          <Prose>
            <p>
              Invitations expire, and can only be used once. Ask whoever invited
              you to send a new one.
            </p>
          </Prose>
          <Link
            href="/login"
            className="inline-block text-[14px] font-medium text-accent underline underline-offset-4"
          >
            Already have an account? Sign in
          </Link>
        </div>
      </Page>
    );
  }

  if (stage === "done") {
    return (
      <Page>
        <div className="space-y-4">
          <PageTitle>Your account is ready</PageTitle>
          <Notice tone="success" live>
            You can now sign in as {invite?.email}.
          </Notice>
          <Prose>
            <p>
              We did not sign you in automatically. Use the password you just
              chose.
            </p>
          </Prose>
          <Link
            href="/login"
            className="inline-flex min-h-[44px] items-center justify-center rounded-md bg-accent px-4 py-2.5 text-[15px] font-medium text-white hover:bg-accent-hover"
          >
            Sign in
          </Link>
        </div>
      </Page>
    );
  }

  return (
    <Page>
      <div className="space-y-5">
        <div>
          <PageTitle>Join {invite?.company_name}</PageTitle>
          <p className="mt-1 text-[15px] text-ink-muted">
            Setting up your account takes two steps.
          </p>
        </div>

        <Card>
          <SectionTitle>The invitation</SectionTitle>
          <dl className="mt-3 divide-y divide-line">
            <DetailRow label="Company" value={invite?.company_name ?? "—"} />
            <DetailRow label="Your email" value={invite?.email ?? "—"} />
            <DetailRow
              label="Role"
              value={invite?.role === "admin" ? "Administrator" : "HR"}
            />
          </dl>
        </Card>

        {stage === "password" ? (
          <Card>
            <SectionTitle>1. Choose a password</SectionTitle>
            <Prose>
              <p>
                Then we will email a short code to{" "}
                <strong>{invite?.email}</strong> to confirm the address is
                yours. Your account is created once that code is accepted.
              </p>
            </Prose>

            <div className="mt-4">
              <PasswordField
                value={password}
                confirmValue={confirm}
                onChange={setPassword}
                onConfirmChange={setConfirm}
              />
            </div>

            <div className="mt-4">
              <Button onClick={submitPassword} disabled={busy || !password}>
                {busy ? "Saving..." : "Continue"}
              </Button>
            </div>

            {error && (
              <div className="mt-3">
                <Notice tone="error">{error}</Notice>
              </div>
            )}
          </Card>
        ) : (
          <Card>
            <SectionTitle>2. Enter the code</SectionTitle>
            <Prose>
              <p>
                We emailed a code to <strong>{invite?.email}</strong>. Entering
                it creates your account.
              </p>
            </Prose>

            <div className="mt-4">
              <label
                htmlFor="invite-otp"
                className="block text-[13px] font-medium uppercase tracking-wide text-ink-faint"
              >
                Code
              </label>
              <input
                id="invite-otp"
                value={otp}
                onChange={(event) => setOtp(event.target.value)}
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={10}
                className="mt-2 w-full max-w-[220px] rounded-md border border-line bg-canvas px-3.5 py-2.5 font-mono text-[18px] tracking-[0.3em]"
              />
            </div>

            <div className="mt-4">
              <Button onClick={submitCode} disabled={busy || otp.trim().length < 6}>
                {busy ? "Checking..." : "Create my account"}
              </Button>
            </div>

            {error && (
              <div className="mt-3">
                <Notice tone="error">{error}</Notice>
              </div>
            )}
          </Card>
        )}
      </div>
    </Page>
  );
}
