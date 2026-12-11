import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

// The production build is written into the Python package so `archaeon serve`
// can serve the workbench from the same origin as the API.
export default defineConfig(({ mode }) => ({
  plugins: [react()],
  build: {
    outDir: "../backend/src/archaeon/web_dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 1500,
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    // ARCHAEON_API lets the dev server talk to a backend on another port.
    proxy: { "/api": loadEnv(mode, ".", "").ARCHAEON_API || "http://127.0.0.1:8765" },
  },
}));
