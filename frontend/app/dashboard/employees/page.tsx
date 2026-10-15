"use client";

/**
 * Which branch a departing employee worked at.
 *
 * WHY THIS PAGE IS NOT OPTIONAL
 * -----------------------------
 * An employee with no branch is nobody's: their transfers are invisible to
 * every branch-assigned member, by design, because null means "nobody has
 * said yet" rather than "any branch may handle it". Without this page those
 * requests would sit unseen with nobody aware of them - so the untagged queue
 * is the first thing shown, and the count is stated plainly.
 *
 * THESE ARE NOT THE PEOPLE ON THE TEAM PAGE
 * -----------------------------------------
 * The Team page lists accounts - colleagues who sign in. These are former
 * employees, the subjects of transfers, who have no account and never will.
 * The two are easy to confuse, so this page says which it means rather than
 * relying on the heading.
 *
 * WHY TAGGING DOES NOT ASK FIRST
 * ------------------------------
 * It is reversible by tagging again, and the page shows what it did. Asking
 * about everything teaches people to click through the question, which is
 * what makes the confirmation on disabling and withdrawing worth anything.
 *
 * WHY ONLY AN OWNER OR ADMIN SEES IT
 * ----------------------------------
 * Every route behind it needs `locations:manage`, reading included: a list of
 * every former employee and their branch is exactly the cross-branch view
 * that transfer routing withholds from a member. So a member is told, not
 * shown - and nothing is fetched for them, because asking would 403.
 */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import {
  Button,
  Card,
  Notice,
  Page,
  PageTitle,
  Prose,
  SectionTitle,
  Skeleton,
} from "@/components/ui";
import {
  Branch,
  PortalError,
  RoutableEmployee,
  Session,
  currentSession,
  listBranches,
  listRoutableEmployees,
  setEmployeeBranch,
} from "@/lib/portal";

const MANAGING_ROLES = new Set(["owner", "admin"]);
const PAGE_SIZE = 50;

interface Feedback {
  target: string;
  tone: "success" | "error";
  text: string;
}

export default function EmployeesPage() {
  const router = useRouter();

  const [session, setSession] = useState<Session | null>(null);
  const [employees, setEmployees] = useState<RoutableEmployee[] | null>(null);
  const [total, setTotal] = useState(0);
  const [branches, setBranches] = useState<Branch[]>([]);
  const [untaggedOnly, setUntaggedOnly] = useState(true);
  const [offset, setOffset] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const load = useCallback(async () => {
    try {
      const current = await currentSession();
      setSession(current);

      if (!MANAGING_ROLES.has(current.user?.role ?? "")) {
        setEmployees([]);
        setError(null);
        return;
      }

      const [page, places] = await Promise.all([
        listRoutableEmployees({
          untagged: untaggedOnly,
          limit: PAGE_SIZE,
          offset,
        }),
        listBranches(),
      ]);
      setEmployees(page.employees);
      setTotal(page.total);
      setBranches(places.locations);
      setError(null);
    } catch (caught) {
      if (caught instanceof PortalError && caught.isUnauthenticated) {
        router.replace("/login");
        return;
      }
      setError(
        caught instanceof PortalError
          ? caught.message
          : "Something went wrong loading your employees.",
      );
    }
  }, [router, untaggedOnly, offset]);

  useEffect(() => {
    void load();
  }, [load]);

  if (error && !session) {
    return (
      <Page>
        <Notice tone="error">{error}</Notice>
      </Page>
    );
  }

  if (!session || employees === null) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  const mayManage = MANAGING_ROLES.has(session.user?.role ?? "");
  const pending = session.company_status !== "verified";
  const canAct = mayManage && !pending;
  const openBranches = branches.filter((branch) => !branch.archived_at);

  const selectTab = (untagged: boolean) => {
    // A filter change invalidates the page number; keeping it would land the
    // reader on an empty page of a list that is not empty.
    setOffset(0);
    setUntaggedOnly(untagged);
    setFeedback(null);
  };

  return (
    <Page>
      <div className="space-y-6">
        <div>
          <Link
            href="/dashboard"
            className="text-[15px] text-muted underline hover:no-underline"
          >
            Back to transfers
          </Link>
          <PageTitle>Employees</PageTitle>
          <Prose>
            People who have left {session.company_name} and whose documents
            another employer may request. These are not accounts &mdash; they
            cannot sign in. Telling us which branch someone worked at is what
            sends their requests to that branch.
          </Prose>
        </div>

        {!mayManage && (
          <Notice tone="info">
            Only an owner or an admin can see and change which branch an
            employee worked at.
          </Notice>
        )}

        {mayManage && pending && (
          <Notice tone="info">
            Your company is still being reviewed, so this cannot be changed
            yet.
          </Notice>
        )}

        {error && <Notice tone="error">{error}</Notice>}

        {mayManage && (
          <Card>
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <SectionTitle>
                  {untaggedOnly ? "Waiting to be routed" : "Everyone"}
                </SectionTitle>
                <nav
                  aria-label="Filter employees"
                  className="flex flex-wrap gap-2"
                >
                  <FilterTab
                    label="Not yet routed"
                    active={untaggedOnly}
                    onClick={() => selectTab(true)}
                  />
                  <FilterTab
                    label="Everyone"
                    active={!untaggedOnly}
                    onClick={() => selectTab(false)}
                  />
                </nav>
              </div>

              {untaggedOnly && (
                <Prose>
                  Until someone is routed, their requests are visible only to
                  owners and admins &mdash; no branch sees them, because no
                  branch has been told they are theirs.
                </Prose>
              )}

              {openBranches.length === 0 && (
                <Notice tone="info">
                  You have no branches yet, so there is nothing to route to.{" "}
                  <Link href="/dashboard/branches" className="underline">
                    Add a branch
                  </Link>{" "}
                  first.
                </Notice>
              )}

              {employees.length === 0 ? (
                <Prose>
                  {untaggedOnly
                    ? "Everyone has been routed. Nothing is waiting."
                    : "No former employees yet. They appear here once another employer requests someone's documents."}
                </Prose>
              ) : (
                <ul className="divide-y divide-line">
                  {employees.map((person) => (
                    <EmployeeRow
                      key={person.id}
                      person={person}
                      branches={openBranches}
                      canAct={canAct}
                      feedback={
                        feedback?.target === person.id ? feedback : null
                      }
                      onChanged={(text) => {
                        setFeedback({
                          target: person.id,
                          tone: "success",
                          text,
                        });
                        void load();
                      }}
                      onFailed={(text) =>
                        setFeedback({
                          target: person.id,
                          tone: "error",
                          text,
                        })
                      }
                    />
                  ))}
                </ul>
              )}

              <Paging
                total={total}
                offset={offset}
                shown={employees.length}
                onOffset={(next) => {
                  setOffset(next);
                  setFeedback(null);
                }}
              />
            </div>
          </Card>
        )}
      </div>
    </Page>
  );
}

