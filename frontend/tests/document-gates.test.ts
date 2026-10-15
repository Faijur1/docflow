/**
 * Which document actions the interface offers.
 *
 * This is the consent scope made visible. The API enforces it independently
 * and is the real control, but a screen that offered an upload for a document
 * the employee refused would teach the user that the scope is advisory and
 * that refusals are glitches. Rendering nothing says the opposite, and says it
 * before they pick a file.
 *
 * The case that matters most is the one a browser test would be least likely
 * to reach by accident: a transfer where the employee approved SOME of the
 * documents requested. Every live test so far has had full consent.
 */

import { describe, expect, it } from "vitest";

import { canCollect, canUpload } from "@/lib/documents";
import type { DocumentType, Transfer, TransferDocument } from "@/lib/portal";

const RELEASING = "11111111-1111-1111-1111-111111111111";
const RECEIVING = "22222222-2222-2222-2222-222222222222";

function doc(overrides: Partial<TransferDocument> = {}): TransferDocument {
  return {
    document_type: "salary_slip",
    status: "pending",
    sender_checksum: null,
    receiver_checksum: null,
    sender_size_bytes: null,
    sent_at: null,
    received_at: null,
    failure_code: null,
    media_type: null,
    collected_at: null,
    in_custody: false,
    ...overrides,
  };
}

function transfer(overrides: Partial<Transfer> = {}): Transfer {
  return {
    id: "33333333-3333-3333-3333-333333333333",
    from_company_id: RELEASING,
    to_company_id: RECEIVING,
    from_company_name: "Old Co",
    to_company_name: "New Co",
    employee: null,
    requested_documents: ["salary_slip", "experience_letter"],
    status: "in_progress",
    has_active_consent: true,
    consented_scope: ["salary_slip", "experience_letter"],
    requested_at: "2026-01-01T00:00:00Z",
    consent_requested_at: null,
    consented_at: null,
    started_at: null,
    completed_at: null,
    failure_code: null,
    failure_detail: null,
    fulfilment: "upload",
    documents: [],
    // The API always sends this, null when nobody at this company holds the
    // transfer - so the fixture says so rather than leaving it undefined.
    assignment: null,
    ...overrides,
  };
}

// -----------------------------------------------------------------------------
// canUpload
// -----------------------------------------------------------------------------

describe("canUpload", () => {
  it("offers an upload on a consented document", () => {
    expect(canUpload(transfer(), "releasing", doc())).toBe(true);
  });

  it("REFUSES a document the employee did not consent to", () => {
    // The whole point. Requested but not granted.
    const narrowed = transfer({ consented_scope: ["salary_slip"] });
    const refused = doc({ document_type: "experience_letter" });

    expect(narrowed.requested_documents).toContain("experience_letter");
    expect(canUpload(narrowed, "releasing", refused)).toBe(false);
  });

  it("reads the consented scope, not the requested list", () => {
    // If the gate were written against requested_documents it would pass
    // here, which is exactly the mistake this guards.
    const narrowed = transfer({
      requested_documents: ["salary_slip", "form_16"],
      consented_scope: [],
    });

    for (const type of ["salary_slip", "form_16"] as DocumentType[]) {
      expect(canUpload(narrowed, "releasing", doc({ document_type: type }))).toBe(
        false,
      );
    }
  });

  it("is for the releasing company only", () => {
    expect(canUpload(transfer(), "receiving", doc())).toBe(false);
  });

  it("does not appear on a webhook transfer", () => {
    // Webhook always wins; the API refuses custody outright on that path, so
    // this control would always fail.
    expect(
      canUpload(transfer({ fulfilment: "webhook" }), "releasing", doc()),
    ).toBe(false);
  });

  it("only while the transfer is in progress", () => {
    for (const status of ["requested", "consented", "completed", "failed"] as const) {
      expect(canUpload(transfer({ status }), "releasing", doc())).toBe(false);
    }
  });

  it("not when a document is already held", () => {
    expect(canUpload(transfer(), "releasing", doc({ in_custody: true }))).toBe(
      false,
    );
  });

  it("not after collection", () => {
    // Re-uploading would put a document back into custody that the employee
    // was told had been deleted.
    expect(
      canUpload(
        transfer(),
        "releasing",
        doc({ collected_at: "2026-01-02T00:00:00Z" }),
      ),
    ).toBe(false);
  });
});

// -----------------------------------------------------------------------------
// canCollect
// -----------------------------------------------------------------------------

describe("canCollect", () => {
  const held = doc({ in_custody: true, media_type: "application/pdf" });

  it("offers a download while bytes are held", () => {
    expect(canCollect(transfer(), "receiving", held)).toBe(true);
  });

  it("is for the receiving company only", () => {
    expect(canCollect(transfer(), "releasing", held)).toBe(false);
  });

  it("nothing to collect before an upload", () => {
    expect(canCollect(transfer(), "receiving", doc())).toBe(false);
  });

  it("nothing to collect after one", () => {
    // in_custody covers both ends: never uploaded, and already collected.
    expect(
      canCollect(
        transfer(),
        "receiving",
        doc({ in_custody: false, collected_at: "2026-01-02T00:00:00Z" }),
      ),
    ).toBe(false);
  });

  it("does not appear on a webhook transfer", () => {
    expect(
      canCollect(transfer({ fulfilment: "webhook" }), "receiving", held),
    ).toBe(false);
  });
});

// -----------------------------------------------------------------------------
// The two must never both be true
// -----------------------------------------------------------------------------

describe("the two gates are mutually exclusive", () => {
  it("no role is ever offered both actions on the same document", () => {
    const states: TransferDocument[] = [
      doc(),
      doc({ in_custody: true }),
      doc({ collected_at: "2026-01-02T00:00:00Z" }),
      doc({ in_custody: true, collected_at: "2026-01-02T00:00:00Z" }),
    ];

    for (const state of states) {
      for (const role of ["releasing", "receiving"] as const) {
        const both =
          canUpload(transfer(), role, state) && canCollect(transfer(), role, state);
        expect(both).toBe(false);
      }
    }
  });
});
