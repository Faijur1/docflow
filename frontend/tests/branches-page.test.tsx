// @vitest-environment jsdom

/**
 * The Branches page, rendered.
 *
 * The first component tests in this project, and they start here because this
 * page has already produced two real defects that no other kind of test could
 * have caught.
 *
 * ONE: the page assumed reading the branch list required `locations:manage`,
 * skipped the fetch for a member, and rendered "this company has no branches
 * yet" while the company had three. tsc was happy, the build was happy, and
 * the client tests were happy - because the bug was in what the component
 * decided to render.
 *
 * TWO: messages appeared at the top of the page, far from the control that
 * caused them, so a refused duplicate name read as being about something
 * else. The fix places each message beside its own control, and "beside" is a
 * claim about the rendered tree. These tests assert containment rather than
 * mere presence, because a message that exists somewhere on the page is
 * exactly the bug that was reported.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

const replace = vi.fn();
/**
 * ONE router object, not a fresh one per call.
 *
 * The page's load() is a useCallback keyed on `router`, so a mock that
 * returned a new object each render changed its identity every time, re-fired
 * the effect, and fetched in a loop - four requests for a single click, which
 * also drained any mockResolvedValueOnce queue before the assertion ran.
 * Next's own useRouter is stable, so this matches the real thing rather than
 * working around the component.
 */
const router = { replace, push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({ useRouter: () => router }));

// Keep the real PortalError - the page branches on `instanceof` and on
// isUnauthenticated, so a stand-in class would make those paths untestable.
const { currentSession, listBranches, createBranch, updateBranch } = vi.hoisted(
  () => ({
    currentSession: vi.fn(),
    listBranches: vi.fn(),
    createBranch: vi.fn(),
    updateBranch: vi.fn(),
  }),
);

vi.mock("@/lib/portal", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/portal")>();
  return { ...actual, currentSession, listBranches, createBranch, updateBranch };
});

import BranchesPage from "@/app/dashboard/branches/page";
import { PortalError } from "@/lib/portal";

const MUMBAI = "7ebdefcb-c7cc-47a0-ac84-514ea34fa66a";
const PUNE = "de5d0f1b-a3fe-47bb-a6f2-9073bb8f2a7a";
const CLOSED = "de5d0f1b-a3fe-47bb-a6f2-9073bb8f2a7b";

function session(role: string, locationName: string | null = null) {
  return {
    user: {
      id: "u1",
      email: "person@acme.example",
      full_name: "Priya Nair",
      role,
      location_id: locationName ? MUMBAI : null,
      location_name: locationName,
    },
    company_id: "c1",
    company_name: "Acme Pvt Ltd",
    company_status: "verified",
    expires_at: null,
  };
}

const BRANCHES = {
  total: 3,
  locations: [
    { id: MUMBAI, name: "Mumbai", code: null, archived_at: null,
      created_at: "2026-09-01T00:00:00Z" },
    { id: PUNE, name: "Pune", code: "PNQ", archived_at: null,
      created_at: "2026-09-02T00:00:00Z" },
    { id: CLOSED, name: "Surat", code: null,
      archived_at: "2026-10-01T00:00:00Z", created_at: "2026-09-03T00:00:00Z" },
  ],
};

/** The Add form, found by its own heading rather than by position. */
function addForm(): HTMLElement {
  return screen.getByRole("button", { name: /add branch/i }).closest("form")!;
}

/** One branch's row, found by its name. */
function row(name: string): HTMLElement {
  return screen.getByText(name).closest("li")!;
}

beforeEach(() => {
  replace.mockReset();
  currentSession.mockReset().mockResolvedValue(session("owner"));
  listBranches.mockReset().mockResolvedValue(BRANCHES);
  createBranch.mockReset();
  updateBranch.mockReset();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

// -----------------------------------------------------------------------------
// What each role is shown
// -----------------------------------------------------------------------------

describe("what each role is shown", () => {
  it("gives an owner the add form and the per-branch controls", async () => {
    render(<BranchesPage />);

    expect(await screen.findByText("Mumbai")).toBeTruthy();
    expect(screen.getByRole("button", { name: /add branch/i })).toBeTruthy();
    expect(within(row("Mumbai")).getByRole("button", { name: /rename/i })).toBeTruthy();
    expect(within(row("Mumbai")).getByRole("button", { name: /archive/i })).toBeTruthy();
  });

  it("shows a member the real list with no controls", async () => {
    currentSession.mockResolvedValue(session("member", "Mumbai"));

    render(<BranchesPage />);

    // The list is fetched and shown: the API gates only writing.
    expect(await screen.findByText("Mumbai")).toBeTruthy();
    expect(screen.getByText("Pune")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /add branch/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /rename/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /^archive$/i })).toBeNull();
    expect(screen.getByText(/only an owner or an admin can change them/i)).toBeTruthy();
  });

  it("never tells a member there are no branches when there are", async () => {
    // The exact defect found in the live check. The page used to skip the
    // fetch for a member and render the empty state over a company with
    // three branches - a false statement, not a withheld one.
    currentSession.mockResolvedValue(session("member", "Mumbai"));

    render(<BranchesPage />);

    await screen.findByText("Mumbai");
    expect(screen.queryByText(/has no branches yet/i)).toBeNull();
    expect(listBranches).toHaveBeenCalled();
  });

  it("explains itself to a company still being reviewed", async () => {
    currentSession.mockResolvedValue({
      ...session("owner"),
      company_status: "pending_verification",
    });

    render(<BranchesPage />);

    expect(await screen.findByText(/still being reviewed/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /add branch/i })).toBeNull();
  });

  it("sends an unauthenticated visitor to sign in", async () => {
    currentSession.mockRejectedValue(new PortalError("nope", 401));

    render(<BranchesPage />);

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
  });
});

