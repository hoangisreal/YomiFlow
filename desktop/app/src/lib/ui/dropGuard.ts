// A file dropped where no page takes it would be opened by the WebView in place of the app, with
// no way back. Pages that take dropped files (the library) keep their own listeners.
export function guardFileDrops(target: Window): () => void {
  const stop = (e: DragEvent) => {
    if (!e.dataTransfer?.types.includes('Files')) return // dragged text still drops into a field
    // A file input takes a dropped file natively.
    if (e.target instanceof Element && e.target.closest('input[type="file"]:not(:disabled)')) return
    e.preventDefault()
  }
  target.addEventListener('dragover', stop)
  target.addEventListener('drop', stop)
  return () => {
    target.removeEventListener('dragover', stop)
    target.removeEventListener('drop', stop)
  }
}
