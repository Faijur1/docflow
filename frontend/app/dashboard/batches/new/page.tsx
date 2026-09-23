"use client";

/**
 * Upload a manifest of people hired and where they came from.
 *
 * WHAT THIS SCREEN DOES NOT DO
 * ----------------------------
 * It does not email anyone. Creating transfers and asking employees for
 * consent are separate steps on purpose: a manifest uploaded by mistake is a
 * cleanup, and a manifest that emailed fifty employees is not retractable. The
 * consent step lives on the batch page, behind a confirmation, after the
 * operator has had a chance to look at what they actually created.
 *
 * THE FILE IS NOT KEPT
 * --------------------
 * The platform stores a hash of it and nothing else - not the rows, not the
 * names, not the addresses. That is why failures are reported by line number:
 * the operator has the file and can resolve a line against it, and we cannot.
 * It is also why re-uploading the same file is how an interrupted batch is
 * finished rather than something the server does by itself.
 */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { Button, Card, Notice, Page, PageTitle, Prose, SectionTitle } from "@/components/ui";
import { PortalError, uploadManifest, type BatchRow } from "@/lib/portal";

const COLUMNS = [
  ["employee_full_name", "Required"],
  ["employee_email", "Required. Where their consent request will be sent"],
  ["from_company_id", "Required. The former employer's DocFlow company id"],
  ["requested_documents", "Required. Separate several with | (a pipe)"],
  ["employee_code", "Optional. Their payroll id at the former employer"],
  ["employment_start", "Optional. YYYY-MM-DD"],
  ["employment_end", "Optional. YYYY-MM-DD"],
] as const;

const EXAMPLE = `employee_full_name,employee_email,from_company_id,requested_documents
Asha Menon,asha@example.com,4f1c...,salary_slip|form_16
Ravi Kumar,ravi@example.com,9b2d...,experience_letter`;

export default function NewBatchPage() {
  const router = useRouter();
  const input = useRef<HTMLInputElement>(null);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rejected, setRejected] = useState<BatchRow[] | null>(null);

  async function onPick(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    // Let the same file be chosen again after a failure; otherwise the input
    // keeps its value and re-picking fires no event.
    event.target.value = "";
    if (!file) return;

    setError(null);
    setRejected(null);
    setBusy(true);
    try {
      const batch = await uploadManifest(file);
      if (batch.rejected.length > 0 && batch.accepted === 0) {
        // Nothing was accepted, so there is no batch worth opening. Show the
        // reasons here rather than navigating to an empty result.
        setRejected(batch.rejected);
        return;
      }
      router.push(`/dashboard/batches/${batch.id}`);
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "That manifest could not be uploaded.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <Page>
      <div className="space-y-5">
        <div>
          <PageTitle>Upload a manifest</PageTitle>
          <p className="mt-1 text-[15px] text-ink-muted">
            Create one transfer request per person, instead of one at a time.
          </p>
        </div>

        <Card>
          <SectionTitle>The file</SectionTitle>
          <Prose>
            <p>
              A UTF-8 CSV with a header row, up to 50 people. Exported straight
              from a spreadsheet is fine.
            </p>
          </Prose>

          <dl className="mt-4 divide-y divide-line text-[14px]">
            {COLUMNS.map(([name, note]) => (
              <div key={name} className="flex flex-wrap gap-x-3 py-2">
                <dt className="font-mono text-[13px] font-medium">{name}</dt>
                <dd className="text-ink-muted">{note}</dd>
              </div>
            ))}
          </dl>

          <pre className="mt-4 overflow-x-auto rounded-md border border-line bg-canvas p-3 text-[12px] leading-relaxed">
            {EXAMPLE}
          </pre>

          <div className="mt-4">
            <Notice tone="info">
              You need each former employer&rsquo;s company id. Find it by
              searching for them on the{" "}
              <Link href="/dashboard/new" className="underline underline-offset-4">
                single transfer form
              </Link>
              , which looks companies up by name.
            </Notice>
          </div>
        </Card>

        <Card>
          <SectionTitle>What happens next</SectionTitle>
          <Prose>
            <p>
              Uploading creates the transfer requests. <strong>It does not
              contact anyone.</strong> You will see what each line produced, and
              can then ask those employees for consent in one step.
            </p>
            <p>
              We do not keep the file &mdash; only a fingerprint of it, so that
              uploading the same one twice cannot create duplicates. Any line
              that fails is reported by its line number for you to look up.
            </p>
          </Prose>

          <div className="mt-4">
            <input
              ref={input}
              type="file"
              accept=".csv,text/csv"
              className="sr-only"
              disabled={busy}
              onChange={onPick}
            />
            <Button disabled={busy} onClick={() => input.current?.click()}>
              {busy ? "Uploading..." : "Choose a CSV file"}
            </Button>
          </div>

          {error && (
            <div className="mt-3">
              <Notice tone="error">{error}</Notice>
            </div>
          )}

          {rejected && (
            <div className="mt-3 space-y-2">
              <Notice tone="error" title="No rows could be used">
                Every line in that file was refused. Nothing was created.
              </Notice>
              <ul className="divide-y divide-line rounded-md border border-line">
                {rejected.map((row) => (
                  <li key={row.row_number} className="px-3 py-2 text-[14px]">
                    <span className="font-medium">Line {row.row_number}</span>
                    <span className="text-ink-muted"> &mdash; {row.error_detail}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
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
