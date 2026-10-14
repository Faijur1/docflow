// @vitest-environment jsdom

/**
 * The Team page, rendered.
 *
 * Four things are specific to this page and worth pinning.
 *
 * ONE: a member must not be fetched for. Every route behind this page needs
 * users:manage, so a fetch would 403 under an explanation the reader has
 * already seen. This is the OPPOSITE of the branches page, where reading is
 * open to everyone - and getting it backwards either way produces a wrong
 * page, as the branches live check showed.
 *
 * TWO: the page must not claim an invitation was sent. The API answers
 * identically whether one was created or the address already had an account,
 * because emails are unique platform-wide. "Invitation sent to X" would be a
 * sentence the server deliberately refused to stand behind, so the page shows
 * the server's own wording.
 *
 * THREE: both destructive actions ask twice. Disabling ends access on that
 * person's next request, including a session open right now; withdrawing an
 * invitation invalidates the token, so the link in somebody's inbox stops
 * working and a replacement is a different link. Neither can be undone by
 * clicking again. Restoring access does not ask, because asking about
 * everything teaches people to click through the question.
 *
 * FOUR: the owner and yourself have no Change or Disable controls. The API
 * refuses both, and a dead button that returns 409 is a worse answer than no
 * button.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const replace = vi.fn();
// One router object: a new one per render changes the page's useCallback
// identity and re-fires its effect in a loop. Next's own router is stable.
const router = { replace, push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

const {
  currentSession,
  listColleagues,
  listInvitations,
  listBranches,
  inviteColleague,
  revokeInvitation,
  updateColleague,
  setColleagueDisabled,
} = vi.hoisted(() => ({
  currentSession: vi.fn(),
  listColleagues: vi.fn(),
  listInvitations: vi.fn(),
  listBranches: vi.fn(),
  inviteColleague: vi.fn(),
  revokeInvitation: vi.fn(),
  updateColleague: vi.fn(),
  setColleagueDisabled: vi.fn(),
}));

vi.mock("@/lib/portal", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/portal")>();
  return {
    ...actual,
    currentSession,
    listColleagues,
    listInvitations,
    listBranches,
    inviteColleague,
    revokeInvitation,
    updateColleague,
    setColleagueDisabled,
  };
});

import TeamPage from "@/app/dashboard/team/page";
import { PortalError } from "@/lib/portal";

const MUMBAI = "7ebdefcb-c7cc-47a0-ac84-514ea34fa66a";
const CLOSED = "7ebdefcb-c7cc-47a0-ac84-514ea34fa66b";
const OWNER_ID = "owner-1";
const ADMIN_ID = "admin-1";
const MEMBER_ID = "member-1";
const INVITE_ID = "invite-1";

function session(role: string, userId: string) {
  return {
    user: {
      id: userId,
      email: "priya@acme.example",
      full_name: "Priya Nair",
      role,
      location_id: null,
      location_name: null,
    },
    company_id: "c1",
    company_name: "Acme Pvt Ltd",
    company_status: "verified",
    expires_at: null,
  };
}

const PEOPLE = {
  users: [
    { id: OWNER_ID, email: "owner@acme.example", full_name: "Owner Person",
      role: "owner", location_id: null, location_name: null, disabled: false,
      email_verified: true, last_login_at: null },
    { id: ADMIN_ID, email: "priya@acme.example", full_name: "Priya Nair",
      role: "admin", location_id: null, location_name: null, disabled: false,
      email_verified: true, last_login_at: null },
    { id: MEMBER_ID, email: "ravi@acme.example", full_name: "Ravi Kumar",
      role: "member", location_id: MUMBAI, location_name: "Mumbai",
      disabled: false, email_verified: false, last_login_at: null },
  ],
};

const INVITES = {
  invites: [
    { id: INVITE_ID, email: "new@acme.example", full_name: "Fresh Invitee",
      role: "member", location_id: MUMBAI, location_name: "Mumbai",
      status: "pending", expires_at: "2099-01-01T00:00:00Z",
      created_at: "2026-10-10T00:00:00Z" },
    { id: "invite-2", email: "half@acme.example", full_name: "Half Way",
      role: "member", location_id: null, location_name: null,
      status: "awaiting_code", expires_at: "2099-01-01T00:00:00Z",
      created_at: "2026-10-09T00:00:00Z" },
    // Finished and cancelled invitations must not appear as waiting.
    { id: "invite-3", email: "done@acme.example", full_name: "Already In",
      role: "member", location_id: null, location_name: null,
      status: "accepted", expires_at: "2026-10-01T00:00:00Z",
      created_at: "2026-09-01T00:00:00Z" },
    { id: "invite-4", email: "gone@acme.example", full_name: "Withdrawn",
      role: "member", location_id: null, location_name: null,
      status: "cancelled", expires_at: "2026-10-01T00:00:00Z",
      created_at: "2026-09-02T00:00:00Z" },
  ],
};

const BRANCHES = {
  total: 2,
  locations: [
    { id: MUMBAI, name: "Mumbai", code: null, archived_at: null,
      created_at: "2026-09-01T00:00:00Z" },
    { id: CLOSED, name: "Surat", code: null,
      archived_at: "2026-10-01T00:00:00Z", created_at: "2026-09-02T00:00:00Z" },
  ],
};

function row(name: string): HTMLElement {
  return screen.getByText(name).closest("li")!;
}

beforeEach(() => {
  replace.mockReset();
  currentSession.mockReset().mockResolvedValue(session("admin", ADMIN_ID));
  listColleagues.mockReset().mockResolvedValue(PEOPLE);
  listInvitations.mockReset().mockResolvedValue(INVITES);
  listBranches.mockReset().mockResolvedValue(BRANCHES);
  inviteColleague.mockReset();
  revokeInvitation.mockReset();
  updateColleague.mockReset();
  setColleagueDisabled.mockReset();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

// -----------------------------------------------------------------------------
// Who may see any of it
// -----------------------------------------------------------------------------

describe("who may see the page", () => {
  it("does not fetch anything for a member", async () => {
    currentSession.mockResolvedValue(session("member", MEMBER_ID));

    render(<TeamPage />);

    expect(
      await screen.findByText(/only an owner or an admin can see and manage/i),
    ).toBeTruthy();
    // Every route here needs users:manage, so asking would simply 403.
    expect(listColleagues).not.toHaveBeenCalled();
    expect(listInvitations).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /send invitation/i })).toBeNull();
  });

  it("shows an admin the people and the invite form", async () => {
    render(<TeamPage />);

    expect(await screen.findByText("Ravi Kumar")).toBeTruthy();
    expect(screen.getByRole("button", { name: /send invitation/i })).toBeTruthy();
  });

  it("explains itself to a company still being reviewed", async () => {
    currentSession.mockResolvedValue({
      ...session("admin", ADMIN_ID),
      company_status: "pending_verification",
    });

    render(<TeamPage />);

    expect(await screen.findByText(/still being reviewed/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /send invitation/i })).toBeNull();
  });

  it("sends an unauthenticated visitor to sign in", async () => {
    currentSession.mockRejectedValue(new PortalError("nope", 401));

    render(<TeamPage />);

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  });
});

// -----------------------------------------------------------------------------
// Inviting
// -----------------------------------------------------------------------------

describe("inviting a colleague", () => {
  it("sends the name, address, role and branch", async () => {
    inviteColleague.mockResolvedValue({ message: "on its way" });
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.type(screen.getByLabelText(/their name/i), "New Person");
    await userEvent.type(
      screen.getByLabelText(/their work email/i),
      "new.person@acme.example",
    );
    await userEvent.selectOptions(screen.getByLabelText(/^role$/i), "admin");
    await userEvent.selectOptions(screen.getByLabelText(/^branch/i), MUMBAI);
    await userEvent.click(screen.getByRole("button", { name: /send invitation/i }));

    await waitFor(() =>
      expect(inviteColleague).toHaveBeenCalledWith({
        email: "new.person@acme.example",
        full_name: "New Person",
        role: "admin",
        location_id: MUMBAI,
      }),
    );
  });

  it("repeats the server's hedge rather than claiming it was sent", async () => {
    // The API will not say whether an invitation was created, because an
    // address that already has an account produces the same answer.
    inviteColleague.mockResolvedValue({
      message: "If that address can be invited, an invitation is on its way to it.",
    });
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.type(screen.getByLabelText(/their name/i), "New Person");
    await userEvent.type(
      screen.getByLabelText(/their work email/i),
      "new.person@acme.example",
    );
    await userEvent.click(screen.getByRole("button", { name: /send invitation/i }));

    expect(await screen.findByText(/if that address can be invited/i)).toBeTruthy();
    // Not a claim the server refused to make.
    expect(screen.queryByText(/invitation sent to/i)).toBeNull();
  });

  it("offers only branches that can still be assigned", async () => {
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    const picker = screen.getByLabelText(/^branch/i);
    const options = within(picker).getAllByRole("option").map((o) => o.textContent);
    expect(options).toContain("Mumbai");
    // Archived branches are refused by the API, so offering one would offer a
    // choice that fails.
    expect(options).not.toContain("Surat");
  });

  it("points at the branches page when there are none", async () => {
    listBranches.mockResolvedValue({ total: 0, locations: [] });
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    expect(screen.getByText(/you have no branches yet/i)).toBeTruthy();
    // Plain property rather than a jest-dom matcher: this project does not
    // install jest-dom, and one fewer dependency is worth an explicit check.
    const picker = screen.getByLabelText(/^branch/i) as HTMLSelectElement;
    expect(picker.disabled).toBe(true);
  });

  it("shows a refusal beside the invite form", async () => {
    inviteColleague.mockRejectedValue(
      new PortalError("That address is not allowed.", 422),
    );
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.type(screen.getByLabelText(/their name/i), "X");
    await userEvent.type(screen.getByLabelText(/their work email/i), "x@acme.example");
    await userEvent.click(screen.getByRole("button", { name: /send invitation/i }));

    const message = await screen.findByText(/not allowed/i);
    const form = screen
      .getByRole("button", { name: /send invitation/i })
      .closest("form")!;
    expect(form.contains(message)).toBe(true);
  });
});

// -----------------------------------------------------------------------------
// Invitations waiting
// -----------------------------------------------------------------------------

describe("invitations waiting", () => {
  it("lists only the ones still waiting on the invitee", async () => {
    render(<TeamPage />);
    await screen.findByText("Fresh Invitee");

    expect(screen.getByText("Half Way")).toBeTruthy();
    // Accepted and cancelled are finished, not waiting.
    expect(screen.queryByText("Already In")).toBeNull();
    expect(screen.queryByText("Withdrawn")).toBeNull();
  });

  it("says what someone awaiting a code is waiting for", async () => {
    render(<TeamPage />);
    await screen.findByText("Half Way");

    expect(
      within(row("Half Way")).getByText(/need to enter the emailed code/i),
    ).toBeTruthy();
  });

  it("asks before withdrawing", async () => {
    render(<TeamPage />);
    await screen.findByText("Fresh Invitee");

    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /^withdraw$/i }),
    );

    // Nothing has happened yet.
    expect(revokeInvitation).not.toHaveBeenCalled();
    expect(
      screen.getByText(/withdraw the invitation to new@acme\.example\?/i),
    ).toBeTruthy();
  });

  it("says what withdrawing actually does", async () => {
    // It cannot be undone by clicking again: the token is invalidated, and a
    // replacement invitation is a different link.
    render(<TeamPage />);
    await screen.findByText("Fresh Invitee");

    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /^withdraw$/i }),
    );

    const panel = row("Fresh Invitee");
    expect(within(panel).getByText(/link stops working immediately/i)).toBeTruthy();
    expect(within(panel).getByText(/invite them again/i)).toBeTruthy();
  });

  it("does nothing if the confirmation is cancelled", async () => {
    render(<TeamPage />);
    await screen.findByText("Fresh Invitee");

    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /^withdraw$/i }),
    );
    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /cancel/i }),
    );

    expect(revokeInvitation).not.toHaveBeenCalled();
    expect(screen.queryByText(/link stops working immediately/i)).toBeNull();
    // And the invitation is still listed.
    expect(screen.getByText("Fresh Invitee")).toBeTruthy();
  });

  it("asks on one row without asking on the others", async () => {
    render(<TeamPage />);
    await screen.findByText("Fresh Invitee");

    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /^withdraw$/i }),
    );

    // Half Way keeps its ordinary button; the question belongs to one row.
    expect(
      within(row("Half Way")).getByRole("button", { name: /^withdraw$/i }),
    ).toBeTruthy();
    expect(
      within(row("Half Way")).queryByRole("button", { name: /yes, withdraw/i }),
    ).toBeNull();
  });

  it("withdraws once confirmed, and reports it on that row", async () => {
    revokeInvitation.mockResolvedValue({ id: INVITE_ID });
    render(<TeamPage />);
    await screen.findByText("Fresh Invitee");

    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /^withdraw$/i }),
    );
    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /yes, withdraw/i }),
    );

    await waitFor(() => expect(revokeInvitation).toHaveBeenCalledWith(INVITE_ID));
    const message = await screen.findByText(/was withdrawn/i);
    expect(row("Fresh Invitee").contains(message)).toBe(true);
  });

  it("shows a withdrawal failure on that row and nowhere else", async () => {
    revokeInvitation.mockRejectedValue(
      new PortalError("That invitation is no longer outstanding.", 409),
    );
    render(<TeamPage />);
    await screen.findByText("Fresh Invitee");

    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /^withdraw$/i }),
    );
    await userEvent.click(
      within(row("Fresh Invitee")).getByRole("button", { name: /yes, withdraw/i }),
    );

    const message = await screen.findByText(/no longer outstanding/i);
    expect(row("Fresh Invitee").contains(message)).toBe(true);
    expect(row("Half Way").contains(message)).toBe(false);
  });
});

// -----------------------------------------------------------------------------
// Managing people
// -----------------------------------------------------------------------------

describe("managing people", () => {
  it("offers no controls on the owner's row", async () => {
    render(<TeamPage />);
    await screen.findByText("Owner Person");

    const owner = row("Owner Person");
    expect(within(owner).queryByRole("button", { name: /change/i })).toBeNull();
    expect(within(owner).queryByRole("button", { name: /disable/i })).toBeNull();
    expect(
      within(owner).getByText(/owner.+cannot be changed/i),
    ).toBeTruthy();
  });

  it("offers no controls on your own row", async () => {
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    // The signed-in admin is Priya.
    const self = row("Priya Nair");
    expect(within(self).getByText(/\(you\)/i)).toBeTruthy();
    expect(within(self).queryByRole("button", { name: /change/i })).toBeNull();
    expect(within(self).queryByRole("button", { name: /disable/i })).toBeNull();
  });

  it("sends only the role when only the role changed", async () => {
    updateColleague.mockResolvedValue({ ...PEOPLE.users[2], role: "admin" });
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.click(
      within(row("Ravi Kumar")).getByRole("button", { name: /change/i }),
    );
    await userEvent.selectOptions(
      screen.getByLabelText(/^role$/i, { selector: `#person-${MEMBER_ID}-role` }),
      "admin",
    );
    await userEvent.click(screen.getByRole("button", { name: /^save$/i }));

    // location_id absent: this person keeps their branch. Sending it would
    // mean "set the branch", and the API treats presence as intent.
    await waitFor(() =>
      expect(updateColleague).toHaveBeenCalledWith(MEMBER_ID, { role: "admin" }),
    );
  });

  it("sends an explicit null when a branch is cleared", async () => {
    updateColleague.mockResolvedValue({ ...PEOPLE.users[2], location_id: null });
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.click(
      within(row("Ravi Kumar")).getByRole("button", { name: /change/i }),
    );
    await userEvent.selectOptions(
      screen.getByLabelText(/^branch$/i, {
        selector: `#person-${MEMBER_ID}-branch`,
      }),
      "",
    );
    await userEvent.click(screen.getByRole("button", { name: /^save$/i }));

    await waitFor(() =>
      expect(updateColleague).toHaveBeenCalledWith(MEMBER_ID, {
        location_id: null,
      }),
    );
  });

  it("saves nothing when nothing was changed", async () => {
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.click(
      within(row("Ravi Kumar")).getByRole("button", { name: /change/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: /^save$/i }));

    // A request that changes nothing would still write an audit entry
    // describing a change.
    expect(updateColleague).not.toHaveBeenCalled();
  });
});

// -----------------------------------------------------------------------------
// Disabling
// -----------------------------------------------------------------------------

describe("disabling an account", () => {
  it("asks before doing it", async () => {
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.click(
      within(row("Ravi Kumar")).getByRole("button", { name: /^disable$/i }),
    );

    // Nothing has happened yet.
    expect(setColleagueDisabled).not.toHaveBeenCalled();
    expect(screen.getByText(/disable ravi kumar\?/i)).toBeTruthy();
    // And it says what it actually does.
    expect(screen.getByText(/signed out on their next action/i)).toBeTruthy();
  });

  it("does it once confirmed", async () => {
    setColleagueDisabled.mockResolvedValue({ ...PEOPLE.users[2], disabled: true });
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.click(
      within(row("Ravi Kumar")).getByRole("button", { name: /^disable$/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: /yes, disable/i }));

    await waitFor(() =>
      expect(setColleagueDisabled).toHaveBeenCalledWith(MEMBER_ID, true),
    );
  });

  it("does nothing if the confirmation is cancelled", async () => {
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    await userEvent.click(
      within(row("Ravi Kumar")).getByRole("button", { name: /^disable$/i }),
    );
    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));

    expect(setColleagueDisabled).not.toHaveBeenCalled();
    expect(screen.queryByText(/disable ravi kumar\?/i)).toBeNull();
  });

  it("offers Restore, with no confirmation, for a disabled account", async () => {
    listColleagues.mockResolvedValue({
      users: [
        PEOPLE.users[0],
        PEOPLE.users[1],
        { ...PEOPLE.users[2], disabled: true },
      ],
    });
    setColleagueDisabled.mockResolvedValue({ ...PEOPLE.users[2], disabled: false });
    render(<TeamPage />);
    await screen.findByText("Ravi Kumar");

    expect(within(row("Ravi Kumar")).getByText(/cannot sign in/i)).toBeTruthy();
    await userEvent.click(
      within(row("Ravi Kumar")).getByRole("button", { name: /restore/i }),
    );

    // Restoring access is not the destructive direction, so it does not ask.
    await waitFor(() =>
      expect(setColleagueDisabled).toHaveBeenCalledWith(MEMBER_ID, false),
    );
  });
});
