import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

// Development server only. No CORS is configured: the browser talks to this server,
// which proxies /api and /health to the backend.
const backend = process.env.BACKEND_PROXY_TARGET ?? "http://127.0.0.1:8000";
const gatewayOrigin = process.env.GATEWAY_PUBLIC_ORIGIN ?? "http://127.0.0.1:8000";

/** The gateway is served on the backend origin only. Vite's proxy resolves dot segments (including %2e%2e) before
 * Warden could validate the raw path, so this middleware runs before the proxy and:
 * 1. refuses any raw path with dot segments, encoded dots, slashes, backslashes or NUL (never forwarded), so that
 *    `/api/../gateway/...` cannot be normalized into a gateway request by the proxy;
 * 2. answers every path that resolves to /gateway with a fixed 404 pointing to the backend origin. */
const AMBIGUOUS = /(^|\/)\.{1,2}(\/|$)|%2e|%2f|%5c|%00|\\/i;

function json(res: import("node:http").ServerResponse, status: number, error: Record<string, string>) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json");
  res.setHeader("Cache-Control", "no-store");
  res.end(JSON.stringify({ error }));
}

function gatewayNotHere(): Plugin {
  return {
    name: "warden-gateway-not-here",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const target = (req.url ?? "").split("?")[0];
        if (AMBIGUOUS.test(target)) {
          json(res, 400, { code: "invalid_path", message: "Ambiguous paths are not accepted by the development server." });
          return;
        }
        let decoded = target;
        try {
          decoded = decodeURIComponent(target);
        } catch {
          json(res, 400, { code: "invalid_path", message: "Ambiguous paths are not accepted by the development server." });
          return;
        }
        if (/^\/+gateway(\/|$)/i.test(decoded)) {
          json(res, 404, { code: "not_found", message: "The gateway is served on the backend origin, not the frontend.", gateway_origin: gatewayOrigin });
          return;
        }
        next();
      });
    },
  };
}

export default defineConfig({
  plugins: [gatewayNotHere(), react(), tailwindcss()],
  server: {
    host: "0.0.0.0", // inside the container; the host port is published on 127.0.0.1 only
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": backend,
      "/health": backend,
    },
  },
});
