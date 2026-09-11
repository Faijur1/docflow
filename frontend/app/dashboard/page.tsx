"use client";

/**
 * The signed-in shell.
 *
 * Its main job right now is the verification gate: a pending company must be
 * told clearly why it cannot do anything, rather than being shown controls that
 * refuse when used. The backend enforces the gate regardless - this is the
 * honest explanation of it, not the enforcement.
 */

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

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
import { PortalError, currentSession, logout, type Session } from "@/lib/portal";

export default function DashboardPage() {
  const router = useRouter();
  const [session, setSession] = useState<Session | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const data = await currentSession();
        if (!cancelled) setSession(data);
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

  const signOut = async () => {
    try {
      await logout();
    } finally {
      // Leave for the sign-in page regardless: a failed logout must not strand
      // someone on a page they believe is signed out.
      router.replace("/login");
    }
  };

  if (error) {
    return (
      <Page>
        <Notice tone="error">{error}</Notice>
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

  const verified = session.company_status === "verified";

  return (
    <Page>
      <div className="space-y-5">
        <div className="space-y-2">
          <PageTitle>{session.company_name}</PageTitle>
          <Prose>
            Signed in as {session.user?.email ?? "your account"}
            {session.user?.role ? ` (${session.user.role})` : ""}.
          </Prose>
        </div>

        {!verified && <PendingBanner status={session.company_status} />}

        <Card>
          <SectionTitle>Company</SectionTitle>
          <dl className="mt-1 divide-y divide-line">
            <DetailRow
              label="Status"
              value={<StatusPill status={session.company_status} />}
            />
            <DetailRow
              label="Reference"
              value={
                <code className="font-mono text-[13px]">{session.company_id}</code>
              }
            />
          </dl>
        </Card>

        {verified && (
          <Card>
            <SectionTitle>Transfers</SectionTitle>
            <p className="mt-2 text-[15px] leading-relaxed text-ink-muted">
              Transfer management is available through the API. A dashboard view
              for it is not built yet.
            </p>
          </Card>
        )}

        <div>
          <Button variant="secondary" onClick={signOut}>
            Sign out
          </Button>
        </div>
      </div>
    </Page>
  );
}

function PendingBanner({ status }: { status: string }) {
  if (status === "pending_verification") {
    return (
      <Notice tone="warning" title="Your company is awaiting verification">
        You can sign in, but no transfers can be created or received until your
        registration is approved. We check your registration identifiers against
        public records and email you the outcome. Nothing further is needed from
        you unless we ask.
      </Notice>
    );
  }
  if (status === "suspended") {
    return (
      <Notice tone="error" title="Your company is suspended">
        Transfers are paused. Contact support for the reason and what is needed
        to reinstate the account.
      </Notice>
    );
  }
  return (
    <Notice tone="error" title="This account cannot be used">
      This registration was not approved. Contact support if you believe that is
      wrong.
    </Notice>
  );
}

function StatusPill({ status }: { status: string }) {
  const tones: Record<string, string> = {
    verified: "bg-success-soft text-success border-success/30",
    pending_verification: "bg-warning-soft text-warning border-warning/30",
    suspended: "bg-danger-soft text-danger border-danger/30",
    deactivated: "bg-danger-soft text-danger border-danger/30",
  };
  const tone = tones[status] ?? "bg-canvas text-ink-muted border-line";
  return (
    <span
      className={`inline-block rounded-full border px-2.5 py-0.5 text-[13px] font-semibold ${tone}`}
    >
      {status.replace(/_/g, " ")}
    </span>
  );
}
