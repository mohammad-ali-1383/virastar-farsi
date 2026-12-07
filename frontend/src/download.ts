/**
 * Save a generated file without leaving the page.
 *
 * The object URL is revoked asynchronously: the click that starts the download
 * reads it in the browser, and revoking it in the same tick is not reliable in
 * every browser. Shared by the correction export and the chapter merge so both
 * download flows behave identically.
 */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}
