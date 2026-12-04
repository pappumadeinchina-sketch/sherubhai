import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Archive,
  ArrowLeft,
  CheckSquare,
  ChevronDown,
  ChevronRight,
  Download,
  FilePlus2,
  Folder,
  FolderOpen,
  HardDrive,
  Loader2,
  Pause,
  Play,
  RefreshCw,
  Search,
  ShieldCheck,
  Square,
  Terminal,
  UploadCloud,
} from 'lucide-react'
import { api } from '../api'
import type { DirectoryEntry, FileEntry, NodeRecord } from '../types'
import { formatBytes, formatDateTime, formatDurationMs, formatRelativeTime } from '../utils/format'
import { FileBadge } from './FileBadge'
import { NoteModal } from './NoteModal'

interface Props {
  node: NodeRecord
  stagedKeys: Set<string>
  scanTick: number
  onBack: () => void
  onRefreshNode: () => void
  onToggleStage: (file: FileEntry) => Promise<void>
  onStageBatch: (files: FileEntry[], autoVault?: boolean) => Promise<void>
  onDownloadZip: (items: Array<{ hostname: string; path: string }>) => Promise<void>
  onOpenUploadForDir: (hostname: string, dirPath: string) => void
  onToast: (title: string, detail?: string, tone?: 'success' | 'error' | 'info') => void
}

const EXT_FILTERS = [
  { id: '', label: 'All Docs' },
  { id: '.pdf', label: 'PDF' },
  { id: '.doc,.docx', label: 'DOC / DOCX' },
  { id: '.xlsx', label: 'XLSX' },
  { id: '.jpg,.jpeg,.png', label: 'Images' },
  { id: '.mp4', label: 'MP4' },
  { id: '.txt', label: 'Notes (.txt)' },
]

