import { useCallback, useEffect, useState } from 'react'
import {
  CheckCircle2,
  Cloud,
  Download,
  FilePlus2,
  FolderSearch,
  Loader2,
  Monitor,
  RefreshCw,
  Trash2,
  UploadCloud,
  X,
} from 'lucide-react'
import { api } from '../api'
import type { B2FileEntry, B2Status, DirectoryEntry, NodeRecord } from '../types'
import { formatBytes, formatDateTime } from '../utils/format'

interface Props {
  nodes: NodeRecord[]
  initialHost?: string
  initialDir?: string
  onUploaded: () => void
  onToast: (title: string, detail?: string, tone?: 'success' | 'error' | 'info') => void
}

interface UploadResult {
  name: string
  path: string
  size: number
  ok: boolean
  error?: string
}

export function UploadTab({ nodes, initialHost, initialDir, onUploaded, onToast }: Props) {
  const [targetMode, setTargetMode] = useState<'node' | 'b2'>('node')

  const onlineNodes = nodes.filter((n) => n.online)
  const [selectedHost, setSelectedHost] = useState(initialHost || onlineNodes[0]?.hostname || '')
  const [dirPath, setDirPath] = useState(initialDir || '')
  const [dirQuery, setDirQuery] = useState('')
  const [dirSuggestions, setDirSuggestions] = useState<DirectoryEntry[]>([])
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState(false)
  const [progressMap, setProgressMap] = useState<Record<string, number>>({})
  const [results, setResults] = useState<UploadResult[]>([])

  // Quick .txt record panel
  const [noteName, setNoteName] = useState(`record_${new Date().toISOString().slice(0, 10)}.txt`)
  const [noteBody, setNoteBody] = useState('')
  const [writingNote, setWritingNote] = useState(false)

  // Backblaze B2 state
  const [b2Status, setB2Status] = useState<B2Status | null>(null)
  const [b2Prefix, setB2Prefix] = useState('uploads')
  const [b2Files, setB2Files] = useState<B2FileEntry[]>([])
  const [b2Picked, setB2Picked] = useState<File[]>([])
  const [b2Loading, setB2Loading] = useState(false)

  useEffect(() => {
    if (initialHost) {
      setSelectedHost(initialHost)
      setTargetMode('node')
    }
  }, [initialHost])

  useEffect(() => {
    if (initialDir !== undefined && initialDir !== '') setDirPath(initialDir)
  }, [initialDir])

  useEffect(() => {
    if (!selectedHost && onlineNodes.length > 0) {
      setSelectedHost(onlineNodes[0].hostname)
    }
  }, [selectedHost, onlineNodes])

  useEffect(() => {
    if (!selectedHost) {
      setDirSuggestions([])
      return
    }
    const t = setTimeout(async () => {
      try {
        const res = await api.searchDirs(selectedHost, dirQuery)
        setDirSuggestions(res.directories)
        if (!dirPath && res.directories.length > 0) {
          setDirPath(res.directories[0].path)
        }
      } catch {
        setDirSuggestions([])
      }
    }, 150)
    return () => clearTimeout(t)
  }, [selectedHost, dirQuery, dirPath])

  const loadB2 = useCallback(async () => {
    setB2Loading(true)
    try {
      const st = await api.getB2Status()
      setB2Status(st)
      if (st.configured && st.connected) {
        const list = await api.listB2Files('')
        setB2Files(list.files)
      }
    } catch {
      // ignore
    } finally {
      setB2Loading(false)
    }
  }, [])

  useEffect(() => {
    void loadB2()
  }, [loadB2])

  const handleFilePick = (picked: FileList | null) => {
    if (!picked) return
    setFiles((prev) => [...prev, ...Array.from(picked)])
  }

  const handleUploadAll = async () => {
    if (!selectedHost) {
      onToast('Select an online computer first', undefined, 'error')
      return
    }
    if (!dirPath.trim()) {
      onToast('Enter a target folder path', undefined, 'error')
      return
    }
    if (files.length === 0) {
      onToast('Choose at least one file to upload', undefined, 'error')
      return
    }

    setUploading(true)
    const nextResults: UploadResult[] = []
    for (const file of files) {
      try {
        const res = await api.uploadFile(selectedHost, dirPath.trim(), file, (pct) => {
          setProgressMap((prev) => ({ ...prev, [file.name]: pct }))
        })
        nextResults.push({ name: file.name, path: res.path, size: res.size, ok: true })
        onToast('File uploaded', `${file.name} -> ${res.path}`, 'success')
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'Upload failed'
        nextResults.push({ name: file.name, path: dirPath, size: file.size, ok: false, error: msg })
        onToast(`Failed to upload ${file.name}`, msg, 'error')
      }
    }
    setResults((prev) => [...nextResults, ...prev])
    setFiles([])
    setProgressMap({})
    setUploading(false)
    onUploaded()
  }

  const handleUploadToB2 = async () => {
    if (b2Picked.length === 0) return
    setUploading(true)
    const nextResults: UploadResult[] = []
    for (const file of b2Picked) {
      try {
        const res = await api.uploadToB2(file, b2Prefix.trim(), (pct) => {
          setProgressMap((prev) => ({ ...prev, [file.name]: pct }))
        })
        nextResults.push({ name: file.name, path: res.file_name, size: res.size, ok: true })
        onToast('Uploaded to Backblaze B2', res.file_name, 'success')
      } catch (err) {
        const msg = err instanceof Error ? err.message : 'B2 upload failed'
        nextResults.push({ name: file.name, path: b2Prefix, size: file.size, ok: false, error: msg })
        onToast(`Failed to upload ${file.name} to B2`, msg, 'error')
      }
    }
    setResults((prev) => [...nextResults, ...prev])
    setB2Picked([])
    setProgressMap({})
    setUploading(false)
    void loadB2()
  }

  const handleDeleteB2 = async (f: B2FileEntry) => {
    try {
      await api.deleteB2File(f.file_name, f.file_id)
      onToast('Deleted from B2 bucket', f.file_name, 'info')
      void loadB2()
    } catch (err) {
      onToast('Delete failed', err instanceof Error ? err.message : undefined, 'error')
    }
  }

  const handleWriteNote = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedHost || !dirPath.trim() || !noteName.trim()) {
      onToast('Select an online node, folder path, and filename', undefined, 'error')
      return
    }
    setWritingNote(true)
    try {
      const res = await api.createNote(selectedHost, {
        dir_path: dirPath.trim(),
        filename: noteName.trim(),
        content: noteBody,
        append_timestamp: true,
      })
      onToast('Custom .txt written', res.path, 'success')
      setResults((prev) => [{ name: noteName, path: res.path, size: res.size, ok: true }, ...prev])
      setNoteBody('')
      onUploaded()
    } catch (err) {
      onToast('Failed to write .txt', err instanceof Error ? err.message : undefined, 'error')
    } finally {
      setWritingNote(false)
    }
  }

  return (
    <div className="space-y-4">
      {/* Mode Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-zinc-200 bg-white px-4 py-3 shadow-sm">
        <div className="inline-flex rounded-lg border border-zinc-200 bg-zinc-50 p-1">
          <button
            type="button"
            onClick={() => setTargetMode('node')}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition ${
              targetMode === 'node'
                ? 'bg-white text-zinc-900 shadow-sm'
                : 'text-zinc-600 hover:text-zinc-900'
            }`}
          >
            <Monitor className="h-3.5 w-3.5 text-emerald-600" />
            Send to Computer (Node)
          </button>
          <button
            type="button"
            onClick={() => setTargetMode('b2')}
            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition ${
              targetMode === 'b2'
                ? 'bg-white text-zinc-900 shadow-sm'
                : 'text-zinc-600 hover:text-zinc-900'
            }`}
          >
            <Cloud className="h-3.5 w-3.5 text-emerald-600" />
            Backblaze B2 Cloud Bucket
          </button>
        </div>

        <div className="text-xs text-zinc-500">
          {b2Status?.connected ? (
            <span className="inline-flex items-center gap-1.5 text-emerald-700">
              <span className="h-2 w-2 rounded-full bg-emerald-500" />
              B2 Bucket: <strong className="font-mono">{b2Status.bucket_name}</strong>
            </span>
          ) : (
            <span>B2 Bucket: not configured (set B2_KEY_ID, B2_APPLICATION_KEY, B2_BUCKET_NAME)</span>
          )}
        </div>
      </div>

      {targetMode === 'b2' ? (
        <div className="grid gap-5 lg:grid-cols-12">
          <div className="space-y-4 lg:col-span-5">
            <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
                  <Cloud className="h-5 w-5" />
                </div>
                <div>
                  <h2 className="text-base font-semibold text-zinc-900">Upload to Backblaze B2</h2>
                  <p className="text-xs text-zinc-500">
                    Store files directly in your Backblaze B2 bucket so they are always downloadable even when PCs are off.
                  </p>
                </div>
              </div>

              {!b2Status?.configured ? (
                <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900">
                  <strong>Backblaze B2 credentials missing.</strong> Set{' '}
                  <code className="font-mono">B2_KEY_ID</code>,{' '}
                  <code className="font-mono">B2_APPLICATION_KEY</code>, and{' '}
                  <code className="font-mono">B2_BUCKET_NAME</code> in your Render Environment Variables (or local environment) and restart.
                </div>
              ) : !b2Status.connected ? (
                <div className="mt-4 rounded-lg border border-red-200 bg-red-50 p-4 text-xs text-red-800">
                  Could not connect to Backblaze B2: {b2Status.error}
                </div>
              ) : (
                <div className="mt-4 space-y-4">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-zinc-700">
                      Bucket Folder Prefix
                    </label>
                    <input
                      type="text"
                      value={b2Prefix}
                      onChange={(e) => setB2Prefix(e.target.value)}
                      placeholder="e.g. uploads or backups/laptop"
                      className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none"
                    />
                  </div>

                  <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-zinc-200 bg-zinc-50/50 p-6 text-center transition hover:border-emerald-400 hover:bg-emerald-50/30">
                    <UploadCloud className="h-7 w-7 text-zinc-400" />
                    <span className="mt-2 text-xs font-semibold text-zinc-800">
                      Select files to upload to {b2Status.bucket_name}
                    </span>
                    <span className="mt-0.5 text-[11px] text-zinc-400">
                      Supports single-part and large multi-part uploads (.mp4, .pdf, .docx, .xlsx, images)
                    </span>
                    <input
                      type="file"
                      multiple
                      className="hidden"
                      onChange={(e) => e.target.files && setB2Picked((p) => [...p, ...Array.from(e.target.files!)])}
                    />
                  </label>

                  {b2Picked.length > 0 && (
                    <div className="space-y-1.5 rounded-lg border border-zinc-200 p-3">
                      {b2Picked.map((f, idx) => (
                        <div key={`${f.name}-${idx}`} className="flex items-center justify-between gap-2 text-xs">
                          <div className="min-w-0 flex-1">
                            <div className="truncate font-medium text-zinc-900">{f.name}</div>
                            <div className="text-[11px] text-zinc-400">{formatBytes(f.size)}</div>
                          </div>
                          {progressMap[f.name] !== undefined && (
                            <span className="font-mono text-xs text-emerald-700">{progressMap[f.name]}%</span>
                          )}
                          {!uploading && (
                            <button
                              type="button"
                              onClick={() => setB2Picked((p) => p.filter((_, i) => i !== idx))}
                              className="rounded p-1 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700"
                            >
                              <X className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>
                      ))}
                      <button
                        type="button"
                        disabled={uploading}
                        onClick={() => void handleUploadToB2()}
                        className="mt-2 w-full rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                      >
                        {uploading ? 'Uploading to Backblaze B2...' : `Upload ${b2Picked.length} File(s) to B2`}
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>

          <div className="lg:col-span-7">
            <div className="overflow-hidden rounded-xl border border-zinc-200 bg-white shadow-sm">
              <div className="flex items-center justify-between border-b border-zinc-100 px-4 py-3">
                <div>
                  <h3 className="text-sm font-semibold text-zinc-900">Files in Backblaze B2 Bucket</h3>
                  <p className="text-[11px] text-zinc-500">
                    Includes both direct B2 uploads and files backed up from your computers via Vault.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void loadB2()}
                  className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${b2Loading ? 'animate-spin' : ''}`} /> Refresh
                </button>
              </div>

              {b2Loading && b2Files.length === 0 ? (
                <div className="flex items-center justify-center gap-2 py-12 text-xs text-zinc-400">
                  <Loader2 className="h-4 w-4 animate-spin" /> Loading bucket files...
                </div>
              ) : b2Files.length === 0 ? (
                <div className="py-12 text-center text-xs text-zinc-400">
                  {b2Status?.connected
                    ? 'No files stored in this Backblaze B2 bucket yet.'
                    : 'Connect Backblaze B2 via environment variables to browse and upload bucket files.'}
                </div>
              ) : (
                <div className="max-h-[520px] overflow-y-auto divide-y divide-zinc-100">
                  {b2Files.map((bf) => (
                    <div key={bf.file_id} className="flex items-center justify-between gap-3 px-4 py-2.5 hover:bg-zinc-50">
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-mono text-xs font-medium text-zinc-900">{bf.file_name}</div>
                        <div className="text-[11px] text-zinc-400">
                          {formatBytes(bf.size)} · {formatDateTime(bf.upload_timestamp)}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-2">
                        <a
                          href={api.b2DownloadUrl(bf.file_name)}
                          download
                          className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:border-emerald-300 hover:text-emerald-700"
                        >
                          <Download className="h-3 w-3" /> Download
                        </a>
                        <button
                          type="button"
                          onClick={() => void handleDeleteB2(bf)}
                          title="Delete from B2"
                          className="rounded p-1 text-zinc-400 hover:bg-red-50 hover:text-red-600"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        </div>
      ) : (
        <div className="grid gap-5 lg:grid-cols-12">
          <div className="space-y-4 lg:col-span-7">
            <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
                  <UploadCloud className="h-5 w-5" />
                </div>
                <div>
                  <h2 className="text-base font-semibold text-zinc-900">Upload Files to a Computer</h2>
                  <p className="text-xs text-zinc-500">
                    Send PDFs, spreadsheets, images, videos, or documentation directly to any folder on an online node.
                  </p>
                </div>
              </div>

              {onlineNodes.length === 0 ? (
                <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-4 text-xs text-amber-800">
                  No computers are currently online. Open <strong>Connect / Help</strong> to connect a PC, or switch to{' '}
                  <strong>Backblaze B2 Cloud Bucket</strong> above to upload straight to B2.
                </div>
              ) : (
                <div className="mt-4 space-y-4">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-zinc-700">Target Online Computer</label>
                    <select
                      value={selectedHost}
                      onChange={(e) => setSelectedHost(e.target.value)}
                      className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none"
                    >
                      {onlineNodes.map((n) => (
                        <option key={n.hostname} value={n.hostname}>
                          {n.hostname} ({n.local_ip || 'online'})
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label className="mb-1 block text-xs font-medium text-zinc-700">Destination Folder Path</label>
                    <input
                      type="text"
                      value={dirPath}
                      onChange={(e) => setDirPath(e.target.value)}
                      placeholder="e.g. D:\Documents\Backup"
                      className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none focus:ring-2 focus:ring-emerald-500/15"
                    />
                    <div className="mt-2 rounded-lg border border-zinc-200 bg-zinc-50/70 p-2.5">
                      <div className="relative mb-2">
                        <FolderSearch className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400" />
                        <input
                          type="text"
                          value={dirQuery}
                          onChange={(e) => setDirQuery(e.target.value)}
                          placeholder="Filter scanned folders on this PC to pick quickly..."
                          className="w-full rounded-md border border-zinc-200 bg-white py-1.5 pl-8 pr-2.5 text-xs text-zinc-800 focus:border-emerald-500 focus:outline-none"
                        />
                      </div>
                      <div className="flex max-h-32 flex-wrap gap-1.5 overflow-y-auto">
                        {dirSuggestions.slice(0, 18).map((d) => (
                          <button
                            key={d.path}
                            type="button"
                            onClick={() => setDirPath(d.path)}
                            className={`rounded border px-2 py-1 font-mono text-[11px] transition ${
                              dirPath === d.path
                                ? 'border-emerald-500 bg-emerald-50 text-emerald-800'
                                : 'border-zinc-200 bg-white text-zinc-600 hover:border-zinc-300'
                            }`}
                          >
                            {d.path}
                          </button>
                        ))}
                        {dirSuggestions.length === 0 && (
                          <span className="text-[11px] text-zinc-400">
                            No scanned folder matches — you can type any new path above and it will be created automatically.
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed border-zinc-200 bg-zinc-50/50 p-6 text-center transition hover:border-emerald-400 hover:bg-emerald-50/30">
                    <UploadCloud className="h-7 w-7 text-zinc-400" />
                    <span className="mt-2 text-xs font-semibold text-zinc-800">
                      Click to select files to upload to {selectedHost}
                    </span>
                    <span className="mt-0.5 text-[11px] text-zinc-400">
                      Supports large PDFs, DOCX, XLSX, images, MP4 videos, or notes
                    </span>
                    <input
                      type="file"
                      multiple
                      className="hidden"
                      onChange={(e) => handleFilePick(e.target.files)}
                    />
                  </label>

                  {files.length > 0 && (
                    <div className="space-y-1.5 rounded-lg border border-zinc-200 p-3">
                      {files.map((f, idx) => (
                        <div key={`${f.name}-${idx}`} className="flex items-center justify-between gap-2 text-xs">
                          <div className="min-w-0 flex-1">
                            <div className="truncate font-medium text-zinc-900">{f.name}</div>
                            <div className="text-[11px] text-zinc-400">{formatBytes(f.size)}</div>
                          </div>
                          {progressMap[f.name] !== undefined && (
                            <span className="font-mono text-xs text-emerald-700">{progressMap[f.name]}%</span>
                          )}
                          {!uploading && (
                            <button
                              type="button"
                              onClick={() => setFiles((p) => p.filter((_, i) => i !== idx))}
                              className="rounded p-1 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700"
                            >
                              <X className="h-3.5 w-3.5" />
                            </button>
                          )}
                        </div>
                      ))}
                      <div className="pt-2">
                        <button
                          type="button"
                          disabled={uploading}
                          onClick={() => void handleUploadAll()}
                          className="w-full rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                        >
                          {uploading ? 'Uploading to node...' : `Upload ${files.length} File(s) Now`}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>

            {results.length > 0 && (
              <div className="rounded-xl border border-zinc-200 bg-white p-4 shadow-sm">
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-zinc-500">
                  Recent Transfers
                </h3>
                <div className="space-y-1.5">
                  {results.slice(0, 8).map((r, i) => (
                    <div
                      key={`${r.path}-${i}`}
                      className="flex items-center justify-between gap-2 rounded-lg border border-zinc-100 px-3 py-2 text-xs"
                    >
                      <div className="flex min-w-0 items-center gap-2">
                        <CheckCircle2
                          className={`h-4 w-4 shrink-0 ${r.ok ? 'text-emerald-600' : 'text-red-500'}`}
                        />
                        <span className="truncate font-mono text-zinc-800">{r.path}</span>
                      </div>
                      <span className="shrink-0 text-zinc-400">
                        {r.ok ? formatBytes(r.size) : r.error}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="lg:col-span-5">
            <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
              <div className="flex items-center gap-2.5">
                <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-zinc-100 text-zinc-700">
                  <FilePlus2 className="h-5 w-5" />
                </div>
                <div>
                  <h2 className="text-base font-semibold text-zinc-900">Create Custom .txt Record</h2>
                  <p className="text-xs text-zinc-500">
                    Write notes, folder logs, or checklists directly into the chosen folder on the computer.
                  </p>
                </div>
              </div>

              <form onSubmit={handleWriteNote} className="mt-4 space-y-3">
                <div>
                  <label className="mb-1 block text-xs font-medium text-zinc-700">Folder</label>
                  <input
                    type="text"
                    value={dirPath}
                    onChange={(e) => setDirPath(e.target.value)}
                    placeholder="Pick folder on the left or type path..."
                    className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-zinc-700">Text Filename</label>
                  <input
                    type="text"
                    value={noteName}
                    onChange={(e) => setNoteName(e.target.value)}
                    className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-zinc-700">Content</label>
                  <textarea
                    rows={8}
                    value={noteBody}
                    onChange={(e) => setNoteBody(e.target.value)}
                    placeholder="Type your record here..."
                    className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none"
                  />
                </div>

                <button
                  type="submit"
                  disabled={writingNote || onlineNodes.length === 0}
                  className="w-full rounded-lg border border-zinc-200 bg-zinc-900 px-4 py-2 text-xs font-semibold text-white hover:bg-zinc-800 disabled:opacity-40"
                >
                  {writingNote ? 'Saving .txt to computer...' : 'Write .txt File to Folder'}
                </button>
              </form>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
