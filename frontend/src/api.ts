import type {
  B2FileEntry,
  B2Status,
  DirectoryEntry,
  FileEntry,
  NodeRecord,
  StagedItem,
  SystemInfo,
  ZipJob,
} from './types'

async function reqJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, init)
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`
    try {
      const data = await resp.json()
      msg = data.detail || data.error || msg
    } catch {
      // ignore parse failure
    }
    throw new Error(msg)
  }
  return resp.json() as Promise<T>
}

export const api = {
  getSystemInfo(): Promise<SystemInfo> {
    return reqJson('/api/system/info')
  },

  rotateToken(): Promise<{ token: string }> {
    return reqJson('/api/system/rotate-token', { method: 'POST' })
  },

  updateSettings(patch: {
    skip_entire_windows_dir?: boolean
    skip_app_and_program_dirs?: boolean
  }): Promise<{ skip_entire_windows_dir: boolean; skip_app_and_program_dirs: boolean }> {
    return reqJson('/api/system/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    })
  },

  listNodes(): Promise<{ nodes: NodeRecord[] }> {
    return reqJson('/api/nodes')
  },

  getNode(hostname: string): Promise<{ node: NodeRecord }> {
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}`)
  },

  deleteNode(hostname: string): Promise<{ ok: boolean }> {
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}`, { method: 'DELETE' })
  },

  startScan(hostname: string, drive?: string): Promise<{ ok: boolean }> {
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}/scan`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(drive ? { drive } : {}),
    })
  },

  stopScan(hostname: string): Promise<{ ok: boolean }> {
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}/scan/stop`, { method: 'POST' })
  },

  getTree(
    hostname: string,
    parent: string,
    onlyWithDocs: boolean
  ): Promise<{ parent: string; directories: DirectoryEntry[]; files: FileEntry[] }> {
    const qs = new URLSearchParams({
      parent,
      only_with_docs: onlyWithDocs ? 'true' : 'false',
    })
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}/tree?${qs}`)
  },

  searchDirs(hostname: string, q: string): Promise<{ directories: DirectoryEntry[] }> {
    const qs = new URLSearchParams({ q, limit: '80' })
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}/dirs?${qs}`)
  },

  queryFiles(params: {
    hostname?: string
    q?: string
    ext?: string
    drive?: string
    notes_only?: boolean
    limit?: number
    offset?: number
  }): Promise<{ total: number; items: FileEntry[]; ext_counts: Record<string, number> }> {
    const qs = new URLSearchParams()
    if (params.hostname) qs.set('hostname', params.hostname)
    if (params.q) qs.set('q', params.q)
    if (params.ext) qs.set('ext', params.ext)
    if (params.drive) qs.set('drive', params.drive)
    if (params.notes_only) qs.set('notes_only', 'true')
    qs.set('limit', String(params.limit ?? 150))
    qs.set('offset', String(params.offset ?? 0))
    return reqJson(`/api/files?${qs}`)
  },

  downloadFileUrl(hostname: string, path: string): string {
    const qs = new URLSearchParams({ path })
    return `/api/nodes/${encodeURIComponent(hostname)}/download?${qs}`
  },

  createNote(
    hostname: string,
    payload: { dir_path: string; filename: string; content: string; append_timestamp: boolean }
  ): Promise<{ ok: boolean; path: string; size: number; file: FileEntry }> {
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}/create-note`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
  },

  uploadFile(
    hostname: string,
    dirPath: string,
    file: File,
    onProgress?: (pct: number) => void
  ): Promise<{ ok: boolean; path: string; size: number; file: FileEntry }> {
    return new Promise((resolve, reject) => {
      const qs = new URLSearchParams({
        dir_path: dirPath,
        filename: file.name,
        create_dir: 'true',
      })
      const xhr = new XMLHttpRequest()
      xhr.open('POST', `/api/nodes/${encodeURIComponent(hostname)}/upload?${qs}`)
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable && onProgress) {
          onProgress(Math.round((ev.loaded / ev.total) * 100))
        }
      }
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText))
          } catch {
            reject(new Error('Invalid server response'))
          }
        } else {
          try {
            const err = JSON.parse(xhr.responseText)
            reject(new Error(err.detail || `Upload failed (${xhr.status})`))
          } catch {
            reject(new Error(`Upload failed (${xhr.status})`))
          }
        }
      }
      xhr.onerror = () => reject(new Error('Network error during upload'))
      xhr.send(file)
    })
  },

  listStaged(hostname?: string): Promise<{ items: StagedItem[] }> {
    const qs = hostname ? `?hostname=${encodeURIComponent(hostname)}` : ''
    return reqJson(`/api/staged${qs}`)
  },

  stageItems(
    items: Array<{ hostname: string; path: string; name?: string; ext?: string; size?: number }>,
    autoVault = false
  ): Promise<{ items: StagedItem[] }> {
    return reqJson('/api/staged', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items, auto_vault: autoVault }),
    })
  },

  unstageItems(items: Array<{ hostname: string; path: string }>): Promise<{ items: StagedItem[] }> {
    return reqJson('/api/staged/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    })
  },

  clearStaged(hostname?: string): Promise<{ ok: boolean }> {
    const qs = hostname ? `?hostname=${encodeURIComponent(hostname)}` : ''
    return reqJson(`/api/staged${qs}`, { method: 'DELETE' })
  },

  syncStagedToVault(
    items: Array<{ hostname: string; path: string; name?: string; ext?: string; size?: number }>
  ): Promise<{ ok: boolean; queued_hosts: string[] }> {
    return reqJson('/api/staged/sync-vault', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items, auto_vault: true }),
    })
  },

  startZipDownload(items: Array<{ hostname: string; path: string }>): Promise<{ job: ZipJob }> {
    return reqJson('/api/nodes/download-zip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    })
  },

  getZipJob(jobId: string): Promise<{ job: ZipJob }> {
    return reqJson(`/api/jobs/${encodeURIComponent(jobId)}`)
  },

  zipDownloadUrl(jobId: string): string {
    return `/api/jobs/${encodeURIComponent(jobId)}/download`
  },

  getB2Status(): Promise<B2Status> {
    return reqJson('/api/b2/status')
  },

  listB2Files(prefix = ''): Promise<{ configured: boolean; bucket_name?: string; files: B2FileEntry[] }> {
    const qs = new URLSearchParams({ prefix, limit: '200' })
    return reqJson(`/api/b2/files?${qs}`)
  },

  uploadToB2(
    file: File,
    prefix: string,
    onProgress?: (pct: number) => void
  ): Promise<{ ok: boolean; file_name: string; file_id: string; size: number }> {
    return new Promise((resolve, reject) => {
      const qs = new URLSearchParams({ filename: file.name, prefix })
      const xhr = new XMLHttpRequest()
      xhr.open('POST', `/api/b2/upload?${qs}`)
      xhr.upload.onprogress = (ev) => {
        if (ev.lengthComputable && onProgress) {
          onProgress(Math.round((ev.loaded / ev.total) * 100))
        }
      }
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(xhr.responseText))
          } catch {
            reject(new Error('Invalid server response'))
          }
        } else {
          try {
            const err = JSON.parse(xhr.responseText)
            reject(new Error(err.detail || `B2 upload failed (${xhr.status})`))
          } catch {
            reject(new Error(`B2 upload failed (${xhr.status})`))
          }
        }
      }
      xhr.onerror = () => reject(new Error('Network error during Backblaze B2 upload'))
      xhr.send(file)
    })
  },

  b2DownloadUrl(key: string): string {
    const qs = new URLSearchParams({ key })
    return `/api/b2/download?${qs}`
  },

  deleteB2File(key: string, fileId: string): Promise<{ ok: boolean }> {
    const qs = new URLSearchParams({ key, file_id: fileId })
    return reqJson(`/api/b2/file?${qs}`, { method: 'DELETE' })
  },

  runCmd(
    hostname: string,
    command: string,
    cwd = '',
    timeout_sec = 30
  ): Promise<{
    ok: boolean
    exit_code: number
    duration_ms: number
    cwd: string
    stdout: string
    stderr: string
  }> {
    return reqJson(`/api/nodes/${encodeURIComponent(hostname)}/cmd`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command, cwd, timeout_sec }),
    })
  },
}
