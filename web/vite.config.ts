import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In development the API runs next to Vite: `prospector dashboard --demo`.
const api = process.env.WAYPOST_API ?? "http://127.0.0.1:8700";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // fonts stay files: the page's security policy allows nothing inline
  build: { assetsInlineLimit: 0, chunkSizeWarningLimit: 900 },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    // the API only accepts requests whose Origin equals its own Host
    proxy: { "/api": { target: api, changeOrigin: false } },
  },
});
