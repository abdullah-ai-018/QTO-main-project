/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  output: process.env.BUILD_STANDALONE === "1" ? "standalone" : undefined,
  poweredByHeader: false,
  devIndicators: { position: "bottom-right" },
  // This testing gate has no signup or password-recovery flow.
  async redirects() {
    return ["/register", "/forgot-password", "/reset-password"].map((source) => ({ source, destination: "/login", permanent: false }));
  },
  async headers() {
    return ["/login", "/api/test-access"].map((source) => ({ source, headers: [
      { key: "Cache-Control", value: "private, no-store" },
      { key: "X-Robots-Tag", value: "noindex, nofollow" },
      { key: "Referrer-Policy", value: "same-origin" },
    ] }));
  },
  webpack: (config) => {
    // Konva has an optional Node "canvas" dependency that the browser build never uses.
    config.externals = [...(config.externals || []), { canvas: "commonjs canvas" }];
    return config;
  },
};

export default nextConfig;
