/**
 * Shared vocabulary for the transfer screens.
 *
 * The point of this file is that a status means the same thing everywhere it
 * appears. A transfer that reads "awaiting employee consent" in the list and
 * "consent_pending" in the detail view is the same transfer described twice,
 * and the second description is the raw database value leaking into a product
 * a person has to make decisions from.
 *
 * Two rules held here:
 *   1. Statuses are translated into what they mean for the reader, not what
 *      they are called in the schema.
 *   2. Nothing in this file invents authority. Whether an action is allowed is
 *      the backend's answer; these helpers only decide what to *offer*, and an
 *      offer that turns out to be wrong surfaces the API's error rather than
 *      being hidden.
 */

import type { DocumentType, Transfer, TransferStatus } from "@/lib/portal";

// -----------------------------------------------------------------------------
// Documents
// -----------------------------------------------------------------------------

export const DOCUMENT_TYPES: { value: DocumentType; label: string; hint: string }[] =
  [
    {
      value: "experience_letter",
      label: "Experience letter",
      hint: "Confirms the role and period of employment.",
    },
    {
      value: "relieving_letter",
      label: "Relieving letter",
      hint: "Confirms the employment ended and dues were settled.",
    },
    {
      value: "salary_slip",
      label: "Salary slips",
      hint: "Monthly pay statements.",
    },
    {
      value: "form_16",
      label: "Form 16",
      hint: "Annual TDS certificate issued by the employer.",
    },
    {
      value: "pf_uan_details",
      label: "PF / UAN details",
      hint: "Provident fund account and UAN, for transferring the balance.",
    },
    {
      value: "offer_letter",
      label: "Offer letter",
      hint: "The original terms of the offer.",
    },
  ];

const DOCUMENT_LABELS = new Map(
  DOCUMENT_TYPES.map((entry) => [entry.value, entry.label]),
);

export function documentLabel(value: string): string {
  return DOCUMENT_LABELS.get(value as DocumentType) ?? humanise(value);
}

// -----------------------------------------------------------------------------
// Status
// -----------------------------------------------------------------------------

type Tone = "neutral" | "waiting" | "good" | "bad";

interface StatusMeaning {
  label: string;
  tone: Tone;
  /** What the reader should understand is true right now. */
  explains: string;
}

const STATUS: Record<TransferStatus, StatusMeaning> = {
  requested: {
    label: "Requested",
    tone: "neutral",
    explains: "Created, but the employee has not been asked for consent yet.",
  },
  consent_pending: {
    label: "Awaiting consent",
    tone: "waiting",
    explains:
      "The employee has been emailed and has not yet responded. Nothing moves until they do.",
  },
  consented: {
    label: "Consented",
    tone: "good",
    explains:
      "The employee approved. The former employer can now release the documents they approved.",
  },
  in_progress: {
    label: "In progress",
    tone: "waiting",
    explains: "The documents are being released and receipted.",
  },
  completed: {
    label: "Completed",
    tone: "good",
    explains: "Every approved document was delivered and receipted by both sides.",
  },
  failed: {
    label: "Failed",
    tone: "bad",
    explains: "The transfer stopped before completing.",
  },
  cancelled: {
    label: "Cancelled",
    tone: "bad",
    explains: "Withdrawn before completion. Nothing further will happen.",
  },
  expired: {
    label: "Expired",
    tone: "bad",
    explains:
      "The consent request lapsed without an answer. Create a new request if it is still needed.",
  },
};

export function statusMeaning(status: string): StatusMeaning {
  return (
    STATUS[status as TransferStatus] ?? {
      label: humanise(status),
      tone: "neutral" as Tone,
      explains: "",
    }
  );
}

export function StatusPill({ status }: { status: string }) {
  const { label, tone } = statusMeaning(status);
  const tones: Record<Tone, string> = {
    neutral: "border-line bg-canvas text-ink-muted",
    waiting: "border-warning/30 bg-warning-soft text-warning",
    good: "border-success/30 bg-success-soft text-success",
    bad: "border-danger/30 bg-danger-soft text-danger",
  };
  return (
    <span
      className={`inline-block whitespace-nowrap rounded-full border px-2.5 py-0.5 text-[13px] font-semibold ${tones[tone]}`}
    >
      {label}
    </span>
  );
}

// -----------------------------------------------------------------------------
// Direction
// -----------------------------------------------------------------------------

export type Role = "releasing" | "receiving";

/**
 * Which side of this transfer the signed-in company is on.
 *
 * This decides what the screen offers, and it matters: the releasing company
 * hands documents over, the receiving company asked for them, and showing
 * either of them the other's controls would be an invitation to attempt
 * something the API will refuse.
 */
/**
 * Returns null when the company is neither party.
 *
 * An earlier version tested from_company_id and treated everything else as
 * "receiving". That is a confident wrong answer for any id that matches neither
 * side - a stale session held by a tab left open across a sign-in, most
 * obviously - and it surfaced as the releasing company being shown the
 * receiving company's screen, told there was nothing for it to do while the
 * API was waiting for it to act. Not knowing has to be representable, because
 * the alternative is guessing and sounding certain.
 */
export function roleOf(transfer: Transfer, companyId: string): Role | null {
  if (transfer.from_company_id === companyId) return "releasing";
  if (transfer.to_company_id === companyId) return "receiving";
  return null;
}

/** The other party's name, falling back to nothing readable rather than a UUID. */
export function counterparty(transfer: Transfer, companyId: string): string {
  const role = roleOf(transfer, companyId);
  if (role === null) return "another company";
  const name =
    role === "releasing" ? transfer.to_company_name : transfer.from_company_name;
  return name ?? "Another company";
}

// -----------------------------------------------------------------------------
// Formatting
// -----------------------------------------------------------------------------

export function formatDateTime(iso: string | null): string {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}

export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(
      new Date(iso),
    );
  } catch {
    return iso;
  }
}

function humanise(value: string): string {
  const spaced = value.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}
