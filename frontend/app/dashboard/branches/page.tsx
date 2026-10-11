"use client";

/**
 * Branches: the places a company has, and the thing routing is built on.
 *
 * WHY THIS PAGE IS CAREFUL ABOUT ARCHIVING RATHER THAN DELETING
 * ------------------------------------------------------------
 * A branch cannot be deleted, and the interface should not imply otherwise.
 * Users and former employees reference it, and those references describe how
 * past transfers were handled - so "Archive" retires it from pickers and
 * leaves the history readable. Offering a Delete button that then failed, or
 * that silently orphaned those references, would be worse than not offering
 * it.
 *
 * WHY A DUPLICATE NAME IS REFUSED BY THE SERVER AND NOT CHECKED HERE
 * ------------------------------------------------------------------
 * Two branches called "Mumbai" and "mumbai" are two branches nobody can tell
 * apart, and an employee tagged to the wrong one is routed to the wrong
 * queue. A check in this component would pass for two admins typing at the
 * same moment; the database refuses the second one regardless, and this page
 * shows that refusal.
 *
 * WHERE A MESSAGE APPEARS
 * -----------------------
 * Beside the control that caused it, never at the top of the page. A refused
 * duplicate name belongs under the name field that was refused; a banner
 * three sections away is read as being about something else, or not read.
 *
 * Feedback is held HERE rather than inside each control, addressed to a
 * target ("add", or a branch id). Archiving moves a row from the live list
 * into the archived one, which unmounts it - a message owned by the row would
 * disappear at the moment it was needed. Held here, it follows the branch.
 *
 * Only a failure to LOAD stays at page level, because it belongs to no
 * control and there is nothing else to show.
 *
 * WHO SEES IT
 * -----------
 * Owner and admin. A member is shown an explanation rather than a form,
 * because the API would refuse them `locations:manage` anyway and an
 * unexplained 403 is a worse answer than a sentence. The gate is the API's;
 * this is the honest account of it.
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
  Session,
  createBranch,
  currentSession,
  listBranches,
  updateBranch,
} from "@/lib/portal";

const MANAGING_ROLES = new Set(["owner", "admin"]);

/**
 * A message and who it is about.
 *
 * `target` is "add" for the Add form, or a branch id for one row.
 */
interface Feedback {
  target: string;
  tone: "success" | "error";
  text: string;
}

export default function BranchesPage() {
  const router = useRouter();

  const [session, setSession] = useState<Session | null>(null);
  const [branches, setBranches] = useState<Branch[] | null>(null);
  // Only for a failure to load the page itself.
  const [error, setError] = useState<string | null>(null);
  // One message at a time, addressed to the control that caused it. Showing a
  // success by the Add form while a stale error sits on a row would leave the
  // reader deciding which one is current.
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const load = useCallback(async () => {
    try {
      const current = await currentSession();
      setSession(current);

      // Everyone may READ the list - the API gates only writing on
      // `locations:manage`. Skipping the fetch for a member would show them
      // "you have no branches yet" while the company has three, which is a
      // false statement rather than a withheld one.
      const page = await listBranches();
      setBranches(page.locations);
      setError(null);
    } catch (caught) {
      if (caught instanceof PortalError && caught.isUnauthenticated) {
        router.replace("/login");
        return;
      }
      setError(
        caught instanceof PortalError
          ? caught.message
          : "Something went wrong loading your branches.",
      );
    }
  }, [router]);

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

  if (!session || branches === null) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  const role = session.user?.role ?? "";
  const mayManage = MANAGING_ROLES.has(role);
  const pending = session.company_status !== "verified";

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
          <PageTitle>Branches</PageTitle>
          <Prose>
            A branch is one of your offices or sites. Once you have branches,
            you can assign colleagues to one and tag departing employees to
            the branch they worked at &mdash; and then each branch sees only
            its own requests.
          </Prose>
        </div>

        {!mayManage && (
          <Notice tone="info">
            You can see your company&rsquo;s branches here, but only an owner
            or an admin can change them. Ask one of them if something needs
            adding or renaming.
          </Notice>
        )}

        {mayManage && pending && (
          <Notice tone="info">
            Your company is still being reviewed, so branches cannot be changed
            yet. You will be emailed when the review is complete.
          </Notice>
        )}

        {/* Loading failed, so there is no control to attach this to. */}
        {error && <Notice tone="error">{error}</Notice>}

        {mayManage && !pending && (
          <AddBranch
            feedback={feedback?.target === "add" ? feedback : null}
            onAdded={(text) => {
              setFeedback({ target: "add", tone: "success", text });
              void load();
            }}
            onFailed={(text) =>
              setFeedback({ target: "add", tone: "error", text })
            }
          />
        )}

        <BranchList
          branches={branches}
          mayManage={mayManage && !pending}
          feedback={feedback}
          onChanged={(branchId, text) => {
            setFeedback({ target: branchId, tone: "success", text });
            void load();
          }}
          onFailed={(branchId, text) =>
            setFeedback({ target: branchId, tone: "error", text })
          }
        />
      </div>
    </Page>
  );
}

