/**
 * How failures reach the user, and what a download is allowed to be called.
 *
 * Both behaviours in here were written during the document-custody work and
 * neither had any coverage: the 422 detail surfacing was added because
 * "Invalid request payload." told a user nothing about which field was wrong,
 * and the filename handling exists because the name arrives in a header and a
 * header is caller-influenced data.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const API_BASE = "http://api.test.local";

function respondWith(
  status: number,
  body: unknown,
  headers: Record<string, string> = {},
) {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(
          typeof body === "string" ? body : JSON.stringify(body),
          {
            status,
            headers: { "Content-Type": "application/json", ...headers },
          },
        ),
    ),
  );
}

async function loadPortal() {
  vi.stubEnv("NEXT_PUBLIC_API_URL", API_BASE);
  vi.resetModules();
  return import("@/lib/portal");
}

beforeEach(() => vi.resetModules());
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("validation failures name the field", () => {
  it("surfaces the reason instead of the summary message", async () => {
    respondWith(422, {
      error: {
        message: "Invalid request payload.",
        details: [
          {
            field: "employee.phone",
            reason: "Value error, Phone must be in E.164 format, e.g. +919876543210",
          },
        ],
      },
    });
    const { createTransfer, PortalError } = await loadPortal();

    const caught = await createTransfer({
      from_company_id: "x",
      employee: { full_name: "A", email: "a@b.co" },
      requested_documents: ["salary_slip"],
    }).catch((error) => error);

    expect(caught).toBeInstanceOf(PortalError);
    // The actionable part, not "Invalid request payload."
    expect(caught.message).toContain("E.164");
    // Pydantic's prefix is machinery the reader does not need.
    expect(caught.message).not.toContain("Value error");
  });

  it("joins several field failures", async () => {
    respondWith(422, {
      error: {
        message: "Invalid request payload.",
        details: [
          { field: "employee.phone", reason: "Bad phone." },
          { field: "employee.employment_end", reason: "Bad dates." },
        ],
      },
    });
    const { createTransfer } = await loadPortal();

    const caught = await createTransfer({
      from_company_id: "x",
      employee: { full_name: "A", email: "a@b.co" },
      requested_documents: ["salary_slip"],
    }).catch((error) => error);

    expect(caught.message).toContain("Bad phone.");
    expect(caught.message).toContain("Bad dates.");
  });

  it("falls back to the summary when there are no details", async () => {
    respondWith(409, { error: { message: "That document was already sent." } });
    const { getTransfer } = await loadPortal();

    const caught = await getTransfer("x").catch((error) => error);

    expect(caught.message).toBe("That document was already sent.");
    expect(caught.status).toBe(409);
  });

  it("a body that is not our error shape does not become a blank message", async () => {
    // Starlette's own 404 looks like {"detail": "Not Found"} - no error key.
    respondWith(404, { detail: "Not Found" });
    const { getTransfer } = await loadPortal();

    const caught = await getTransfer("x").catch((error) => error);

    expect(caught.message).toBe("Something went wrong.");
    expect(caught.status).toBe(404);
  });

  it("401 is reported as unauthenticated so the caller can redirect", async () => {
    respondWith(401, { error: { message: "Not signed in." } });
    const { currentSession } = await loadPortal();

    const caught = await currentSession().catch((error) => error);

    expect(caught.isUnauthenticated).toBe(true);
  });
});

describe("the collected file's name", () => {
  async function collectWith(disposition?: string) {
    respondWith(
      200,
      "%PDF-1.7",
      disposition ? { "Content-Disposition": disposition } : {},
    );
    const { collectDocument } = await loadPortal();
    return collectDocument("11111111-1111-1111-1111-111111111111", "salary_slip");
  }

  it("uses the name the server chose", async () => {
    const result = await collectWith('attachment; filename="salary_slip.pdf"');
    expect(result.filename).toBe("salary_slip.pdf");
  });

  it("falls back to the document type when the header is unreadable", async () => {
    // What a browser reports when Content-Disposition is not exposed via CORS.
    // The fallback must not be empty, or the download is saved unnamed.
    const result = await collectWith(undefined);
    expect(result.filename).toBe("salary_slip");
  });

  it("strips path separators out of the header", async () => {
    // A filename is a leaf name. One containing separators has no legitimate
    // reading, and the value arrives in a header.
    const result = await collectWith(
      'attachment; filename="../../etc/passwd"',
    );
    expect(result.filename).toBe("passwd");
    expect(result.filename).not.toContain("..");
    expect(result.filename).not.toContain("/");
  });

  it("refuses a traversal-only name and falls back", async () => {
    const result = await collectWith('attachment; filename=".."');
    expect(result.filename).toBe("salary_slip");
  });
});
