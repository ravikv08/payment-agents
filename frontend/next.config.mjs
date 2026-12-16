/** Static export: FastAPI serves frontend/out, so the UI and API share one origin (no CORS, one Databricks App). */
const nextConfig = {
  output: "export",
  trailingSlash: true,
  images: { unoptimized: true },
  // `next dev` proxies the API to the local FastAPI server; ignored by the static export.
  ...(process.env.NODE_ENV === "development"
    ? { async rewrites() { return [{ source: "/api/:path*", destination: "http://127.0.0.1:8000/api/:path*" }]; } }
    : {}),
};
export default nextConfig;
