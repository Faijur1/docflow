/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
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
