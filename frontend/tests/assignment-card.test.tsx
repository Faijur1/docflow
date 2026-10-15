// @vitest-environment jsdom

/**
 * The assignment card on a transfer's own page.
 *
 * This is where the intricate half of the claim queue lives: handing work to
 * a named colleague, with a reason, and only for the people allowed to do it.
 *
 * What these pin:
 *
 * ONE: the controls follow who holds it. Unclaimed offers Claim; mine offers
 * a hand-back; a colleague's offers nothing at all unless you are an owner or
 * admin, because the API refuses the rest and a button that only ever returns
 * 403 is worse than no button.
 *
 * TWO: the reason is offered only when taking work off somebody else. On your
 * own claim there is nobody to explain it to, and a field that is always
 * there teaches people to ignore it.
 *
 * THREE: the colleague list is fetched only when it is needed. It requires
 * users:manage, so requesting it for a member would be a 403 behind a panel
 * they never opened.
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
const router = { replace, push: vi.fn(), refresh: vi.fn() };
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useParams: () => ({ id: TRANSFER }),
}));

const TRANSFER = "33333333-3333-3333-3333-333333333333";
const COMPANY = "11111111-1111-1111-1111-111111111111";
const OTHER = "22222222-2222-2222-2222-222222222222";
const ME = "aaaaaaaa-0000-0000-0000-000000000001";
const COLLEAGUE = "aaaaaaaa-0000-0000-0000-000000000002";

const {
  currentSession,
  getTransfer,
  claimTransfer,
  releaseTransfer,
  reassignTransfer,
  listColleagues,
  completeTransfer,
  startTransfer,
} = vi.hoisted(() => ({
  currentSession: vi.fn(),
  getTransfer: vi.fn(),
  claimTransfer: vi.fn(),
  releaseTransfer: vi.fn(),
  reassignTransfer: vi.fn(),
  listColleagues: vi.fn(),
  completeTransfer: vi.fn(),
  startTransfer: vi.fn(),
}));

vi.mock("@/lib/portal", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/portal")>();
  return {
    ...actual,
    currentSession,
    getTransfer,
    claimTransfer,
    releaseTransfer,
    reassignTransfer,
    listColleagues,
    completeTransfer,
    startTransfer,
  };
});

import TransferDetailPage from "@/app/dashboard/transfers/[id]/page";
import { PortalError } from "@/lib/portal";

function session(role: string, userId: string | null = ME) {
  return {
    user: userId
      ? {
          id: userId,
          email: "priya@acme.example",
          full_name: "Priya Nair",
          role,
          location_id: null,
          location_name: null,
        }
      : null,
    company_id: COMPANY,
    company_name: "Old Employer Pvt Ltd",
    company_status: "verified",
    expires_at: null,
  };
}

function transfer(assignment: unknown) {
  return {
    id: TRANSFER,
    from_company_id: COMPANY,
    to_company_id: OTHER,
    from_company_name: "Old Employer Pvt Ltd",
    to_company_name: "New Employer Pvt Ltd",
    employee: {
      id: "e1",
      full_name: "Asha Menon",
      employee_code: null,
      employment_start: null,
      employment_end: null,
    },
    requested_documents: ["experience_letter"],
    status: "in_progress",
    has_active_consent: false,
    consented_scope: [],
    requested_at: "2026-10-01T00:00:00Z",
    consent_requested_at: null,
    consented_at: null,
    started_at: null,
    completed_at: null,
    failure_code: null,
    failure_detail: null,
    delivery_endpoint: null,
    consent_expires_at: null,
    fulfilment: null,
    documents: [],
    assignment,
  };
}

const MINE = {
  id: "a1", transfer_id: TRANSFER, claimed_by: ME,
  claimed_by_name: "Priya Nair",
  claimed_at: "2026-10-10T00:00:00Z", released_at: null,
};

const THEIRS = {
  id: "a2", transfer_id: TRANSFER, claimed_by: COLLEAGUE,
  claimed_by_name: "Ravi Kumar",
  claimed_at: "2026-10-10T00:00:00Z", released_at: null,
};

const COLLEAGUES = {
  users: [
    { id: ME, email: "priya@acme.example", full_name: "Priya Nair",
      role: "admin", location_id: null, location_name: null, disabled: false,
      email_verified: true, last_login_at: null },
    { id: COLLEAGUE, email: "ravi@acme.example", full_name: "Ravi Kumar",
      role: "member", location_id: "b1", location_name: "Mumbai",
      disabled: false, email_verified: true, last_login_at: null },
    { id: "aaaaaaaa-0000-0000-0000-000000000003", full_name: "Gone Away",
      email: "gone@acme.example", role: "member", location_id: null,
      location_name: null, disabled: true, email_verified: true,
      last_login_at: null },
  ],
};

/** The assignment card, found by its heading. */
function card(): HTMLElement {
  return screen.getByText(/who is handling this/i).closest("div")!
    .parentElement!;
}

