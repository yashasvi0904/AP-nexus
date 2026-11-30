import { ExternalLink, FileX2, ZoomIn, ZoomOut } from 'lucide-react'
import { useEffect, useState } from 'react'
import { ApiError, fetchObjectUrl } from '../lib/api'
import { Button, Loading } from './ui'

/** Original document side by side with the extracted data. Fetched with the auth header, shown from a blob URL. */
export function DocumentViewer({ documentId, page, height = '78vh' }: { documentId: number; page?: number | null; height?: string }) {
  const [src, setSrc] = useState<{ url: string; type: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [zoom, setZoom] = useState(1)
  useEffect(() => {
    let url: string | null = null
    let cancelled = false
    setSrc(null); setError(null)
    fetchObjectUrl(`/documents/${documentId}/file`)
      .then((r) => { url = r.url; if (!cancelled) setSrc(r) })
      .catch((e) => { if (!cancelled) setError(e instanceof ApiError ? e.message : String(e)) })
    return () => { cancelled = true; if (url) URL.revokeObjectURL(url) }
  }, [documentId])

  if (error) {
    return (
      <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-line-strong bg-surface-2 p-10 text-center" style={{ minHeight: 240 }}>
        <FileX2 className="mb-2 size-8 text-ink-3" />
        <p className="text-[13.5px] font-medium text-ink">Original not viewable</p>
        <p className="mt-1 text-[12.5px] text-ink-3">{error}</p>
      </div>
    )
  }
  if (!src) return <div className="p-4"><Loading rows={8} label="Loading document" /></div>
  const isPdf = src.type.includes('pdf')
  return (
    <div className="overflow-hidden rounded-lg border border-line bg-surface-3">
      <div className="flex items-center justify-between gap-2 border-b border-line bg-surface px-3 py-1.5 text-[12px] text-ink-3">
        <span>{isPdf ? 'PDF' : 'Image'} · original as received{page ? ` · invoice starts on page ${page}` : ''}</span>
        <div className="flex items-center gap-1">
          {!isPdf && <>
            <Button size="sm" variant="ghost" onClick={() => setZoom((z) => Math.max(0.5, z - 0.25))} aria-label="Zoom out"><ZoomOut className="size-3.5" /></Button>
            <span className="w-10 text-center num">{Math.round(zoom * 100)}%</span>
            <Button size="sm" variant="ghost" onClick={() => setZoom((z) => Math.min(3, z + 0.25))} aria-label="Zoom in"><ZoomIn className="size-3.5" /></Button>
          </>}
          <a href={src.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 rounded px-2 py-1 font-medium text-accent-ink hover:bg-surface-3"><ExternalLink className="size-3.5" />Open</a>
        </div>
      </div>
      {isPdf
        ? <iframe title="Invoice document" src={`${src.url}#page=${page ?? 1}&view=FitH`} className="block w-full bg-white" style={{ height }} />
        : <div className="overflow-auto scroll-thin" style={{ height }}><img src={src.url} alt="Invoice document" className="origin-top-left" style={{ width: `${zoom * 100}%`, maxWidth: 'none' }} /></div>}
    </div>
  )
}
