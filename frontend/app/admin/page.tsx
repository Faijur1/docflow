"use client";

/**
 * Platform admin console: review and decide on company registrations.
 *
 * This is the most privileged screen in the product - approving a company is
 * what lets it receive other people's employment documents. Three things follow
 * from that, and they are design decisions rather than styling:
 *
 *   1. Approve is not the visually dominant action. A reviewer should read the
 *      identifiers first, and a big blue button invites clicking without doing
 *      so.
 *   2. Rejecting requires a written reason before the button enables. The
 *      backend and the database both refuse a reasonless refusal; the form
 *      should not let someone discover that by being rejected.
 *   3. Every past decision is shown with its reason, so a reviewer sees the
 *      history rather than deciding blind.
 */

import { useCallback, useEffect, useId, useState } from "react";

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
  adminLogin,
  adminLogout,
  adminSession,
  decideCompany,
  listCompanies,
  type AdminSession,
  type CompanyReview,
} from "@/lib/portal";

export default function AdminPage() {
  const [admin, setAdmin] = useState<AdminSession | null>(null);
  const [checking, setChecking] = useState(true);

  // Stable identity: ReviewQueue lists this in a useCallback dependency that
  // drives a load effect, and a fresh arrow each render would re-run it.
  const signOut = useCallback(() => setAdmin(null), []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const session = await adminSession();
        if (!cancelled) setAdmin(session);
      } catch {
        // Not signed in; the login form is rendered below.
      } finally {
        if (!cancelled) setChecking(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (checking) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  if (!admin) {
    return <AdminLogin onSignedIn={setAdmin} />;
  }

  return <ReviewQueue admin={admin} onSignedOut={signOut} />;
}

// -----------------------------------------------------------------------------

function AdminLogin({ onSignedIn }: { onSignedIn: (a: AdminSession) => void }) {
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
      onSignedIn(await adminLogin(email.trim(), password));
    } catch (caught) {
      setError(
        caught instanceof PortalError ? caught.message : "Sign-in failed.",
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
          <PageTitle>Administration</PageTitle>
          <Prose>
            Platform operators only. This is a separate account from any company
            sign-in.
          </Prose>
        </div>

        <Card>
          <form onSubmit={submit} noValidate>
            <label htmlFor={emailId} className="block text-[15px] font-medium">
              Email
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
      </div>
    </Page>
  );
}

// -----------------------------------------------------------------------------

const QUEUES = [
  { key: "pending_verification", label: "Pending" },
  { key: "verified", label: "Verified" },
  { key: "suspended", label: "Suspended" },
  { key: "deactivated", label: "Rejected" },
] as const;

function ReviewQueue({
  admin,
  onSignedOut,
}: {
  admin: AdminSession;
  onSignedOut: () => void;
}) {
  const [queue, setQueue] = useState<string>("pending_verification");
  const [companies, setCompanies] = useState<CompanyReview[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // An expired admin session must return to the sign-in form, not sit behind a
  // generic "could not load" message. Admin sessions are short by design, so
  // expiry during a review is the normal case rather than an edge one - and a
  // reviewer who cannot tell "signed out" from "something broke" will retry the
  // same failing action instead of signing in again.
  const load = useCallback(
    async (status: string) => {
      setCompanies(null);
      setError(null);
      try {
        const page = await listCompanies(status);
        setCompanies(page.companies);
      } catch (caught) {
        if (caught instanceof PortalError && caught.isUnauthenticated) {
          onSignedOut();
          return;
        }
        setError(
          caught instanceof PortalError
            ? caught.message
            : "Could not load companies.",
        );
      }
    },
    [onSignedOut],
  );

  useEffect(() => {
    void load(queue);
  }, [queue, load]);

  const signOut = async () => {
    try {
      await adminLogout();
    } finally {
      onSignedOut();
    }
  };

  return (
    <Page>
      <div className="space-y-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <PageTitle>Company review</PageTitle>
            <p className="text-[14px] text-ink-muted">
              Signed in as {admin.email}
            </p>
          </div>
          <Button variant="secondary" onClick={signOut}>
            Sign out
          </Button>
        </div>

        <Notice tone="info" title="What approving means">
          An approved company can receive employees&rsquo; documents. Check the
          registration identifiers against public records before deciding.
        </Notice>

        <nav aria-label="Company queues" className="flex flex-wrap gap-2">
          {QUEUES.map((tab) => (
            <button
              key={tab.key}
              type="button"
              onClick={() => setQueue(tab.key)}
              aria-current={queue === tab.key ? "page" : undefined}
              className={`rounded-md border px-3.5 py-2 text-[14px] font-medium transition-colors ${
                queue === tab.key
                  ? "border-accent bg-accent text-white"
                  : "border-line bg-surface text-ink hover:bg-canvas"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        {notice && (
          <Notice tone="success" live>
            {notice}
          </Notice>
        )}
        {error && (
          <Notice tone="error" live>
            {error}
          </Notice>
        )}

        {companies === null && !error && <Skeleton />}

        {companies?.length === 0 && (
          <Card>
            <p className="text-[15px] text-ink-muted">
              Nothing in this queue.
            </p>
          </Card>
        )}

        {companies?.map((company) => (
          <CompanyCard
            key={company.id}
            company={company}
            onDecided={(message) => {
              setNotice(message);
              void load(queue);
            }}
            onError={setError}
            onSessionExpired={onSignedOut}
          />
        ))}
      </div>
    </Page>
  );
}

// -----------------------------------------------------------------------------

function CompanyCard({
  company,
  onDecided,
  onError,
  onSessionExpired,
}: {
  company: CompanyReview;
  onDecided: (message: string) => void;
  onError: (message: string) => void;
  onSessionExpired: () => void;
}) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const reasonId = useId();

  const pending = company.status === "pending_verification";
  const verified = company.status === "verified";
  const suspended = company.status === "suspended";

  // The backend requires at least 10 characters; the button stays disabled
  // rather than letting someone find that out by being refused.
  const reasonUsable = reason.trim().length >= 10;

  const decide = async (
    decision: "approved" | "rejected" | "suspended" | "reinstated",
  ) => {
    setBusy(decision);
    try {
      await decideCompany(company.id, {
        decision,
        reason: reason.trim() || undefined,
        evidence: { reviewed_identifiers: true },
      });
      onDecided(`${company.legal_name}: ${decision}.`);
      setReason("");
    } catch (caught) {
      // Worth separating from a generic failure: "the decision failed" invites
      // clicking Approve again, and approving a company is the single most
      // privileged action in the product. Say plainly that the session ended.
      if (caught instanceof PortalError && caught.isUnauthenticated) {
        onSessionExpired();
        return;
      }
      onError(
        caught instanceof PortalError ? caught.message : "The decision failed.",
      );
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <SectionTitle>{company.legal_name}</SectionTitle>
        <span className="text-[13px] text-ink-faint">
          registered {formatDate(company.created_at)}
        </span>
      </div>

      <dl className="mt-2 divide-y divide-line">
        <DetailRow label="CIN" value={<Identifier value={company.cin} />} />
        <DetailRow label="PAN" value={<Identifier value={company.pan} />} />
        <DetailRow label="GSTIN" value={<Identifier value={company.gstin} />} />
        <DetailRow label="Contact" value={company.contact_email} />
        {company.verified_domain && (
          <DetailRow label="Domain" value={company.verified_domain} />
        )}
      </dl>

      {!company.cin && !company.pan && !company.gstin && (
        <div className="mt-3">
          <Notice tone="warning">
            No registration identifiers were provided, so this company cannot be
            verified against public records. Reject and ask them to supply at
            least one.
          </Notice>
        </div>
      )}

      {company.decisions.length > 0 && (
        <div className="mt-4">
          <h4 className="text-[13px] font-semibold uppercase tracking-wide text-ink-faint">
            Previous decisions
          </h4>
          <ul className="mt-2 space-y-2">
            {company.decisions.map((decision) => (
              <li key={decision.id} className="text-[14px] leading-relaxed">
                <span className="font-medium">{decision.decision}</span>{" "}
                <span className="text-ink-faint">
                  {formatDate(decision.decided_at)}
                </span>
                {decision.reason && (
                  <span className="block text-ink-muted">{decision.reason}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="mt-5 border-t border-line pt-5">
        <label htmlFor={reasonId} className="block text-[15px] font-medium">
          Reason
        </label>
        <p id={`${reasonId}-hint`} className="mt-1 text-[13px] text-ink-muted">
          Required to reject or suspend, and shown in the permanent record.
          Minimum 10 characters.
        </p>
        <textarea
          id={reasonId}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          rows={2}
          maxLength={1000}
          aria-describedby={`${reasonId}-hint`}
          className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
          placeholder="e.g. CIN does not match MCA records for this name."
        />

        <div className="mt-4 flex flex-wrap gap-3">
          {pending && (
            <>
              {/* Secondary, not primary: approving should follow reading the
                  identifiers above, not be the obvious first click. */}
              <Button
                variant="secondary"
                onClick={() => decide("approved")}
                busy={busy === "approved"}
                disabled={busy !== null}
              >
                Approve
              </Button>
              <Button
                variant="danger"
                onClick={() => decide("rejected")}
                busy={busy === "rejected"}
                disabled={busy !== null || !reasonUsable}
              >
                Reject
              </Button>
            </>
          )}

          {verified && (
            <Button
              variant="danger"
              onClick={() => decide("suspended")}
              busy={busy === "suspended"}
              disabled={busy !== null || !reasonUsable}
            >
              Suspend
            </Button>
          )}

          {suspended && (
            <Button
              variant="secondary"
              onClick={() => decide("reinstated")}
              busy={busy === "reinstated"}
              disabled={busy !== null}
            >
              Reinstate
            </Button>
          )}
        </div>

        {(pending || verified) && !reasonUsable && (
          <p className="mt-2 text-[13px] text-ink-faint">
            Write a reason of at least 10 characters to enable rejection or
            suspension.
          </p>
        )}
      </div>
    </Card>
  );
}

function Identifier({ value }: { value: string | null }) {
  if (!value) {
    return <span className="text-[14px] text-ink-faint">not provided</span>;
  }
  return <code className="font-mono text-[14px]">{value}</code>;
}

function formatDate(iso: string): string {
  try {
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(
      new Date(iso),
    );
  } catch {
    return iso;
  }
}