beforeEach(() => {
  replace.mockReset();
  currentSession.mockReset().mockResolvedValue(session("member"));
  getTransfer.mockReset().mockResolvedValue(transfer(null));
  claimTransfer.mockReset();
  releaseTransfer.mockReset();
  reassignTransfer.mockReset();
  listColleagues.mockReset().mockResolvedValue(COLLEAGUES);
  completeTransfer.mockReset();
  startTransfer.mockReset();
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

// -----------------------------------------------------------------------------
// Which controls appear
// -----------------------------------------------------------------------------

describe("the controls follow who holds it", () => {
  it("offers Claim when nobody holds it", async () => {
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    expect(screen.getByRole("button", { name: /claim this/i })).toBeTruthy();
  });

  it("offers a hand-back on my own claim, and no reason field", async () => {
    // As an ADMIN, deliberately. With a member session the reason field is
    // absent because of the role, so this could not tell "hidden on my own
    // claim" from "hidden from members" - and a sabotage showing it on an
    // own claim passed.
    currentSession.mockResolvedValue(session("admin"));
    getTransfer.mockResolvedValue(transfer(MINE));
    render(<TransferDetailPage />);
    await screen.findByText(/you are handling this/i);

    expect(
      screen.getByRole("button", { name: /hand back to the queue/i }),
    ).toBeTruthy();
    // Nobody to explain it to.
    expect(screen.queryByLabelText(/^why/i)).toBeNull();
  });

  it("offers a member nothing on a colleague's claim", async () => {
    getTransfer.mockResolvedValue(transfer(THEIRS));
    render(<TransferDetailPage />);
    await screen.findByText(/ravi kumar is handling this/i);

    expect(screen.queryByRole("button", { name: /return to the queue/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /hand to someone else/i })).toBeNull();
    // Told why, rather than left wondering.
    expect(
      screen.getByText(/only an owner or an admin can move this/i),
    ).toBeTruthy();
  });

  it.each(["owner", "admin"])(
    "offers %s both actions on a colleague's claim, with a reason",
    async (role) => {
      currentSession.mockResolvedValue(session(role));
      getTransfer.mockResolvedValue(transfer(THEIRS));
      render(<TransferDetailPage />);
      await screen.findByText(/ravi kumar is handling this/i);

      expect(
        screen.getByRole("button", { name: /return to the queue/i }),
      ).toBeTruthy();
      expect(
        screen.getByRole("button", { name: /hand to someone else/i }),
      ).toBeTruthy();
      expect(screen.getByLabelText(/^why/i)).toBeTruthy();
    },
  );

  it("offers nothing to claim with when no person is signed in", async () => {
    // An API key: the API refuses a claim it cannot name.
    currentSession.mockResolvedValue(session("", null));
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    expect(screen.queryByRole("button", { name: /claim this/i })).toBeNull();
  });
});

// -----------------------------------------------------------------------------
// Claiming and handing back
// -----------------------------------------------------------------------------

describe("claiming and handing back", () => {
  it("claims and refreshes", async () => {
    claimTransfer.mockResolvedValue(MINE);
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);
    const before = getTransfer.mock.calls.length;

    await userEvent.click(screen.getByRole("button", { name: /claim this/i }));

    await waitFor(() => expect(claimTransfer).toHaveBeenCalledWith(TRANSFER));
    await waitFor(() =>
      expect(getTransfer.mock.calls.length).toBeGreaterThan(before),
    );
  });

  it("hands my own claim back with no reason", async () => {
    getTransfer.mockResolvedValue(transfer(MINE));
    releaseTransfer.mockResolvedValue({ ...MINE, released_at: "now" });
    render(<TransferDetailPage />);
    await screen.findByText(/you are handling this/i);

    await userEvent.click(
      screen.getByRole("button", { name: /hand back to the queue/i }),
    );

    // Released with nothing to explain.
    await waitFor(() =>
      expect(releaseTransfer).toHaveBeenCalledWith(TRANSFER),
    );
  });

  it("sends the reason when an admin takes work off a colleague", async () => {
    currentSession.mockResolvedValue(session("admin"));
    getTransfer.mockResolvedValue(transfer(THEIRS));
    releaseTransfer.mockResolvedValue({ ...THEIRS, released_at: "now" });
    render(<TransferDetailPage />);
    await screen.findByText(/ravi kumar is handling this/i);

    await userEvent.type(
      screen.getByLabelText(/^why/i),
      "On leave until the 20th",
    );
    await userEvent.click(
      screen.getByRole("button", { name: /return to the queue/i }),
    );

    await waitFor(() =>
      expect(releaseTransfer).toHaveBeenCalledWith(
        TRANSFER,
        "On leave until the 20th",
      ),
    );
  });

  it("shows a refusal without claiming anything happened", async () => {
    claimTransfer.mockRejectedValue(
      new PortalError("Ravi Kumar is already handling this request.", 409),
    );
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    await userEvent.click(screen.getByRole("button", { name: /claim this/i }));

    expect(
      await screen.findByText(/already handling this request/i),
    ).toBeTruthy();
  });
});

// -----------------------------------------------------------------------------
// Handing to a named colleague
// -----------------------------------------------------------------------------

describe("handing it to somebody", () => {
  it("fetches colleagues only when the panel is opened", async () => {
    currentSession.mockResolvedValue(session("admin"));
    getTransfer.mockResolvedValue(transfer(THEIRS));
    render(<TransferDetailPage />);
    await screen.findByText(/ravi kumar is handling this/i);

    // Needs users:manage, so asking before it is wanted risks a 403 behind a
    // panel nobody opened.
    expect(listColleagues).not.toHaveBeenCalled();

    await userEvent.click(
      screen.getByRole("button", { name: /hand to someone else/i }),
    );

    await waitFor(() => expect(listColleagues).toHaveBeenCalled());
  });

  it("leaves out the current holder and anyone disabled", async () => {
    currentSession.mockResolvedValue(session("admin"));
    getTransfer.mockResolvedValue(transfer(THEIRS));
    render(<TransferDetailPage />);
    await screen.findByText(/ravi kumar is handling this/i);

    await userEvent.click(
      screen.getByRole("button", { name: /hand to someone else/i }),
    );
    const picker = await screen.findByLabelText(/hand it to/i);
    const options = within(picker)
      .getAllByRole("option")
      .map((option) => option.textContent);

    // Handing it to whoever already has it is not a move; a disabled account
    // cannot work it.
    expect(options.join(" ")).not.toContain("Ravi Kumar");
    expect(options.join(" ")).not.toContain("Gone Away");
    expect(options.join(" ")).toContain("Priya Nair");
  });

  it("will not confirm until a colleague is chosen", async () => {
    currentSession.mockResolvedValue(session("admin"));
    getTransfer.mockResolvedValue(transfer(THEIRS));
    render(<TransferDetailPage />);
    await screen.findByText(/ravi kumar is handling this/i);

    await userEvent.click(
      screen.getByRole("button", { name: /hand to someone else/i }),
    );
    await screen.findByLabelText(/hand it to/i);

    const confirm = screen.getByRole("button", { name: /^confirm$/i });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    expect(reassignTransfer).not.toHaveBeenCalled();
  });

  it("reassigns with the chosen colleague and the reason", async () => {
    currentSession.mockResolvedValue(session("admin"));
    getTransfer.mockResolvedValue(transfer(THEIRS));
    reassignTransfer.mockResolvedValue({ ...THEIRS, claimed_by: ME });
    render(<TransferDetailPage />);
    await screen.findByText(/ravi kumar is handling this/i);

    await userEvent.type(screen.getByLabelText(/^why/i), "Covering Mumbai");
    await userEvent.click(
      screen.getByRole("button", { name: /hand to someone else/i }),
    );
    await userEvent.selectOptions(
      await screen.findByLabelText(/hand it to/i),
      ME,
    );
    await userEvent.click(screen.getByRole("button", { name: /^confirm$/i }));

    await waitFor(() =>
      expect(reassignTransfer).toHaveBeenCalledWith(
        TRANSFER,
        ME,
        "Covering Mumbai",
      ),
    );
  });

  it("does nothing when the hand-over is cancelled", async () => {
    currentSession.mockResolvedValue(session("admin"));
    getTransfer.mockResolvedValue(transfer(THEIRS));
    render(<TransferDetailPage />);
    await screen.findByText(/ravi kumar is handling this/i);

    await userEvent.click(
      screen.getByRole("button", { name: /hand to someone else/i }),
    );
    await screen.findByLabelText(/hand it to/i);
    await userEvent.click(screen.getByRole("button", { name: /cancel/i }));

    expect(reassignTransfer).not.toHaveBeenCalled();
    expect(screen.queryByLabelText(/hand it to/i)).toBeNull();
  });
});

// -----------------------------------------------------------------------------
// What the page says versus what it shows
// -----------------------------------------------------------------------------
// The reported bug: a green "You are now handling this request.", a card
// saying nobody had picked it up, and a connection error - all at once, after
// a claim that had in fact succeeded. The claim worked; the re-read that
// followed did not, and the success was announced before anything was known
// about it.

describe("a message never contradicts the card below it", () => {
  it("says nothing until the re-read has worked", async () => {
    claimTransfer.mockResolvedValue(MINE);
    // The claim succeeds; the refresh behind it fails.
    getTransfer
      .mockResolvedValueOnce(transfer(null))
      .mockRejectedValue(
        new PortalError("We couldn't reach the service.", 0),
      );
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    await userEvent.click(screen.getByRole("button", { name: /claim this/i }));

    // Not the bare success, which would sit above a card still saying
    // nobody holds it.
    await waitFor(() =>
      expect(screen.getByText(/could not be refreshed/i)).toBeTruthy(),
    );
    // It still says the claim worked, because it did - reporting only a
    // connection error would send the reader to claim it twice.
    expect(screen.getByText(/you are now handling this request/i)).toBeTruthy();
    expect(screen.getByText(/reload to be sure/i)).toBeTruthy();
  });

  it("announces success once, after the re-read agrees", async () => {
    claimTransfer.mockResolvedValue(MINE);
    getTransfer
      .mockResolvedValueOnce(transfer(null))
      .mockResolvedValue(transfer(MINE));
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    await userEvent.click(screen.getByRole("button", { name: /claim this/i }));

    await waitFor(() =>
      expect(screen.getByText(/you are handling this/i)).toBeTruthy(),
    );
    // No contradiction: the card agrees, so the message is plain.
    expect(screen.queryByText(/could not be refreshed/i)).toBeNull();
  });

  it("clears the previous message when the next action FAILS", async () => {
    // The failing case is the one that matters, and the first version of
    // this test missed it: when the next action succeeds it announces its own
    // message, which replaces the old one whether or not anything was
    // cleared - so removing the clearing step failed no test. It is when the
    // next action fails that a stale success would sit above an error about
    // the very thing it claims worked.
    claimTransfer.mockResolvedValue(MINE);
    releaseTransfer.mockRejectedValue(
      new PortalError("We couldn't reach the service.", 0),
    );
    getTransfer
      .mockResolvedValueOnce(transfer(null))
      .mockResolvedValue(transfer(MINE));
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    await userEvent.click(screen.getByRole("button", { name: /claim this/i }));
    await screen.findByText(/you are now handling this request/i);

    await userEvent.click(
      screen.getByRole("button", { name: /hand back to the queue/i }),
    );

    await waitFor(() =>
      expect(screen.getByText(/couldn't reach the service/i)).toBeTruthy(),
    );
    // Gone. Leaving it would put a success about handling the request
    // directly above a failure to stop handling it.
    expect(
      screen.queryByText(/you are now handling this request/i),
    ).toBeNull();
  });

  it("still replaces the message when the next action succeeds", async () => {
    currentSession.mockResolvedValue(session("admin"));
    claimTransfer.mockResolvedValue(MINE);
    releaseTransfer.mockResolvedValue({ ...MINE, released_at: "now" });
    getTransfer
      .mockResolvedValueOnce(transfer(null))
      .mockResolvedValueOnce(transfer(MINE))
      .mockResolvedValue(transfer(null));
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    await userEvent.click(screen.getByRole("button", { name: /claim this/i }));
    await screen.findByText(/you are now handling this request/i);

    await userEvent.click(
      screen.getByRole("button", { name: /hand back to the queue/i }),
    );

    await waitFor(() =>
      expect(screen.getByText(/returned to the queue/i)).toBeTruthy(),
    );
    expect(
      screen.queryByText(/you are now handling this request/i),
    ).toBeNull();
  });

  it("reports a failed action as a failure and announces nothing", async () => {
    claimTransfer.mockRejectedValue(
      new PortalError("Ravi Kumar is already handling this request.", 409),
    );
    render(<TransferDetailPage />);
    await screen.findByText(/nobody at your company has picked this up/i);

    await userEvent.click(screen.getByRole("button", { name: /claim this/i }));

    expect(
      await screen.findByText(/already handling this request/i),
    ).toBeTruthy();
    // The action did not happen, so nothing is announced and nothing claims
    // it worked.
    expect(screen.queryByText(/you are now handling this request/i)).toBeNull();
    expect(screen.queryByText(/could not be refreshed/i)).toBeNull();
  });
});

// -----------------------------------------------------------------------------
// The same rule for the other actions on this page
// -----------------------------------------------------------------------------
// Start, complete and cancel had the identical announce-then-refresh ordering,
// so they could produce the identical contradiction. Starting a transfer is
// the interesting one: it mints a delivery grant shown ONCE, which must
// survive a failed re-read because it cannot be minted again.

describe("the start/complete/cancel actions follow the same rule", () => {
  const CONSENTED = {
    ...transfer(null),
    status: "consented",
    has_active_consent: true,
    consented_scope: ["experience_letter"],
  };

  // Shaped as the API actually answers: the secret is delivery_grant, and
  // the panel renders only for the webhook route. An earlier version of this
  // fixture invented a grant_token field and the panel never appeared.
  const GRANT = {
    transfer_id: TRANSFER,
    status: "in_progress" as const,
    fulfilment: "webhook" as const,
    authorised_documents: ["experience_letter" as const],
    delivery_endpoint: "https://hr.example/ingest",
    delivery_grant: "dfg_test_ONE_TIME_SECRET",
    grant_expires_at: "2026-10-16T00:30:00Z",
  };

  it("announces a completion only after the re-read agrees", async () => {
    const inProgress = { ...transfer(null), status: "in_progress" };
    getTransfer.mockResolvedValue(inProgress);
    completeTransfer.mockResolvedValue({ ...inProgress, status: "completed" });
    render(<TransferDetailPage />);
    await screen.findByText(/what you can do/i);

    await userEvent.click(
      screen.getByRole("button", { name: /mark.*complete|complete/i }),
    );

    await waitFor(() => expect(completeTransfer).toHaveBeenCalled());
    expect(screen.queryByText(/could not be refreshed/i)).toBeNull();
  });

  it("says the action worked when only the re-read failed", async () => {
    const inProgress = { ...transfer(null), status: "in_progress" };
    getTransfer
      .mockResolvedValueOnce(inProgress)
      .mockRejectedValue(new PortalError("We couldn't reach the service.", 0));
    completeTransfer.mockResolvedValue({ ...inProgress, status: "completed" });
    render(<TransferDetailPage />);
    await screen.findByText(/what you can do/i);

    await userEvent.click(
      screen.getByRole("button", { name: /mark.*complete|complete/i }),
    );

    // Not reported as a failed action: the server did it.
    expect(await screen.findByText(/could not be refreshed/i)).toBeTruthy();
    expect(screen.getByText(/reload to be sure/i)).toBeTruthy();

    // ONCE, inside that sentence - not twice. Announcing before the re-read
    // puts a plain success banner above this, which is the contradiction
    // being fixed; asserting only that the honest message appears could not
    // tell the two apart, and a sabotage proved it.
    expect(screen.getAllByText(/marked complete/i)).toHaveLength(1);
  });

  it("clears a previous message when the next action fails", async () => {
    const inProgress = { ...transfer(null), status: "in_progress" };
    getTransfer.mockResolvedValue(inProgress);
    completeTransfer
      .mockResolvedValueOnce({ ...inProgress, status: "completed" })
      .mockRejectedValue(new PortalError("Documents are still outstanding.", 409));
    render(<TransferDetailPage />);
    await screen.findByText(/what you can do/i);

    const button = screen.getByRole("button", {
      name: /mark.*complete|complete/i,
    });
    await userEvent.click(button);
    await screen.findByText(/marked complete/i);

    await userEvent.click(button);

    await waitFor(() =>
      expect(screen.getByText(/documents are still outstanding/i)).toBeTruthy(),
    );
    // The earlier success described a state this attempt just failed to
    // reach, so leaving it would put the two side by side.
    expect(screen.queryByText(/marked complete/i)).toBeNull();
  });

  it("keeps the one-time delivery grant even when the re-read fails", async () => {
    // The grant cannot be minted again. Losing it to a failed refresh costs
    // the reader something unrecoverable, which a stale message does not.
    getTransfer
      .mockResolvedValueOnce(CONSENTED)
      .mockRejectedValue(new PortalError("We couldn't reach the service.", 0));
    startTransfer.mockResolvedValue(GRANT);
    render(<TransferDetailPage />);
    await screen.findByText(/what you can do/i);

    await userEvent.click(
      screen.getByRole("button", { name: /start|release/i }),
    );

    await waitFor(() => expect(startTransfer).toHaveBeenCalled());
    // Still on screen despite the failed re-read.
    expect(await screen.findByText(/dfg_test_ONE_TIME_SECRET/)).toBeTruthy();
    expect(screen.getByText(/could not be refreshed/i)).toBeTruthy();
  });

  it("does not announce an action that failed", async () => {
    const inProgress = { ...transfer(null), status: "in_progress" };
    getTransfer.mockResolvedValue(inProgress);
    completeTransfer.mockRejectedValue(
      new PortalError("Documents are still outstanding.", 409),
    );
    render(<TransferDetailPage />);
    await screen.findByText(/what you can do/i);

    await userEvent.click(
      screen.getByRole("button", { name: /mark.*complete|complete/i }),
    );

    expect(
      await screen.findByText(/documents are still outstanding/i),
    ).toBeTruthy();
    expect(screen.queryByText(/could not be refreshed/i)).toBeNull();
    // Nothing happened, so nothing is announced. Asserting only that the
    // error appears would pass even if a success banner appeared beside it.
    expect(screen.queryByText(/marked complete/i)).toBeNull();
  });
});
