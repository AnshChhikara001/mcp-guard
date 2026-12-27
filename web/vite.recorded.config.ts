import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const here = (path: string) => fileURLToPath(new URL(path, import.meta.url));

// The public demo (ADR 0008): a site of its own, so the live chat, which needs our servers, is
// never published with it. `npm run build:recorded` writes it to dist-recorded/.
export default defineConfig({
  root: here("recorded"),
  plugins: [react(), tailwindcss()],
  build: { outDir: here("dist-recorded"), emptyOutDir: true },
  server: { port: 5175, strictPort: true, fs: { allow: [here(".")] } },
  preview: { strictPort: true },
});
