"use client";

/**
 * Create a transfer request.
 *
 * DIRECTION IS NOT A CHOICE HERE, AND THAT IS DELIBERATE
 * -----------------------------------------------------
 * The API always makes the authenticated company the *receiving* party. There
 * is no field for it and no toggle for it, because a company cannot decide to
 * push an employee's documents at someone - the request has to come from the
 * side that wants them, and then the employee has to agree. Offering a
 * direction control would suggest otherwise and then be refused by the API,
 * which teaches the wrong model of the product.
 *
 * WHAT THIS FORM ASKS FOR, AND WHAT IT REFUSES TO ASK FOR
 * -------------------------------------------------------
 * Name, work email, optionally a phone number, payroll code and employment
 * dates. That is the whole of it. There is no field here for Aadhaar, PAN,
 * date of birth, address or salary, the schema has none either, and none
 * should be added: the platform cannot leak what it never collected.
 *
 * Nothing is created until Submit. The company search runs against the
 * verified-company directory, which returns names and domains only.
 */

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useState } from "react";

import {
  Button,
  Card,
  Notice,
  Page,
  PageTitle,
  Prose,
  SectionTitle,
  Skeleton,
} from "@/components/ui";
import { DOCUMENT_TYPES } from "@/components/transfers";
import {
  PortalError,
  createTransfer,
  currentSession,
  lookupCompanies,
  type DirectoryCompany,
  type DocumentType,
  type Session,
} from "@/lib/portal";

/**
 * Guards the form behind the same check every other protected page makes.
 *
 * This page previously rendered to anyone who reached the URL. The backend
 * always refused the submission, so nothing leaked outward - but the person
 * only found out after typing in a third party's name, email and employment
 * dates. Collecting someone else's personal data into a form that cannot
 * succeed is the part worth preventing, not the failed request.
 *
 * An unverified company is told why rather than being allowed to fill it in:
 * the API would refuse the transfer, and discovering that at the end is the
 * same trap one step later.
 */
export default function NewTransferPage() {
  const router = useRouter();
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const who = await currentSession();
        if (!cancelled) setSession(who);
      } catch (caught) {
        if (cancelled) return;
        if (caught instanceof PortalError && caught.isUnauthenticated) {
          router.replace("/login");
          return;
        }
        setError(
          caught instanceof PortalError
            ? caught.message
            : "Could not load your account.",
        );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [router]);

  if (error) {
    return (
      <Page>
        <div className="space-y-4">
          <Notice tone="error">{error}</Notice>
          <BackLink />
        </div>
      </Page>
    );
  }

  if (!session) {
    return (
      <Page>
        <Skeleton />
      </Page>
    );
  }

  if (session.company_status !== "verified") {
    return (
      <Page>
        <div className="space-y-4">
          <PageTitle>New transfer request</PageTitle>
          <Notice tone="warning" title="Your company is not verified yet">
            Transfer requests can only be raised once your registration is
            approved. We check your registration identifiers against public
            records and email you the outcome.
          </Notice>
          <BackLink />
        </div>
      </Page>
    );
  }

  return <NewTransferForm />;
}

function BackLink() {
  return (
    <Link
      href="/dashboard"
      className="inline-flex text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
    >
      &larr; Back to transfers
    </Link>
  );
}

