"use client";

/**
 * The signed-in shell and the transfer list.
 *
 * Two jobs, and the order matters:
 *
 *   1. The verification gate. A pending company must be told plainly why it
 *      cannot do anything, rather than being shown controls that refuse when
 *      used. The backend enforces the gate regardless - this is the honest
 *      explanation of it, not the enforcement.
 *
 *   2. The list. Each row answers the only question a reader actually has:
 *      what is this waiting on, and is it waiting on me? That is why the
 *      counterparty name and the role ("you are releasing" / "you requested")
 *      are on the row itself, rather than something to be worked out by opening
 *      each transfer in turn.
 */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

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
  StatusPill,
  counterparty,
  documentLabel,
  formatDate,
  roleOf,
} from "@/components/transfers";
import {
  PortalError,
  claimTransfer,
  currentSession,
  listTransfers,
  logout,
  type Session,
  type Transfer,
} from "@/lib/portal";

/**
 * The API filters by one exact status, so these are single statuses rather than
 * invented groupings. "All" is the only place a cancelled, failed, or expired
 * transfer appears - closed work should not compete for attention with open
 * work, but it must still be findable.
 */
const TABS = [
  { key: "", label: "All" },
  { key: "requested", label: "Requested" },
  { key: "consent_pending", label: "Awaiting consent" },
  { key: "consented", label: "Consented" },
  { key: "in_progress", label: "In progress" },
  { key: "completed", label: "Completed" },
] as const;

/**
 * The claim queue filter.
 *
 * "" is not a value - it is the absence of the parameter, which is why the
 * client only sends `assigned` when one of the other two is chosen. The
 * server filters in the query; filtering here would only filter the page in
 * front of you and would make `total` a lie.
 */
const QUEUES = [
  { key: "", label: "Everyone's" },
  { key: "unclaimed", label: "Unclaimed" },
  { key: "mine", label: "Mine" },
] as const;

const PAGE_SIZE = 25;

// Roles that may manage the company itself rather than just its transfers.
// Mirrors the API's `locations:manage` and `users:manage`, which belong to
// owner and admin alone.
const MANAGING_ROLES = new Set(["owner", "admin"]);

export default function DashboardPage() {
  const router = useRouter();
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const data = await currentSession();
        if (!cancelled) setSession(data);
      } catch (caught) {
        if (cancelled) return;
        if (caught instanceof PortalError && caught.isUnauthenticated) {
          router.replace("/login");
          return;
        }
        setError(
          caught instanceof PortalError
            ? caught.message
            : "Could not load your account.",
        );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [router]);

  // Stable identity: TransferList lists this in a useCallback dependency, and a
  // fresh arrow on every render would re-run the load effect in a loop.
  const goToLogin = useCallback(() => {
    router.replace("/login");
  }, [router]);

  const signOut = async () => {
    try {
      await logout();
    } finally {
      // Leave for the sign-in page regardless: a failed logout must not strand
      // someone on a page they believe is signed out.
      router.replace("/login");
    }
  };

  if (error) {
    return (
      <Page>
        <Notice tone="error">{error}</Notice>
      </Page>
    );
  }

  if (!session) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  const verified = session.company_status === "verified";

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>{session.company_name}</PageTitle>
          <Prose>
            Signed in as {session.user?.email ?? "your account"}
            {session.user?.role ? ` (${session.user.role})` : ""}
            {/*
              The branch, when there is one. A member assigned to a branch sees
              only that branch's releases, so naming it here is what makes a
              short list legible rather than looking like missing data.
            */}
            {session.user?.location_name
              ? ` — ${session.user.location_name} branch`
              : ""}
            .
          </Prose>
          {/*
            Owner/admin only. The API refuses `locations:manage` to a member
            regardless; hiding the link spares them a 403 they cannot act on,
            and is not itself a control.
          */}
          {MANAGING_ROLES.has(session.user?.role ?? "") && (
            <div className="flex flex-wrap gap-4">
              <Link
                href="/dashboard/team"
                className="text-[15px] text-muted underline hover:no-underline"
              >
                People
              </Link>
              <Link
                href="/dashboard/branches"
                className="text-[15px] text-muted underline hover:no-underline"
              >
                Branches
              </Link>
              <Link
                href="/dashboard/employees"
                className="text-[15px] text-muted underline hover:no-underline"
              >
                Employees
              </Link>
            </div>
          )}
        </div>

        {!verified && <PendingBanner status={session.company_status} />}

        {verified && (
          <TransferList
            companyId={session.company_id}
            onSession={setSession}
            onUnauthenticated={goToLogin}
          />
        )}

        <Card>
          <SectionTitle>Company</SectionTitle>
          <dl className="mt-1 divide-y divide-line">
            <DetailRow
              label="Status"
              value={<CompanyStatusPill status={session.company_status} />}
            />
            <DetailRow
              label="Reference"
              value={
                <code className="font-mono text-[13px]">{session.company_id}</code>
              }
            />
          </dl>
        </Card>

        <div>
          <Button variant="secondary" onClick={signOut}>
            Sign out
          </Button>
        </div>
      </div>
    </Page>
  );
}

