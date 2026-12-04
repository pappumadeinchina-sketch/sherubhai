import { File, FileImage, FileSpreadsheet, FileText, Film } from 'lucide-react'

export function FileBadge({ ext }: { ext: string }) {
  const e = (ext || '').toLowerCase()
  if (e === '.pdf') {
    return (
      <span className="inline-flex items-center gap-1 rounded bg-red-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-red-700 ring-1 ring-inset ring-red-200">
        <FileText className="h-3 w-3" /> PDF
      </span>
    )
  }
  if (e === '.doc' || e === '.docx') {
    return (
      <span className="inline-flex items-center gap-1 rounded bg-blue-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-blue-700 ring-1 ring-inset ring-blue-200">
        <FileText className="h-3 w-3" /> {e.slice(1).toUpperCase()}
      </span>
    )
  }
  if (e === '.xlsx') {
    return (
      <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-emerald-700 ring-1 ring-inset ring-emerald-200">
        <FileSpreadsheet className="h-3 w-3" /> XLSX
      </span>
    )
  }
  if (e === '.jpg' || e === '.jpeg' || e === '.png') {
    return (
      <span className="inline-flex items-center gap-1 rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-amber-700 ring-1 ring-inset ring-amber-200">
        <FileImage className="h-3 w-3" /> {e.slice(1).toUpperCase()}
      </span>
    )
  }
  if (e === '.mp4') {
    return (
      <span className="inline-flex items-center gap-1 rounded bg-purple-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-purple-700 ring-1 ring-inset ring-purple-200">
        <Film className="h-3 w-3" /> MP4
      </span>
    )
  }
  if (e === '.txt') {
    return (
      <span className="inline-flex items-center gap-1 rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-zinc-700 ring-1 ring-inset ring-zinc-200">
        <FileText className="h-3 w-3" /> TXT
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1 rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-zinc-600">
      <File className="h-3 w-3" /> {e.replace('.', '').toUpperCase() || 'FILE'}
    </span>
  )
}
