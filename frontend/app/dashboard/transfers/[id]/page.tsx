"use client";

/**
 * One transfer: what has happened, and what this company can do next.
 *
 * THE ACTIONS ARE ROLE-AWARE, AND THE ROLES ARE NOT SYMMETRIC
 * ----------------------------------------------------------
 * The releasing company (from_company) is the only one that can start a
 * transfer or mark it complete - it is the side that actually holds the
 * documents, and the API refuses the other side outright. Both sides can file
 * receipts, but each writes only its own half: the sender reports what it sent,
 * the receiver reports what it received, and the comparison is only meaningful
 * because neither can write the other's number. This screen offers exactly what
 * the caller's role permits, so a refused action is a bug here rather than a
 * routine experience.
 *
 * THE DELIVERY GRANT IS SHOWN ONCE
 * --------------------------------
 * Starting a transfer mints a short-lived, single-use capability token. The API
 * returns it exactly once and cannot return it again; it appears in no list, no
 * detail response, and no audit record. So it is held in component state,
 * displayed with an explicit warning, and lost on navigation or refresh - which
 * is the correct behaviour for a credential, not an oversight to be fixed by
 * storing it somewhere.
 */

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useState } from "react";

import {
  Button,
  Card,
  DetailRow,
  Notice,
  Page,
  PageTitle,
  SectionTitle,
  Skeleton,
} from "@/components/ui";
import {
  DOCUMENT_TYPES,
  StatusPill,
  counterparty,
  documentLabel,
  formatDate,
  formatDateTime,
  roleOf,
  statusMeaning,
  type Role,
} from "@/components/transfers";
import {
  PortalError,
  cancelTransfer,
  completeTransfer,
  currentSession,
  failTransfer,
  fileReceipts,
  getTransfer,
  requestConsent,
  startTransfer,
  type DocumentType,
  type Transfer,
  type TransferStart,
} from "@/lib/portal";

export default function TransferDetailPage() {
  const router = useRouter();
  const params = useParams<{ id: string }>();
  const transferId = params.id;

  const [companyId, setCompanyId] = useState<string | null>(null);
  const [transfer, setTransfer] = useState<Transfer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [grant, setGrant] = useState<TransferStart | null>(null);

  const refresh = useCallback(async () => {
    setTransfer(await getTransfer(transferId));
  }, [transferId]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const session = await currentSession();
        const current = await getTransfer(transferId);
        if (cancelled) return;
        setCompanyId(session.company_id);
        setTransfer(current);
      } catch (caught) {
        if (cancelled) return;
        if (caught instanceof PortalError && caught.isUnauthenticated) {
          router.replace("/login");
          return;
        }
        // A transfer this company is not party to is reported as missing, not
        // forbidden - the API answers that way on purpose, and repeating
        // "you're not allowed" here would confirm the transfer exists.
        setError(
          caught instanceof PortalError
            ? caught.message
            : "Could not load this transfer.",
        );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [transferId, router]);

  if (error) {
    return (
      <Page>
        <div className="space-y-4">
          <Notice tone="error">{error}</Notice>
          <Link
            href="/dashboard"
            className="text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
          >
            &larr; Back to transfers
          </Link>
        </div>
      </Page>
    );
  }

  if (!transfer || !companyId) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  const role = roleOf(transfer, companyId);
  const other = counterparty(transfer, companyId);
  const meaning = statusMeaning(transfer.status);

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <Link
            href="/dashboard"
            className="text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
          >
            &larr; Back to transfers
          </Link>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <PageTitle>
              {transfer.employee?.full_name ?? "Transfer"}
            </PageTitle>
            <StatusPill status={transfer.status} />
          </div>
          <p className="text-[15px] leading-relaxed text-ink-muted">
            {meaning.explains}
          </p>
        </div>

        {notice && (
          <Notice tone="success" live>
            {notice}
          </Notice>
        )}

        {grant && <GrantPanel grant={grant} onDismiss={() => setGrant(null)} />}

        <Actions
          transfer={transfer}
          role={role}
          onDone={async (message, minted) => {
            setNotice(message);
            if (minted) setGrant(minted);
            await refresh();
          }}
        />

        <Card>
          <SectionTitle>Summary</SectionTitle>
          <dl className="mt-1 divide-y divide-line">
            <DetailRow
              label="Direction"
              value={
                role === "releasing"
                  ? `You are releasing to ${other}`
                  : `You requested from ${other}`
              }
            />
            <DetailRow
              label="Released by"
              value={transfer.from_company_name ?? "—"}
            />
            <DetailRow
              label="Received by"
              value={transfer.to_company_name ?? "—"}
            />
            {transfer.employee?.employee_code && (
              <DetailRow
                label="Payroll code"
                value={
                  <code className="font-mono text-[14px]">
                    {transfer.employee.employee_code}
                  </code>
                }
              />
            )}
            {transfer.employee?.employment_start && (
              <DetailRow
                label="Employed"
                value={`${formatDate(transfer.employee.employment_start)} – ${formatDate(
                  transfer.employee.employment_end,
                )}`}
              />
            )}
            <DetailRow
              label="Reference"
              value={<code className="font-mono text-[13px]">{transfer.id}</code>}
            />
          </dl>
        </Card>

        <ScopeCard transfer={transfer} />

        {transfer.documents.length > 0 && (
          <ReceiptsCard transfer={transfer} role={role} />
        )}

        <HistoryCard transfer={transfer} />

        {transfer.failure_code && (
          <Notice tone="error" title="Why this stopped">
            <span className="font-medium">
              {transfer.failure_code.replace(/_/g, " ")}
            </span>
            {transfer.failure_detail && <span>: {transfer.failure_detail}</span>}
          </Notice>
        )}
      </div>
    </Page>
  );
}

