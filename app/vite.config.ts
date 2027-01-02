import { defineConfig } from "vite";
import { resolve } from "node:path";

// Three pages: the island panel, Settings and First-run. Tauri serves dist/ in the bundle.
export default defineConfig({
  clearScreen: false,
  server: { port: 1420, strictPort: true, host: "127.0.0.1" },
  build: {
    target: "safari15",
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      input: {
        panel: resolve(__dirname, "panel.html"),
        settings: resolve(__dirname, "settings.html"),
        setup: resolve(__dirname, "setup.html"),
      },
    },
  },
});