// -----------------------------------------------------------------------------
// Where a message appears - the reported defect
// -----------------------------------------------------------------------------

describe("a message appears beside the control that caused it", () => {
  it("puts a refused duplicate name inside the add form", async () => {
    createBranch.mockRejectedValue(
      new PortalError("A branch with that name or code already exists.", 409),
    );
    render(<BranchesPage />);
    await screen.findByText("Mumbai");

    await userEvent.type(screen.getByLabelText(/^name$/i), "mumbai");
    await userEvent.click(screen.getByRole("button", { name: /add branch/i }));

    const message = await screen.findByText(/already exists/i);
    // Containment, not presence. The bug being fixed was a message that
    // existed - at the top of the page, three sections from the field.
    expect(addForm().contains(message)).toBe(true);
  });

  it("puts a successful add inside the add form", async () => {
    createBranch.mockResolvedValue({
      id: "new", name: "Hyderabad", code: "HYD", archived_at: null,
      created_at: "2026-10-11T00:00:00Z",
    });
    render(<BranchesPage />);
    await screen.findByText("Mumbai");

    await userEvent.type(screen.getByLabelText(/^name$/i), "Hyderabad");
    await userEvent.click(screen.getByRole("button", { name: /add branch/i }));

    const message = await screen.findByText(/Hyderabad added/i);
    expect(addForm().contains(message)).toBe(true);
  });

  it("puts an archive failure inside that branch's own row", async () => {
    updateBranch.mockRejectedValue(new PortalError("Server said no.", 500));
    render(<BranchesPage />);
    await screen.findByText("Mumbai");

    await userEvent.click(
      within(row("Mumbai")).getByRole("button", { name: /archive/i }),
    );

    const message = await screen.findByText(/Server said no/i);
    expect(row("Mumbai").contains(message)).toBe(true);
    // And not on a different branch's row.
    expect(row("Pune").contains(message)).toBe(false);
  });

  it("keeps the confirmation visible after the row moves to Archived", async () => {
    // The wrinkle this design exists for. Archiving moves the row out of the
    // live list and into the archived one, which unmounts it - a message
    // owned by the row would vanish at the moment it was needed, so the page
    // holds it and addresses it to the branch.
    updateBranch.mockResolvedValue({
      id: MUMBAI, name: "Mumbai", code: null,
      archived_at: "2026-10-11T00:00:00Z", created_at: "2026-09-01T00:00:00Z",
    });
    listBranches
      .mockResolvedValueOnce(BRANCHES)
      .mockResolvedValueOnce({
        total: 3,
        locations: BRANCHES.locations.map((b) =>
          b.id === MUMBAI ? { ...b, archived_at: "2026-10-11T00:00:00Z" } : b,
        ),
      });
    render(<BranchesPage />);
    await screen.findByText("Mumbai");

    await userEvent.click(
      within(row("Mumbai")).getByRole("button", { name: /archive/i }),
    );

    const message = await screen.findByText(/Mumbai archived/i);
    // Still on the Mumbai row, which is now in the archived section.
    expect(row("Mumbai").contains(message)).toBe(true);
    expect(within(row("Mumbai")).getByRole("button", { name: /restore/i })).toBeTruthy();
  });

  it("shows one message at a time", async () => {
    createBranch.mockResolvedValue({
      id: "new", name: "Hyderabad", code: null, archived_at: null,
      created_at: "2026-10-11T00:00:00Z",
    });
    updateBranch.mockRejectedValue(new PortalError("Server said no.", 500));
    render(<BranchesPage />);
    await screen.findByText("Mumbai");

    await userEvent.type(screen.getByLabelText(/^name$/i), "Hyderabad");
    await userEvent.click(screen.getByRole("button", { name: /add branch/i }));
    await screen.findByText(/Hyderabad added/i);

    await userEvent.click(
      within(row("Pune")).getByRole("button", { name: /archive/i }),
    );

    // The success by the add form is gone, so the reader is not left deciding
    // which of two messages is the current one.
    expect(await screen.findByText(/Server said no/i)).toBeTruthy();
    expect(screen.queryByText(/Hyderabad added/i)).toBeNull();
  });
});

// -----------------------------------------------------------------------------
// The archived section
// -----------------------------------------------------------------------------

describe("archived branches", () => {
  it("lists them separately and offers Restore rather than Archive", async () => {
    render(<BranchesPage />);
    await screen.findByText("Surat");

    const surat = row("Surat");
    expect(within(surat).getByRole("button", { name: /restore/i })).toBeTruthy();
    expect(within(surat).queryByRole("button", { name: /^archive$/i })).toBeNull();
    // Renaming an archived branch is not offered; restore it first.
    expect(within(surat).queryByRole("button", { name: /rename/i })).toBeNull();
  });

  it("says what archiving means for people already assigned", async () => {
    render(<BranchesPage />);
    await screen.findByText("Surat");

    expect(
      screen.getByText(/anyone already assigned keeps their branch/i),
    ).toBeTruthy();
  });
});
