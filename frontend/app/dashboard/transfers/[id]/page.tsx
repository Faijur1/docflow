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
 * Starting a transfer mints a short-lived, signed capability token. The API
 * returns it exactly once and cannot return it again; it appears in no list, no
 * detail response, and no audit record. So it is held in component state,
 * displayed with an explicit warning, and lost on navigation or refresh - which
 * is the correct behaviour for a credential, not an oversight to be fixed by
 * storing it somewhere.
 *
 * It is NOT single-use, and the copy must not say so. The grant is a signed
 * statement verified without calling us, and nothing here records that one has
 * been spent - the nonce exists so the RECEIVING company can detect a replay,
 * which is their check to make, not a guarantee we provide. Until it expires,
 * whoever holds it can deliver with it.
 */

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import {
  Button,
  Card,
  DetailRow,
  Notice,
  Page,
  PageTitle,
  Prose,
  SectionTitle,
  Skeleton,
} from "@/components/ui";
import {
  StatusPill,
  counterparty,
  documentLabel,
  formatDate,
  formatDateTime,
  roleOf,
  statusMeaning,
  type Role,
} from "@/components/transfers";
import { canCollect, canUpload } from "@/lib/documents";
import {
  PortalError,
  cancelTransfer,
  claimTransfer,
  completeTransfer,
  currentSession,
  failTransfer,
  fileReceipts,
  getTransfer,
  listColleagues,
  reassignTransfer,
  releaseTransfer,
  requestConsent,
  collectDocument,
  startTransfer,
  uploadDocument,
  type Colleague,
  type DocumentType,
  type Session,
  type Transfer,
  type TransferDocument,
  type TransferStart,
} from "@/lib/portal";

