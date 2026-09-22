/**
 * Which document actions the interface offers.
 *
 * Deliberately a plain .ts module with no JSX: these are pure predicates over
 * a transfer, they are the consent scope made visible, and that makes them the
 * most security-relevant logic on the frontend. Separated from the components
 * so they can be tested directly rather than by clicking - the same logic
 * inline in a page can only be checked by hand, which is how an upload URL
 * missing its /api/v1 prefix reached production.
 *
 * Every condition here has a matching refusal in the API, and none of them
 * replaces it. The reason to render nothing rather than render-and-fail is
 * that a control returning 403 teaches the user that the scope is advisory
 * and that refusals are glitches.
 */

import type { Role } from "@/components/transfers";
import type { Transfer, TransferDocument } from "@/lib/portal";

/**
 * Whether to offer an upload for one document.
 *
 * THIS IS THE CONSENT SCOPE MADE VISIBLE
 * --------------------------------------
 * The employee consented to specific documents, and only those may pass
 * through the platform. The API enforces that independently and is the real
 * control - but a screen that offered a control for an unconsented document
 * would teach the user that the scope is advisory and that refusals are
 * glitches. Rendering nothing says the opposite, and says it before they pick
 * a file.
 *
 * Every condition here has a matching refusal in the API. None of them is a
 * substitute for it.
 */
export function canUpload(
  transfer: Transfer,
  role: Role,
  document: TransferDocument,
): boolean {
  return (
    // Only the side that holds the documents.
    role === "releasing" &&
    // Webhook always wins; there is no upload path on those transfers.
    transfer.fulfilment === "upload" &&
    // Custody exists only while the transfer is running.
    transfer.status === "in_progress" &&
    // The consent scope. Not requested_documents - the employee may have
    // narrowed it, and what was asked for is not what was agreed.
    transfer.consented_scope.includes(document.document_type) &&
    // Already uploaded and waiting to be collected.
    !document.in_custody &&
    // Already collected. Re-uploading would put a document back into custody
    // that the employee was told had been deleted.
    !document.collected_at
  );
}

/**
 * Whether to offer a collection for one document.
 *
 * The mirror of canUpload: the RECEIVING company, and only while bytes are
 * actually held. in_custody is the whole condition - a document not yet
 * uploaded and a document already collected both read false, which is correct,
 * because in both cases there is nothing to hand over.
 */
export function canCollect(
  transfer: Transfer,
  role: Role,
  document: TransferDocument,
): boolean {
  return (
    role === "receiving" &&
    transfer.fulfilment === "upload" &&
    transfer.status === "in_progress" &&
    document.in_custody
  );
}