function NewTransferForm() {
  const router = useRouter();

  const [company, setCompany] = useState<DirectoryCompany | null>(null);
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [employeeCode, setEmployeeCode] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [documents, setDocuments] = useState<DocumentType[]>([]);
  const [endpoint, setEndpoint] = useState("");
  // Collecting is the default because it is the case that needs no
  // integration, and the companies this form exists for are the ones
  // without one.
  const [delivery, setDelivery] = useState<"collect" | "endpoint">("collect");

  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const nameId = useId();
  const emailId = useId();
  const phoneId = useId();
  const codeId = useId();
  const startId = useId();
  const endId = useId();
  const endpointId = useId();

  const toggleDocument = (value: DocumentType) => {
    setDocuments((current) =>
      current.includes(value)
        ? current.filter((entry) => entry !== value)
        : [...current, value],
    );
  };

  // Mirrors the API's own requirements so the form does not let someone
  // discover them by being rejected. The API still enforces all of it.
  const complete =
    company !== null &&
    fullName.trim().length > 0 &&
    email.trim().length > 0 &&
    documents.length > 0 &&
    (delivery === "collect" || endpoint.trim().startsWith("https://"));

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!company || busy) return;

    setBusy(true);
    setError(null);
    try {
      const transfer = await createTransfer({
        from_company_id: company.id,
        employee: {
          full_name: fullName.trim(),
          email: email.trim(),
          ...(phone.trim() ? { phone: phone.trim() } : {}),
          ...(employeeCode.trim() ? { employee_code: employeeCode.trim() } : {}),
          ...(startDate ? { employment_start: startDate } : {}),
          ...(endDate ? { employment_end: endDate } : {}),
        },
        requested_documents: documents,
        ...(delivery === "endpoint"
          ? { delivery_endpoint: endpoint.trim() }
          : {}),
      });
      router.push(`/dashboard/transfers/${transfer.id}`);
    } catch (caught) {
      setError(
        caught instanceof PortalError
          ? caught.message
          : "The request could not be created.",
      );
      setBusy(false);
    }
    // Deliberately no setBusy(false) on success: the button stays disabled
    // while the route changes, so an impatient second click cannot create a
    // second transfer.
  };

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
          <PageTitle>New transfer request</PageTitle>
          <Prose>
            Ask an employee&rsquo;s former employer for their documents. Nothing
            is sent until the employee reviews the request and consents.
          </Prose>
        </div>

        <form onSubmit={submit} noValidate className="space-y-5">
          <CompanyPicker selected={company} onSelect={setCompany} />

          <Card>
            <SectionTitle>Employee</SectionTitle>
            <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
              We email this person to ask for their consent, so the address must
              be one they can reach &mdash; a personal address is usually safer
              than a former work address.
            </p>

            <div className="mt-4 space-y-4">
              <Field
                id={nameId}
                label="Full name"
                value={fullName}
                onChange={setFullName}
                autoComplete="off"
                required
              />
              <Field
                id={emailId}
                label="Email"
                type="email"
                value={email}
                onChange={setEmail}
                autoComplete="off"
                required
              />
              <Field
                id={phoneId}
                label="Phone (optional)"
                value={phone}
                onChange={setPhone}
                hint="Include the country code, e.g. +919876543210."
                autoComplete="off"
              />
              <Field
                id={codeId}
                label="Payroll code at the former employer (optional)"
                value={employeeCode}
                onChange={setEmployeeCode}
                hint="Helps them find the right record faster, if you know it."
                autoComplete="off"
              />

              <div className="grid gap-4 sm:grid-cols-2">
                <Field
                  id={startId}
                  label="Employment started (optional)"
                  type="date"
                  value={startDate}
                  onChange={setStartDate}
                />
                <Field
                  id={endId}
                  label="Employment ended (optional)"
                  type="date"
                  value={endDate}
                  onChange={setEndDate}
                />
              </div>
            </div>
          </Card>

          <Card>
            <SectionTitle>Documents</SectionTitle>
            <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
              Ask only for what you need. The employee sees this exact list and
              may approve a narrower one &mdash; in which case only what they
              approved will be sent.
            </p>

            <fieldset className="mt-4">
              <legend className="sr-only">Documents to request</legend>
              <div className="space-y-1">
                {DOCUMENT_TYPES.map((entry) => (
                  <label
                    key={entry.value}
                    className="flex cursor-pointer items-start gap-3 rounded-md p-2.5 hover:bg-canvas"
                  >
                    <input
                      type="checkbox"
                      checked={documents.includes(entry.value)}
                      onChange={() => toggleDocument(entry.value)}
                      className="mt-1 h-4 w-4 shrink-0 accent-accent"
                    />
                    <span>
                      <span className="block text-[15px] font-medium">
                        {entry.label}
                      </span>
                      <span className="block text-[14px] text-ink-muted">
                        {entry.hint}
                      </span>
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          </Card>

          <Card>
            <SectionTitle>How will you receive these documents?</SectionTitle>
            <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
              Most companies collect them here. Choose the second option only if
              you already run a system that accepts document delivery.
            </p>

            <fieldset className="mt-4">
              <legend className="sr-only">Delivery method</legend>
              <div className="space-y-1">
                <label className="flex cursor-pointer items-start gap-3 rounded-md p-2.5 hover:bg-canvas">
                  <input
                    type="radio"
                    name="delivery"
                    checked={delivery === "collect"}
                    onChange={() => setDelivery("collect")}
                    className="mt-1 h-4 w-4 shrink-0 accent-accent"
                  />
                  <span>
                    <span className="block text-[15px] font-medium">
                      Collect them from DocFlow
                    </span>
                    <span className="block text-[14px] text-ink-muted">
                      The former employer sends the approved documents to
                      DocFlow, and you download them here. They are encrypted
                      while we hold them and deleted once you have them.
                    </span>
                  </span>
                </label>

                <label className="flex cursor-pointer items-start gap-3 rounded-md p-2.5 hover:bg-canvas">
                  <input
                    type="radio"
                    name="delivery"
                    checked={delivery === "endpoint"}
                    onChange={() => setDelivery("endpoint")}
                    className="mt-1 h-4 w-4 shrink-0 accent-accent"
                  />
                  <span>
                    <span className="block text-[15px] font-medium">
                      Deliver to our own system
                    </span>
                    <span className="block text-[14px] text-ink-muted">
                      The former employer sends them straight to an endpoint you
                      operate. Nothing passes through DocFlow.
                    </span>
                  </span>
                </label>
              </div>
            </fieldset>

            {delivery === "endpoint" && (
              <div className="mt-4 border-t border-line pt-4">
                <Field
                  id={endpointId}
                  label="Delivery endpoint"
                  value={endpoint}
                  onChange={setEndpoint}
                  placeholder="https://hr.yourcompany.com/docflow/intake"
                  hint="An HTTPS address you operate that accepts document uploads. It must be reachable from the public internet; internal addresses are rejected."
                  autoComplete="off"
                  required
                />
              </div>
            )}
          </Card>

          {error && (
            <Notice tone="error" live>
              {error}
            </Notice>
          )}

          <div className="flex flex-wrap items-center gap-4">
            <Button type="submit" busy={busy} disabled={!complete}>
              Create request
            </Button>
            <Link
              href="/dashboard"
              className="text-[14px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
            >
              Cancel
            </Link>
          </div>

          {!complete && (
            <p className="text-[13px] text-ink-faint">
              Choose the former employer, enter the employee&rsquo;s name and
              email, and select at least one document.
              {delivery === "endpoint" &&
                " Your delivery endpoint must begin with https://."}
            </p>
          )}
        </form>
      </div>
    </Page>
  );
}

// -----------------------------------------------------------------------------
// Company search
// -----------------------------------------------------------------------------

/**
 * Search is explicit rather than type-ahead.
 *
 * Every keystroke against a company directory is a query someone could use to
 * enumerate it. A deliberate search, with a minimum length the API also
 * enforces, is both cheaper and quieter.
 */
function CompanyPicker({
  selected,
  onSelect,
}: {
  selected: DirectoryCompany | null;
  onSelect: (company: DirectoryCompany | null) => void;
}) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<DirectoryCompany[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const queryId = useId();

  const search = async () => {
    const term = query.trim();
    if (term.length < 3) return;

    setBusy(true);
    setError(null);
    setResults(null);
    try {
      // A term with a dot is almost certainly a domain; the API indexes those
      // separately and a domain match is the more exact of the two.
      const found = await lookupCompanies(
        term.includes(".") ? { domain: term } : { name: term },
      );
      setResults(found);
    } catch (caught) {
      setError(
        caught instanceof PortalError ? caught.message : "The search failed.",
      );
    } finally {
      setBusy(false);
    }
  };

  if (selected) {
    return (
      <Card>
        <SectionTitle>Former employer</SectionTitle>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-md border border-accent/30 bg-accent-soft p-4">
          <div>
            <p className="text-[15px] font-semibold">{selected.legal_name}</p>
            {selected.verified_domain && (
              <p className="text-[14px] text-ink-muted">
                {selected.verified_domain}
              </p>
            )}
          </div>
          <Button
            variant="secondary"
            onClick={() => {
              onSelect(null);
              setResults(null);
            }}
          >
            Change
          </Button>
        </div>
      </Card>
    );
  }

  return (
    <Card>
      <SectionTitle>Former employer</SectionTitle>
      <p className="mt-1 text-[14px] leading-relaxed text-ink-muted">
        Search by company name or email domain. Only companies verified on
        DocFlow can receive a request.
      </p>

      <div className="mt-4 flex flex-wrap items-end gap-3">
        <div className="min-w-[240px] flex-1">
          <label htmlFor={queryId} className="block text-[15px] font-medium">
            Name or domain
          </label>
          <input
            id={queryId}
            type="text"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                // This input lives inside the larger form; Enter here means
                // "search", not "create the transfer".
                event.preventDefault();
                void search();
              }
            }}
            spellCheck={false}
            placeholder="Acme Pvt Ltd or acme.com"
            className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
          />
        </div>
        <Button
          variant="secondary"
          onClick={() => void search()}
          busy={busy}
          disabled={query.trim().length < 3}
        >
          Search
        </Button>
      </div>

      {query.trim().length > 0 && query.trim().length < 3 && (
        <p className="mt-2 text-[13px] text-ink-faint">
          Type at least 3 characters.
        </p>
      )}

      {error && (
        <div className="mt-4">
          <Notice tone="error" live>
            {error}
          </Notice>
        </div>
      )}

      {results?.length === 0 && (
        <div className="mt-4">
          <Notice tone="warning" live>
            No verified company matches that. They may not be registered on
            DocFlow yet &mdash; a request can only be sent to a company that is.
          </Notice>
        </div>
      )}

      {results && results.length > 0 && (
        <ul className="mt-4 divide-y divide-line rounded-md border border-line">
          {results.map((entry) => (
            <li key={entry.id}>
              <button
                type="button"
                onClick={() => onSelect(entry)}
                className="flex w-full flex-col items-start gap-0.5 p-4 text-left transition-colors hover:bg-canvas"
              >
                <span className="text-[15px] font-medium">
                  {entry.legal_name}
                </span>
                {entry.verified_domain && (
                  <span className="text-[14px] text-ink-muted">
                    {entry.verified_domain}
                  </span>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

// -----------------------------------------------------------------------------

function Field({
  id,
  label,
  value,
  onChange,
  type = "text",
  hint,
  placeholder,
  required = false,
  autoComplete,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: string;
  hint?: string;
  placeholder?: string;
  required?: boolean;
  autoComplete?: string;
}) {
  return (
    <div>
      <label htmlFor={id} className="block text-[15px] font-medium">
        {label}
      </label>
      {hint && (
        <p id={`${id}-hint`} className="mt-1 text-[13px] text-ink-muted">
          {hint}
        </p>
      )}
      <input
        id={id}
        type={type}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        required={required}
        autoComplete={autoComplete}
        spellCheck={false}
        aria-describedby={hint ? `${id}-hint` : undefined}
        className="mt-2 w-full rounded-md border border-line bg-surface px-3.5 py-2.5 text-[15px]"
      />
    </div>
  );
}
