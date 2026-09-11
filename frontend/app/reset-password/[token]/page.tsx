"use client";

/**
 * Choose a new password from an emailed link.
 *
 * The link is checked BEFORE the form is shown, so an expired link says so
 * immediately rather than after someone has thought of a password and typed it
 * twice.
 *
 * The token sits in the URL, so the layout's no-referrer policy matters here
 * for the same reason it does on the consent page.
 */

import { useParams, useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { PasswordField } from "@/components/PasswordField";
import {
  Button,
  Card,
  Notice,
  Page,
  PageTitle,
  Prose,
  Skeleton,
} from "@/components/ui";
import { passwordIsAcceptable } from "@/lib/passwordPolicy";
import { PortalError, checkResetToken, completePasswordReset } from "@/lib/portal";

type Stage =
  | { name: "checking" }
  | { name: "invalid"; message: string }
  | { name: "form"; accountType: string }
  | { name: "done"; accountType: string };

// Exactly what secrets.token_urlsafe(32) produces.
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{43}$/;

export default function ResetPasswordPage() {
  const params = useParams<{ token: string }>();
  const router = useRouter();
  const token = typeof params?.token === "string" ? params.token : "";

  const [stage, setStage] = useState<Stage>({ name: "checking" });
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;

    // A malformed link is answered here, without a network round trip.
    if (!TOKEN_PATTERN.test(token)) {
      setStage({
        name: "invalid",
        message: "This link is incomplete or has been altered.",
      });
      return;
    }

    (async () => {
      try {
        const status = await checkResetToken(token);
        if (!cancelled) setStage({ name: "form", accountType: status.account_type });
      } catch (caught) {
        if (cancelled) return;
        setStage({
          name: "invalid",
          message:
            caught instanceof PortalError
              ? caught.message
              : "This reset link is no longer valid.",
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [token]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await completePasswordReset(token, password);
      setStage((s) => ({
        name: "done",
        accountType: s.name === "form" ? s.accountType : "company_user",
      }));
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "We could not set your new password. Please try again.",
      );
    } finally {
      setBusy(false);
      // Do not leave the new password sitting in component state.
      setPassword("");
      setConfirm("");
    }
  };

  if (stage.name === "checking") {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  if (stage.name === "invalid") {
    return (
      <Page>
        <div className="space-y-5">
          <PageTitle>{stage.message}</PageTitle>
          <Prose>
            Reset links are short-lived and can only be used once. Request a new
            one and it will arrive within a few minutes.
          </Prose>
          <Card>
            <p className="text-[14px] leading-relaxed text-ink-muted">
              Your password has not changed. Nothing happens until a valid link
              is used.
            </p>
          </Card>
          <a
            href="/forgot-password"
            className="inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
          >
            Request a new link
          </a>
        </div>
      </Page>
    );
  }

  if (stage.name === "done") {
    const signInPath = stage.accountType === "platform_admin" ? "/admin" : "/login";
    return (
      <Page>
        <div className="space-y-5">
          <PageTitle>Your password has been changed</PageTitle>
          <Prose>
            You can sign in with your new password now.
          </Prose>
          <Notice tone="info" title="You have been signed out everywhere">
            Any other device that was signed in to this account has been signed
            out. If you did not request this reset, sign in and change your
            password again immediately.
          </Notice>
          <Button onClick={() => router.push(signInPath)}>Go to sign in</Button>
        </div>
      </Page>
    );
  }

  const canSubmit = passwordIsAcceptable(password) && password === confirm;

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>Choose a new password</PageTitle>
          <Prose>
            Pick something you do not use anywhere else. Setting it will sign
            you out on every other device.
          </Prose>
        </div>

        <Card>
          <form onSubmit={submit} noValidate>
            <PasswordField
              label="New password"
              value={password}
              confirmValue={confirm}
              onChange={setPassword}
              onConfirmChange={setConfirm}
              confirmError={
                confirm.length > 0 && password !== confirm
                  ? "Both passwords must match."
                  : undefined
              }
            />

            {error && (
              <div className="mt-4">
                <Notice tone="error" live>
                  {error}
                </Notice>
              </div>
            )}

            <div className="mt-6">
              <Button type="submit" busy={busy} disabled={!canSubmit}>
                Set new password
              </Button>
            </div>
          </form>
        </Card>
      </div>
    </Page>
  );
}
