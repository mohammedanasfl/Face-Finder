import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    // In development, send API calls to the backend on port 8000. The browser sees
    // one address, so no CORS setup is needed while coding. (127.0.0.1, not
    // "localhost": that name can resolve to IPv6, where uvicorn isn't listening.)
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
      // Photos too (`make phone`): then a phone needs only this one address.
      // The Host header is passed through unchanged, so signed photo links still match.
      "/facefind-photos": { target: "http://127.0.0.1:8333", changeOrigin: false },
    },
  },
});
