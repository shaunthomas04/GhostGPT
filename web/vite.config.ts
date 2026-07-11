import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The app only ever calls same-origin paths (/api/*, /auth/*). In production
// Firebase Hosting rewrites map those to the Cloud Functions, so the real
// function URLs never appear in the client. In local dev there's no hosting
// layer, so we proxy those paths — either to the deployed Hosting site, or
// (flip USE_LOCAL_BACKEND) to the local FastAPI backend:
//   uvicorn backend.main:app --reload   # from the repo root
// Dev-only — vite.config is never shipped to the browser.
const USE_LOCAL_BACKEND = false;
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