export function NodeDetail({
  node,
  stagedKeys,
  scanTick,
  onBack,
  onRefreshNode,
  onToggleStage,
  onStageBatch,
  onDownloadZip,
  onOpenUploadForDir,
  onToast,
}: Props) {
  const [viewMode, setViewMode] = useState<'files' | 'tree' | 'cmd'>('files')
  const [searchQ, setSearchQ] = useState('')
  const [extFilter, setExtFilter] = useState('')
  const [driveFilter, setDriveFilter] = useState('')
  const [onlyWithDocs, setOnlyWithDocs] = useState(true)

  // Flat files state
  const [files, setFiles] = useState<FileEntry[]>([])
  const [totalFiles, setTotalFiles] = useState(0)
  const [extCounts, setExtCounts] = useState<Record<string, number>>({})
  const [loadingFiles, setLoadingFiles] = useState(false)
  const [limit, setLimit] = useState(150)

  // Tree state
  const [rootDirs, setRootDirs] = useState<DirectoryEntry[]>([])
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [treeChildren, setTreeChildren] = useState<
    Record<string, { directories: DirectoryEntry[]; files: FileEntry[]; loading?: boolean }>
  >({})

  // Note modal state
  const [noteOpen, setNoteOpen] = useState(false)
  const [noteInitialDir, setNoteInitialDir] = useState('')
  const [actionBusy, setActionBusy] = useState(false)

  // Remote CMD console state
  const [cmdInput, setCmdInput] = useState('')
  const [cmdCwd, setCmdCwd] = useState('')
  const [cmdRunning, setCmdRunning] = useState(false)
  const [cmdLog, setCmdLog] = useState<
    Array<{ command: string; cwd: string; exit_code: number; duration_ms: number; stdout: string; stderr: string }>
  >([])

  const handleRunCmd = async (overrideCmd?: string) => {
    const text = (overrideCmd ?? cmdInput).trim()
    if (!text || !node.online) return
    setCmdRunning(true)
    if (!overrideCmd) setCmdInput('')
    try {
      const res = await api.runCmd(node.hostname, text, cmdCwd.trim())
      setCmdLog((prev) => [
        {
          command: text,
          cwd: res.cwd,
          exit_code: res.exit_code,
          duration_ms: res.duration_ms,
          stdout: res.stdout,
          stderr: res.stderr,
        },
        ...prev,
      ])
    } catch (err) {
      onToast('CMD failed', err instanceof Error ? err.message : undefined, 'error')
    } finally {
      setCmdRunning(false)
    }
  }

  const isScanning = node.online && node.scan_status === 'scanning'
  const workers = node.scan_progress?.workers || []

  const loadFlatFiles = useCallback(async () => {
    setLoadingFiles(true)
    try {
      const res = await api.queryFiles({
        hostname: node.hostname,
        q: searchQ,
        ext: extFilter,
        drive: driveFilter,
        limit,
        offset: 0,
      })
      setFiles(res.items)
      setTotalFiles(res.total)
      setExtCounts(res.ext_counts || {})
    } catch (err) {
      onToast('Failed to load files', err instanceof Error ? err.message : undefined, 'error')
    } finally {
      setLoadingFiles(false)
    }
  }, [node.hostname, searchQ, extFilter, driveFilter, limit, onToast])

  const loadTreeNode = useCallback(
    async (parentPath: string) => {
      if (parentPath !== '') {
        setTreeChildren((prev) => ({
          ...prev,
          [parentPath]: {
            directories: prev[parentPath]?.directories || [],
            files: prev[parentPath]?.files || [],
            loading: true,
          },
        }))
      }
      try {
        const res = await api.getTree(node.hostname, parentPath, onlyWithDocs)
        if (parentPath === '') {
          setRootDirs(res.directories)
        } else {
          setTreeChildren((prev) => ({
            ...prev,
            [parentPath]: {
              directories: res.directories,
              files: res.files,
              loading: false,
            },
          }))
        }
      } catch (err) {
        onToast('Failed to load folder', err instanceof Error ? err.message : undefined, 'error')
      }
    },
    [node.hostname, onlyWithDocs, onToast]
  )

  useEffect(() => {
    const t = setTimeout(() => {
      void loadFlatFiles()
    }, 150)
    return () => clearTimeout(t)
  }, [loadFlatFiles, scanTick])

  useEffect(() => {
    if (viewMode === 'tree') {
      void loadTreeNode('')
      const openPaths = Object.keys(expanded).filter((k) => expanded[k])
      for (const p of openPaths) {
        void loadTreeNode(p)
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewMode, onlyWithDocs, scanTick, node.hostname])

  const toggleExpand = (dirPath: string) => {
    const next = !expanded[dirPath]
    setExpanded((prev) => ({ ...prev, [dirPath]: next }))
    if (next) {
      void loadTreeNode(dirPath)
    }
  }

  const handleScanAll = async (drive?: string) => {
    if (!node.online) return
    setActionBusy(true)
    try {
      await api.startScan(node.hostname, drive)
      onToast(
        drive ? `Rescanning ${drive}` : `Started parallel scan on ${node.hostname}`,
        'External drives run first; files appear live as scanned.',
        'info'
      )
      onRefreshNode()
    } catch (err) {
      onToast('Could not start scan', err instanceof Error ? err.message : undefined, 'error')
    } finally {
      setActionBusy(false)
    }
  }

  const handleStopScan = async () => {
    if (!node.online) return
    setActionBusy(true)
    try {
      await api.stopScan(node.hostname)
      onToast('Stopping scan...', 'All files scanned so far are safely saved.', 'info')
      onRefreshNode()
    } catch (err) {
      onToast('Failed to stop scan', err instanceof Error ? err.message : undefined, 'error')
    } finally {
      setActionBusy(false)
    }
  }

  const openNoteForFolder = (dirPath: string) => {
    setNoteInitialDir(dirPath)
    setNoteOpen(true)
  }

  const visibleStagedCount = useMemo(
    () => files.filter((f) => stagedKeys.has(`${f.hostname}::${f.path}`)).length,
    [files, stagedKeys]
  )

  const handleMarkAllVisible = async () => {
    if (files.length === 0) return
    await onStageBatch(files, false)
  }

  const canDownloadFile = (f: FileEntry) => node.online || Boolean(f.vault_file)

  const renderFileRow = (f: FileEntry, compact = false) => {
    const key = `${f.hostname}::${f.path}`
    const isMarked = stagedKeys.has(key)
    const downloadable = canDownloadFile(f)

    return (
      <div
        key={f.path}
        className={`flex items-center justify-between gap-3 border-b border-zinc-100 px-3 ${
          compact ? 'py-2' : 'py-2.5'
        } transition-colors hover:bg-zinc-50/90`}
      >
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <button
            type="button"
            onClick={() => void onToggleStage(f)}
            title={isMarked ? 'Unmark file' : 'Mark file for ZIP / Vault backup'}
            className={`shrink-0 rounded p-0.5 ${
              isMarked ? 'text-emerald-600' : 'text-zinc-300 hover:text-zinc-600'
            }`}
          >
            {isMarked ? <CheckSquare className="h-4 w-4" /> : <Square className="h-4 w-4" />}
          </button>

          <div className="shrink-0">
            <FileBadge ext={f.ext} />
          </div>

          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2">
              <span className="truncate text-xs font-medium text-zinc-900">{f.name}</span>
              {Boolean(f.vault_file) && (
                <span className="inline-flex shrink-0 items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700 ring-1 ring-inset ring-emerald-200">
                  <ShieldCheck className="h-3 w-3" />{' '}
                  {f.vault_file.startsWith('b2:') ? 'B2 Cloud' : 'Vault Saved'}
                </span>
              )}
              {Boolean(f.is_note) && (
                <span className="shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-[10px] font-medium text-zinc-600">
                  Note
                </span>
              )}
            </div>
            {!compact && <div className="truncate font-mono text-[11px] text-zinc-400">{f.dir_path}</div>}
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-3">
          <div className="hidden text-right sm:block">
            <div className="text-xs font-medium text-zinc-700">{formatBytes(f.size)}</div>
            <div className="text-[11px] text-zinc-400">{formatDateTime(f.mtime)}</div>
          </div>

          {downloadable ? (
            <a
              href={api.downloadFileUrl(f.hostname, f.path)}
              download={f.name}
              className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 py-1.5 text-xs font-medium text-zinc-700 shadow-sm transition hover:border-emerald-300 hover:bg-emerald-50 hover:text-emerald-700"
            >
              <Download className="h-3.5 w-3.5" /> Download
            </a>
          ) : (
            <span
              title="Node is offline and this file is not yet cached in Server Vault"
              className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-zinc-50 px-2.5 py-1.5 text-xs font-medium text-zinc-400"
            >
              Offline
            </span>
          )}
        </div>
      </div>
    )
  }

  const renderTreeBranch = (dir: DirectoryEntry, depth: number) => {
    const isOpen = Boolean(expanded[dir.path])
    const childData = treeChildren[dir.path]

    return (
      <div key={dir.path}>
        <div
          className="group flex items-center justify-between gap-2 border-b border-zinc-100 py-2 pr-3 hover:bg-zinc-50"
          style={{ paddingLeft: `${12 + depth * 18}px` }}
        >
          <button
            type="button"
            onClick={() => toggleExpand(dir.path)}
            className="flex min-w-0 flex-1 items-center gap-2 text-left"
          >
            {isOpen ? (
              <ChevronDown className="h-3.5 w-3.5 shrink-0 text-zinc-400" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5 shrink-0 text-zinc-400" />
            )}
            {isOpen ? (
              <FolderOpen className="h-4 w-4 shrink-0 text-amber-500" />
            ) : (
              <Folder className="h-4 w-4 shrink-0 text-amber-500" />
            )}
            <span className="truncate text-xs font-medium text-zinc-900">{dir.name}</span>
            <span className="shrink-0 rounded-full bg-zinc-100 px-2 py-0.5 text-[10px] font-medium text-zinc-600">
              {dir.subtree_doc_count} docs
            </span>
          </button>

          <div className="flex shrink-0 items-center gap-1.5 opacity-90 sm:opacity-0 sm:group-hover:opacity-100">
            <button
              type="button"
              disabled={!node.online}
              onClick={() => openNoteForFolder(dir.path)}
              title="Create a custom .txt file inside this folder"
              className="inline-flex items-center gap-1 rounded border border-zinc-200 bg-white px-2 py-1 text-[11px] font-medium text-zinc-700 hover:border-emerald-300 hover:text-emerald-700 disabled:opacity-40"
            >
              <FilePlus2 className="h-3 w-3" /> + .txt
            </button>
            <button
              type="button"
              disabled={!node.online}
              onClick={() => onOpenUploadForDir(node.hostname, dir.path)}
              title="Upload file into this folder"
              className="inline-flex items-center gap-1 rounded border border-zinc-200 bg-white px-2 py-1 text-[11px] font-medium text-zinc-700 hover:border-emerald-300 hover:text-emerald-700 disabled:opacity-40"
            >
              <UploadCloud className="h-3 w-3" /> Upload
            </button>
          </div>
        </div>

        {isOpen && (
          <div>
            {childData?.loading && (
              <div
                className="flex items-center gap-2 py-2 text-xs text-zinc-400"
                style={{ paddingLeft: `${32 + depth * 18}px` }}
              >
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading folder...
              </div>
            )}
            {childData && !childData.loading && childData.directories.length === 0 && childData.files.length === 0 && (
              <div
                className="py-2 text-xs text-zinc-400"
                style={{ paddingLeft: `${32 + depth * 18}px` }}
              >
                No matching documents in this folder
              </div>
            )}
            {childData?.directories.map((sub) => renderTreeBranch(sub, depth + 1))}
            {childData?.files.map((file) => (
              <div key={file.path} style={{ paddingLeft: `${16 + depth * 18}px` }}>
                {renderFileRow(file, true)}
              </div>
            ))}
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* Node Header */}
      <div className="rounded-xl border border-zinc-200 bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <button
              type="button"
              onClick={onBack}
              aria-label="Back to all computers"
              className="mt-0.5 rounded-lg border border-zinc-200 bg-white p-2 text-zinc-600 hover:bg-zinc-50 hover:text-zinc-900"
            >
              <ArrowLeft className="h-4 w-4" />
            </button>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="font-mono text-lg font-semibold text-zinc-900">{node.hostname}</h2>
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${
                    node.online
                      ? 'bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-200'
                      : 'bg-red-50 text-red-700 ring-1 ring-inset ring-red-200'
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${node.online ? 'bg-emerald-500' : 'bg-red-500'}`}
                  />
                  {node.online ? 'online' : 'offline'}
                </span>
                {node.local_ip && (
                  <span className="rounded bg-zinc-100 px-2 py-0.5 font-mono text-[11px] text-zinc-600">
                    {node.local_ip}
                  </span>
                )}
              </div>
              <p className="mt-0.5 text-xs text-zinc-500">
                {node.os_info} {node.ps_version ? `· ${node.ps_version}` : ''} · Last seen{' '}
                {formatRelativeTime(node.last_seen)}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={!node.online}
              onClick={() => openNoteForFolder('')}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-50 disabled:opacity-40"
            >
              <FilePlus2 className="h-3.5 w-3.5 text-emerald-600" /> New .txt Record
            </button>
            <button
              type="button"
              disabled={!node.online}
              onClick={() => onOpenUploadForDir(node.hostname, '')}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-50 disabled:opacity-40"
            >
              <UploadCloud className="h-3.5 w-3.5 text-emerald-600" /> Upload File
            </button>

            {isScanning ? (
              <button
                type="button"
                disabled={actionBusy}
                onClick={() => void handleStopScan()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3 py-1.5 text-xs font-medium text-amber-800 hover:bg-amber-100"
              >
                <Pause className="h-3.5 w-3.5" /> Pause Scan
              </button>
            ) : (
              <button
                type="button"
                disabled={!node.online || actionBusy}
                onClick={() => void handleScanAll()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-medium text-white shadow-sm hover:bg-emerald-700 disabled:opacity-40"
              >
                <Play className="h-3.5 w-3.5" /> Rescan All Drives
              </button>
            )}
          </div>
        </div>

        {/* Drive pills */}
        {node.drives && node.drives.length > 0 && (
          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-zinc-100 pt-3">
            <span className="text-[11px] font-medium uppercase tracking-wide text-zinc-400">Drives:</span>
            {node.drives.map((d) => (
              <div
                key={d.root}
                className="inline-flex items-center gap-2 rounded-lg border border-zinc-200 bg-zinc-50/70 px-2.5 py-1 text-xs"
              >
                <HardDrive className="h-3.5 w-3.5 text-zinc-500" />
                <span className="font-mono font-semibold text-zinc-900">{d.root}</span>
                {d.label && <span className="text-zinc-500">{d.label}</span>}
                {d.is_external && (
                  <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-800">
                    External First
                  </span>
                )}
                <span className="text-[11px] text-zinc-400">
                  {formatBytes(d.free_bytes)} free / {formatBytes(d.total_bytes)}
                </span>
                {node.online && !isScanning && (
                  <button
                    type="button"
                    onClick={() => void handleScanAll(d.root)}
                    title={`Scan only ${d.root}`}
                    className="ml-1 rounded p-0.5 text-zinc-400 hover:bg-white hover:text-emerald-700"
                  >
                    <RefreshCw className="h-3 w-3" />
                  </button>
                )}
              </div>
            ))}
          </div>
        )}

        {/* Parallel Worker Live Status Banner */}
        {(isScanning || (node.scan_status === 'paused' && !node.online)) && (
          <div
            className={`mt-3 rounded-lg border p-3 ${
              isScanning
                ? 'border-amber-200 bg-amber-50/70 text-amber-900'
                : 'border-zinc-200 bg-zinc-50 text-zinc-700'
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex items-center gap-2 font-medium">
                {isScanning ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-amber-600" />
                ) : (
                  <HardDrive className="h-3.5 w-3.5 text-zinc-500" />
                )}
                <span>
                  {isScanning
                    ? 'Parallel workers scanning drives (external drives first, system/cache dirs skipped) — files appear live below'
                    : 'Node went offline mid-scan — all scanned folders & files remain saved below'}
                </span>
              </div>
              <span className="font-mono text-[11px]">
                {node.file_count.toLocaleString()} docs · {node.dir_count.toLocaleString()} folders ·{' '}
                {formatDurationMs(node.scan_progress?.elapsed_ms)}
              </span>
            </div>

            {isScanning && workers.length > 0 && (
              <div className="mt-2.5 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {workers.map((w) => (
                  <div
                    key={w.id}
                    className="rounded-md border border-amber-200/80 bg-white px-2.5 py-2 text-[11px]"
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-mono font-semibold text-zinc-900">
                        Worker #{w.id} · {w.drive}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          w.status === 'done'
                            ? 'bg-emerald-50 text-emerald-700'
                            : w.status === 'scanning'
                            ? 'bg-amber-100 text-amber-800'
                            : 'bg-zinc-100 text-zinc-600'
                        }`}
                      >
                        {w.priority} · {w.status}
                      </span>
                    </div>
                    <div className="mt-1 truncate font-mono text-[10px] text-zinc-500">
                      {w.current_path}
                    </div>
                    <div className="mt-1 flex justify-between text-[10px] text-zinc-400">
                      <span>{w.dirs_scanned.toLocaleString()} dirs</span>
                      <span>{w.files_found.toLocaleString()} docs</span>
                      <span>{formatDurationMs(w.elapsed_ms)}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Controls: View Switcher, Search Bar, Extension Pills, Drive Filter */}
      <div className="rounded-xl border border-zinc-200 bg-white p-3.5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="inline-flex rounded-lg border border-zinc-200 bg-zinc-50 p-0.5">
            <button
              type="button"
              onClick={() => setViewMode('files')}
              className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                viewMode === 'files'
                  ? 'bg-white text-zinc-900 shadow-sm'
                  : 'text-zinc-500 hover:text-zinc-900'
              }`}
            >
              All Documents ({node.file_count.toLocaleString()})
            </button>
            <button
              type="button"
              onClick={() => setViewMode('tree')}
              className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                viewMode === 'tree'
                  ? 'bg-white text-zinc-900 shadow-sm'
                  : 'text-zinc-500 hover:text-zinc-900'
              }`}
            >
              Folder Tree ({node.dir_count.toLocaleString()})
            </button>
            <button
              type="button"
              onClick={() => setViewMode('cmd')}
              className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition ${
                viewMode === 'cmd'
                  ? 'bg-white text-zinc-900 shadow-sm'
                  : 'text-zinc-500 hover:text-zinc-900'
              }`}
            >
              <Terminal className="h-3.5 w-3.5 text-emerald-600" /> CMD Terminal
            </button>
          </div>

          {viewMode === 'files' ? (
            <div className="flex flex-1 flex-wrap items-center justify-end gap-2">
              <div className="relative min-w-[220px] flex-1 sm:max-w-sm">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400" />
                <input
                  type="search"
                  value={searchQ}
                  onChange={(e) => setSearchQ(e.target.value)}
                  placeholder="Search filename or folder path..."
                  className="w-full rounded-lg border border-zinc-200 bg-white py-1.5 pl-8 pr-3 text-xs text-zinc-900 placeholder:text-zinc-400 focus:border-emerald-500 focus:outline-none focus:ring-2 focus:ring-emerald-500/15"
                />
              </div>

              <select
                value={driveFilter}
                onChange={(e) => setDriveFilter(e.target.value)}
                aria-label="Filter by drive"
                className="rounded-lg border border-zinc-200 bg-white px-2.5 py-1.5 text-xs text-zinc-700 focus:border-emerald-500 focus:outline-none"
              >
                <option value="">All Drives</option>
                {(node.drives || []).map((d) => (
                  <option key={d.root} value={d.root}>
                    {d.root} {d.label ? `(${d.label})` : ''}
                  </option>
                ))}
              </select>

              <button
                type="button"
                onClick={() => void handleMarkAllVisible()}
                disabled={files.length === 0}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 bg-white px-2.5 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-50 disabled:opacity-40"
              >
                <CheckSquare className="h-3.5 w-3.5 text-emerald-600" /> Mark Visible ({files.length})
              </button>
            </div>
          ) : (
            <div className="flex items-center gap-3">
              <label className="flex cursor-pointer items-center gap-2 text-xs text-zinc-600">
                <input
                  type="checkbox"
                  checked={onlyWithDocs}
                  onChange={(e) => setOnlyWithDocs(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-zinc-300 text-emerald-600 focus:ring-emerald-500"
                />
                Only show folders containing documents
              </label>
            </div>
          )}
        </div>

        {/* Extension Filter Pills in All Files mode */}
        {viewMode === 'files' && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5 border-t border-zinc-100 pt-2.5">
            {EXT_FILTERS.map((ef) => {
              const active = extFilter === ef.id
              const count =
                ef.id === ''
                  ? Object.values(extCounts).reduce((a, b) => a + b, 0)
                  : ef.id.split(',').reduce((acc, e) => acc + (extCounts[e] || 0), 0)
              return (
                <button
                  key={ef.id}
                  type="button"
                  onClick={() => setExtFilter(ef.id)}
                  className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium transition ${
                    active
                      ? 'bg-emerald-600 text-white'
                      : 'border border-zinc-200 bg-white text-zinc-600 hover:bg-zinc-50'
                  }`}
                >
                  <span>{ef.label}</span>
                  <span
                    className={`rounded-full px-1.5 text-[10px] ${
                      active ? 'bg-emerald-700 text-emerald-50' : 'bg-zinc-100 text-zinc-500'
                    }`}
                  >
                    {count}
                  </span>
                </button>
              )
            })}
          </div>
        )}
      </div>

      {/* Inline Selection Action Bar */}
      {visibleStagedCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-200 bg-emerald-50/70 px-4 py-2.5">
          <div className="flex items-center gap-2 text-xs font-medium text-emerald-900">
            <Archive className="h-4 w-4 text-emerald-700" />
            <span>
              {visibleStagedCount} visible file(s) marked ({stagedKeys.size} total in Backup Queue)
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() =>
                void onStageBatch(
                  files.filter((f) => stagedKeys.has(`${f.hostname}::${f.path}`)),
                  true
                )
              }
              className="rounded-lg border border-emerald-300 bg-white px-3 py-1.5 text-xs font-medium text-emerald-800 hover:bg-emerald-100"
            >
              Backup Marked to Vault
            </button>
            <button
              type="button"
              onClick={() =>
                void onDownloadZip(
                  files
                    .filter((f) => stagedKeys.has(`${f.hostname}::${f.path}`))
                    .map((f) => ({ hostname: f.hostname, path: f.path }))
                )
              }
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700"
            >
              <Download className="h-3.5 w-3.5" /> Download Marked (.zip)
            </button>
          </div>
        </div>
      )}

      {/* Main Content Area */}
      <div className="overflow-hidden rounded-xl border border-zinc-200 bg-white shadow-sm">
        {viewMode === 'files' ? (
          <div>
            {loadingFiles && files.length === 0 ? (
              <div className="flex items-center justify-center gap-2 py-12 text-xs text-zinc-400">
                <Loader2 className="h-4 w-4 animate-spin" /> Loading scanned files...
              </div>
            ) : files.length === 0 ? (
              <div className="py-12 text-center">
                <p className="text-sm font-medium text-zinc-700">
                  {isScanning
                    ? 'Workers are scanning drives — matching documents will appear here as soon as found.'
                    : 'No matching documents found yet.'}
                </p>
                <p className="mt-1 text-xs text-zinc-400">
                  Indexed types: .pdf, .doc, .docx, .xlsx, .jpg, .jpeg, .png, .mp4 (plus custom .txt notes)
                </p>
              </div>
            ) : (
              <div>
                {files.map((f) => renderFileRow(f, false))}
                {totalFiles > files.length && (
                  <div className="flex items-center justify-between border-t border-zinc-100 bg-zinc-50/70 px-4 py-3 text-xs text-zinc-500">
                    <span>
                      Showing {files.length.toLocaleString()} of {totalFiles.toLocaleString()} documents
                    </span>
                    <button
                      type="button"
                      onClick={() => setLimit((prev) => prev + 200)}
                      className="rounded-lg border border-zinc-200 bg-white px-3 py-1.5 font-medium text-zinc-700 hover:bg-zinc-50"
                    >
                      Load 200 More
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        ) : viewMode === 'tree' ? (
          <div>
            {rootDirs.length === 0 ? (
              <div className="py-12 text-center text-xs text-zinc-400">
                {isScanning
                  ? 'Drives are initializing — directory roots will appear momentarily...'
                  : 'No directories match the current filter.'}
              </div>
            ) : (
              <div>{rootDirs.map((d) => renderTreeBranch(d, 0))}</div>
            )}
          </div>
        ) : (
          <div className="p-4 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] font-medium text-zinc-500">Quick Checks:</span>
                {[
                  {
                    label: 'Battery % & Health',
                    cmd: 'wmic path Win32_Battery get EstimatedChargeRemaining,BatteryStatus,EstimatedRunTime',
                  },
                  {
                    label: 'Boot & OS',
                    cmd: 'systeminfo | findstr /B /C:"OS Name" /C:"System Boot Time"',
                  },
                  {
                    label: 'Disk Space',
                    cmd: 'wmic logicaldisk get caption,freespace,size',
                  },
                  {
                    label: 'Top Processes',
                    cmd: 'powershell -NoProfile -Command "Get-Process | Sort-Object CPU -Descending | Select-Object -First 10 Name,Id,CPU,@{N=\'MB\';E={[math]::Round($_.WorkingSet64/1MB,1)}} | Format-Table -AutoSize"',
                  },
                ].map((q) => (
                  <button
                    key={q.label}
                    type="button"
                    disabled={!node.online || cmdRunning}
                    onClick={() => void handleRunCmd(q.cmd)}
                    className="rounded-md border border-zinc-200 bg-zinc-50 px-2.5 py-1 text-[11px] font-medium text-zinc-700 hover:border-emerald-300 hover:bg-emerald-50 hover:text-emerald-800 disabled:opacity-40"
                  >
                    {q.label}
                  </button>
                ))}
              </div>
              {cmdLog.length > 0 && (
                <button
                  type="button"
                  onClick={() => setCmdLog([])}
                  className="text-xs text-zinc-400 hover:text-zinc-700"
                >
                  Clear Output
                </button>
              )}
            </div>

            <form
              onSubmit={(e) => {
                e.preventDefault()
                void handleRunCmd()
              }}
              className="flex flex-wrap gap-2"
            >
              <input
                type="text"
                value={cmdCwd}
                onChange={(e) => setCmdCwd(e.target.value)}
                placeholder="Working dir (optional, e.g. C:\Users)"
                className="w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-800 focus:border-emerald-500 focus:outline-none sm:w-60"
              />
              <input
                type="text"
                value={cmdInput}
                onChange={(e) => setCmdInput(e.target.value)}
                disabled={!node.online || cmdRunning}
                placeholder={
                  node.online
                    ? 'Enter Windows CMD command (e.g. dir, ipconfig, powercfg /batteryreport)...'
                    : 'Node is offline — CMD available when computer turns on'
                }
                className="min-w-[220px] flex-1 rounded-lg border border-zinc-200 bg-white px-3 py-2 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none disabled:bg-zinc-50"
              />
              <button
                type="submit"
                disabled={!node.online || cmdRunning || !cmdInput.trim()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                {cmdRunning ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Terminal className="h-3.5 w-3.5" />}
                Run CMD
              </button>
            </form>

            <div className="max-h-[420px] space-y-2 overflow-y-auto rounded-lg border border-zinc-200 bg-zinc-950 p-3 font-mono text-xs text-zinc-100">
              {cmdLog.length === 0 ? (
                <div className="py-6 text-center text-zinc-500">
                  Run any Windows <code className="text-emerald-400">cmd.exe</code> command on{' '}
                  <span className="text-zinc-300">{node.hostname}</span> above.
                </div>
              ) : (
                cmdLog.map((entry, idx) => (
                  <div key={idx} className="border-b border-zinc-800 pb-2.5 last:border-b-0 last:pb-0">
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                      <span className="text-emerald-400">
                        {entry.cwd}&gt; {entry.command}
                      </span>
                      <span className={entry.exit_code === 0 ? 'text-zinc-400' : 'text-red-400'}>
                        exit {entry.exit_code} · {entry.duration_ms}ms
                      </span>
                    </div>
                    {entry.stdout && (
                      <pre className="mt-1 whitespace-pre-wrap break-words text-[11px] text-zinc-200">
                        {entry.stdout}
                      </pre>
                    )}
                    {entry.stderr && (
                      <pre className="mt-1 whitespace-pre-wrap break-words text-[11px] text-red-400">
                        {entry.stderr}
                      </pre>
                    )}
                  </div>
                ))
              )}
            </div>
          </div>
        )}
      </div>

      <NoteModal
        open={noteOpen}
        hostname={node.hostname}
        initialDir={noteInitialDir}
        availableDirs={(node.drives || []).map((d) => d.root)}
        onClose={() => setNoteOpen(false)}
        onCreated={(savedPath) => {
          onToast('Custom .txt file written', savedPath, 'success')
          void loadFlatFiles()
          onRefreshNode()
        }}
        onError={(msg) => onToast('Failed to write .txt note', msg, 'error')}
      />
    </div>
  )
}