// -----------------------------------------------------------------------------
// Transfers
// -----------------------------------------------------------------------------

function TransferList({
  companyId,
  onSession,
  onUnauthenticated,
}: {
  companyId: string;
  onSession: (session: Session) => void;
  onUnauthenticated: () => void;
}) {
  const [tab, setTab] = useState<string>("");
  const [queue, setQueue] = useState<string>("");
  const [offset, setOffset] = useState(0);
  // Needed to tell "mine" from "a colleague's" on each row. Comes from the
  // session the list already re-reads, so no extra request.
  const [currentUserId, setCurrentUserId] = useState<string | null>(null);
  const [page, setPage] = useState<{ rows: Transfer[]; total: number } | null>(
    null,
  );
  const [error, setError] = useState<string | null>(null);

  // The session is re-read with every load, not once when the page mounted.
  //
  // Each row says which side of its transfer you are on, and that is derived
  // from the signed-in company id. Signing in as a different company in another
  // tab replaces the cookie, so a page still holding the previous id labels
  // every row from the wrong side - confidently, and with no visible sign that
  // anything is stale. The rows and the identity they are described against
  // have to arrive together.
  const load = useCallback(
    async (status: string, assigned: string, from: number) => {
      setPage(null);
      setError(null);
      try {
        const [who, result] = await Promise.all([
          currentSession(),
          listTransfers({
            status: status || undefined,
            // Absent means no filter, which is not the same as a value - so
            // "" is not sent.
            assigned: (assigned || undefined) as "mine" | "unclaimed" | undefined,
            limit: PAGE_SIZE,
            offset: from,
          }),
        ]);
        onSession(who);
        setCurrentUserId(who.user?.id ?? null);
        setPage({ rows: result.transfers, total: result.total });
      } catch (caught) {
        if (caught instanceof PortalError && caught.isUnauthenticated) {
          onUnauthenticated();
          return;
        }
        setError(
          caught instanceof PortalError
            ? caught.message
            : "Could not load your transfers.",
        );
      }
    },
    [onSession, onUnauthenticated],
  );

  useEffect(() => {
    void load(tab, queue, offset);
  }, [tab, queue, offset, load]);

  const selectTab = (key: string) => {
    // A filter change invalidates the page number; keeping it would land the
    // reader on an empty page of a list that is not empty.
    setOffset(0);
    setTab(key);
  };

  const selectQueue = (key: string) => {
    // Same reasoning as the status tabs: a narrower list makes the current
    // page number meaningless.
    setOffset(0);
    setQueue(key);
  };

  const total = page?.total ?? 0;
  const showing = page?.rows.length ?? 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SectionTitle>Transfers</SectionTitle>
        <div className="flex flex-wrap gap-2">
          {/*
            Secondary, deliberately. Uploading a manifest is the less common
            action and the one with more ways to go wrong, so it sits beside
            the ordinary path rather than competing with it.
          */}
          <Link
            href="/dashboard/batches/new"
            className="inline-flex min-h-[44px] items-center justify-center rounded-md border border-line px-4 py-2.5 text-[15px] font-medium transition-colors hover:bg-canvas"
          >
            Upload a manifest
          </Link>
          <Link
            href="/dashboard/new"
            className="inline-flex min-h-[44px] items-center justify-center rounded-md bg-accent px-4 py-2.5 text-[15px] font-medium text-white transition-colors hover:bg-accent-hover"
          >
            New transfer request
          </Link>
        </div>
      </div>

      <nav aria-label="Filter by who is handling" className="flex flex-wrap gap-2">
        {QUEUES.map((entry) => (
          <button
            key={entry.key || "everyone"}
            type="button"
            onClick={() => selectQueue(entry.key)}
            aria-current={queue === entry.key ? "true" : undefined}
            className={`min-h-[44px] rounded-md border px-3 py-2 text-[15px] transition-colors ${
              queue === entry.key
                ? "border-accent bg-accent-soft font-medium"
                : "border-line hover:bg-canvas"
            }`}
          >
            {entry.label}
          </button>
        ))}
      </nav>

      <nav aria-label="Filter transfers" className="flex flex-wrap gap-2">
        {TABS.map((entry) => (
          <button
            key={entry.key || "all"}
            type="button"
            onClick={() => selectTab(entry.key)}
            aria-current={tab === entry.key ? "page" : undefined}
            className={`rounded-md border px-3.5 py-2 text-[14px] font-medium transition-colors ${
              tab === entry.key
                ? "border-accent bg-accent text-white"
                : "border-line bg-surface text-ink hover:bg-canvas"
            }`}
          >
            {entry.label}
          </button>
        ))}
      </nav>

      {error && (
        <Notice tone="error" live>
          {error}
        </Notice>
      )}

      {page === null && !error && <Skeleton />}

      {page?.rows.length === 0 && (
        <Card>
          <p className="text-[15px] leading-relaxed text-ink-muted">
            {tab === ""
              ? "No transfers yet. Start by requesting documents from an employee’s former employer."
              : "Nothing in this view."}
          </p>
        </Card>
      )}

      {page && page.rows.length > 0 && (
        <>
          <ul className="space-y-3">
            {page.rows.map((transfer) => (
              <li key={transfer.id}>
                <TransferRow
                  transfer={transfer}
                  companyId={companyId}
                  currentUserId={currentUserId}
                  onDone={() => void load(tab, queue, offset)}
                />
              </li>
            ))}
          </ul>

          {total > PAGE_SIZE && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-[14px] text-ink-muted" aria-live="polite">
                {offset + 1}&ndash;{offset + showing} of {total}
              </p>
              <div className="flex gap-3">
                <Button
                  variant="secondary"
                  disabled={offset === 0}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                >
                  Previous
                </Button>
                <Button
                  variant="secondary"
                  disabled={offset + showing >= total}
                  onClick={() => setOffset(offset + PAGE_SIZE)}
                >
                  Next
                </Button>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function TransferRow({
  transfer,
  companyId,
  currentUserId,
  onDone,
}: {
  transfer: Transfer;
  companyId: string;
  currentUserId: string | null;
  onDone: () => void;
}) {
  const role = roleOf(transfer, companyId);
  const other = counterparty(transfer, companyId);

  // The scope the employee actually approved, when they have approved one. It
  // can be narrower than what was requested, and the narrower list is the one
  // that will move, so it is the one shown.
  const documents = transfer.has_active_consent
    ? transfer.consented_scope
    : transfer.requested_documents;

  return (
    // A card, with the link covering the content and the claim control as a
    // sibling. A button nested inside an anchor navigates when clicked, which
    // would mean claiming a request also left the page you were triaging.
    <div className="rounded-lg border border-line bg-surface transition-colors hover:border-accent/40">
    <Link
      href={`/dashboard/transfers/${transfer.id}`}
      className="block p-4 hover:bg-canvas sm:p-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-0">
          <p className="text-[15px] font-semibold">
            {transfer.employee?.full_name ?? "Employee"}
          </p>
          <p className="mt-0.5 text-[14px] text-ink-muted">
            {/* role is null when this company is neither party, which means the
                session changed under an open page. Describe the transfer
                without claiming a side rather than picking one. */}
            {role === null
              ? `Between ${transfer.from_company_name ?? "one company"} and ${
                  transfer.to_company_name ?? "another"
                }`
              : role === "releasing"
                ? `You are releasing to ${other}`
                : `You requested from ${other}`}
          </p>
        </div>
        <StatusPill status={transfer.status} />
      </div>

      <p className="mt-3 text-[14px] leading-relaxed text-ink-muted">
        {transfer.has_active_consent && (
          <span className="font-medium text-ink">Approved: </span>
        )}
        {documents.map(documentLabel).join(", ")}
      </p>

      <p className="mt-2 text-[13px] text-ink-faint">
        Requested {formatDate(transfer.requested_at)}
      </p>
    </Link>

    <ClaimBar transfer={transfer} currentUserId={currentUserId} onDone={onDone} />
    </div>
  );
}

/**
 * Who holds this one, and the one action worth taking from a list.
 *
 * Claim is here because taking the next request without opening it is what
 * makes a queue a queue. Release and reassign are not: those belong on the
 * page where the work happens, and a list crowded with every action is a list
 * nobody can scan.
 */
function ClaimBar({
  transfer,
  currentUserId,
  onDone,
}: {
  transfer: Transfer;
  currentUserId: string | null;
  onDone: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const assignment = transfer.assignment;
  const isMine = Boolean(
    assignment && currentUserId && assignment.claimed_by === currentUserId,
  );

  async function claim() {
    if (busy) return;
    setBusy(true);
    setFailure(null);
    try {
      await claimTransfer(transfer.id);
      onDone();
    } catch (caught) {
      setFailure(
        caught instanceof PortalError
          ? caught.message
          : "That could not be claimed.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-2 border-t border-line px-4 py-3 sm:px-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[13px] text-ink-faint">
          {!assignment
            ? "Nobody here has picked this up"
            : isMine
              ? "You are handling this"
              : `${assignment.claimed_by_name ?? "A colleague"} is handling this`}
        </p>

        {/*
          Offered only when unclaimed and only to a person: an API key has
          nobody behind it, so the API refuses a claim it could not name.
        */}
        {!assignment && currentUserId && (
          <Button
            type="button"
            variant="secondary"
            disabled={busy}
            onClick={() => void claim()}
          >
            {busy ? "Claiming\u2026" : "Claim"}
          </Button>
        )}
      </div>

      {failure && (
        <Notice tone="error" live>
          {failure}
        </Notice>
      )}
    </div>
  );
}

// -----------------------------------------------------------------------------
// Account status
// -----------------------------------------------------------------------------

function PendingBanner({ status }: { status: string }) {
  if (status === "pending_verification") {
    return (
      <Notice tone="warning" title="Your company is awaiting verification">
        You can sign in, but no transfers can be created or received until your
        registration is approved. We check your registration identifiers against
        public records and email you the outcome. Nothing further is needed from
        you unless we ask.
      </Notice>
    );
  }
  if (status === "suspended") {
    return (
      <Notice tone="error" title="Your company is suspended">
        Transfers are paused. Contact support for the reason and what is needed
        to reinstate the account.
      </Notice>
    );
  }
  return (
    <Notice tone="error" title="This account cannot be used">
      This registration was not approved. Contact support if you believe that is
      wrong.
    </Notice>
  );
}

function CompanyStatusPill({ status }: { status: string }) {
  const tones: Record<string, string> = {
    verified: "bg-success-soft text-success border-success/30",
    pending_verification: "bg-warning-soft text-warning border-warning/30",
    suspended: "bg-danger-soft text-danger border-danger/30",
    deactivated: "bg-danger-soft text-danger border-danger/30",
  };
  const tone = tones[status] ?? "bg-canvas text-ink-muted border-line";
  return (
    <span
      className={`inline-block rounded-full border px-2.5 py-0.5 text-[13px] font-semibold ${tone}`}
    >
      {status.replace(/_/g, " ")}
    </span>
  );
}
