"use client";

/**
 * Terminal screens.
 *
 * Every outcome says three things: what happened, what it means, and what the
 * employee can do next. A confirmation that only says "Success" leaves someone
 * wondering whether their documents moved - which is the opposite of what a
 * consent record is for.
 */

import { Button, Card, Notice, PageTitle, Prose, SectionTitle } from "@/components/ui";
import { DOCUMENT_LABELS, type ConsentRecord, type DocumentType } from "@/lib/types";

export function GrantedOutcome({
  record,
  fromCompany,
  toCompany,
}: {
  record: ConsentRecord;
  fromCompany: string;
  toCompany: string;
}) {
  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <StatusBadge tone="success">Consent recorded</StatusBadge>
        <PageTitle>Thank you &mdash; your decision has been recorded</PageTitle>
        <Prose>
          {toCompany} may now receive the documents listed below from{" "}
          {fromCompany}. Nothing else will be shared.
        </Prose>
      </div>

      <Card>
        <SectionTitle>What you agreed to share</SectionTitle>
        <ul className="mt-2.5 space-y-1.5">
          {record.scope_documents.map((doc: DocumentType) => (
            <li key={doc} className="flex items-start gap-2 text-[15px]">
              <span aria-hidden="true" className="mt-[3px] text-success">
                &#10003;
              </span>
              <span>{DOCUMENT_LABELS[doc] ?? doc}</span>
            </li>
          ))}
        </ul>
      </Card>

      <Card>
        <SectionTitle>Your consent receipt</SectionTitle>
        <p className="mt-1.5 text-[14px] leading-relaxed text-ink-muted">
          Keep this reference. It identifies your consent record, which cannot be
          altered after the fact.
        </p>
        <dl className="mt-3 space-y-2.5">
          <Receipt label="Reference" value={record.consent_id} mono />
          <Receipt label="Recorded" value={formatDateTime(record.granted_at)} />
          {record.expires_at && (
            <Receipt label="Valid until" value={formatDateTime(record.expires_at)} />
          )}
          <Receipt label="Notice version" value={record.notice_version} />
          <Receipt label="Integrity hash" value={record.record_hash} mono truncate />
        </dl>
      </Card>

      <Notice tone="info" title="You can change your mind">
        You may withdraw this consent at any time, without giving a reason.
        Withdrawing stops any transfer that has not already completed.
      </Notice>

      <a
        href="/consent/withdraw"
        className="inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
      >
        Withdraw this consent
      </a>
    </div>
  );
}

export function WithdrawnOutcome({
  record,
  fromCompany,
  toCompany,
}: {
  record: ConsentRecord;
  fromCompany: string;
  toCompany: string;
}) {
  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <StatusBadge tone="warning">Consent withdrawn</StatusBadge>
        <PageTitle>Your consent has been withdrawn</PageTitle>
        <Prose>
          {toCompany} will not receive any further documents from {fromCompany}.
          Any transfer still in progress has been stopped.
        </Prose>
      </div>

      <Notice tone="warning" title="One thing to be aware of">
        Withdrawing cannot recall documents that were already delivered before
        now. If you are concerned about documents already sent, contact{" "}
        {toCompany} directly.
      </Notice>

      <Card>
        <SectionTitle>Your withdrawal receipt</SectionTitle>
        <dl className="mt-3 space-y-2.5">
          <Receipt label="Reference" value={record.consent_id} mono />
          <Receipt label="Recorded" value={formatDateTime(record.granted_at)} />
        </dl>
      </Card>
    </div>
  );
}

export function DeclinedOutcome({
  fromCompany,
  toCompany,
  isWithdrawalAbandoned,
}: {
  fromCompany: string;
  toCompany: string;
  isWithdrawalAbandoned: boolean;
}) {
  if (isWithdrawalAbandoned) {
    return (
      <div className="space-y-5">
        <StatusBadge tone="info">No change made</StatusBadge>
        <PageTitle>Your consent is unchanged</PageTitle>
        <Prose>
          You chose not to withdraw. Your original consent still stands, and the
          transfer can continue as you originally agreed.
        </Prose>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <StatusBadge tone="info">Request refused</StatusBadge>
        <PageTitle>You refused this request</PageTitle>
        <Prose>
          No documents will be transferred from {fromCompany} to {toCompany}. Your
          refusal has been recorded, and this request is now closed.
        </Prose>
      </div>

      <Notice tone="info">
        You do not need to do anything else. If {toCompany} still needs these
        documents, they will have to ask you again.
      </Notice>
    </div>
  );
}

// -----------------------------------------------------------------------------

function StatusBadge({
  tone,
  children,
}: {
  tone: "success" | "warning" | "info";
  children: React.ReactNode;
}) {
  const tones = {
    success: "bg-success-soft text-success border-success/30",
    warning: "bg-warning-soft text-warning border-warning/30",
    info: "bg-accent-soft text-accent border-accent/30",
  } as const;

  return (
    <span
      className={`inline-block rounded-full border px-3 py-1 text-[13px] font-semibold ${tones[tone]}`}
    >
      {children}
    </span>
  );
}

function Receipt({
  label,
  value,
  mono = false,
  truncate = false,
}: {
  label: string;
  value: string;
  mono?: boolean;
  truncate?: boolean;
}) {
  return (
    <div className="flex flex-col gap-0.5 sm:flex-row sm:gap-4">
      <dt className="w-36 shrink-0 text-[13px] font-medium uppercase tracking-wide text-ink-faint">
        {label}
      </dt>
      <dd
        className={`text-[14px] ${mono ? "font-mono" : ""} ${
          truncate ? "break-all" : ""
        }`}
      >
        {value}
      </dd>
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