function AddBranch({
  feedback,
  onAdded,
  onFailed,
}: {
  feedback: Feedback | null;
  onAdded: (message: string) => void;
  onFailed: (message: string) => void;
}) {
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;

    const trimmed = name.trim();
    if (!trimmed) {
      onFailed("A branch needs a name.");
      return;
    }

    setBusy(true);
    try {
      const created = await createBranch({ name: trimmed, code: code.trim() });
      setName("");
      setCode("");
      onAdded(`${created.name} added.`);
    } catch (caught) {
      onFailed(
        caught instanceof PortalError
          ? caught.message
          : "That branch could not be added.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <form onSubmit={submit} className="space-y-4">
        <SectionTitle>Add a branch</SectionTitle>

        {/*
          The hint is OUTSIDE the label and referenced with aria-describedby.
          Nested inside it, the label's text content is the whole thing, so
          the input's accessible name became "Name What your team calls this
          place. Names must differ from each other." - which is what a screen
          reader announces on focus.
        */}
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label htmlFor="add-branch-name" className="block text-[15px] font-medium">
              Name
            </label>
            <input
              id="add-branch-name"
              aria-describedby="add-branch-name-hint"
              type="text"
              value={name}
              onChange={(event) => setName(event.target.value)}
              maxLength={120}
              required
              placeholder="Mumbai"
              className="min-h-[44px] w-full rounded-md border border-line px-3 py-2 text-[15px]"
            />
            <span id="add-branch-name-hint" className="block text-[13px] text-muted">
              What your team calls this place. Names must differ from each
              other.
            </span>
          </div>

          <div className="space-y-1.5">
            <label htmlFor="add-branch-code" className="block text-[15px] font-medium">
              Short code <span className="font-normal text-muted">(optional)</span>
            </label>
            <input
              id="add-branch-code"
              aria-describedby="add-branch-code-hint"
              type="text"
              value={code}
              onChange={(event) => setCode(event.target.value)}
              maxLength={32}
              placeholder="BLR"
              className="min-h-[44px] w-full rounded-md border border-line px-3 py-2 text-[15px]"
            />
            <span id="add-branch-code-hint" className="block text-[13px] text-muted">
              Useful if you already have codes for your sites.
            </span>
          </div>
        </div>

        {/*
          Under the fields and above the button, which is where the reader is
          looking when the answer arrives. `live` so it is announced rather
          than only drawn.
        */}
        {feedback && (
          <Notice tone={feedback.tone} live>
            {feedback.text}
          </Notice>
        )}

        <Button type="submit" disabled={busy}>
          {busy ? "Adding…" : "Add branch"}
        </Button>
      </form>
    </Card>
  );
}

function BranchList({
  branches,
  mayManage,
  feedback,
  onChanged,
  onFailed,
}: {
  branches: Branch[];
  mayManage: boolean;
  feedback: Feedback | null;
  onChanged: (branchId: string, message: string) => void;
  onFailed: (branchId: string, message: string) => void;
}) {
  // Live branches first. An archived one is still shown, because users and
  // employees tagged before it closed still point at it.
  const live = branches.filter((branch) => !branch.archived_at);
  const archived = branches.filter((branch) => branch.archived_at);

  if (branches.length === 0) {
    return (
      <Card>
        <SectionTitle>Your branches</SectionTitle>
        <Prose>
          This company has no branches yet. Companies that operate from one
          place do not need them &mdash; everyone sees every request, which is
          how this account works today.
        </Prose>
      </Card>
    );
  }

  return (
    <Card>
      <div className="space-y-4">
        <SectionTitle>Your branches</SectionTitle>

        <ul className="divide-y divide-line">
          {live.map((branch) => (
            <BranchRow
              key={branch.id}
              branch={branch}
              mayManage={mayManage}
              feedback={feedback?.target === branch.id ? feedback : null}
              onChanged={onChanged}
              onFailed={onFailed}
            />
          ))}
        </ul>

        {archived.length > 0 && (
          <div className="space-y-2 pt-2">
            <h3 className="text-[15px] font-medium text-muted">Archived</h3>
            <Prose>
              Archived branches no longer appear when assigning someone, but
              anyone already assigned keeps their branch and past requests stay
              readable.
            </Prose>
            <ul className="divide-y divide-line">
              {archived.map((branch) => (
                <BranchRow
                  key={branch.id}
                  branch={branch}
                  mayManage={mayManage}
                  feedback={feedback?.target === branch.id ? feedback : null}
                  onChanged={onChanged}
                  onFailed={onFailed}
                />
              ))}
            </ul>
          </div>
        )}
      </div>
    </Card>
  );
}

function BranchRow({
  branch,
  mayManage,
  feedback,
  onChanged,
  onFailed,
}: {
  branch: Branch;
  mayManage: boolean;
  feedback: Feedback | null;
  onChanged: (branchId: string, message: string) => void;
  onFailed: (branchId: string, message: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(branch.name);
  const [code, setCode] = useState(branch.code ?? "");
  const [busy, setBusy] = useState(false);

  const isArchived = Boolean(branch.archived_at);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;

    const trimmed = name.trim();
    if (!trimmed) {
      onFailed(branch.id, "A branch needs a name.");
      return;
    }

    setBusy(true);
    try {
      // Only what changed. Sending the whole row would rewrite fields nobody
      // touched, and `code: ""` is not the same request as leaving it alone.
      const changes: { name?: string; code?: string | null } = {};
      if (trimmed !== branch.name) changes.name = trimmed;
      const nextCode = code.trim();
      if (nextCode !== (branch.code ?? "")) changes.code = nextCode || null;

      if (Object.keys(changes).length === 0) {
        setEditing(false);
        return;
      }

      await updateBranch(branch.id, changes);
      setEditing(false);
      onChanged(branch.id, `${trimmed} updated.`);
    } catch (caught) {
      onFailed(
        branch.id,
        caught instanceof PortalError
          ? caught.message
          : "That change could not be saved.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function setArchived(next: boolean) {
    if (busy) return;
    setBusy(true);
    try {
      await updateBranch(branch.id, { archived: next });
      onChanged(
        branch.id,
        next
          ? `${branch.name} archived. Nobody new can be assigned to it.`
          : `${branch.name} restored.`,
      );
    } catch (caught) {
      onFailed(
        branch.id,
        caught instanceof PortalError
          ? caught.message
          : "That branch could not be changed.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (editing) {
    return (
      <li className="py-4">
        <form onSubmit={save} className="space-y-3">
          {/* Ids are scoped to the branch: two rows open at once would
              otherwise share an id, and a label would point at whichever
              input the browser found first. */}
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label
                htmlFor={`branch-${branch.id}-name`}
                className="block text-[15px] font-medium"
              >
                Name
              </label>
              <input
                id={`branch-${branch.id}-name`}
                type="text"
                value={name}
                onChange={(event) => setName(event.target.value)}
                maxLength={120}
                required
                className="min-h-[44px] w-full rounded-md border border-line px-3 py-2 text-[15px]"
              />
            </div>
            <div className="space-y-1.5">
              <label
                htmlFor={`branch-${branch.id}-code`}
                className="block text-[15px] font-medium"
              >
                Short code <span className="font-normal text-muted">(optional)</span>
              </label>
              <input
                id={`branch-${branch.id}-code`}
                type="text"
                value={code}
                onChange={(event) => setCode(event.target.value)}
                maxLength={32}
                className="min-h-[44px] w-full rounded-md border border-line px-3 py-2 text-[15px]"
              />
            </div>
          </div>
          {feedback && (
            <Notice tone={feedback.tone} live>
              {feedback.text}
            </Notice>
          )}

          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={busy}>
              {busy ? "Saving…" : "Save"}
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => {
                setName(branch.name);
                setCode(branch.code ?? "");
                setEditing(false);
              }}
            >
              Cancel
            </Button>
          </div>
        </form>
      </li>
    );
  }

  return (
    <li className="space-y-3 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[15px] font-medium">
            {branch.name}
            {branch.code && (
              <span className="ml-2 font-normal text-muted">{branch.code}</span>
            )}
          </p>
          {isArchived && (
            <p className="text-[13px] text-muted">
              Archived &mdash; not offered when assigning someone
            </p>
          )}
        </div>

        {mayManage && (
          <div className="flex flex-wrap gap-2">
            {!isArchived && (
              <Button
                type="button"
                variant="secondary"
                disabled={busy}
                onClick={() => setEditing(true)}
              >
                Rename
              </Button>
            )}
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => void setArchived(!isArchived)}
            >
              {isArchived ? "Restore" : "Archive"}
            </Button>
          </div>
        )}
      </div>

      {/*
        Under this row's own controls. Held by the page rather than here, so
        that archiving - which moves the row into the archived list and
        unmounts this component - does not take the confirmation with it.
      */}
      {feedback && (
        <Notice tone={feedback.tone} live>
          {feedback.text}
        </Notice>
      )}
    </li>
  );
}