// -----------------------------------------------------------------------------
// Actions
// -----------------------------------------------------------------------------

function Actions({
  transfer,
  role,
  onDone,
}: {
  transfer: Transfer;
  role: Role;
  onDone: (message: string, grant?: TransferStart) => Promise<void>;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filing, setFiling] = useState(false);

  const run = async (
    key: string,
    action: () => Promise<unknown>,
    message: string,
  ) => {
    setBusy(key);
    setError(null);
    try {
      const result = await action();
      await onDone(
        message,
        key === "start" ? (result as TransferStart) : undefined,
      );
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "That action did not go through.",
      );
    } finally {
      setBusy(null);
    }
  };

  const { status } = transfer;
  const open = !["completed", "failed", "cancelled", "expired"].includes(status);

  const canAskConsent = status === "requested" || status === "consent_pending";
  const canStart =
    role === "releasing" && status === "consented" && transfer.has_active_consent;
  const canFileReceipts = status === "in_progress";
  const canComplete = role === "releasing" && status === "in_progress";
  const canCancel = ["requested", "consent_pending", "consented"].includes(status);

  const anything =
    canAskConsent || canStart || canFileReceipts || canComplete || canCancel || open;

  if (!anything) return null;

  return (
    <Card>
      <SectionTitle>What you can do</SectionTitle>

      {status === "consented" && role === "receiving" && (
        <p className="mt-2 text-[14px] leading-relaxed text-ink-muted">
          The employee has approved. {transfer.from_company_name ?? "The former employer"}{" "}
          releases the documents from here &mdash; there is nothing for you to do
          until they do.
        </p>
      )}

      {status === "consented" && role === "releasing" && !transfer.has_active_consent && (
        <div className="mt-3">
          <Notice tone="warning">
            This transfer is marked consented but no consent is currently active
            &mdash; it may have been withdrawn or have expired. It cannot be
            started.
          </Notice>
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-3">
        {canAskConsent && (
          <Button
            onClick={() =>
              void run(
                "consent",
                () => requestConsent(transfer.id),
                status === "consent_pending"
                  ? "We sent the employee another consent request."
                  : "We emailed the employee to ask for their consent.",
              )
            }
            busy={busy === "consent"}
            disabled={busy !== null}
          >
            {status === "consent_pending"
              ? "Send the request again"
              : "Ask the employee for consent"}
          </Button>
        )}

        {canStart && (
          <Button
            onClick={() =>
              void run(
                "start",
                () => startTransfer(transfer.id),
                "Started. The delivery grant below is shown only once.",
              )
            }
            busy={busy === "start"}
            disabled={busy !== null}
          >
            Start the transfer
          </Button>
        )}

        {canFileReceipts && !filing && (
          <Button
            variant="secondary"
            onClick={() => setFiling(true)}
            disabled={busy !== null}
          >
            Record a document receipt
          </Button>
        )}

        {canComplete && (
          <Button
            variant="secondary"
            onClick={() =>
              void run(
                "complete",
                () => completeTransfer(transfer.id),
                "Marked complete.",
              )
            }
            busy={busy === "complete"}
            disabled={busy !== null}
          >
            Mark complete
          </Button>
        )}

        {canCancel && (
          <Button
            variant="danger"
            onClick={() =>
              void run("cancel", () => cancelTransfer(transfer.id), "Cancelled.")
            }
            busy={busy === "cancel"}
            disabled={busy !== null}
          >
            Cancel this request
          </Button>
        )}

        {open && !canCancel && (
          <Button
            variant="danger"
            onClick={() =>
              void run(
                "fail",
                () =>
                  failTransfer(transfer.id, {
                    failure_code: "aborted_by_party",
                    failure_detail:
                      "Stopped from the portal by one of the parties.",
                  }),
                "Marked as failed.",
              )
            }
            busy={busy === "fail"}
            disabled={busy !== null}
          >
            Stop this transfer
          </Button>
        )}
      </div>

      {canAskConsent && (
        <p className="mt-3 text-[13px] leading-relaxed text-ink-faint">
          The consent link goes to the employee, never to either company. We
          cannot see it or use it on their behalf.
        </p>
      )}

      {error && (
        <div className="mt-4">
          <Notice tone="error" live>
            {error}
          </Notice>
        </div>
      )}

      {filing && (
        <ReceiptForm
          transfer={transfer}
          role={role}
          onCancel={() => setFiling(false)}
          onFiled={async () => {
            setFiling(false);
            await onDone("Receipt recorded.");
          }}
        />
      )}
    </Card>
  );
}

// -----------------------------------------------------------------------------
// Delivery grant
// -----------------------------------------------------------------------------

function GrantPanel({
  grant,
  onDismiss,
}: {
  grant: TransferStart;
  onDismiss: () => void;
}) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(grant.delivery_grant);
      setCopied(true);
    } catch {
      // Clipboard access can be refused; the value is selectable on screen, so
      // there is nothing to recover from here.
      setCopied(false);
    }
  };

  return (
    <Card className="border-accent/40">
      <SectionTitle>Delivery grant &mdash; shown once</SectionTitle>
      <div className="mt-3">
        <Notice tone="warning" title="Copy this now">
          This is a single-use credential authorising delivery of the approved
          documents, and it expires shortly. We cannot show it again: leaving or
          refreshing this page loses it, and you would have to start over. Treat
          it like a password &mdash; do not email it or paste it into a ticket.
        </Notice>
      </div>

      <dl className="mt-4 divide-y divide-line">
        <DetailRow
          label="Deliver to"
          value={
            <code className="break-all font-mono text-[13px]">
              {grant.delivery_endpoint}
            </code>
          }
        />
        <DetailRow
          label="Authorised"
          value={grant.authorised_documents.map(documentLabel).join(", ")}
        />
        <DetailRow
          label="Expires"
          value={formatDateTime(grant.grant_expires_at)}
        />
      </dl>

      <div className="mt-4">
        <label className="block text-[13px] font-medium uppercase tracking-wide text-ink-faint">
          Grant
        </label>
        <textarea
          readOnly
          value={grant.delivery_grant}
          rows={3}
          onFocus={(event) => event.currentTarget.select()}
          className="mt-2 w-full rounded-md border border-line bg-canvas px-3.5 py-2.5 font-mono text-[13px]"
        />
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Button variant="secondary" onClick={() => void copy()}>
          {copied ? "Copied" : "Copy grant"}
        </Button>
        <Button variant="quiet" onClick={onDismiss}>
          I&rsquo;ve saved it &mdash; hide this
        </Button>
      </div>
    </Card>
  );
}

