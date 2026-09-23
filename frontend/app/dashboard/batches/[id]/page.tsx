"use client";

/**
 * One manifest: what each line produced, and the consent step.
 *
 * THE CONSENT BUTTON IS THE IRREVERSIBLE ONE
 * ------------------------------------------
 * Uploading creates transfer requests and contacts nobody. This screen is
 * where fifty people get emailed, so the action is behind a confirmation that
 * says how many and makes clear it cannot be taken back. One message per
 * employee: consent is an individual decision and there is no bulk version of
 * it, only a bulk way of asking.
 *
 * PROCESSING FINISHES AFTER THE UPLOAD RESPONDS
 * ---------------------------------------------
 * Creating fifty transfers takes tens of seconds, so the upload returns as
 * soon as the rows are recorded and the work continues behind it. This page
 * polls while the batch is still running rather than showing a figure that
 * silently stops being true.
 *
 * ROWS ARE LINE NUMBERS, NOT PEOPLE
 * ---------------------------------
 * The platform does not keep the manifest, so it cannot show who line 7 was.
 * The operator has the file. Anything here that tried to name the employee
 * would mean the platform had kept a copy of a list of people changing jobs.
 */

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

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
import { formatDateTime } from "@/components/transfers";
import {
  PortalError,
  getBatch,
  requestBatchConsents,
  type Batch,
  type BatchConsentResult,
} from "@/lib/portal";

const RUNNING = ["pending", "processing"];

export default function BatchPage() {
  const params = useParams<{ id: string }>();
  const batchId = params.id;

  const [batch, setBatch] = useState<Batch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<BatchConsentResult | null>(null);

  const refresh = useCallback(async () => {
    setBatch(await getBatch(batchId));
  }, [batchId]);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const tick = async () => {
      try {
        const current = await getBatch(batchId);
        if (cancelled) return;
        setBatch(current);
        // Poll only while there is something to watch. A page that keeps
        // asking after the batch has finished is a page quietly making
        // requests for the rest of the day.
        if (RUNNING.includes(current.status)) {
          timer = setTimeout(tick, 2000);
        }
      } catch (caught) {
        if (cancelled) return;
        setError(
          caught instanceof PortalError
            ? caught.message
            : "That batch could not be loaded.",
        );
      }
    };

    void tick();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [batchId]);

  if (error) {
    return (
      <Page>
        <div className="space-y-4">
          <Notice tone="error">{error}</Notice>
          <Link
            href="/dashboard"
            className="text-[14px] font-medium text-accent underline underline-offset-4"
          >
            &larr; Back to transfers
          </Link>
        </div>
      </Page>
    );
  }

  if (!batch) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  const running = RUNNING.includes(batch.status);
  const awaiting = batch.rows.filter(
    (row) => row.status === "created" && row.transfer_status === "requested",
  );

  async function send() {
    setSending(true);
    try {
      const outcome = await requestBatchConsents(batchId);
      setResult(outcome);
      setConfirming(false);
      await refresh();
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "The consent requests could not be sent.",
      );
    } finally {
      setSending(false);
    }
  }

  return (
    <Page>
      <div className="space-y-5">
        <div>
          <PageTitle>Manifest</PageTitle>
          <p className="mt-1 text-[15px] text-ink-muted">
            {batch.row_count} {batch.row_count === 1 ? "line" : "lines"} uploaded{" "}
            {formatDateTime(batch.created_at)}
          </p>
        </div>

        {running && (
          <Notice tone="info" live>
            Still creating transfer requests. This page updates itself.
          </Notice>
        )}

        <Card>
          <SectionTitle>Result</SectionTitle>
          <dl className="mt-3 divide-y divide-line">
            <DetailRow label="Status" value={batch.status.replace(/_/g, " ")} />
            <DetailRow label="Requests created" value={String(batch.created_count)} />
            <DetailRow label="Lines refused" value={String(batch.failed_count)} />
            {batch.finished_at && (
              <DetailRow
                label="Finished"
                value={formatDateTime(batch.finished_at)}
              />
            )}
          </dl>
        </Card>

        {!running && batch.created_count > 0 && (
          <Card>
            <SectionTitle>Ask for consent</SectionTitle>

            {awaiting.length === 0 ? (
              <p className="mt-2 text-[14px] text-ink-muted">
                Everyone on this manifest has already been asked. To ask someone
                again, open their transfer.
              </p>
            ) : !confirming ? (
              <>
                <p className="mt-2 text-[14px] leading-relaxed text-ink-muted">
                  {awaiting.length}{" "}
                  {awaiting.length === 1 ? "person has" : "people have"} not been
                  asked yet. Each one receives their own request and decides for
                  themselves which documents to allow.
                </p>
                <div className="mt-3">
                  <Button onClick={() => setConfirming(true)}>
                    Ask {awaiting.length}{" "}
                    {awaiting.length === 1 ? "employee" : "employees"} for consent
                  </Button>
                </div>
              </>
            ) : (
              <div className="mt-3 rounded-lg border border-line bg-canvas p-3">
                <Notice tone="warning" title="This sends email and cannot be undone">
                  {awaiting.length}{" "}
                  {awaiting.length === 1 ? "person" : "people"} will receive a
                  request asking them to allow the transfer of their documents.
                  There is no way to recall it. Check the manifest was right
                  before continuing.
                </Notice>
                <div className="mt-3 flex flex-wrap gap-2">
                  <Button onClick={send} disabled={sending}>
                    {sending ? "Sending..." : "Send the requests"}
                  </Button>
                  <Button
                    variant="secondary"
                    onClick={() => setConfirming(false)}
                    disabled={sending}
                  >
                    Cancel
                  </Button>
                </div>
              </div>
            )}

            {result && (
              <div className="mt-3 space-y-2">
                <Notice tone="success" live>
                  Sent {result.requested}{" "}
                  {result.requested === 1 ? "request" : "requests"}.
                </Notice>
                {result.deferred > 0 && (
                  <Notice tone="warning" title="Some are still waiting">
                    {result.deferred} could not be sent yet because this
                    company&rsquo;s hourly limit was reached. Nothing went wrong
                    with them &mdash; come back within the hour and send the rest.
                  </Notice>
                )}
                {result.failed > 0 && (
                  <Notice tone="error">
                    {result.failed} could not be sent. Open those transfers to
                    see why.
                  </Notice>
                )}
              </div>
            )}
          </Card>
        )}

        <Card>
          <SectionTitle>Lines</SectionTitle>
          <p className="mt-1 text-[14px] text-ink-muted">
            Line numbers match the file you uploaded. We do not keep the file
            itself, so look up a line there to see who it was.
          </p>

          <ul className="mt-4 divide-y divide-line">
            {batch.rows.map((row) => (
              <li key={row.row_number} className="flex flex-wrap items-center justify-between gap-2 py-2.5">
                <span className="text-[14px]">
                  <span className="font-medium">Line {row.row_number}</span>
                  {row.error_detail && (
                    <span className="text-ink-muted"> &mdash; {row.error_detail}</span>
                  )}
                </span>

                {row.status === "created" && row.transfer_id ? (
                  <Link
                    href={`/dashboard/transfers/${row.transfer_id}`}
                    className="text-[13px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
                  >
                    {(row.transfer_status ?? "created").replace(/_/g, " ")}
                  </Link>
                ) : (
                  <span className="text-[13px] text-danger">Refused</span>
                )}
              </li>
            ))}
          </ul>
        </Card>

        <Link
          href="/dashboard"
          className="inline-block text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
        >
          &larr; Back to transfers
        </Link>
      </div>
    </Page>
  );
}
