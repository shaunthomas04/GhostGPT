import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The app only ever calls same-origin paths (/api/*, /auth/*). In production
// Firebase Hosting rewrites map those to the Cloud Functions, so the real
// function URLs never appear in the client. In local dev there's no hosting
// layer, so we proxy those paths to the deployed Hosting site (which applies the
// same rewrites). Point this at your Hosting URL after the first deploy.
// Dev-only — vite.config is never shipped to the browser.
const HOSTING_ORIGIN = "https://ghostgpt-agent.web.app";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": { target: HOSTING_ORIGIN, changeOrigin: true, secure: true },
      "/auth": { target: HOSTING_ORIGIN, changeOrigin: true, secure: true },
    },
  },
});
