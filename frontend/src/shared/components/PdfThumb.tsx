import { useQuery } from "@tanstack/react-query";
import { getDocument, GlobalWorkerOptions } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

import { Icon } from "./icons";

GlobalWorkerOptions.workerSrc = workerUrl;

const WIDTH = 640; // px drawn: about twice the widest slot, so it stays sharp on HiDPI

/** Draws the top of page 1 (`ratio` = height / width) and returns it as a JPEG data URL. */
async function firstPage(source: string | File, ratio: number) {
  const task = getDocument(
    typeof source === "string" ? { url: source } : { data: await source.arrayBuffer() },
  );
  try {
    const page = await (await task.promise).getPage(1);
    const viewport = page.getViewport({ scale: WIDTH / page.getViewport({ scale: 1 }).width });
    const canvas = document.createElement("canvas");
    canvas.width = WIDTH;
    canvas.height = Math.round(Math.min(viewport.height, WIDTH * ratio));
    await page.render({ canvas, viewport }).promise;
    return canvas.toDataURL("image/jpeg", 0.85);
  } finally {
    void task.destroy();
  }
}

/**
 * Picture of a PDF's first page. `source` is a same-origin URL or a file the user just chose
 * (read in the browser, not uploaded); null means there is no PDF to draw, e.g. a DOCX.
 */
export function PdfThumb({
  source,
  ratio,
  label,
}: {
  source: string | File | null;
  ratio: number;
  label: string;
}) {
  const id =
    source instanceof File ? `${source.name}:${source.size}:${source.lastModified}` : source;
  const image = useQuery({
    queryKey: ["pdf-thumb", id, ratio],
    enabled: source !== null,
    queryFn: () => firstPage(source!, ratio),
    staleTime: Infinity, // an uploaded original never changes
    gcTime: 30 * 60_000,
    retry: false,
  });
  return (
    <span className="pdf-thumb" style={{ aspectRatio: `1 / ${ratio}` }} aria-hidden="true">
      {image.data ? (
        <img src={image.data} alt="" />
      ) : source && image.isPending ? (
        <i className="skeleton" />
      ) : (
        <span className="pdf-thumb-none">
          <Icon name="file" />
          {label}
        </span>
      )}
    </span>
  );
}
