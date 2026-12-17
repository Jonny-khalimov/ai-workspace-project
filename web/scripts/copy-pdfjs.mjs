/**
 * Copies the files that pdf.js loads at run time into public/pdfjs (git-ignored), before `next dev`
 * and `next build`: the worker, the maps for Korean fonts that a PDF does not contain, and the
 * decoders for scanned pages. They come from our own origin, so the CSP stays strict, and reading a
 * PDF needs no other server. The "legacy" build also runs on phones that are a few years old.
 */
import { cpSync, mkdirSync, rmSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const from = path.join(root, "node_modules/pdfjs-dist");
const to = path.join(root, "public/pdfjs");

rmSync(to, { recursive: true, force: true });
mkdirSync(to, { recursive: true });
cpSync(path.join(from, "legacy/build/pdf.worker.min.mjs"), path.join(to, "pdf.worker.min.mjs"));
for (const folder of ["cmaps", "standard_fonts", "wasm"]) cpSync(path.join(from, folder), path.join(to, folder), { recursive: true });
