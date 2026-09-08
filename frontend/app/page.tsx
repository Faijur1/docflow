import { Card, Page, PageTitle, Prose, SectionTitle } from "@/components/ui";

/**
 * Public landing page. Someone who receives a consent email may well visit the
 * bare domain first to check the service is real, so this exists to answer
 * "what is this and should I trust it?" rather than to sell anything.
 */
export default function HomePage() {
  return (
    <Page>
      <div className="space-y-6">
        <div className="space-y-2">
          <PageTitle>Employment document transfers, with your consent</PageTitle>
          <Prose>
            DocFlow lets a former employer send your employment documents
            directly to a new employer &mdash; but only after you have seen
            exactly what is being requested and agreed to it.
          </Prose>
        </div>

        <Card>
          <SectionTitle>If you received an email from us</SectionTitle>
          <p className="mt-2 text-[15px] leading-relaxed text-ink-muted">
            Open the link in that email to review the request. The link is
            personal to you and expires; we cannot look it up from this page.
          </p>
        </Card>

        <Card>
          <SectionTitle>What we do and do not hold</SectionTitle>
          <ul className="mt-2.5 space-y-2 text-[15px] leading-relaxed text-ink-muted">
            <li className="flex gap-2">
              <span aria-hidden="true" className="text-success">&#10003;</span>
              <span>A record of the consent you gave, and when.</span>
            </li>
            <li className="flex gap-2">
              <span aria-hidden="true" className="text-success">&#10003;</span>
              <span>Which documents were transferred, and between whom.</span>
            </li>
            <li className="flex gap-2">
              <span aria-hidden="true" className="text-danger">&#10007;</span>
              <span>
                The documents themselves. They move directly between the two
                employers and never pass through us.
              </span>
            </li>
          </ul>
        </Card>

        <Card>
          <SectionTitle>Changed your mind?</SectionTitle>
          <p className="mt-2 text-[15px] leading-relaxed text-ink-muted">
            You can withdraw consent at any time, without giving a reason.
          </p>
          <a
            href="/consent/withdraw"
            className="mt-3 inline-block text-[15px] font-medium text-accent underline underline-offset-4 hover:text-accent-hover"
          >
            Withdraw consent
          </a>
        </Card>
      </div>
    </Page>
  );
}
