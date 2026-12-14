/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  output: process.env.BUILD_STANDALONE === "1" ? "standalone" : undefined,
  poweredByHeader: false,
  devIndicators: { position: "bottom-right" },
  // There is no login: the old login addresses lead into the app.
  async redirects() {
    return ["/login", "/register", "/forgot-password", "/reset-password"].map((source) => ({ source, destination: "/projects", permanent: false }));
  },
  webpack: (config) => {
    // Konva has an optional Node "canvas" dependency that the browser build never uses.
    config.externals = [...(config.externals || []), { canvas: "commonjs canvas" }];
    return config;
  },
};

export default nextConfig;