export default function TransferDetailPage() {
  const router = useRouter();
  const params = useParams<{ id: string }>();
  const transferId = params.id;

  const [session, setSession] = useState<Session | null>(null);
  const [transfer, setTransfer] = useState<Transfer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [grant, setGrant] = useState<TransferStart | null>(null);

  // The session is re-read alongside the transfer, not just once on mount.
  // Signing in as a different company in another tab replaces the cookie, and a
  // page still holding the previous company's id derives the wrong role from
  // it - which is how the releasing company ends up being shown the receiving
  // company's screen.
  const refresh = useCallback(async () => {
    const [current, who] = await Promise.all([
      getTransfer(transferId),
      currentSession(),
    ]);
    setTransfer(current);
    setSession(who);
  }, [transferId]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const who = await currentSession();
        const current = await getTransfer(transferId);
        if (cancelled) return;
        setSession(who);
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

  if (!transfer || !session) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  const companyId = session.company_id;
  const role = roleOf(transfer, companyId);
  const other = counterparty(transfer, companyId);
  const meaning = statusMeaning(transfer.status);

  // Neither party. The API will not normally serve such a transfer at all, so
  // reaching here means the page is working from a session that has since
  // changed. Say so and reload, rather than rendering a role guessed from an
  // id that matches nothing.
  if (role === null) {
    return (
      <Page>
        <div className="space-y-4">
          <Notice tone="warning" title="This transfer belongs to another company">
            You are signed in as {session.company_name}, which is not a party to
            this transfer. If you signed in as a different company in another
            tab, reload this page.
          </Notice>
          <div className="flex flex-wrap gap-3">
            <Button onClick={() => window.location.reload()}>Reload</Button>
            <Link
              href="/dashboard"
              className="inline-flex min-h-[44px] items-center text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
            >
              Back to transfers
            </Link>
          </div>
        </div>
      </Page>
    );
  }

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
          {/* Every sentence on this page is written in the second person, so
              who "you" refers to has to be on the page. It is not obvious when
              a person holds accounts at more than one company. */}
          <p className="text-[13px] text-ink-faint">
            Acting as {session.company_name} &mdash;{" "}
            {role === "releasing"
              ? "you hold these documents"
              : "you requested these documents"}
            .
          </p>
        </div>

        {notice && (
          <Notice tone="success" live>
            {notice}
          </Notice>
        )}

        {grant?.fulfilment === "webhook" && grant.delivery_grant && (
          <GrantPanel grant={grant} onDismiss={() => setGrant(null)} />
        )}
        {grant?.fulfilment === "upload" && (
          <Notice tone="info" title="Ready for the documents">
            {transfer.to_company_name ?? "The receiving company"} has no system
            to deliver into, so they will collect the documents here. No delivery
            grant is issued for this route &mdash; there would be nowhere for it
            to authorise delivery to.
          </Notice>
        )}

        <Actions
          transfer={transfer}
          role={role}
          // Same four-part contract as the assignment card, for the same
          // reason: announcing before the re-read left a success message
          // above a card that still showed the previous state.
          onStart={() => setNotice(null)}
          // A started transfer mints a delivery grant that is shown ONCE and
          // cannot be minted again. It is stashed the moment it arrives,
          // before anything else can fail - losing it would cost the reader
          // something unrecoverable, which a stale message does not.
          onGrant={(minted) => setGrant(minted)}
          refresh={refresh}
          onDone={(message) => setNotice(message)}
        />

        <AssignmentCard
          transfer={transfer}
          session={session}
          // Three callbacks rather than one, because the order matters:
          // clear any previous message when something starts, re-read the
          // transfer, and only then say what happened. Announcing first left
          // a success banner above a card that still showed the old state
          // when the re-read failed.
          onStart={() => setNotice(null)}
          refresh={refresh}
          onDone={(message) => setNotice(message)}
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
          <ReceiptsCard
            transfer={transfer}
            role={role}
            onChanged={async (message) => {
              setNotice(message);
              await refresh();
            }}
          />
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
  onStart,
  onGrant,
  refresh,
  onDone,
}: {
  transfer: Transfer;
  role: Role;
  /** Called as an action begins, so a previous message cannot linger. */
  onStart: () => void;
  /** Hand over a one-time result the instant it exists. */
  onGrant: (grant: TransferStart) => void;
  /** Re-read the transfer. Must resolve before anything is announced. */
  refresh: () => Promise<void>;
  onDone: (message: string) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async (
    key: string,
    action: () => Promise<unknown>,
    message: string,
  ) => {
    setBusy(key);
    setError(null);
    // Whatever the last action said is no longer the current state of
    // affairs, whichever way this one goes.
    onStart();

    let result: unknown;
    try {
      result = await action();
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "That action did not go through.",
      );
      setBusy(null);
      return;
    }

    // Before anything else can fail. The grant is shown once and cannot be
    // minted again, so it must not be lost to a failed re-read.
    if (key === "start" && result) onGrant(result as TransferStart);

    // THE ACTION HAS ALREADY WORKED BY HERE, so a failure now is not a
    // failure of the action - the server did it, and what is wrong is that
    // this page cannot show the result. Reporting it as a failed action
    // would invite the reader to do it again.
    try {
      await refresh();
    } catch {
      setError(
        `${message} The page could not be refreshed, so what you see below ` +
          "may be out of date - reload to be sure.",
      );
      setBusy(null);
      return;
    }

    // Announced only now that the page below it agrees.
    onDone(message);
    setBusy(null);
  };

  const { status } = transfer;
  const open = !["completed", "failed", "cancelled", "expired"].includes(status);

  const canAskConsent = status === "requested" || status === "consent_pending";
  const canStart =
    role === "releasing" && status === "consented" && transfer.has_active_consent;
  const canComplete = role === "releasing" && status === "in_progress";
  const canCancel = ["requested", "consent_pending", "consented"].includes(status);

  // Receipts are filed from the Documents list, next to the document each one
  // is about, rather than from here.
  const anything = canAskConsent || canStart || canComplete || canCancel || open;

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
  const grantId = useId();
  const grantHintId = useId();
  const [copied, setCopied] = useState(false);
  // Narrowed by the caller: this panel is only rendered for a webhook start,
  // which is the only route that mints one.
  const token = grant.delivery_grant ?? "";
  const endpoint = grant.delivery_endpoint ?? "";

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(token);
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
          This authorises delivery of the approved documents for this
          transfer. Anyone holding it can use it until it expires, shortly
          &mdash; we do not track its use and cannot revoke it, so treat it
          like a password: do not email it or paste it into a ticket. We
          cannot show it again either; leaving or refreshing this page loses
          it, and you would have to start over.
        </Notice>
      </div>

      <dl className="mt-4 divide-y divide-line">
        <DetailRow
          label="Deliver to"
          value={
            <code className="break-all font-mono text-[13px]">
              {endpoint}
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
        {/*
          htmlFor/id, not just a styled line of text above the box. Without
          the association a screen reader announces an unnamed multi-line
          text field containing a long opaque string, with no indication of
          what it is or that it will not be shown again - and this is the one
          value on the page the user must not fail to copy.
        */}
        <label
          htmlFor={grantId}
          className="block text-[13px] font-medium uppercase tracking-wide text-ink-faint"
        >
          Delivery grant
        </label>
        <textarea
          id={grantId}
          readOnly
          value={token}
          rows={3}
          spellCheck={false}
          aria-describedby={grantHintId}
          onFocus={(event) => event.currentTarget.select()}
          className="mt-2 w-full rounded-md border border-line bg-canvas px-3.5 py-2.5 font-mono text-[13px]"
        />
        <p id={grantHintId} className="mt-1.5 text-[13px] text-ink-faint">
          Shown once. Copy it before leaving this page.
        </p>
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

/**
 * Filing one document's receipt, inline beneath the document it concerns.
 *
 * The document type is fixed by the row this was opened from rather than being
 * chosen again from a dropdown. A receipt filed against the wrong document is a
 * false entry in an audit trail, and re-asking a question the interface has
 * already answered is how that mistake gets made.
 */
function ReceiptForm({
  transfer,
  documentType,
  role,
  onCancel,
  onFiled,
}: {
  transfer: Transfer;
  documentType: DocumentType;
  role: Role;
  onCancel: () => void;
  onFiled: () => Promise<void>;
}) {
  const [checksum, setChecksum] = useState("");
  const [size, setSize] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const checksumId = useId();
  const sizeId = useId();

  const checksumValid = /^[a-fA-F0-9]{64}$/.test(checksum.trim());
  const sizeValid = Number(size) > 0 && Number.isFinite(Number(size));
  const complete = checksumValid && sizeValid;

  const submit = async () => {
    if (!complete) return;
    setBusy(true);
    setError(null);
    try {
      await fileReceipts(transfer.id, [
        {
          document_type: documentType,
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
    <div className="mt-3 rounded-md border border-line bg-canvas p-4">
      <p className="text-[15px] font-medium">
        Record what you {role === "releasing" ? "sent" : "received"} &mdash;{" "}
        {documentLabel(documentType)}
      </p>
      <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
        The SHA-256 checksum and size of the file,{" "}
        <strong className="font-medium text-ink">never the file itself</strong>.
        Both sides file their own half and DocFlow compares them: matching
        numbers prove the document arrived intact without us ever holding it.
      </p>

      <div className="mt-4 space-y-4">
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
            autoComplete="off"
            aria-describedby={`${checksumId}-hint`}
            className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 font-mono text-[14px]"
          />
          {checksum.trim().length > 0 && !checksumValid && (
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

/**
 * The documents, each with the action that belongs to it.
 *
 * The receipt action lives here rather than in the actions card at the top of
 * the page. It is an action about one document, so it belongs beside that
 * document: looking for it next to the row is the correct instinct, and an
 * earlier version of this screen put it elsewhere and was simply missed.
 */
function ReceiptsCard({
  transfer,
  role,
  onChanged,
}: {
  transfer: Transfer;
  role: Role;
  // Takes the message because three different actions land here now - a
  // receipt, an upload and a collection - and "Receipt recorded." after an
  // upload is a screen telling the user something that did not happen.
  onChanged: (message: string) => Promise<void>;
}) {
  const [filing, setFiling] = useState<DocumentType | null>(null);

  // Documents collected in THIS session. The server releases the bytes after
  // the response is delivered, so a refetch immediately afterwards can still
  // report a document as held. Trusting that read would re-offer a button
  // whose second click fails, so what this tab has already collected is
  // remembered here and wins over the refetched value.
  const [collected, setCollected] = useState<DocumentType[]>([]);

  // Matches the API, which accepts receipts while in progress and after
  // completion. The second case is not an edge case: the releasing side can
  // mark a transfer complete before the receiver has filed its half, and that
  // late receipt is what makes the checksum comparison possible at all.
  const receiptable = ["in_progress", "completed"].includes(transfer.status);

  return (
    <Card>
      <SectionTitle>Documents</SectionTitle>
      {/*
        This line used to read "DocFlow holds no document content at any
        point". On a webhook transfer that is still true. On an upload
        transfer it is not, and consent notice v2.0.0 exists precisely because
        it stopped being true - so the screen must not keep making the older,
        stronger promise.
      */}
      <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
        {transfer.fulfilment === "upload"
          ? "Documents you upload are encrypted, held only until the receiving company collects them, and deleted immediately afterwards."
          : "Checksums only. Documents are delivered straight to the receiving company's endpoint and never pass through DocFlow."}
      </p>

      <ul className="mt-4 divide-y divide-line">
        {transfer.documents.map((document) => {
          const mine =
            role === "releasing"
              ? document.sender_checksum
              : document.receiver_checksum;
          const isOpen = filing === document.document_type;

          return (
            <li key={document.document_type} className="py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[15px] font-medium">
                  {documentLabel(document.document_type)}
                </span>
                <ReceiptState status={document.status} />
              </div>

              <dl className="mt-1 space-y-0.5 text-[13px] text-ink-muted">
                <div>Sent {formatDateTime(document.sent_at)}</div>
                <div>Received {formatDateTime(document.received_at)}</div>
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

              {canCollect(transfer, role, document) &&
                !collected.includes(document.document_type) && (
                  <CollectControl
                    transfer={transfer}
                    documentType={document.document_type}
                    onCollected={async (documentType) => {
                      setCollected((seen) => [...seen, documentType]);
                      await onChanged(
                        "Document collected. It is no longer held by DocFlow.",
                      );
                    }}
                  />
                )}

              {collected.includes(document.document_type) &&
                !document.collected_at && (
                  <p className="mt-2 text-[13px] text-ink-faint">
                    Collected. Check your downloads folder &mdash; it is no
                    longer held by DocFlow.
                  </p>
                )}

              {canUpload(transfer, role, document) && (
                <UploadControl
                  transfer={transfer}
                  documentType={document.document_type}
                  onUploaded={() => onChanged("Document uploaded.")}
                />
              )}

              {role === "releasing" && document.in_custody && (
                <p className="mt-2 text-[13px] text-ink-faint">
                  Uploaded and waiting for{" "}
                  {transfer.to_company_name ?? "the receiving company"} to
                  collect it. It is deleted as soon as they do.
                </p>
              )}

              {document.collected_at && (
                <p className="mt-2 text-[13px] text-ink-faint">
                  Collected {formatDateTime(document.collected_at)}. The file is
                  no longer held by DocFlow.
                </p>
              )}

              {receiptable && !mine && !isOpen && (
                <div className="mt-3">
                  <Button
                    variant="secondary"
                    onClick={() => setFiling(document.document_type)}
                  >
                    Record what you {role === "releasing" ? "sent" : "received"}
                  </Button>
                </div>
              )}

              {receiptable && mine && (
                <p className="mt-2 text-[13px] text-ink-faint">
                  {role === "releasing"
                    ? "You have reported what you sent. Waiting for the receiving company to confirm what arrived."
                    : "You have reported what you received."}
                </p>
              )}

              {isOpen && (
                <ReceiptForm
                  transfer={transfer}
                  documentType={document.document_type}
                  role={role}
                  onCancel={() => setFiling(null)}
                  onFiled={async () => {
                    setFiling(null);
                    await onChanged("Receipt recorded.");
                  }}
                />
              )}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

/** Accepted formats, matching the server's magic-byte check. */
const ACCEPTED = ["application/pdf", "image/png", "image/jpeg"];
const MAX_BYTES = 10 * 1024 * 1024;

/**
 * Upload one document.
 *
 * The client-side checks on type and size are a COURTESY, not a control: they
 * turn a wasted round trip into an instant answer. The server re-reads the
 * file's magic bytes and its real length regardless, because everything here
 * is supplied by the caller and a determined one simply would not run it.
 */
function UploadControl({
  transfer,
  documentType,
  onUploaded,
}: {
  transfer: Transfer;
  documentType: DocumentType;
  onUploaded: () => Promise<void>;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onPick(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    // Let the same file be chosen again after a failure; without this the
    // input holds the old value and picking it again fires no event.
    event.target.value = "";
    if (!file) return;

    if (!ACCEPTED.includes(file.type)) {
      setError("That file must be a PDF, PNG or JPEG.");
      return;
    }
    if (file.size > MAX_BYTES) {
      setError("That file is larger than 10 MB.");
      return;
    }
    if (file.size === 0) {
      setError("That file is empty.");
      return;
    }

    setError(null);
    setBusy(true);
    try {
      await uploadDocument(transfer.id, documentType, file);
      await onUploaded();
    } catch (cause) {
      setError(
        cause instanceof PortalError
          ? cause.message
          : "The document was not uploaded.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-3">
      <input
        ref={input}
        type="file"
        className="sr-only"
        accept={ACCEPTED.join(",")}
        disabled={busy}
        onChange={onPick}
      />
      <Button
        variant="secondary"
        disabled={busy}
        onClick={() => input.current?.click()}
      >
        {busy ? "Uploading..." : "Upload this document"}
      </Button>

      <p className="mt-2 text-[13px] text-ink-faint">
        PDF, PNG or JPEG, up to 10 MB. It is encrypted on arrival, held only
        until {transfer.to_company_name ?? "the receiving company"} collects it,
        and deleted immediately afterwards.
      </p>

      {error && (
        <div className="mt-2">
          <Notice tone="error">{error}</Notice>
        </div>
      )}
    </div>
  );
}

/**
 * Collect one held document, for the receiving company.
 *
 * THIS IS THE DESTRUCTIVE HALF OF THE FLOW
 * ----------------------------------------
 * The bytes are released once the response has been delivered, so a
 * successful download is the only chance to keep the file. If the browser
 * discards it - a cancelled save dialog, a full disk, a closed tab mid-stream
 * - the document is gone from DocFlow and the only recovery is asking the
 * releasing company to upload it again.
 *
 * That is a deliberate trade: consent notice v2.0.0 promises the employee
 * deletion as soon as the receiving company has the document, and "within
 * seven days" would be a weaker promise than the one actually made. But a
 * promise kept this precisely has to be SAID before the click, not discovered
 * after it. Hence the confirmation step rather than a plain button.
 */
function CollectControl({
  transfer,
  documentType,
  onCollected,
}: {
  transfer: Transfer;
  documentType: DocumentType;
  onCollected: (documentType: DocumentType) => Promise<void>;
}) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function collect() {
    setError(null);
    setBusy(true);
    try {
      const { blob, filename } = await collectDocument(transfer.id, documentType);
      save(blob, filename);
      setConfirming(false);
      // Tell the parent regardless of what a refetch would say: the purge runs
      // after the response is delivered, so the server can still report the
      // document as held for a moment. Offering the button again on that
      // stale read would produce a second click that fails.
      await onCollected(documentType);
    } catch (cause) {
      setError(
        cause instanceof PortalError
          ? cause.message
          : "The document could not be collected.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (!confirming) {
    return (
      <div className="mt-3">
        <Button variant="secondary" onClick={() => setConfirming(true)}>
          Collect this document
        </Button>
        {error && (
          <div className="mt-2">
            <Notice tone="error">{error}</Notice>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="mt-3 rounded-lg border border-line bg-canvas p-3">
      <Notice tone="warning" title="This is the only copy">
        Downloading this document removes it from DocFlow. We delete it as soon
        as you have it, which is what{" "}
        {transfer.employee?.full_name ?? "the employee"} was told would happen.
        Save it somewhere you can find again &mdash; if the download fails, the
        only way to get it back is to ask{" "}
        {transfer.from_company_name ?? "the releasing company"} to send it
        again.
      </Notice>

      {/*
        Deliberately NOT a second Notice. The warning above is the consequence
        of this click and cannot be undone; this is standing advice that is
        true of every document here. Giving both the same visual weight would
        leave two alarms competing and neither being read.

        It states what the platform does not do. It says nothing about what it
        does check - the format validation is real, but mentioning it here
        would read as partial reassurance, and the one thing this paragraph
        must not do is suggest the file has been looked at.
      */}
      <p className="mt-3 text-[13px] leading-relaxed text-ink-muted">
        <span className="font-medium text-ink">Not checked for malware.</span>{" "}
        DocFlow does not scan documents for viruses or malicious content.
        Before you open this file, scan it with your own tools, as you would
        any attachment from outside your organisation.
      </p>

      <div className="mt-3 flex flex-wrap gap-2">
        <Button onClick={collect} disabled={busy}>
          {busy ? "Collecting..." : "Download and delete from DocFlow"}
        </Button>
        <Button
          variant="secondary"
          onClick={() => setConfirming(false)}
          disabled={busy}
        >
          Cancel
        </Button>
      </div>

      {error && (
        <div className="mt-2">
          <Notice tone="error">{error}</Notice>
        </div>
      )}
    </div>
  );
}

/**
 * Hand a blob to the browser as a download.
 *
 * The object URL is revoked straight after the click. It is a live handle to
 * the document bytes held in this tab's memory, and leaving it alive would
 * keep a copy of an employee's document reachable from the page for as long
 * as the tab is open - which is exactly what the rest of this flow works to
 * avoid.
 */
function save(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
  } finally {
    URL.revokeObjectURL(url);
  }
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


// -----------------------------------------------------------------------------
// Who at this company is handling it
// -----------------------------------------------------------------------------
// A claim is one company's internal work assignment, not a stage of the
// transfer - nothing here changes its status, and the counterparty is never
// shown any of it. The API resolves the assignment only for the company
// asking, so this card can render whatever it is given.
//
// Claiming does not ask for confirmation: it is undone by releasing, and
// asking about everything is what makes the confirmations elsewhere worth
// anything.

const MANAGING_ROLES = new Set(["owner", "admin"]);

function AssignmentCard({
  transfer,
  session,
  onStart,
  refresh,
  onDone,
}: {
  transfer: Transfer;
  session: Session | null;
  /** Called as an action begins, so a previous message cannot linger. */
  onStart: () => void;
  /** Re-read the transfer. Must resolve before anything is announced. */
  refresh: () => Promise<void>;
  onDone: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [reassigning, setReassigning] = useState(false);
  const [colleagues, setColleagues] = useState<Colleague[] | null>(null);
  const [target, setTarget] = useState("");

  const assignment = transfer.assignment;
  const me = session?.user?.id ?? null;
  const role = session?.user?.role ?? "";
  const isMine = Boolean(assignment && me && assignment.claimed_by === me);
  const mayManage = MANAGING_ROLES.has(role);
  // An API key has no person behind it, so it cannot claim - the API refuses.
  // Without a user id there is nobody to name, so no controls are offered.
  const isPerson = Boolean(me);

  async function act(
    what: () => Promise<unknown>,
    message: string,
  ): Promise<void> {
    if (busy) return;
    setBusy(true);
    setFailure(null);
    // Whatever the last action said is no longer the current state of
    // affairs, whichever way this one goes.
    onStart();

    try {
      await what();
    } catch (caught) {
      setFailure(
        caught instanceof PortalError
          ? caught.message
          : "That could not be done.",
      );
      setBusy(false);
      return;
    }

    setReason("");
    setReassigning(false);
    setTarget("");

    // THE ACTION HAS ALREADY WORKED BY HERE.
    //
    // So a failure now is not a failure of the action, and must not be
    // reported as one: the request went through and the server did it. What
    // is wrong is that this page cannot show the result, which is a
    // different sentence and a different thing for the reader to do.
    //
    // This is the state that was reported: a success banner, an "unclaimed"
    // card and a connection error, all at once, after a claim that had in
    // fact succeeded.
    try {
      await refresh();
    } catch {
      setFailure(
        `${message} The page could not be refreshed, so what you see below ` +
          "may be out of date - reload to be sure.",
      );
      setBusy(false);
      return;
    }

    // Announced only now that the card below it agrees.
    onDone(message);
    setBusy(false);
  }

  async function openReassign(): Promise<void> {
    setReassigning(true);
    setFailure(null);
    if (colleagues !== null) return;
    try {
      // Needs users:manage, which is why only an owner or admin is offered
      // this at all.
      const list = await listColleagues();
      setColleagues(
        list.users.filter(
          (person) => !person.disabled && person.id !== assignment?.claimed_by,
        ),
      );
    } catch (caught) {
      setFailure(
        caught instanceof PortalError
          ? caught.message
          : "Your colleagues could not be listed.",
      );
    }
  }

  return (
    <Card>
      <div className="space-y-4">
        <SectionTitle>Who is handling this</SectionTitle>

        {!assignment && (
          <Prose>
            Nobody at your company has picked this up yet. Claiming it tells
            your colleagues you are dealing with it &mdash; it changes nothing
            for {transfer.from_company_name ?? "the other company"}.
          </Prose>
        )}

        {assignment && (
          <Prose>
            {isMine
              ? "You are handling this."
              : `${assignment.claimed_by_name ?? "A colleague"} is handling this.`}{" "}
            Claimed {formatDate(assignment.claimed_at)}.
          </Prose>
        )}

        {/* A reason is worth recording when taking work off somebody else. */}
        {assignment && !isMine && mayManage && (
          <div className="space-y-1.5">
            <label
              htmlFor="assignment-reason"
              className="block text-[15px] font-medium"
            >
              Why <span className="font-normal text-muted">(optional)</span>
            </label>
            <input
              id="assignment-reason"
              aria-describedby="assignment-reason-hint"
              type="text"
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              maxLength={200}
              placeholder="On leave until the 20th"
              className="min-h-[44px] w-full rounded-md border border-line px-3 py-2 text-[15px]"
            />
            <span
              id="assignment-reason-hint"
              className="block text-[13px] text-muted"
            >
              Recorded against the change, so it is clear later why this moved.
            </span>
          </div>
        )}

        {reassigning && (
          <div className="space-y-1.5">
            <label
              htmlFor="assignment-target"
              className="block text-[15px] font-medium"
            >
              Hand it to
            </label>
            <select
              id="assignment-target"
              value={target}
              onChange={(event) => setTarget(event.target.value)}
              className="min-h-[44px] w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px]"
            >
              <option value="">Choose a colleague</option>
              {(colleagues ?? []).map((person) => (
                <option key={person.id} value={person.id}>
                  {person.full_name}
                  {person.location_name ? ` \u2014 ${person.location_name}` : ""}
                </option>
              ))}
            </select>
          </div>
        )}

        {failure && (
          <Notice tone="error" live>
            {failure}
          </Notice>
        )}

        <div className="flex flex-wrap gap-2">
          {!assignment && isPerson && (
            <Button
              type="button"
              disabled={busy}
              onClick={() =>
                void act(
                  () => claimTransfer(transfer.id),
                  "You are now handling this request.",
                )
              }
            >
              {busy ? "Claiming\u2026" : "Claim this"}
            </Button>
          )}

          {assignment && isMine && (
            <Button
              type="button"
              variant="secondary"
              disabled={busy}
              onClick={() =>
                void act(
                  () => releaseTransfer(transfer.id),
                  "Returned to the queue.",
                )
              }
            >
              {busy ? "Releasing\u2026" : "Hand back to the queue"}
            </Button>
          )}

          {assignment && !isMine && mayManage && (
            <>
              <Button
                type="button"
                variant="secondary"
                disabled={busy}
                onClick={() =>
                  void act(
                    () => releaseTransfer(transfer.id, reason),
                    "Returned to the queue.",
                  )
                }
              >
                {busy ? "Releasing\u2026" : "Return to the queue"}
              </Button>

              {!reassigning ? (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void openReassign()}
                >
                  Hand to someone else
                </Button>
              ) : (
                <>
                  <Button
                    type="button"
                    disabled={busy || !target}
                    onClick={() =>
                      void act(
                        () => reassignTransfer(transfer.id, target, reason),
                        "Handed to your colleague.",
                      )
                    }
                  >
                    {busy ? "Handing over\u2026" : "Confirm"}
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => {
                      setReassigning(false);
                      setTarget("");
                    }}
                  >
                    Cancel
                  </Button>
                </>
              )}
            </>
          )}
        </div>

        {assignment && !isMine && !mayManage && (
          <Prose>
            Only an owner or an admin can move this to somebody else.
          </Prose>
        )}
      </div>
    </Card>
  );
}
