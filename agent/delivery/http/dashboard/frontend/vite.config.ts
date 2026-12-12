import { fileURLToPath, URL } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";
import solidPlugin from "vite-plugin-solid";

const fastApiTarget = "http://localhost:4141";

export default defineConfig({
  base: "/dashboard-assets/",
  worker: { format: "es" },
  plugins: [solidPlugin(), tailwindcss()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  build: {
    outDir: "../static",
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 700,
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            { name: "solid", test: /node_modules\/(?:solid-js|@solidjs\/router)\// },
            { name: "markdown", test: /node_modules\/(?:marked|dompurify)\// },
            { name: "diff-view", test: /node_modules\/diff2html\// },
          ],
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/health": fastApiTarget,
      "/api": fastApiTarget,
      "/v2/api": fastApiTarget,
      "/dashboard-api": { target: fastApiTarget, ws: true },
      "/services": fastApiTarget,
      "/agents/cards": fastApiTarget,
      "/agents/reload": fastApiTarget,
      "/prompt-variables": fastApiTarget,
      "/providers/models": fastApiTarget,
      "/channels/pair": fastApiTarget,
      "/channels/identities": fastApiTarget,
      "/channels/custom/webhook/": fastApiTarget,
      "/settings": fastApiTarget,
      "/scheduler/jobs": fastApiTarget,
      "/scheduler/runs": fastApiTarget,
      "/tasks/list": fastApiTarget,
      "/tasks": fastApiTarget,
      "/login": fastApiTarget,
      "/logout": fastApiTarget,
      "/change-password": fastApiTarget,
    },
  },
});