function FilterTab({
  label,
  active,
  onClick,
}: {
  label: string;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active ? "true" : undefined}
      className={`min-h-[44px] rounded-md border px-3 py-2 text-[15px] transition-colors ${
        active
          ? "border-accent bg-accent-soft font-medium"
          : "border-line hover:bg-canvas"
      }`}
    >
      {label}
    </button>
  );
}

function Paging({
  total,
  offset,
  shown,
  onOffset,
}: {
  total: number;
  offset: number;
  shown: number;
  onOffset: (next: number) => void;
}) {
  if (total <= PAGE_SIZE) return null;

  const first = total === 0 ? 0 : offset + 1;
  const last = offset + shown;

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-2">
      <p className="text-[13px] text-muted">
        Showing {first}&ndash;{last} of {total}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="secondary"
          disabled={offset === 0}
          onClick={() => onOffset(Math.max(0, offset - PAGE_SIZE))}
        >
          Previous
        </Button>
        <Button
          type="button"
          variant="secondary"
          disabled={last >= total}
          onClick={() => onOffset(offset + PAGE_SIZE)}
        >
          Next
        </Button>
      </div>
    </div>
  );
}

function EmployeeRow({
  person,
  branches,
  canAct,
  feedback,
  onChanged,
  onFailed,
}: {
  person: RoutableEmployee;
  branches: Branch[];
  canAct: boolean;
  feedback: Feedback | null;
  onChanged: (message: string) => void;
  onFailed: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);

  async function choose(next: string) {
    if (busy) return;
    setBusy(true);
    try {
      const branchId = next || null;
      const updated = await setEmployeeBranch(person.id, branchId);
      onChanged(
        branchId
          ? `${person.full_name} routed to ${updated.location_name}.`
          : `${person.full_name} is no longer routed to a branch.`,
      );
    } catch (caught) {
      onFailed(
        caught instanceof PortalError
          ? caught.message
          : "That branch could not be set.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="space-y-3 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[15px] font-medium">{person.full_name}</p>
          {/*
            The address is here to tell two people of the same name apart.
            Tagging the wrong one shows their documents to a branch that
            should not see them.
          */}
          {/*
            Each datum in its own element rather than one run of adjacent text
            nodes, so the address can be read, selected and copied on its own -
            which is what somebody checking "is this the right Asha Menon?"
            actually does.
          */}
          <p className="text-[13px] text-muted">
            <span>{person.email}</span>
            {person.employee_code && <span> &middot; {person.employee_code}</span>}
            {person.employment_end && (
              <span> &middot; left {person.employment_end}</span>
            )}
          </p>
          {!person.location_id && (
            <p className="text-[13px] text-muted">
              Not routed &mdash; only owners and admins see their requests
            </p>
          )}
        </div>

        {canAct && branches.length > 0 && (
          <div className="space-y-1.5">
            <label
              htmlFor={`employee-${person.id}-branch`}
              className="block text-[13px] text-muted"
            >
              Branch
            </label>
            <select
              id={`employee-${person.id}-branch`}
              value={person.location_id ?? ""}
              disabled={busy}
              onChange={(event) => void choose(event.target.value)}
              className="min-h-[44px] rounded-md border border-line bg-surface px-3 py-2 text-[15px] disabled:opacity-60"
            >
              <option value="">Not routed</option>
              {branches.map((branch) => (
                <option key={branch.id} value={branch.id}>
                  {branch.name}
                </option>
              ))}
            </select>
          </div>
        )}

        {canAct && branches.length === 0 && person.location_name && (
          <p className="text-[13px] text-muted">{person.location_name}</p>
        )}

        {!canAct && (
          <p className="text-[13px] text-muted">
            {person.location_name ?? "Not routed"}
          </p>
        )}
      </div>

      {feedback && (
        <Notice tone={feedback.tone} live>
          {feedback.text}
        </Notice>
      )}
    </li>
  );
}
