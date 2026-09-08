import { ConsentFlow } from "@/components/ConsentFlow";
import { Page, PageTitle, Prose } from "@/components/ui";

/**
 * The page the emailed link opens.
 *
 * The token stays in the URL and is handed to a client component. It is never
 * sent to this server: the browser talks to the API directly, so that the
 * employee's own IP address is what gets recorded as consent evidence.
 */

// Never prerender or cache: every visit is a live, single-use interaction.
export const dynamic = "force-dynamic";

// A token is exactly what secrets.token_urlsafe(32) produces.
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{43}$/;

export default async function ConsentPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = await params;

  // Reject a malformed token here rather than sending it to the API, so an
  // obviously wrong link produces a clear answer without a network round trip.
  if (!TOKEN_PATTERN.test(token)) {
    return (
      <Page>
        <div className="space-y-4">
          <PageTitle>This link isn&rsquo;t valid</PageTitle>
          <Prose>
            The address appears to be incomplete. Links are often broken when an
            email client wraps them across lines &mdash; try copying the whole
            link from your email and pasting it into the address bar.
          </Prose>
          <Prose>Nothing has been shared.</Prose>
        </div>
      </Page>
    );
  }

  return (
    <Page>
      <ConsentFlow token={token} />
    </Page>
  );
}
