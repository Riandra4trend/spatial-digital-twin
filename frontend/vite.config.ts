import basicSsl from "@vitejs/plugin-basic-ssl";
import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

// The dev server proxies /api (HTTP + WebSocket) to the backend so the browser uses one origin.
// The backend address comes from SDT_API_URL (environment or frontend/.env.local), default http://localhost:8000.
// `npm run dev:lan` (mode "lan") listens on every interface over HTTPS with a self-signed certificate:
// phone browsers only grant camera access (getUserMedia) to secure origins.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "SDT_");
  const lan = mode === "lan";
  return {
    plugins: [react(), ...(lan ? [basicSsl({ name: "spatial-twin-dev" })] : [])],
    server: {
      port: 5173,
      proxy: {
        "/api": { target: env.SDT_API_URL || "http://localhost:8000", changeOrigin: true, ws: true },
      },
    },
    build: {
      sourcemap: true,
      chunkSizeWarningLimit: 1800,
    },
    test: {
      environment: "node",
      include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
    },
  };
});
