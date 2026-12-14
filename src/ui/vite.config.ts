import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// pywebview は index.html をローカルのファイルとして開くことがある。file:// では
// type="module" のスクリプトが読めないため、1 つのふつうのスクリプトにまとめる。
function classicScript(): Plugin {
  return {
    name: "digger-classic-script",
    enforce: "post",
    transformIndexHtml(html) {
      return html
        .replace(/<script type="module" crossorigin src=/g, "<script defer src=")
        .replace(/<link rel="stylesheet" crossorigin href=/g, '<link rel="stylesheet" href=');
    },
  };
}

// 試験用の組み立て（vite build --mode e2e）のときだけ true。製品では false に置き換わり、
// 試験用の上書きの読み取り（src/lib/limits.ts）は組み立てで取り除かれる（r28 低1）
export default defineConfig(({ mode }) => ({
  define: { __DIGGER_E2E__: JSON.stringify(mode === "e2e") },
  base: "./",
  plugins: [react(), classicScript()],
  build: {
    license: { fileName: "THIRD_PARTY_LICENSES.md" },
    outDir: "../digger/web",
    emptyOutDir: true,
    target: "es2020",
    chunkSizeWarningLimit: 4000,
    modulePreload: false,
    rollupOptions: {
      output: {
        format: "iife",
        inlineDynamicImports: true,
        entryFileNames: "assets/digger.js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
  server: {
    port: 5173,
    proxy: { "/api": "http://127.0.0.1:8765" },
  },
}));
