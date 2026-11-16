import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The API serves the built dashboard from the same origin; in development Vite proxies the API.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": "http://localhost:8000", "/healthz": "http://localhost:8000" },
  },
  build: { outDir: "dist", sourcemap: false },
});
