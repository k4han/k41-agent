import { fileURLToPath } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import { defineConfig, searchForWorkspaceRoot } from "vite";
import solid from "vite-plugin-solid";

import { componentApi } from "./component-api.mjs";

const gallery = fileURLToPath(new URL("./", import.meta.url));
const dashboardSource = fileURLToPath(new URL("../../agent/delivery/http/dashboard/frontend/src", import.meta.url));

export default defineConfig({
  base: "/docs/components/",
  plugins: [componentApi(gallery, dashboardSource), solid(), tailwindcss()],
  resolve: { alias: { "@": dashboardSource }, dedupe: ["solid-js"] },
  server: {
    fs: { allow: [searchForWorkspaceRoot(gallery)] },
  },
  build: {
    outDir: "../../dist/components",
    emptyOutDir: true,
  },
});
