"use client";

/**
 * The people at a company: inviting them, and managing them afterwards.
 *
 * WHY THIS PAGE DOES NOT FETCH FOR A MEMBER, AND BRANCHES DOES
 * -----------------------------------------------------------
 * Every route behind this page needs `users:manage`, which only owner and
 * admin carry. The branch list is readable by anyone, so that page fetches for
 * everybody; here a fetch would simply 403 under an explanation the reader has
 * already seen. The two pages differ because the API differs, not because one
 * of them is being careful.
 *
 * WHAT AN INVITATION RESPONSE DOES NOT TELL US
 * --------------------------------------------
 * The API answers the same way whether an invitation was created or the
 * address already had an account, because emails are unique platform-wide and
 * saying otherwise would let one company discover where somebody works. So
 * this page repeats the API's hedge rather than claiming the invitation was
 * sent. Saying "Invitation sent to X" would be a sentence the server
 * deliberately refused to stand behind.
 *
 * WHY THE TWO DESTRUCTIVE ACTIONS ASK TWICE
 * -----------------------------------------
 * Disabling ends that person's access on their very next request, including a
 * session they have open right now. Withdrawing an invitation invalidates the
 * token, so the link in somebody's inbox stops working and a replacement is a
 * different link. Neither is a preference, neither can be undone by clicking
 * again, and a single mis-aimed click should not do either.
 *
 * Restoring access and the ordinary edits do NOT ask, because they are not
 * the destructive direction - asking about everything teaches people to click
 * through the question.
 *
 * WHERE A MESSAGE APPEARS
 * -----------------------
 * Beside the control that caused it, held here and addressed to a target, for
 * the same reasons as the branches page: a banner at the top reads as being
 * about something else, and a message owned by a row disappears when that row
 * moves between sections.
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
  Colleague,
  Invitation,
  PortalError,
  Session,
  inviteColleague,
  listBranches,
  listColleagues,
  listInvitations,
  revokeInvitation,
  setColleagueDisabled,
  updateColleague,
  currentSession,
} from "@/lib/portal";

const MANAGING_ROLES = new Set(["owner", "admin"]);

/** A message, and which control it is about. */
interface Feedback {
  target: string;
  tone: "success" | "error";
  text: string;
}

/** Invitations that are still waiting on the invitee. */
const OUTSTANDING = new Set(["pending", "awaiting_code"]);

