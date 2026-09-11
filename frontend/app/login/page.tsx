"use client";

/**
 * Company sign-in.
 *
 * The session cookie is set by the response; nothing here reads or stores a
 * token. On success the page routes to the dashboard, which decides what to
 * show based on company_status - a pending company signs in successfully and
 * still cannot act, and being told that plainly is better than discovering it
 * through a series of refused actions.
 */

import { useRouter } from "next/navigation";
import { useId, useState } from "react";

import { Button, Card, Notice, Page, PageTitle, Prose } from "@/components/ui";
import { PortalError, login } from "@/lib/portal";

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const emailId = useId();
  const passwordId = useId();

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(email.trim(), password);
      router.push("/dashboard");
    } catch (caught) {
      // The backend returns one message for every sign-in failure, so this
      // does not need to - and must not - distinguish them either.
      setError(
        caught instanceof PortalError
          ? caught.message
          : "Sign-in failed. Please try again.",
      );
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>Sign in</PageTitle>
          <Prose>Access your transfers and audit trail.</Prose>
        </div>

        <Card>
          <form onSubmit={submit} noValidate>
            <label htmlFor={emailId} className="block text-[15px] font-medium">
              Work email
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

            <div className="mt-5">
              <label htmlFor={passwordId} className="block text-[15px] font-medium">
                Password
              </label>
              <input
                id={passwordId}
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                autoComplete="current-password"
                required
                className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
              />
            </div>

            {error && (
              <div className="mt-4">
                <Notice tone="error" live>
                  {error}
                </Notice>
              </div>
            )}

            <div className="mt-6 flex flex-wrap items-center gap-4">
              <Button type="submit" busy={busy} disabled={!email || !password}>
                Sign in
              </Button>
              <a
                href="/forgot-password"
                className="text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
              >
                Forgot your password?
              </a>
            </div>
          </form>
        </Card>

        <Card>
          <p className="text-[14px] leading-relaxed text-ink-muted">
            Not registered yet?{" "}
            <a
              href="/register"
              className="font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
            >
              Register your company
            </a>
            .
          </p>
        </Card>
      </div>
    </Page>
  );
}
