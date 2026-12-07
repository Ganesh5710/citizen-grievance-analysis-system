import type { NextConfig } from "next";

const backendOrigin = process.env.BACKEND_URL || "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  async rewrites() {
    if (process.env.NODE_ENV === "development" || process.env.BACKEND_URL) {
      return [
        {
          source: "/api/:path*",
          destination: `${backendOrigin}/api/:path*`,
        },
      ];
    }
    return [];
  },
};

export default nextConfig;
