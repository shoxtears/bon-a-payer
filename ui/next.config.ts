import type { NextConfig } from "next";

const config: NextConfig = {
  output: "standalone",
  outputFileTracingRoot: import.meta.dirname,
  turbopack: { root: import.meta.dirname },
  poweredByHeader: false,
  devIndicators: false,
  images: { unoptimized: true },
  // A build beside a long measurement must not take every processor.
  experimental: { cpus: 2 },
};

export default config;
