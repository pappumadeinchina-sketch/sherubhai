import { Archive, Download, Loader2, ShieldCheck, Trash2, X } from 'lucide-react'
import { api } from '../api'
import type { StagedItem, ZipJob } from '../types'
import { formatBytes } from '../utils/format'
import { FileBadge } from './FileBadge'

interface Props {
  items: StagedItem[]
  zipJob: ZipJob | null
  onRemove: (item: StagedItem) => Promise<void>
  onClear: () => Promise<void>
  onDownloadZip: (items: Array<{ hostname: string; path: string }>) => Promise<void>
  onSyncAllVault: (items: StagedItem[]) => Promise<void>
}

export function StagedTab({
  items,
  zipJob,
  onRemove,
  onClear,
  onDownloadZip,
  onSyncAllVault,
}: Props) {
  const totalBytes = items.reduce((acc, it) => acc + (it.size || 0), 0)
  const cachedCount = items.filter((it) => it.vault_status === 'cached' || it.vault_file).length
  const onlineCount = items.filter((it) => Boolean(it.node_online)).length

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
              <Archive className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-zinc-900">
                Marked Files &amp; Batch ZIP Download
              </h2>
              <p className="mt-0.5 max-w-2xl text-xs text-zinc-500">
                <strong>What is Staging / Marking?</strong> Check any files while browsing your computers to queue them here.
                Click <strong>Download Marked (.zip)</strong> to bundle everything into one compressed ZIP archive — or click{' '}
                <strong>Backup to Server Vault</strong> so this server automatically grabs a safe copy whenever a battery-limited laptop turns on.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={items.length === 0}
              onClick={() => void onSyncAllVault(items)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs font-medium text-zinc-700 hover:bg-zinc-50 disabled:opacity-40"
            >
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" /> Backup to Server Vault
            </button>
            <button
              type="button"
              disabled={items.length === 0 || zipJob?.status === 'packing'}
              onClick={() =>
                void onDownloadZip(items.map((it) => ({ hostname: it.hostname, path: it.path })))
              }
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white shadow-sm hover:bg-emerald-700 disabled:opacity-40"
            >
              {zipJob?.status === 'packing' ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Download className="h-3.5 w-3.5" />
              )}
              Download Marked (.zip)
            </button>
            {items.length > 0 && (
              <button
                type="button"
                onClick={() => void onClear()}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs font-medium text-zinc-500 hover:bg-red-50 hover:text-red-600"
              >
                <Trash2 className="h-3.5 w-3.5" /> Clear
              </button>
            )}
          </div>
        </div>

        <div className="mt-4 flex flex-wrap gap-3 border-t border-zinc-100 pt-3 text-xs text-zinc-600">
          <span>
            <strong>{items.length}</strong> marked file(s)
          </span>
          <span>·</span>
          <span>
            Total size: <strong>{formatBytes(totalBytes)}</strong>
          </span>
          <span>·</span>
          <span>
            <strong>{cachedCount}</strong> cached in Server Vault (downloadable even when offline)
          </span>
          <span>·</span>
          <span>
            <strong>{onlineCount}</strong> currently reachable online
          </span>
        </div>

        {/* ZIP Packing Progress Banner */}
        {zipJob && (
          <div className="mt-3 rounded-lg border border-zinc-200 bg-zinc-50 p-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-medium text-zinc-800">
                {zipJob.status === 'packing' && <Loader2 className="h-3.5 w-3.5 animate-spin text-emerald-600" />}
                <span>
                  {zipJob.status === 'packing'
                    ? `Compressing ${zipJob.done}/${zipJob.total}: ${zipJob.current_file}`
                    : zipJob.status === 'ready'
                    ? `ZIP ready (${zipJob.packed}/${zipJob.total} files · ${formatBytes(zipJob.zip_bytes)})`
                    : `ZIP failed: ${zipJob.error}`}
                </span>
              </div>
              {zipJob.status === 'ready' && (
                <a
                  href={api.zipDownloadUrl(zipJob.job_id)}
                  download
                  className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-700"
                >
                  <Download className="h-3 w-3" /> Save .zip Again
                </a>
              )}
            </div>
            {zipJob.skipped.length > 0 && (
              <div className="mt-1.5 text-[11px] text-amber-700">
                Skipped {zipJob.skipped.length} offline/unavailable file(s):{' '}
                {zipJob.skipped.map((s) => `${s.hostname}: ${s.path}`).join(', ')}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Staged List */}
      <div className="overflow-hidden rounded-xl border border-zinc-200 bg-white shadow-sm">
        {items.length === 0 ? (
          <div className="py-12 text-center">
            <p className="text-sm font-medium text-zinc-700">No files marked yet</p>
            <p className="mt-1 text-xs text-zinc-400">
              Open any computer and check the box next to PDFs, Word docs, Excel sheets, images, or videos to mark them for ZIP download or Vault backup.
            </p>
          </div>
        ) : (
          items.map((it) => {
            const isVault = it.vault_status === 'cached' || Boolean(it.vault_file)
            const online = Boolean(it.node_online)
            return (
              <div
                key={`${it.hostname}::${it.path}`}
                className="flex items-center justify-between gap-3 border-b border-zinc-100 px-4 py-2.5 hover:bg-zinc-50"
              >
                <div className="flex min-w-0 flex-1 items-center gap-3">
                  <FileBadge ext={it.ext} />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="truncate text-xs font-medium text-zinc-900">{it.name}</span>
                      <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-[10px] text-zinc-700">
                        {it.hostname}
                      </span>
                      {isVault ? (
                        <span className="inline-flex items-center gap-1 rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                          <ShieldCheck className="h-3 w-3" />{' '}
                          {it.vault_file?.startsWith('b2:') ? 'In Backblaze B2' : 'In Server Vault'}
                        </span>
                      ) : it.vault_status === 'pulling' ? (
                        <span className="inline-flex items-center gap-1 rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-700">
                          <Loader2 className="h-3 w-3 animate-spin" /> Backing up...
                        </span>
                      ) : online ? (
                        <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                          Online
                        </span>
                      ) : (
                        <span className="rounded bg-red-50 px-1.5 py-0.5 text-[10px] font-medium text-red-700">
                          Offline {it.auto_vault ? '· Auto-vault on connect' : ''}
                        </span>
                      )}
                    </div>
                    <div className="truncate font-mono text-[11px] text-zinc-400">{it.path}</div>
                  </div>
                </div>

                <div className="flex shrink-0 items-center gap-2">
                  <span className="text-xs text-zinc-500">{formatBytes(it.size)}</span>
                  {(online || isVault) && (
                    <a
                      href={api.downloadFileUrl(it.hostname, it.path)}
                      download={it.name}
                      className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:border-emerald-300 hover:text-emerald-700"
                    >
                      <Download className="h-3 w-3" /> Download
                    </a>
                  )}
                  <button
                    type="button"
                    onClick={() => void onRemove(it)}
                    aria-label="Remove from marked list"
                    className="rounded p-1 text-zinc-400 hover:bg-zinc-100 hover:text-red-600"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
              </div>
            )
          })
        )}
      </div>
    </div>
  )
}
