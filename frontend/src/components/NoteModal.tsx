import { useEffect, useState } from 'react'
import { FileText, X } from 'lucide-react'
import { api } from '../api'

interface Props {
  open: boolean
  hostname: string
  initialDir: string
  availableDirs: string[]
  onClose: () => void
  onCreated: (savedPath: string) => void
  onError: (msg: string) => void
}

export function NoteModal({
  open,
  hostname,
  initialDir,
  availableDirs,
  onClose,
  onCreated,
  onError,
}: Props) {
  const [dirPath, setDirPath] = useState(initialDir)
  const [filename, setFilename] = useState(`note_${new Date().toISOString().slice(0, 10)}.txt`)
  const [content, setContent] = useState('')
  const [appendTimestamp, setAppendTimestamp] = useState(true)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    if (open) {
      setDirPath(initialDir || availableDirs[0] || 'C:\\Users')
      setFilename(`record_${new Date().toISOString().slice(0, 10)}.txt`)
      setContent('')
    }
  }, [open, initialDir, availableDirs])

  if (!open) return null

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!dirPath.trim() || !filename.trim()) {
      onError('Target folder and filename are required.')
      return
    }
    setSaving(true)
    try {
      const res = await api.createNote(hostname, {
        dir_path: dirPath.trim(),
        filename: filename.trim(),
        content,
        append_timestamp: appendTimestamp,
      })
      onCreated(res.path)
      onClose()
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Failed to create .txt note')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-zinc-950/30 p-4 backdrop-blur-[1px]">
      <div className="w-full max-w-lg rounded-xl border border-zinc-200 bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-zinc-200 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
              <FileText className="h-4 w-4" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-zinc-900">Create Custom .txt Record</h3>
              <p className="text-xs text-zinc-500">
                Write directly to <span className="font-mono">{hostname}</span>
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4 p-5">
          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-700">Target Folder Path</label>
            <input
              type="text"
              value={dirPath}
              onChange={(e) => setDirPath(e.target.value)}
              placeholder="e.g. D:\Documents\Records"
              list="note-dir-suggestions"
              className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none focus:ring-2 focus:ring-emerald-500/15"
            />
            <datalist id="note-dir-suggestions">
              {availableDirs.slice(0, 25).map((d) => (
                <option key={d} value={d} />
              ))}
            </datalist>
            <p className="mt-1 text-[11px] text-zinc-400">
              Folder is created automatically if it does not exist yet.
            </p>
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-700">File Name (.txt)</label>
            <input
              type="text"
              value={filename}
              onChange={(e) => setFilename(e.target.value)}
              placeholder="my_record.txt"
              className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none focus:ring-2 focus:ring-emerald-500/15"
            />
          </div>

          <div>
            <label className="mb-1 block text-xs font-medium text-zinc-700">Text Content</label>
            <textarea
              rows={6}
              value={content}
              onChange={(e) => setContent(e.target.value)}
              placeholder="Write your notes, asset checklist, serial numbers, or backup records..."
              className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none focus:ring-2 focus:ring-emerald-500/15"
            />
          </div>

          <label className="flex cursor-pointer items-center gap-2 text-xs text-zinc-600">
            <input
              type="checkbox"
              checked={appendTimestamp}
              onChange={(e) => setAppendTimestamp(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-zinc-300 text-emerald-600 focus:ring-emerald-500"
            />
            Prepend current date &amp; time header
          </label>

          <div className="flex items-center justify-end gap-2 border-t border-zinc-100 pt-3">
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-zinc-200 bg-white px-3.5 py-2 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="rounded-lg bg-emerald-600 px-4 py-2 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
            >
              {saving ? 'Writing file...' : 'Write .txt to Node'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
