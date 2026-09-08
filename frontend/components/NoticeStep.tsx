"use client";

/**
 * Step 1 - what is being asked, and which documents the employee agrees to.
 *
 * Two decisions worth stating plainly:
 *
 * 1. Checkboxes start UNCHECKED. Pre-ticked consent boxes are precisely what
 *    data protection law treats as invalid consent, and the backend enforces
 *    the same rule: an absent selection is refused rather than read as
 *    agreement to everything.
 *
 * 2. The notice is rendered verbatim, not summarised. That exact text is what
 *    gets hashed into the consent record, so showing a friendlier paraphrase
 *    would mean the employee agreed to something other than what we stored.
 */

import { useId, useState } from "react";

import {
  Button,
  Card,
  DetailRow,
  Notice,
  PageTitle,
  Prose,
  SectionTitle,
} from "@/components/ui";
import {
  DOCUMENT_DESCRIPTIONS,
  DOCUMENT_LABELS,
  type ConsentNotice,
  type DocumentType,
} from "@/lib/types";

export function NoticeStep({
  notice,
  onContinue,
  onDecline,
  busy,
}: {
  notice: ConsentNotice;
  onContinue: (scope: DocumentType[]) => void;
  onDecline: () => void;
  busy: boolean;
}) {
  const [selected, setSelected] = useState<DocumentType[]>([]);
  const [showFullNotice, setShowFullNotice] = useState(false);
  const groupId = useId();
  const isWithdrawal = notice.purpose === "withdrawal";

  const toggle = (doc: DocumentType) =>
    setSelected((current) =>
      current.includes(doc) ? current.filter((d) => d !== doc) : [...current, doc],
    );

  const allSelected = selected.length === notice.requested_documents.length;

  if (isWithdrawal) {
    return (
      <WithdrawalNotice notice={notice} onContinue={onContinue} onDecline={onDecline} busy={busy} />
    );
  }

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <PageTitle>
          {notice.to_company} has requested your employment documents
        </PageTitle>
        <Prose>
          Hello {notice.employee_name}. Nothing will be shared unless you agree.
          You can choose which documents to allow, or refuse the request entirely.
        </Prose>
      </div>

      <Card>
        <dl className="divide-y divide-line">
          <DetailRow label="Documents held by" value={notice.from_company} />
          <DetailRow label="Requested by" value={notice.to_company} />
          <DetailRow
            label="Request expires"
            value={<time dateTime={notice.expires_at}>{formatDateTime(notice.expires_at)}</time>}
          />
        </dl>
      </Card>

      <Card>
        <fieldset>
          <legend className="mb-1 text-[15px] font-semibold tracking-tight">
            Choose what you agree to share
          </legend>
          <p className="mb-4 text-[14px] leading-relaxed text-ink-muted" id={`${groupId}-hint`}>
            Select each document you are willing to have transferred. Anything
            you leave unticked will not be shared.
          </p>

          <ul className="space-y-2" aria-describedby={`${groupId}-hint`}>
            {notice.requested_documents.map((doc) => {
              const inputId = `${groupId}-${doc}`;
              const checked = selected.includes(doc);
              return (
                <li key={doc}>
                  <label
                    htmlFor={inputId}
                    className={`flex cursor-pointer gap-3 rounded-md border p-3.5 transition-colors ${
                      checked
                        ? "border-accent bg-accent-soft"
                        : "border-line bg-surface hover:bg-canvas"
                    }`}
                  >
                    <input
                      id={inputId}
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggle(doc)}
                      className="mt-0.5 h-[18px] w-[18px] shrink-0 accent-accent"
                    />
                    <span>
                      <span className="block text-[15px] font-medium">
                        {DOCUMENT_LABELS[doc] ?? doc}
                      </span>
                      <span className="mt-0.5 block text-[13px] leading-relaxed text-ink-muted">
                        {DOCUMENT_DESCRIPTIONS[doc] ?? ""}
                      </span>
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>

          {notice.requested_documents.length > 1 && (
            <button
              type="button"
              onClick={() =>
                setSelected(allSelected ? [] : [...notice.requested_documents])
              }
              className="mt-3 text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
            >
              {allSelected ? "Clear all" : "Select all"}
            </button>
          )}
        </fieldset>
      </Card>

      <Card>
        <SectionTitle id="full-notice">What you are agreeing to</SectionTitle>
        <p className="mt-1 text-[13px] text-ink-faint">
          Notice version {notice.notice_version}. This exact wording is stored
          with your consent record.
        </p>

        <button
          type="button"
          onClick={() => setShowFullNotice((v) => !v)}
          aria-expanded={showFullNotice}
          aria-controls="notice-body"
          className="mt-3 text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
        >
          {showFullNotice ? "Hide the full notice" : "Read the full notice"}
        </button>

        <div id="notice-body" hidden={!showFullNotice} className="mt-4">
          <pre className="max-h-96 overflow-y-auto whitespace-pre-wrap rounded-md border border-line bg-canvas p-4 font-sans text-[14px] leading-relaxed text-ink">
            {notice.notice_text}
          </pre>
        </div>
      </Card>

      {selected.length === 0 && (
        <Notice tone="info">
          Select at least one document to continue, or refuse the request below.
        </Notice>
      )}

      <div className="flex flex-col gap-3 sm:flex-row">
        <Button
          onClick={() => onContinue(selected)}
          disabled={selected.length === 0}
          busy={busy}
        >
          Continue to verify your identity
        </Button>
        {/* A refusal is a peer of approval, not a small grey link. */}
        <Button variant="danger" onClick={onDecline} disabled={busy}>
          Refuse this request
        </Button>
      </div>
    </div>
  );
}

function WithdrawalNotice({
  notice,
  onContinue,
  onDecline,
  busy,
}: {
  notice: ConsentNotice;
  onContinue: (scope: DocumentType[]) => void;
  onDecline: () => void;
  busy: boolean;
}) {
  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <PageTitle>Withdraw your consent</PageTitle>
        <Prose>
          Hello {notice.employee_name}. You are about to withdraw the consent you
          previously gave for documents to be transferred from{" "}
          {notice.from_company} to {notice.to_company}.
        </Prose>
      </div>

      <Notice tone="warning" title="What withdrawing does">
        Withdrawing stops any transfer that has not already completed. It cannot
        recall documents that have already been delivered.
      </Notice>

      <Card>
        <SectionTitle>Your original consent</SectionTitle>
        <p className="mt-2 text-[14px] leading-relaxed text-ink-muted">
          Withdrawing covers everything you originally agreed to share. You do
          not need to select anything.
        </p>
      </Card>

      <div className="flex flex-col gap-3 sm:flex-row">
        <Button variant="danger" onClick={() => onContinue([])} busy={busy}>
          Continue to withdraw consent
        </Button>
        <Button variant="secondary" onClick={onDecline} disabled={busy}>
          Keep my consent as it is
        </Button>
      </div>
    </div>
  );
}

function formatDateTime(iso: string): string {
  try {
    return new Intl.DateTimeFormat(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(new Date(iso));
  } catch {
    return iso;
  }
}
