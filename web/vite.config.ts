import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The app only ever calls same-origin paths (/api/*, /auth/*), so whatever
// serves those paths is its backend. In dev we proxy them to the local FastAPI
// backend (the production path):
//   uvicorn backend.main:app --reload   # from the repo root
// Flip USE_LOCAL_BACKEND off to proxy to a deployed site instead (e.g. the
// legacy Firebase hosting). Dev-only — vite.config is never shipped.
const USE_LOCAL_BACKEND = true;
const HOSTING_ORIGIN = "https://ghostgpt-agent.web.app";
const TARGET = USE_LOCAL_BACKEND ? "http://127.0.0.1:8000" : HOSTING_ORIGIN;

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": { target: TARGET, changeOrigin: true, secure: !USE_LOCAL_BACKEND },
      "/auth": { target: TARGET, changeOrigin: true, secure: !USE_LOCAL_BACKEND },
    },
  },
});
