import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Archive,
  ChevronRight,
  Clock,
  Download,
  HardDrive,
  HelpCircle,
  Loader2,
  Monitor,
  RefreshCw,
  Search,
  Server,
  Trash2,
  UploadCloud,
} from 'lucide-react'
import { api } from './api'
import { FileBadge } from './components/FileBadge'
import { HelpTab } from './components/HelpTab'
import { NodeDetail } from './components/NodeDetail'
import { StagedTab } from './components/StagedTab'
import { ToastContainer } from './components/ToastContainer'
import { UploadTab } from './components/UploadTab'
import type { FileEntry, NodeRecord, StagedItem, ToastMessage, ZipJob } from './types'
import { formatBytes, formatRelativeTime } from './utils/format'

type MainTab = 'computers' | 'staged' | 'upload' | 'help'

export function App() {
  const [tab, setTab] = useState<MainTab>('computers')
  const [nodes, setNodes] = useState<NodeRecord[]>([])
  const [loadingNodes, setLoadingNodes] = useState(true)
  const [selectedHostname, setSelectedHostname] = useState<string | null>(null)
  const [staged, setStaged] = useState<StagedItem[]>([])
  const [zipJob, setZipJob] = useState<ZipJob | null>(null)
  const [scanTick, setScanTick] = useState(0)
  const [wsConnected, setWsConnected] = useState(false)
  const [toasts, setToasts] = useState<ToastMessage[]>([])

  // Global cross-node search when on Computers overview
  const [globalQuery, setGlobalQuery] = useState('')
  const [globalResults, setGlobalResults] = useState<FileEntry[]>([])
  const [globalTotal, setGlobalTotal] = useState(0)

  // Prefill upload target when jumping from a folder
  const [uploadTargetHost, setUploadTargetHost] = useState('')
  const [uploadTargetDir, setUploadTargetDir] = useState('')

  const lastAutoDownloadedZipRef = useRef<string>('')

  const addToast = useCallback(
    (title: string, detail?: string, tone: 'success' | 'error' | 'info' = 'info') => {
      const id = `${title}::${detail || ''}`
      setToasts((prev) => {
        const filtered = prev.filter((t) => t.id !== id)
        return [{ id, title, detail, tone }, ...filtered].slice(0, 4)
      })
      setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.id !== id))
      }, 4500)
    },
    []
  )

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id))
  }, [])

  const fetchNodes = useCallback(async () => {
    try {
      const res = await api.listNodes()
      setNodes(res.nodes)
    } catch {
      // silent on poll
    } finally {
      setLoadingNodes(false)
    }
  }, [])

  const fetchStaged = useCallback(async () => {
    try {
      const res = await api.listStaged()
      setStaged(res.items)
    } catch {
      // ignore
    }
  }, [])

  useEffect(() => {
    void fetchNodes()
    void fetchStaged()
  }, [fetchNodes, fetchStaged])

  // Global search effect
  useEffect(() => {
    if (!globalQuery.trim() || selectedHostname) {
      setGlobalResults([])
      setGlobalTotal(0)
      return
    }
    const t = setTimeout(async () => {
      try {
        const res = await api.queryFiles({ q: globalQuery.trim(), limit: 60 })
        setGlobalResults(res.items)
        setGlobalTotal(res.total)
      } catch {
        // ignore
      }
    }, 180)
    return () => clearTimeout(t)
  }, [globalQuery, selectedHostname, scanTick])

  // Live WebSocket subscription
  useEffect(() => {
    let closed = false
    let ws: WebSocket | null = null
    let reconnectTimer: number | undefined

    const connect = () => {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      ws = new WebSocket(`${proto}//${window.location.host}/ws/ui`)

      ws.onopen = () => setWsConnected(true)
      ws.onclose = () => {
        setWsConnected(false)
        if (!closed) {
          reconnectTimer = window.setTimeout(connect, 2500)
        }
      }
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data)
          if (msg.type === 'node_status') {
            const updated: NodeRecord = msg.data
            setNodes((prev) => {
              const idx = prev.findIndex((n) => n.hostname === updated.hostname)
              if (idx === -1) return [updated, ...prev]
              const copy = [...prev]
              copy[idx] = updated
              return copy
            })
          } else if (msg.type === 'node_removed') {
            const h = msg.data?.hostname
            setNodes((prev) => prev.filter((n) => n.hostname !== h))
            if (selectedHostname === h) setSelectedHostname(null)
          } else if (msg.type === 'scan_progress') {
            const { hostname, drives, scan_progress } = msg.data || {}
            setNodes((prev) =>
              prev.map((n) =>
                n.hostname === hostname
                  ? {
                      ...n,
                      drives: drives || n.drives,
                      scan_progress: scan_progress || n.scan_progress,
                    }
                  : n
              )
            )
          } else if (msg.type === 'scan_delta') {
            const d = msg.data || {}
            setNodes((prev) =>
              prev.map((n) =>
                n.hostname === d.hostname
                  ? {
                      ...n,
                      file_count: d.file_count ?? n.file_count,
                      dir_count: d.dir_count ?? n.dir_count,
                      total_bytes: d.total_bytes ?? n.total_bytes,
                      scan_progress: d.scan_progress ?? n.scan_progress,
                    }
                  : n
              )
            )
            setScanTick((t) => t + 1)
          } else if (msg.type === 'file_added') {
            setScanTick((t) => t + 1)
            void fetchNodes()
          } else if (msg.type === 'staged_updated' || msg.type === 'vault_progress') {
            void fetchStaged()
            setScanTick((t) => t + 1)
          } else if (msg.type === 'zip_progress') {
            const job: ZipJob = msg.data
            setZipJob(job)
            if (job.status === 'ready' && lastAutoDownloadedZipRef.current !== job.job_id) {
              lastAutoDownloadedZipRef.current = job.job_id
              const a = document.createElement('a')
              a.href = api.zipDownloadUrl(job.job_id)
              a.download = `marked-assets-${job.job_id.slice(0, 6)}.zip`
              document.body.appendChild(a)
              a.click()
              a.remove()
              addToast('ZIP archive ready', `Downloading ${job.packed} file(s)`, 'success')
            } else if (job.status === 'error') {
              addToast('ZIP archive failed', job.error || undefined, 'error')
            }
          }
        } catch {
          // ignore malformed WS frames
        }
      }
    }

    connect()
    return () => {
      closed = true
      if (reconnectTimer) clearTimeout(reconnectTimer)
      if (ws) ws.close()
    }
  }, [addToast, fetchNodes, fetchStaged, selectedHostname])

  const stagedKeys = useMemo(() => {
    const s = new Set<string>()
    for (const it of staged) s.add(`${it.hostname}::${it.path}`)
    return s
  }, [staged])

  const selectedNode = useMemo(
    () => nodes.find((n) => n.hostname === selectedHostname) || null,
    [nodes, selectedHostname]
  )

  const onlineCount = nodes.filter((n) => n.online).length

  const handleToggleStage = async (file: FileEntry) => {
    const key = `${file.hostname}::${file.path}`
    try {
      if (stagedKeys.has(key)) {
        const res = await api.unstageItems([{ hostname: file.hostname, path: file.path }])
        setStaged(res.items)
      } else {
        const res = await api.stageItems(
          [
            {
              hostname: file.hostname,
              path: file.path,
              name: file.name,
              ext: file.ext,
              size: file.size,
            },
          ],
          false
        )
        setStaged(res.items)
      }
    } catch (err) {
      addToast('Could not update marked files', err instanceof Error ? err.message : undefined, 'error')
    }
  }

  const handleStageBatch = async (filesToMark: FileEntry[], autoVault = false) => {
    try {
      const payload = filesToMark.map((f) => ({
        hostname: f.hostname,
        path: f.path,
        name: f.name,
        ext: f.ext,
        size: f.size,
      }))
      if (autoVault) {
        await api.syncStagedToVault(payload)
        await fetchStaged()
        addToast('Vault backup queued', `${filesToMark.length} file(s) scheduled for Server Vault`, 'success')
      } else {
        const res = await api.stageItems(payload, false)
        setStaged(res.items)
        addToast('Files marked', `${filesToMark.length} file(s) added to Marked Backup`, 'success')
      }
    } catch (err) {
      addToast('Failed to mark files', err instanceof Error ? err.message : undefined, 'error')
    }
  }

  const handleStartZip = async (items: Array<{ hostname: string; path: string }>) => {
    if (items.length === 0) return
    try {
      const res = await api.startZipDownload(items)
      setZipJob(res.job)
      addToast('Preparing ZIP archive...', `Bundling ${items.length} file(s)`, 'info')
    } catch (err) {
      addToast('ZIP download failed', err instanceof Error ? err.message : undefined, 'error')
    }
  }

  const handleDeleteOfflineNode = async (hostname: string, e: React.MouseEvent) => {
    e.stopPropagation()
    try {
      await api.deleteNode(hostname)
      addToast('Node removed', hostname, 'info')
      void fetchNodes()
      void fetchStaged()
    } catch (err) {
      addToast('Could not remove node', err instanceof Error ? err.message : undefined, 'error')
    }
  }

  return (
    <div className="flex min-h-screen flex-col bg-white text-zinc-900">
      <ToastContainer toasts={toasts} onDismiss={dismissToast} />

      {/* Top Sticky Header */}
      <header className="sticky top-0 z-40 border-b border-zinc-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <button
            type="button"
            onClick={() => {
              setTab('computers')
              setSelectedHostname(null)
            }}
            className="flex items-center gap-3 text-left"
          >
            <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-emerald-200 bg-emerald-50 text-emerald-600">
              <Monitor className="h-5 w-5" />
            </div>
            <div>
              <div className="text-sm font-semibold text-zinc-900">Asset Inventory</div>
              <div className="text-xs text-zinc-500">
                browse, stage, upload &amp; download documents across your computers
              </div>
            </div>
          </button>

          {/* Always-visible Navigation Tabs */}
          <nav className="flex flex-wrap items-center gap-1 rounded-xl border border-zinc-200 bg-zinc-50 p-1">
            <button
              type="button"
              onClick={() => setTab('computers')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                tab === 'computers'
                  ? 'bg-white text-zinc-900 shadow-sm'
                  : 'text-zinc-600 hover:text-zinc-900'
              }`}
            >
              <Server className="h-3.5 w-3.5 text-emerald-600" />
              <span>Computers</span>
              <span className="rounded-full bg-zinc-100 px-1.5 py-0.5 text-[10px] font-semibold text-zinc-700">
                {onlineCount}/{nodes.length}
              </span>
            </button>

            <button
              type="button"
              onClick={() => setTab('staged')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                tab === 'staged'
                  ? 'bg-white text-zinc-900 shadow-sm'
                  : 'text-zinc-600 hover:text-zinc-900'
              }`}
            >
              <Archive className="h-3.5 w-3.5 text-emerald-600" />
              <span>Marked / ZIP</span>
              {staged.length > 0 && (
                <span className="rounded-full bg-emerald-600 px-1.5 py-0.5 text-[10px] font-semibold text-white">
                  {staged.length}
                </span>
              )}
            </button>

            <button
              type="button"
              onClick={() => setTab('upload')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                tab === 'upload'
                  ? 'bg-white text-zinc-900 shadow-sm'
                  : 'text-zinc-600 hover:text-zinc-900'
              }`}
            >
              <UploadCloud className="h-3.5 w-3.5 text-emerald-600" />
              <span>Upload</span>
            </button>

            <button
              type="button"
              onClick={() => setTab('help')}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                tab === 'help'
                  ? 'bg-white text-zinc-900 shadow-sm'
                  : 'text-zinc-600 hover:text-zinc-900'
              }`}
            >
              <HelpCircle className="h-3.5 w-3.5 text-emerald-600" />
              <span>Connect / Help</span>
            </button>
          </nav>

          {/* Status & Refresh */}
          <div className="flex items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium ${
                wsConnected
                  ? 'border-emerald-200 bg-emerald-50 text-emerald-700'
                  : 'border-zinc-200 bg-zinc-50 text-zinc-500'
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${wsConnected ? 'bg-emerald-500' : 'bg-zinc-400'}`}
              />
              {wsConnected ? 'Live' : 'Connecting'}
            </span>
            <button
              type="button"
              onClick={() => void fetchNodes()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
            >
              <RefreshCw className="h-3.5 w-3.5" /> Refresh
            </button>
          </div>
        </div>
      </header>

      {/* Main Content */}
      <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6">
        {tab === 'computers' && selectedNode && (
          <NodeDetail
            node={selectedNode}
            stagedKeys={stagedKeys}
            scanTick={scanTick}
            onBack={() => setSelectedHostname(null)}
            onRefreshNode={() => void fetchNodes()}
            onToggleStage={handleToggleStage}
            onStageBatch={handleStageBatch}
            onDownloadZip={handleStartZip}
            onOpenUploadForDir={(host, dir) => {
              setUploadTargetHost(host)
              setUploadTargetDir(dir)
              setTab('upload')
            }}
            onToast={addToast}
          />
        )}

        {tab === 'computers' && !selectedNode && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h1 className="text-lg font-semibold text-zinc-900">Computers</h1>
                <p className="text-xs text-zinc-500">
                  Click any computer to browse its directory tree, search files, download documents, or write .txt notes.
                </p>
              </div>

              <div className="relative w-full sm:w-80">
                <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400" />
                <input
                  type="search"
                  value={globalQuery}
                  onChange={(e) => setGlobalQuery(e.target.value)}
                  placeholder="Search files across all computers..."
                  className="w-full rounded-lg border border-zinc-200 bg-white py-2 pl-9 pr-3 text-xs text-zinc-900 placeholder:text-zinc-400 focus:border-emerald-500 focus:outline-none focus:ring-2 focus:ring-emerald-500/15"
                />
              </div>
            </div>

            {/* Global Search Results */}
            {globalQuery.trim() && (
              <div className="overflow-hidden rounded-xl border border-zinc-200 bg-white shadow-sm">
                <div className="flex items-center justify-between border-b border-zinc-100 bg-zinc-50/70 px-4 py-2.5 text-xs font-medium text-zinc-700">
                  <span>
                    Search results for &ldquo;{globalQuery}&rdquo; ({globalTotal} matching document(s))
                  </span>
                  <button
                    type="button"
                    onClick={() => setGlobalQuery('')}
                    className="text-zinc-500 hover:text-zinc-900"
                  >
                    Clear Search
                  </button>
                </div>
                {globalResults.length === 0 ? (
                  <div className="py-8 text-center text-xs text-zinc-400">
                    No matching PDF, Word, Excel, image, MP4, or note files across saved computers.
                  </div>
                ) : (
                  <div>
                    {globalResults.map((f) => (
                      <div
                        key={`${f.hostname}::${f.path}`}
                        className="flex items-center justify-between gap-3 border-b border-zinc-100 px-4 py-2.5 hover:bg-zinc-50"
                      >
                        <div className="flex min-w-0 flex-1 items-center gap-3">
                          <FileBadge ext={f.ext} />
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-2">
                              <span className="truncate text-xs font-medium text-zinc-900">{f.name}</span>
                              <button
                                type="button"
                                onClick={() => setSelectedHostname(f.hostname)}
                                className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-[10px] text-zinc-700 hover:bg-emerald-50 hover:text-emerald-700"
                              >
                                {f.hostname}
                              </button>
                            </div>
                            <div className="truncate font-mono text-[11px] text-zinc-400">{f.path}</div>
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-2">
                          <span className="text-xs text-zinc-500">{formatBytes(f.size)}</span>
                          <a
                            href={api.downloadFileUrl(f.hostname, f.path)}
                            download={f.name}
                            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:border-emerald-300 hover:text-emerald-700"
                          >
                            <Download className="h-3 w-3" /> Download
                          </a>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* Computers Card Grid */}
            {loadingNodes ? (
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {[1, 2, 3].map((i) => (
                  <div
                    key={i}
                    className="h-44 animate-pulse rounded-xl border border-zinc-200 bg-zinc-50/70 p-4"
                  />
                ))}
              </div>
            ) : nodes.length === 0 ? (
              <div className="rounded-xl border border-zinc-200 bg-zinc-50/50 p-10 text-center">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl border border-emerald-200 bg-emerald-50 text-emerald-600">
                  <Monitor className="h-6 w-6" />
                </div>
                <h2 className="mt-3 text-sm font-semibold text-zinc-900">No computers connected yet</h2>
                <p className="mx-auto mt-1 max-w-md text-xs text-zinc-500">
                  Open the Connect / Help tab to copy the single-line CMD or PowerShell command and connect your first PC in seconds.
                </p>
                <button
                  type="button"
                  onClick={() => setTab('help')}
                  className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-700"
                >
                  Open Connect / Help
                </button>
              </div>
            ) : (
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {nodes.map((node) => {
                  const scanning = node.online && node.scan_status === 'scanning'
                  return (
                    <div
                      key={node.hostname}
                      onClick={() => setSelectedHostname(node.hostname)}
                      className="group cursor-pointer rounded-xl border border-zinc-200 bg-white p-4 shadow-sm transition hover:border-emerald-300 hover:shadow-md"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-3">
                          <div
                            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border ${
                              node.online
                                ? 'border-emerald-200 bg-emerald-50 text-emerald-600'
                                : 'border-red-200 bg-red-50 text-red-500'
                            }`}
                          >
                            <Server className="h-5 w-5" />
                          </div>
                          <div className="min-w-0">
                            <div className="flex items-center gap-2">
                              <span className="truncate font-mono text-sm font-semibold text-zinc-900">
                                {node.hostname}
                              </span>
                              <span
                                className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                  node.online
                                    ? 'bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-200'
                                    : 'bg-red-50 text-red-700 ring-1 ring-inset ring-red-200'
                                }`}
                              >
                                <span
                                  className={`h-1.5 w-1.5 rounded-full ${
                                    node.online ? 'bg-emerald-500' : 'bg-red-500'
                                  }`}
                                />
                                {node.online ? 'online' : 'offline'}
                              </span>
                            </div>
                            <p className="mt-0.5 truncate text-xs text-zinc-500">
                              {node.os_info || 'Windows'}
                            </p>
                          </div>
                        </div>

                        {!node.online && (
                          <button
                            type="button"
                            onClick={(e) => void handleDeleteOfflineNode(node.hostname, e)}
                            title="Remove offline node record"
                            className="rounded p-1 text-zinc-300 hover:bg-red-50 hover:text-red-600"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        )}
                      </div>

                      <div className="mt-3 flex flex-wrap items-center gap-3 text-xs text-zinc-500">
                        <span className="inline-flex items-center gap-1">
                          <HardDrive className="h-3.5 w-3.5" /> {node.drives?.length || 0} drive(s)
                        </span>
                        <span className="inline-flex items-center gap-1">
                          <Clock className="h-3.5 w-3.5" /> {formatRelativeTime(node.last_seen)}
                        </span>
                      </div>

                      <div className="mt-2.5 flex flex-wrap items-center gap-2 text-xs">
                        <span className="rounded bg-zinc-100 px-2 py-0.5 font-medium text-zinc-800">
                          {node.file_count.toLocaleString()} documents
                        </span>
                        <span className="rounded bg-zinc-100 px-2 py-0.5 text-zinc-600">
                          {node.dir_count.toLocaleString()} folders
                        </span>
                        <span className="text-zinc-400">{formatBytes(node.total_bytes)}</span>
                      </div>

                      {scanning && (
                        <div className="mt-3 flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] font-medium text-amber-800">
                          <Loader2 className="h-3 w-3 animate-spin text-amber-600" />
                          <span className="truncate">
                            Scanning in parallel ({node.scan_progress?.workers?.length || 1} workers)...
                          </span>
                        </div>
                      )}

                      <div className="mt-3 flex items-center justify-between border-t border-zinc-100 pt-2.5 text-xs">
                        <span className="text-zinc-400">
                          {node.online ? 'ready to manage' : 'cached index available'}
                        </span>
                        <span className="inline-flex items-center gap-1 font-semibold text-emerald-700 group-hover:translate-x-0.5 transition">
                          Open <ChevronRight className="h-3.5 w-3.5" />
                        </span>
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        )}

        {tab === 'staged' && (
          <StagedTab
            items={staged}
            zipJob={zipJob}
            onRemove={async (item) => {
              const res = await api.unstageItems([{ hostname: item.hostname, path: item.path }])
              setStaged(res.items)
            }}
            onClear={async () => {
              await api.clearStaged()
              setStaged([])
            }}
            onDownloadZip={handleStartZip}
            onSyncAllVault={async (items) => {
              await api.syncStagedToVault(
                items.map((it) => ({
                  hostname: it.hostname,
                  path: it.path,
                  name: it.name,
                  ext: it.ext,
                  size: it.size,
                }))
              )
              await fetchStaged()
              addToast('Server Vault backup started', 'Online files are pulling to Vault now.', 'success')
            }}
          />
        )}

        {tab === 'upload' && (
          <UploadTab
            nodes={nodes}
            initialHost={uploadTargetHost}
            initialDir={uploadTargetDir}
            onUploaded={() => {
              void fetchNodes()
              setScanTick((t) => t + 1)
            }}
            onToast={addToast}
          />
        )}

        {tab === 'help' && <HelpTab onToast={addToast} />}
      </main>

      {/* Clean Footer */}
      <footer className="border-t border-zinc-200 bg-zinc-50">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-2 px-4 py-3 text-xs text-zinc-500 sm:px-6">
          <span>
            documents: PDF · DOC · DOCX · XLSX · JPG · PNG · MP4 · direct &amp; ZIP download · upload · custom .txt notes
          </span>
          <span>parallel multi-worker scan · external drives first · system &amp; cache dirs skipped</span>
        </div>
      </footer>
    </div>
  )
}

export default App
