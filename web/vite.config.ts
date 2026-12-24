import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Dev: `jobagent serve --db jobs.db` on :8000, then `npm run dev` here. The dev server proxies /api, so the
// browser stays same-origin, exactly like the built files served by `jobagent serve` in production.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 3000,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
  build: { outDir: "dist", sourcemap: false },
});