// -----------------------------------------------------------------------------
// Receipts
// -----------------------------------------------------------------------------

function ReceiptForm({
  transfer,
  role,
  onCancel,
  onFiled,
}: {
  transfer: Transfer;
  role: Role;
  onCancel: () => void;
  onFiled: () => Promise<void>;
}) {
  const [documentType, setDocumentType] = useState<DocumentType | "">("");
  const [checksum, setChecksum] = useState("");
  const [size, setSize] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const typeId = useId();
  const checksumId = useId();
  const sizeId = useId();

  // Only the consented scope can be receipted; the API refuses anything else
  // outright, because a receipt outside the scope means something moved that
  // should not have.
  const allowed = transfer.consented_scope.length
    ? transfer.consented_scope
    : transfer.requested_documents;

  const checksumValid = /^[a-fA-F0-9]{64}$/.test(checksum.trim());
  const sizeValid = Number(size) > 0;
  const complete = documentType !== "" && checksumValid && sizeValid;

  const submit = async () => {
    if (!complete) return;
    setBusy(true);
    setError(null);
    try {
      await fileReceipts(transfer.id, [
        {
          document_type: documentType as DocumentType,
          checksum: checksum.trim().toLowerCase(),
          size_bytes: Number(size),
        },
      ]);
      await onFiled();
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "The receipt was not recorded.",
      );
      setBusy(false);
    }
  };

  return (
    <div className="mt-5 border-t border-line pt-5">
      <SectionTitle>
        Record what you {role === "releasing" ? "sent" : "received"}
      </SectionTitle>
      <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
        Send the SHA-256 checksum and size of the file &mdash;{" "}
        <strong className="font-medium text-ink">never the file itself</strong>.
        Both sides file their own half, and DocFlow compares them: matching
        numbers prove the document arrived intact without us ever holding it.
      </p>

      <div className="mt-4 space-y-4">
        <div>
          <label htmlFor={typeId} className="block text-[15px] font-medium">
            Document
          </label>
          <select
            id={typeId}
            value={documentType}
            onChange={(event) =>
              setDocumentType(event.target.value as DocumentType | "")
            }
            className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
          >
            <option value="">Choose a document&hellip;</option>
            {DOCUMENT_TYPES.filter((entry) => allowed.includes(entry.value)).map(
              (entry) => (
                <option key={entry.value} value={entry.value}>
                  {entry.label}
                </option>
              ),
            )}
          </select>
        </div>

        <div>
          <label htmlFor={checksumId} className="block text-[15px] font-medium">
            SHA-256 checksum
          </label>
          <p id={`${checksumId}-hint`} className="mt-1 text-[13px] text-ink-muted">
            64 hexadecimal characters.
          </p>
          <input
            id={checksumId}
            type="text"
            value={checksum}
            onChange={(event) => setChecksum(event.target.value)}
            spellCheck={false}
            aria-describedby={`${checksumId}-hint`}
            className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 font-mono text-[14px]"
          />
          {checksum.length > 0 && !checksumValid && (
            <p className="mt-1 text-[13px] text-danger">
              That is not a SHA-256 checksum &mdash; it must be exactly 64
              hexadecimal characters.
            </p>
          )}
        </div>

        <div>
          <label htmlFor={sizeId} className="block text-[15px] font-medium">
            Size in bytes
          </label>
          <input
            id={sizeId}
            type="number"
            min={1}
            value={size}
            onChange={(event) => setSize(event.target.value)}
            className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
          />
        </div>
      </div>

      {error && (
        <div className="mt-4">
          <Notice tone="error" live>
            {error}
          </Notice>
        </div>
      )}

      <div className="mt-4 flex flex-wrap gap-3">
        <Button onClick={() => void submit()} busy={busy} disabled={!complete}>
          Record receipt
        </Button>
        <Button variant="secondary" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function ReceiptsCard({ transfer, role }: { transfer: Transfer; role: Role }) {
  return (
    <Card>
      <SectionTitle>Documents</SectionTitle>
      <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
        Checksums only. DocFlow holds no document content at any point.
      </p>

      <ul className="mt-4 divide-y divide-line">
        {transfer.documents.map((document) => (
          <li key={document.document_type} className="py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[15px] font-medium">
                {documentLabel(document.document_type)}
              </span>
              <ReceiptState status={document.status} />
            </div>

            <dl className="mt-1 space-y-0.5 text-[13px] text-ink-muted">
              <div>
                Sent {formatDateTime(document.sent_at)}
                {role === "releasing" && !document.sender_checksum && (
                  <span className="text-ink-faint"> &mdash; not yet reported by you</span>
                )}
              </div>
              <div>
                Received {formatDateTime(document.received_at)}
                {role === "receiving" && !document.receiver_checksum && (
                  <span className="text-ink-faint"> &mdash; not yet reported by you</span>
                )}
              </div>
            </dl>

            {document.status === "mismatched" && (
              <div className="mt-2">
                <Notice tone="error">
                  The two sides reported different checksums. The file that
                  arrived is not the file that was sent &mdash; do not use it,
                  and ask for it to be sent again.
                </Notice>
              </div>
            )}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function ReceiptState({ status }: { status: string }) {
  const tones: Record<string, string> = {
    pending: "border-line bg-canvas text-ink-muted",
    delivered: "border-warning/30 bg-warning-soft text-warning",
    confirmed: "border-success/30 bg-success-soft text-success",
    mismatched: "border-danger/30 bg-danger-soft text-danger",
    failed: "border-danger/30 bg-danger-soft text-danger",
  };
  const labels: Record<string, string> = {
    pending: "Not sent yet",
    delivered: "Sent, awaiting confirmation",
    confirmed: "Confirmed intact",
    mismatched: "Checksums disagree",
    failed: "Failed",
  };
  const tone = tones[status] ?? "border-line bg-canvas text-ink-muted";
  return (
    <span
      className={`inline-block whitespace-nowrap rounded-full border px-2.5 py-0.5 text-[13px] font-semibold ${tone}`}
    >
      {labels[status] ?? status}
    </span>
  );
}

// -----------------------------------------------------------------------------
// Scope and history
// -----------------------------------------------------------------------------

function ScopeCard({ transfer }: { transfer: Transfer }) {
  const requested = transfer.requested_documents;
  const approved = transfer.consented_scope;
  const narrowed =
    transfer.has_active_consent && approved.length < requested.length;

  return (
    <Card>
      <SectionTitle>Consent</SectionTitle>

      <dl className="mt-1 divide-y divide-line">
        <DetailRow
          label="Requested"
          value={requested.map(documentLabel).join(", ")}
        />
        <DetailRow
          label="Approved"
          value={
            transfer.has_active_consent ? (
              approved.map(documentLabel).join(", ")
            ) : (
              <span className="text-ink-muted">
                No consent is active on this transfer.
              </span>
            )
          }
        />
      </dl>

      {narrowed && (
        <div className="mt-4">
          <Notice tone="info" title="The employee approved less than was asked">
            Only the approved documents may be sent. Everything else on the
            request stays where it is, and no further approval is implied by
            this one.
          </Notice>
        </div>
      )}
    </Card>
  );
}

function HistoryCard({ transfer }: { transfer: Transfer }) {
  const events = [
    { label: "Requested", at: transfer.requested_at },
    { label: "Employee asked for consent", at: transfer.consent_requested_at },
    { label: "Employee consented", at: transfer.consented_at },
    { label: "Release started", at: transfer.started_at },
    { label: "Completed", at: transfer.completed_at },
  ].filter((event) => event.at);

  return (
    <Card>
      <SectionTitle>History</SectionTitle>
      <ol className="mt-3 space-y-3">
        {events.map((event) => (
          <li key={event.label} className="flex gap-3">
            <span
              aria-hidden="true"
              className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-accent"
            />
            <div>
              <p className="text-[15px] font-medium">{event.label}</p>
              <p className="text-[13px] text-ink-faint">
                {formatDateTime(event.at)}
              </p>
            </div>
          </li>
        ))}
      </ol>
      <p className="mt-4 text-[13px] leading-relaxed text-ink-faint">
        This is the transfer&rsquo;s own timeline. The full tamper-evident audit
        trail, including who acted and from where, is available through the audit
        API.
      </p>
    </Card>
  );
}