export default function TeamPage() {
  const router = useRouter();

  const [session, setSession] = useState<Session | null>(null);
  const [colleagues, setColleagues] = useState<Colleague[] | null>(null);
  const [invitations, setInvitations] = useState<Invitation[]>([]);
  const [branches, setBranches] = useState<Branch[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const load = useCallback(async () => {
    try {
      const current = await currentSession();
      setSession(current);

      if (!MANAGING_ROLES.has(current.user?.role ?? "")) {
        // Not withheld politely - genuinely refused by every route here.
        setColleagues([]);
        setError(null);
        return;
      }

      const [people, invites, places] = await Promise.all([
        listColleagues(),
        listInvitations(),
        listBranches(),
      ]);
      setColleagues(people.users);
      setInvitations(invites.invites);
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
          : "Something went wrong loading your team.",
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

  if (!session || colleagues === null) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  const role = session.user?.role ?? "";
  const mayManage = MANAGING_ROLES.has(role);
  const pending = session.company_status !== "verified";
  const canAct = mayManage && !pending;
  // Branches that can still be assigned. An archived one is refused by the
  // API, so offering it would be offering a choice that fails.
  const openBranches = branches.filter((branch) => !branch.archived_at);

  const report = (target: string, tone: "success" | "error", text: string) =>
    setFeedback({ target, tone, text });

  const reload = (target: string, text: string) => {
    report(target, "success", text);
    void load();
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
          <PageTitle>People</PageTitle>
          <Prose>
            Everyone who can sign in to {session.company_name}, and the
            invitations you have sent. Assign someone to a branch and they see
            that branch&rsquo;s requests rather than all of them.
          </Prose>
        </div>

        {!mayManage && (
          <Notice tone="info">
            Only an owner or an admin can see and manage who works here. Ask one
            of them if somebody needs adding or removing.
          </Notice>
        )}

        {mayManage && pending && (
          <Notice tone="info">
            Your company is still being reviewed, so you cannot invite
            colleagues yet. You will be emailed when the review is complete.
          </Notice>
        )}

        {error && <Notice tone="error">{error}</Notice>}

        {canAct && (
          <InviteForm
            branches={openBranches}
            feedback={feedback?.target === "invite" ? feedback : null}
            onSent={(text) => reload("invite", text)}
            onFailed={(text) => report("invite", "error", text)}
          />
        )}

        {mayManage && (
          <>
            <PendingInvitations
              invitations={invitations}
              canAct={canAct}
              feedback={feedback}
              onChanged={reload}
              onFailed={(target, text) => report(target, "error", text)}
            />

            <Colleagues
              colleagues={colleagues}
              branches={openBranches}
              canAct={canAct}
              currentUserId={session.user?.id ?? null}
              feedback={feedback}
              onChanged={reload}
              onFailed={(target, text) => report(target, "error", text)}
            />
          </>
        )}
      </div>
    </Page>
  );
}

// -----------------------------------------------------------------------------
// Inviting
// -----------------------------------------------------------------------------

function InviteForm({
  branches,
  feedback,
  onSent,
  onFailed,
}: {
  branches: Branch[];
  feedback: Feedback | null;
  onSent: (message: string) => void;
  onFailed: (message: string) => void;
}) {
  const [email, setEmail] = useState("");
  const [fullName, setFullName] = useState("");
  const [inviteRole, setInviteRole] = useState<"admin" | "member">("member");
  const [branchId, setBranchId] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;

    const trimmedName = fullName.trim();
    const trimmedEmail = email.trim();
    if (!trimmedName || !trimmedEmail) {
      onFailed("A name and an email address are both needed.");
      return;
    }

    setBusy(true);
    try {
      const result = await inviteColleague({
        email: trimmedEmail,
        full_name: trimmedName,
        role: inviteRole,
        location_id: branchId || null,
      });
      setEmail("");
      setFullName("");
      setBranchId("");
      setInviteRole("member");
      // The server's own wording. It will not confirm that an invitation was
      // created, so neither does this.
      onSent(result.message);
    } catch (caught) {
      onFailed(
        caught instanceof PortalError
          ? caught.message
          : "That invitation could not be sent.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <form onSubmit={submit} className="space-y-4">
        <SectionTitle>Invite a colleague</SectionTitle>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label
              htmlFor="invite-name"
              className="block text-[15px] font-medium"
            >
              Their name
            </label>
            <input
              id="invite-name"
              aria-describedby="invite-name-hint"
              type="text"
              value={fullName}
              onChange={(event) => setFullName(event.target.value)}
              maxLength={200}
              required
              className="min-h-[44px] w-full rounded-md border border-line px-3 py-2 text-[15px]"
            />
            <span id="invite-name-hint" className="block text-[13px] text-muted">
              So they can see the invitation is meant for them.
            </span>
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="invite-email"
              className="block text-[15px] font-medium"
            >
              Their work email
            </label>
            <input
              id="invite-email"
              type="email"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              maxLength={320}
              required
              className="min-h-[44px] w-full rounded-md border border-line px-3 py-2 text-[15px]"
            />
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="invite-role"
              className="block text-[15px] font-medium"
            >
              Role
            </label>
            <select
              id="invite-role"
              aria-describedby="invite-role-hint"
              value={inviteRole}
              onChange={(event) =>
                setInviteRole(event.target.value as "admin" | "member")
              }
              className="min-h-[44px] w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px]"
            >
              <option value="member">Member</option>
              <option value="admin">Admin</option>
            </select>
            <span id="invite-role-hint" className="block text-[13px] text-muted">
              An admin can invite people, manage branches and see every
              branch&rsquo;s requests. A member works their own branch.
            </span>
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="invite-branch"
              className="block text-[15px] font-medium"
            >
              Branch <span className="font-normal text-muted">(optional)</span>
            </label>
            <select
              id="invite-branch"
              aria-describedby="invite-branch-hint"
              value={branchId}
              onChange={(event) => setBranchId(event.target.value)}
              disabled={branches.length === 0}
              className="min-h-[44px] w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] disabled:opacity-60"
            >
              <option value="">No particular branch</option>
              {branches.map((branch) => (
                <option key={branch.id} value={branch.id}>
                  {branch.name}
                </option>
              ))}
            </select>
            <span
              id="invite-branch-hint"
              className="block text-[13px] text-muted"
            >
              {branches.length === 0 ? (
                <>
                  You have no branches yet.{" "}
                  <Link href="/dashboard/branches" className="underline">
                    Add one
                  </Link>{" "}
                  if you want to route requests by place.
                </>
              ) : (
                <>
                  A member with a branch sees only that branch&rsquo;s
                  requests. Leave this blank and they see all of them.
                </>
              )}
            </span>
          </div>
        </div>

        {feedback && (
          <Notice tone={feedback.tone} live>
            {feedback.text}
          </Notice>
        )}

        <Button type="submit" disabled={busy}>
          {busy ? "Sending…" : "Send invitation"}
        </Button>
      </form>
    </Card>
  );
}

// -----------------------------------------------------------------------------
// Invitations still waiting
// -----------------------------------------------------------------------------

function PendingInvitations({
  invitations,
  canAct,
  feedback,
  onChanged,
  onFailed,
}: {
  invitations: Invitation[];
  canAct: boolean;
  feedback: Feedback | null;
  onChanged: (target: string, message: string) => void;
  onFailed: (target: string, message: string) => void;
}) {
  const outstanding = invitations.filter((invite) =>
    OUTSTANDING.has(invite.status),
  );

  if (outstanding.length === 0) return null;

  return (
    <Card>
      <div className="space-y-4">
        <SectionTitle>Invitations waiting</SectionTitle>
        <Prose>
          These people have been invited but have not finished setting up their
          account. Withdrawing an invitation stops the link working.
        </Prose>

        <ul className="divide-y divide-line">
          {outstanding.map((invite) => (
            <InvitationRow
              key={invite.id}
              invite={invite}
              canAct={canAct}
              feedback={feedback?.target === invite.id ? feedback : null}
              onChanged={onChanged}
              onFailed={onFailed}
            />
          ))}
        </ul>
      </div>
    </Card>
  );
}

function InvitationRow({
  invite,
  canAct,
  feedback,
  onChanged,
  onFailed,
}: {
  invite: Invitation;
  canAct: boolean;
  feedback: Feedback | null;
  onChanged: (target: string, message: string) => void;
  onFailed: (target: string, message: string) => void;
}) {
  const [confirmingWithdraw, setConfirmingWithdraw] = useState(false);
  const [busy, setBusy] = useState(false);

  async function revoke() {
    if (busy) return;
    setBusy(true);
    try {
      await revokeInvitation(invite.id);
      setConfirmingWithdraw(false);
      onChanged(invite.id, `The invitation to ${invite.email} was withdrawn.`);
    } catch (caught) {
      onFailed(
        invite.id,
        caught instanceof PortalError
          ? caught.message
          : "That invitation could not be withdrawn.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="space-y-3 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[15px] font-medium">{invite.full_name}</p>
          <p className="text-[13px] text-muted">
            {invite.email} &middot; {invite.role}
            {invite.location_name ? ` · ${invite.location_name}` : ""}
          </p>
          <p className="text-[13px] text-muted">
            {invite.status === "awaiting_code"
              ? "They have chosen a password and need to enter the emailed code."
              : "They have not opened the invitation yet."}
          </p>
        </div>

        {canAct && !confirmingWithdraw && (
          <Button
            type="button"
            variant="secondary"
            disabled={busy}
            onClick={() => setConfirmingWithdraw(true)}
          >
            Withdraw
          </Button>
        )}
      </div>

      {/*
        Asks first, like disabling an account does. Withdrawing cannot be
        undone - the token is invalidated, and a replacement invitation is a
        new link to a new token - so the panel says what happens rather than
        just asking twice.
      */}
      {confirmingWithdraw && (
        <div className="space-y-2 rounded-md border border-line bg-canvas p-3">
          <p className="text-[15px]">
            Withdraw the invitation to {invite.email}? Their link stops working
            immediately. If they still need an account, you will have to invite
            them again, which sends a new link.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="danger"
              disabled={busy}
              onClick={() => void revoke()}
            >
              {busy ? "Withdrawing…" : "Yes, withdraw"}
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => setConfirmingWithdraw(false)}
            >
              Cancel
            </Button>
          </div>
        </div>
      )}

      {feedback && (
        <Notice tone={feedback.tone} live>
          {feedback.text}
        </Notice>
      )}
    </li>
  );
}

// -----------------------------------------------------------------------------
// People with accounts
// -----------------------------------------------------------------------------

function Colleagues({
  colleagues,
  branches,
  canAct,
  currentUserId,
  feedback,
  onChanged,
  onFailed,
}: {
  colleagues: Colleague[];
  branches: Branch[];
  canAct: boolean;
  currentUserId: string | null;
  feedback: Feedback | null;
  onChanged: (target: string, message: string) => void;
  onFailed: (target: string, message: string) => void;
}) {
  return (
    <Card>
      <div className="space-y-4">
        <SectionTitle>People</SectionTitle>

        <ul className="divide-y divide-line">
          {colleagues.map((person) => (
            <ColleagueRow
              key={person.id}
              person={person}
              branches={branches}
              canAct={canAct}
              isSelf={person.id === currentUserId}
              feedback={feedback?.target === person.id ? feedback : null}
              onChanged={onChanged}
              onFailed={onFailed}
            />
          ))}
        </ul>
      </div>
    </Card>
  );
}

function ColleagueRow({
  person,
  branches,
  canAct,
  isSelf,
  feedback,
  onChanged,
  onFailed,
}: {
  person: Colleague;
  branches: Branch[];
  canAct: boolean;
  isSelf: boolean;
  feedback: Feedback | null;
  onChanged: (target: string, message: string) => void;
  onFailed: (target: string, message: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [confirmingDisable, setConfirmingDisable] = useState(false);
  const [busy, setBusy] = useState(false);

  const isOwner = person.role === "owner";
  // The API refuses both of these, so the buttons would be dead controls.
  // Hiding them is a courtesy; the refusal is the rule.
  const mayEditRole = canAct && !isOwner && !isSelf;
  const mayDisable = canAct && !isOwner && !isSelf;

  async function save(changes: {
    role?: "admin" | "member";
    location_id?: string | null;
  }) {
    if (busy) return;
    setBusy(true);
    try {
      await updateColleague(person.id, changes);
      setEditing(false);
      onChanged(person.id, `${person.full_name} updated.`);
    } catch (caught) {
      onFailed(
        person.id,
        caught instanceof PortalError
          ? caught.message
          : "That change could not be saved.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function setDisabled(next: boolean) {
    if (busy) return;
    setBusy(true);
    try {
      await setColleagueDisabled(person.id, next);
      setConfirmingDisable(false);
      onChanged(
        person.id,
        next
          ? `${person.full_name} can no longer sign in.`
          : `${person.full_name} can sign in again.`,
      );
    } catch (caught) {
      onFailed(
        person.id,
        caught instanceof PortalError
          ? caught.message
          : "That account could not be changed.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="space-y-3 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[15px] font-medium">
            {person.full_name}
            {isSelf && <span className="ml-2 text-muted">(you)</span>}
          </p>
          <p className="text-[13px] text-muted">
            {person.email} &middot; {person.role}
            {person.location_name
              ? ` · ${person.location_name}`
              : " · every branch"}
          </p>
          {person.disabled && (
            <p className="text-[13px] text-muted">
              Disabled &mdash; cannot sign in
            </p>
          )}
        </div>

        <div className="flex flex-wrap gap-2">
          {mayEditRole && !editing && (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => setEditing(true)}
            >
              Change
            </Button>
          )}
          {mayDisable && !person.disabled && !confirmingDisable && (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => setConfirmingDisable(true)}
            >
              Disable
            </Button>
          )}
          {mayDisable && person.disabled && (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => void setDisabled(false)}
            >
              Restore
            </Button>
          )}
        </div>
      </div>

      {isOwner && canAct && (
        <p className="text-[13px] text-muted">
          The owner&rsquo;s role cannot be changed and their account cannot be
          disabled.
        </p>
      )}

      {confirmingDisable && (
        <div className="space-y-2 rounded-md border border-line bg-canvas p-3">
          <p className="text-[15px]">
            Disable {person.full_name}? They will be signed out on their next
            action and will not be able to sign in again until you restore
            them. Any requests they have claimed stay claimed.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              variant="danger"
              disabled={busy}
              onClick={() => void setDisabled(true)}
            >
              {busy ? "Disabling…" : "Yes, disable"}
            </Button>
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() => setConfirmingDisable(false)}
            >
              Cancel
            </Button>
          </div>
        </div>
      )}

      {editing && (
        <EditColleague
          person={person}
          branches={branches}
          busy={busy}
          onSave={save}
          onCancel={() => setEditing(false)}
        />
      )}

      {feedback && (
        <Notice tone={feedback.tone} live>
          {feedback.text}
        </Notice>
      )}
    </li>
  );
}

function EditColleague({
  person,
  branches,
  busy,
  onSave,
  onCancel,
}: {
  person: Colleague;
  branches: Branch[];
  busy: boolean;
  onSave: (changes: {
    role?: "admin" | "member";
    location_id?: string | null;
  }) => void;
  onCancel: () => void;
}) {
  const [role, setRole] = useState(person.role as "admin" | "member");
  const [branchId, setBranchId] = useState(person.location_id ?? "");

  function submit(event: React.FormEvent) {
    event.preventDefault();

    // Only what changed. location_id is sent only when it differs, because
    // sending it always would mean "set the branch", and sending "" as null
    // on an unrelated role edit would quietly unroute this person.
    const changes: { role?: "admin" | "member"; location_id?: string | null } =
      {};
    if (role !== person.role) changes.role = role;
    const next = branchId || null;
    if (next !== (person.location_id ?? null)) changes.location_id = next;

    if (Object.keys(changes).length === 0) {
      onCancel();
      return;
    }
    onSave(changes);
  }

  return (
    <form onSubmit={submit} className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1.5">
          <label
            htmlFor={`person-${person.id}-role`}
            className="block text-[15px] font-medium"
          >
            Role
          </label>
          <select
            id={`person-${person.id}-role`}
            value={role}
            onChange={(event) =>
              setRole(event.target.value as "admin" | "member")
            }
            className="min-h-[44px] w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px]"
          >
            <option value="member">Member</option>
            <option value="admin">Admin</option>
          </select>
        </div>

        <div className="space-y-1.5">
          <label
            htmlFor={`person-${person.id}-branch`}
            className="block text-[15px] font-medium"
          >
            Branch
          </label>
          <select
            id={`person-${person.id}-branch`}
            value={branchId}
            onChange={(event) => setBranchId(event.target.value)}
            className="min-h-[44px] w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px]"
          >
            <option value="">Every branch</option>
            {branches.map((branch) => (
              <option key={branch.id} value={branch.id}>
                {branch.name}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </Button>
        <Button
          type="button"
          variant="secondary"
          disabled={busy}
          onClick={onCancel}
        >
          Cancel
        </Button>
      </div>
    </form>
  );
}
