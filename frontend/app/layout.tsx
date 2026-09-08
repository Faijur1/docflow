import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  title: "DocFlow - Employment document consent",
  description:
    "Review and decide on a request to transfer your employment documents between employers.",
  // A consent page must never be indexed: the URL contains a one-time token.
  robots: { index: false, follow: false, nocache: true },
  referrer: "no-referrer",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>
        <a
          href="#main"
          className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-4 focus:z-50 focus:rounded focus:bg-accent focus:px-4 focus:py-2 focus:text-white"
        >
          Skip to main content
        </a>
        {children}
      </body>
    </html>
  );
}
