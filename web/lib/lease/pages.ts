/**
 * Pages of a document in the browser: photos and PDF pages become canvases, the user draws black
 * boxes, and only the result is uploaded.
 *
 * Why a PDF is turned into pictures HERE: a black box drawn on a PDF only lies on top of the text,
 * and the text under it can still be copied. In a picture the covered pixels are gone. So the
 * original file never leaves the device, and the API accepts nothing but pictures.
 */

export const MAX_CONTRACT_PAGES = 6;
export const MAX_REGISTRY_PAGES = 10;
const MAX_FILE_BYTES = 30 * 1024 * 1024; // of the ORIGINAL, which is only read on this device
const MAX_SIDE = 2000; // pixels; enough to read small print, small enough for a phone connection
const JPEG_QUALITY = 0.85;

/** Relative to the page (0 to 1), so a box fits every zoom level. */
export type Box = { x: number; y: number; width: number; height: number };
/** `seen`: the user had this page open in the editor (asked for before the upload). */
export type Page = { id: string; canvas: HTMLCanvasElement; boxes: Box[]; seen: boolean };
export type FileType = "jpeg" | "png" | "pdf";
export type PageErrorKey = "type" | "size" | "pages" | "password" | "damaged";

export class PageError extends Error {
  constructor(public key: PageErrorKey) {
    super(key);
  }
}

/** The real type from the first bytes; a name or a MIME type can be wrong. */
export function detectType(bytes: Uint8Array): FileType | null {
  const starts = (...magic: number[]) => magic.every((b, i) => bytes[i] === b);
  if (starts(0xff, 0xd8, 0xff)) return "jpeg";
  if (starts(0x89, 0x50, 0x4e, 0x47)) return "png";
  if (starts(0x25, 0x50, 0x44, 0x46, 0x2d)) return "pdf"; // %PDF-
  return null;
}

/** Scale so that the longer side is at most MAX_SIDE. Never enlarges. */
export function fitSize(width: number, height: number, maxSide = MAX_SIDE): { width: number; height: number } {
  const scale = Math.min(1, maxSide / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

/** Two corners in any order -> a box inside the page. Null = too small (a tap, not a drag). */
export function boxFrom(a: { x: number; y: number }, b: { x: number; y: number }): Box | null {
  const clamp = (v: number) => Math.min(1, Math.max(0, v));
  const [x0, x1] = [clamp(Math.min(a.x, b.x)), clamp(Math.max(a.x, b.x))];
  const [y0, y1] = [clamp(Math.min(a.y, b.y)), clamp(Math.max(a.y, b.y))];
  return x1 - x0 < 0.01 || y1 - y0 < 0.004 ? null : { x: x0, y: y0, width: x1 - x0, height: y1 - y0 };
}

/** Box -> whole pixels, rounded OUTWARDS: no readable edge may stay at the border. */
export function boxPixels(box: Box, width: number, height: number) {
  const x = Math.floor(box.x * width);
  const y = Math.floor(box.y * height);
  return { x, y, width: Math.ceil((box.x + box.width) * width) - x, height: Math.ceil((box.y + box.height) * height) - y };
}

function newCanvas(width: number, height: number): [HTMLCanvasElement, CanvasRenderingContext2D] {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  if (!context) throw new PageError("damaged");
  context.fillStyle = "#fff"; // transparent PNGs
  context.fillRect(0, 0, width, height);
  return [canvas, context];
}

let lastId = 0;
const toPage = (canvas: HTMLCanvasElement): Page => ({ id: `page-${++lastId}`, canvas, boxes: [], seen: false });

async function readImage(file: File): Promise<Page> {
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" }); // a phone photo may be rotated
  } catch {
    throw new PageError("damaged");
  }
  const size = fitSize(bitmap.width, bitmap.height);
  const [canvas, context] = newCanvas(size.width, size.height);
  context.drawImage(bitmap, 0, 0, size.width, size.height);
  bitmap.close();
  return toPage(canvas);
}

async function readPdf(file: File, maxPages: number): Promise<Page[]> {
  const pdfjs = await import("pdfjs-dist/legacy/build/pdf.mjs"); // only loaded when somebody picks a PDF
  pdfjs.GlobalWorkerOptions.workerSrc = "/pdfjs/pdf.worker.min.mjs";
  const loading = pdfjs.getDocument({
    data: new Uint8Array(await file.arrayBuffer()),
    cMapUrl: "/pdfjs/cmaps/",
    standardFontDataUrl: "/pdfjs/standard_fonts/",
    wasmUrl: "/pdfjs/wasm/",
  });
  try {
    const pdf = await loading.promise;
    if (pdf.numPages > maxPages) throw new PageError("pages");
    const pages: Page[] = [];
    for (let n = 1; n <= pdf.numPages; n++) {
      const page = await pdf.getPage(n);
      const natural = page.getViewport({ scale: 1 });
      const viewport = page.getViewport({ scale: MAX_SIDE / Math.max(natural.width, natural.height) });
      const [canvas] = newCanvas(Math.round(viewport.width), Math.round(viewport.height));
      await page.render({ canvas, viewport }).promise;
      pages.push(toPage(canvas));
    }
    return pages;
  } catch (err) {
    if (err instanceof PageError) throw err;
    throw new PageError(err instanceof Error && err.name === "PasswordException" ? "password" : "damaged");
  } finally {
    await loading.destroy();
  }
}

/** All pages of the chosen files, in order. Nothing is sent anywhere. */
export async function readPages(files: File[], maxPages: number): Promise<Page[]> {
  const pages: Page[] = [];
  for (const file of files) {
    if (file.size > MAX_FILE_BYTES) throw new PageError("size");
    const type = detectType(new Uint8Array(await file.slice(0, 8).arrayBuffer()));
    if (!type) throw new PageError("type");
    if (type === "pdf") pages.push(...(await readPdf(file, maxPages - pages.length)));
    else pages.push(await readImage(file));
    if (pages.length > maxPages) throw new PageError("pages");
  }
  return pages;
}

/** Burn the boxes into the pixels and make the JPEG that is uploaded. */
export async function burnPage(page: Page): Promise<Blob> {
  const { width, height } = page.canvas;
  const [canvas, context] = newCanvas(width, height);
  context.drawImage(page.canvas, 0, 0);
  context.fillStyle = "#000";
  for (const box of page.boxes) {
    const p = boxPixels(box, width, height);
    context.fillRect(p.x, p.y, p.width, p.height);
  }
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/jpeg", JPEG_QUALITY));
  if (!blob) throw new PageError("damaged");
  return blob;
}
