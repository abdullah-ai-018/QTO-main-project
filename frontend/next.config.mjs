/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  // The dev badge sits bottom-left by default, on top of the Log out button in the side rail.
  devIndicators: { position: "bottom-right" },
  webpack: (config) => {
    // Konva has an optional Node "canvas" dependency that the browser build never uses.
    config.externals = [...(config.externals || []), { canvas: "commonjs canvas" }];
    return config;
  },
};

export default nextConfig;
