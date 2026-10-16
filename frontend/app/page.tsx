import Link from "next/link";

import { Card, Page, PageTitle, Prose, SectionTitle } from "@/components/ui";

/**
 * Public landing page, for two audiences arriving for different reasons.
 *
 * A COMPANY looking for a way in. Until now there was none: the page spoke
 * only to employees, so somebody who wanted to sign in or register had to
 * know the URL. That is what the first section is for.
 *
 * AN EMPLOYEE who has received a consent email and wants to check the service
 * is real before clicking a link about their own documents. Their content is
 * unchanged and still here, under a heading that says who it is for - they
 * scroll past one block to reach it.
 *
 * NOTHING ON THIS PAGE IS INVENTED
 * --------------------------------
 * No customer counts, no testimonials, no "trusted by", no security badges,
 * no claims about speed or volume. The single claim being made is the consent
 * gate, which is true and enforced in code rather than in copy.
 *
 * It also says that registration is reviewed by a person, because somebody
 * deciding whether to register deserves to know that "Register" does not mean
 * immediate access - finding that out after signing up is a worse experience
 * than reading it here.
 */
export default function HomePage() {
  return (
    <Page>
      <div className="space-y-6">
        <div className="space-y-3">
          <PageTitle>
            Employment documents, moved with the employee&rsquo;s consent
          </PageTitle>
          <Prose>
            DocFlow lets a former employer send an employee&rsquo;s documents
            &mdash; experience and relieving letters, salary slips, Form 16
            &mdash; directly to their new employer. Nothing moves until the
            employee has seen exactly what was requested and agreed to it.
          </Prose>
        </div>

        <Card>
          <SectionTitle>For employers</SectionTitle>
          <p className="mt-2 text-[15px] leading-relaxed text-ink-muted">
            Request documents from a previous employer, or respond to a request
            about someone who used to work for you.
          </p>

          {/*
            Sign in leads, because on a pilot the people arriving here are
            mostly coming back. Register is the less frequent action, not the
            less important one.
          */}
          <div className="mt-4 flex flex-wrap gap-2">
            <Link
              href="/login"
              className="inline-flex min-h-[44px] items-center justify-center rounded-md bg-accent px-4 py-2.5 text-[15px] font-medium text-white transition-colors hover:bg-accent-hover"
            >
              Sign in
            </Link>
            <Link
              href="/register"
              className="inline-flex min-h-[44px] items-center justify-center rounded-md border border-line px-4 py-2.5 text-[15px] font-medium transition-colors hover:bg-canvas"
            >
              Register your company
            </Link>
          </div>

          <p className="mt-4 text-[14px] leading-relaxed text-ink-faint">
            Registrations are reviewed by a person before an account can send
            or receive anything, so signing up is not immediate.
          </p>
        </Card>

        <div className="space-y-5 border-t border-line pt-6">
          <div className="space-y-2">
            <SectionTitle>If you are an employee</SectionTitle>
            <Prose>
              You do not need an account. Everything happens through the link
              in the email we send you.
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
                <span aria-hidden="true" className="text-success">
                  &#10003;
                </span>
                <span>A record of the consent you gave, and when.</span>
              </li>
              <li className="flex gap-2">
                <span aria-hidden="true" className="text-success">
                  &#10003;
                </span>
                <span>Which documents were transferred, and between whom.</span>
              </li>
              <li className="flex gap-2">
                <span aria-hidden="true" className="text-danger">
                  &#10007;
                </span>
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
      </div>
    </Page>
  );
}
