/**
 * Shared interface primitives.
 *
 * Kept small and unstyled-by-default on purpose. Every element here is one an
 * employee has to read or operate under some pressure, so the priorities are
 * legibility, obvious affordances, and correct semantics - not visual variety.
 */

import type { ReactNode } from "react";

// -----------------------------------------------------------------------------
// Layout
// -----------------------------------------------------------------------------

export function Page({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-screen bg-canvas">
      <Masthead />
      <main id="main" className="mx-auto w-full max-w-readable px-4 py-8 sm:py-12">
        {children}
      </main>
      <SiteFooter />
    </div>
  );
}

function Masthead() {
  return (
    <header className="border-b border-line bg-surface">
      <div className="mx-auto flex w-full max-w-readable items-center gap-2 px-4 py-4">
        <span
          aria-hidden="true"
          className="grid h-7 w-7 place-items-center rounded bg-accent text-[13px] font-bold text-white"
        >
          D
        </span>
        <span className="text-[15px] font-semibold tracking-tight">DocFlow</span>
      </div>
    </header>
  );
}

function SiteFooter() {
  return (
    <footer className="mx-auto w-full max-w-readable px-4 pb-12 pt-4">
      <p className="text-[13px] leading-relaxed text-ink-faint">
        DocFlow transfers employment documents between employers only with the
        employee&rsquo;s consent. We do not store the documents themselves &mdash;
        only a record of this consent, the transfer details, and an audit log.
      </p>
    </footer>
  );
}

export function Card({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <section
      className={`rounded-lg border border-line bg-surface p-5 sm:p-7 ${className}`}
    >
      {children}
    </section>
  );
}

// -----------------------------------------------------------------------------
// Typography
// -----------------------------------------------------------------------------

export function PageTitle({ children }: { children: ReactNode }) {
  return (
    <h1 className="text-[22px] font-semibold leading-snug tracking-tight sm:text-[26px]">
      {children}
    </h1>
  );
}

export function SectionTitle({
  children,
  id,
}: {
  children: ReactNode;
  id?: string;
}) {
  return (
    <h2 id={id} className="text-[15px] font-semibold tracking-tight">
      {children}
    </h2>
  );
}

export function Prose({ children }: { children: ReactNode }) {
  return <p className="text-[15px] leading-relaxed text-ink-muted">{children}</p>;
}

// -----------------------------------------------------------------------------
// Controls
// -----------------------------------------------------------------------------

type ButtonProps = {
  children: ReactNode;
  onClick?: () => void;
  type?: "button" | "submit";
  variant?: "primary" | "secondary" | "danger" | "quiet";
  disabled?: boolean;
  busy?: boolean;
  full?: boolean;
};

export function Button({
  children,
  onClick,
  type = "button",
  variant = "primary",
  disabled = false,
  busy = false,
  full = false,
}: ButtonProps) {
  const base =
    "inline-flex items-center justify-center gap-2 rounded-md px-4 py-2.5 " +
    "text-[15px] font-medium transition-colors disabled:cursor-not-allowed " +
    "disabled:opacity-55 min-h-[44px]";

  const variants: Record<NonNullable<ButtonProps["variant"]>, string> = {
    primary: "bg-accent text-white hover:bg-accent-hover",
    secondary: "border border-line bg-surface text-ink hover:bg-canvas",
    danger: "border border-danger/35 bg-surface text-danger hover:bg-danger-soft",
    quiet: "text-accent underline underline-offset-4 hover:text-accent-hover",
  };

  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={`${base} ${variants[variant]} ${full ? "w-full" : ""}`}
    >
      {busy && <Spinner />}
      {children}
    </button>
  );
}

function Spinner() {
  return (
    <span
      aria-hidden="true"
      className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-r-transparent"
    />
  );
}

// -----------------------------------------------------------------------------
// Feedback
// -----------------------------------------------------------------------------

export type NoticeTone = "info" | "error" | "success" | "warning";

export function Notice({
  tone = "info",
  title,
  children,
  live = false,
}: {
  tone?: NoticeTone;
  title?: string;
  children: ReactNode;
  /** Announce to assistive technology when the message appears after an action. */
  live?: boolean;
}) {
  const tones: Record<NoticeTone, string> = {
    info: "border-accent/25 bg-accent-soft text-ink",
    error: "border-danger/30 bg-danger-soft text-ink",
    success: "border-success/30 bg-success-soft text-ink",
    warning: "border-warning/30 bg-warning-soft text-ink",
  };

  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      aria-live={live ? (tone === "error" ? "assertive" : "polite") : undefined}
      className={`rounded-md border px-4 py-3 text-[14px] leading-relaxed ${tones[tone]}`}
    >
      {title && <p className="mb-0.5 font-semibold">{title}</p>}
      <div className="text-ink-muted">{children}</div>
    </div>
  );
}

/** A labelled pair, used for the "from / to" summary. */
export function DetailRow({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5 py-2.5 sm:flex-row sm:gap-4">
      <dt className="w-40 shrink-0 text-[13px] font-medium uppercase tracking-wide text-ink-faint">
        {label}
      </dt>
      <dd className="text-[15px] font-medium">{value}</dd>
    </div>
  );
}

export function Skeleton() {
  return (
    <Card>
      <div className="space-y-3" role="status" aria-label="Loading your request">
        <div className="h-5 w-2/3 animate-pulse rounded bg-line" />
        <div className="h-4 w-full animate-pulse rounded bg-line" />
        <div className="h-4 w-5/6 animate-pulse rounded bg-line" />
        <div className="h-28 w-full animate-pulse rounded bg-line" />
        <span className="sr-only">Loading your request&hellip;</span>
      </div>
    </Card>
  );
}
