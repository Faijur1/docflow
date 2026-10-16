/**
 * WHY THE API IS PROXIED THROUGH THIS APP IN PRODUCTION
 * ----------------------------------------------------
 * The portal and the API are deployed to different sites (vercel.app and
 * onrender.com). A browser will not attach a SameSite=Strict session cookie
 * to a request aimed at a different site, so calling the API directly would
 * produce a sign-in that appears to work followed by anonymous requests -
 * and relaxing the cookie to SameSite=None is blocked by Safari and by
 * Firefox's Total Cookie Protection, so it fixes nothing for a good share of
 * users.
 *
 * Rewriting /api/* to the API keeps every request the browser makes on this
 * origin. The cookie stays first-party, SameSite=Strict keeps working, and
 * CORS stops being involved at all.
 *
 * BACKEND_ORIGIN is read at build time and is NOT prefixed NEXT_PUBLIC_,
 * because nothing in the browser needs to know it. Unset - as it is for a
 * developer running the API on localhost and talking to it directly - no
 * rewrite is added and NEXT_PUBLIC_API_URL continues to point straight at
 * it.
 */
const backendOrigin = process.env.BACKEND_ORIGIN?.replace(/\/+$/, "");

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  async rewrites() {
    if (!backendOrigin) return [];
    return [
      {
        source: "/api/:path*",
        destination: `${backendOrigin}/api/:path*`,
      },
    ];
  },
  // The consent token travels in the URL path, so no outbound request may ever
  // carry it in a Referer header.
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "geolocation=(), microphone=(), camera=(), interest-cohort=()" },
        ],
      },
    ];
  },
};
export default nextConfig;
