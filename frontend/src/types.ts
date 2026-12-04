export interface DriveInfo {
  root: string
  label: string
  drive_type: string
  is_external: boolean
  is_system: boolean
  priority: number
  total_bytes: number
  free_bytes: number
}

export interface WorkerProgress {
  id: number
  drive: string
  priority: string
  status: string
  current_path: string
  dirs_scanned: number
  files_found: number
  elapsed_ms: number
}

export interface ScanProgress {
  running?: boolean
  scan_gen?: number
  dirs_scanned?: number
  files_found?: number
  elapsed_ms?: number
  workers?: WorkerProgress[]
}

export interface NodeRecord {
  hostname: string
  os_info: string
  ps_version: string
  local_ip: string
  drives: DriveInfo[]
  online: boolean
  scan_status: 'idle' | 'scanning' | 'completed' | 'paused' | 'error'
  scan_gen: number
  scan_started_at: number
  scan_updated_at: number
  scan_progress: ScanProgress
  last_seen: number
  created_at: number
  file_count: number
  total_bytes: number
  dir_count: number
}

export interface DirectoryEntry {
  path: string
  parent_path: string
  name: string
  drive: string
  depth: number
  direct_doc_count: number
  subtree_doc_count: number
}

export interface FileEntry {
  hostname: string
  drive: string
  dir_path: string
  path: string
  name: string
  ext: string
  size: number
  mtime: number
  is_note: number
  vault_file: string
  vault_synced_at: number
  is_staged?: number
}

export interface StagedItem {
  id: number
  hostname: string
  path: string
  name: string
  ext: string
  size: number
  auto_vault: number
  vault_status: string
  vault_file: string
  last_error: string
  added_at: number
  node_online: boolean | number
}

export interface ZipJob {
  job_id: string
  status: 'queued' | 'packing' | 'ready' | 'error'
  total: number
  done: number
  packed: number
  skipped: Array<{ hostname: string; path: string; reason: string }>
  current_file: string
  zip_bytes: number
  error: string | null
}

export interface B2Status {
  configured: boolean
  has_key_id: boolean
  has_app_key: boolean
  bucket_name: string
  authorized: boolean
  connected?: boolean
  error?: string | null
}

export interface B2FileEntry {
  file_id: string
  file_name: string
  size: number
  content_type: string
  upload_timestamp: number
}

export interface SystemInfo {
  token: string
  lan_ips: string[]
  recommended_urls: string[]
  allowed_extensions: string[]
  skip_windows_paths: Array<{ path: string; reason: string }>
  skip_dir_names: string[]
  skip_file_patterns: string[]
  skip_entire_windows_dir: boolean
  skip_app_and_program_dirs: boolean
  b2?: B2Status
}

export interface ToastMessage {
  id: string
  title: string
  detail?: string
  tone: 'success' | 'error' | 'info'
}
