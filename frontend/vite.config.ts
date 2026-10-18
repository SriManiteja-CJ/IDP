import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev proxy mirrors the nginx API gateway routes used in Docker (deploy/nginx/nginx.conf)
const svc = (port: number, prefix: string) => ({
  target: `http://localhost:${port}`,
  changeOrigin: true,
  rewrite: (p: string) => p.replace(new RegExp(`^${prefix}`), ""),
  headers: { "X-Forwarded-Prefix": prefix },
});

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api/auth": svc(8001, "/api/auth"),
      "/api/sdf": svc(8002, "/api/sdf"),
      "/api/di": svc(8003, "/api/di"),
      "/api/adj": svc(8004, "/api/adj"),
      "/api/llm": svc(8005, "/api/llm"),
      "/api/int": svc(8006, "/api/int"),
    },
  },
  build: { outDir: "dist", sourcemap: false, chunkSizeWarningLimit: 1500 },
});
