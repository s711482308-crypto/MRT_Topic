import { defineConfig } from "vite";

export default defineConfig(({ command }) => ({
  base: command === "build" ? "/assets/frontend/dist/" : "/",
  build: {
    outDir: "../assets/frontend/dist",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: "http://127.0.0.1:8765", ws: true },
      "/assets/frontend": "http://127.0.0.1:8765",
    },
  },
}));
