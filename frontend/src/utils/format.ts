export function formatBytes(bytes: number | undefined | null): string {
  const b = Number(bytes || 0)
  if (b <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let idx = 0
  let val = b
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx++
  }
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`
}

export function formatRelativeTime(unixSec: number | undefined | null): string {
  if (!unixSec) return 'never'
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - unixSec))
  if (diff < 8) return 'just now'
  if (diff < 60) return `${diff}s ago`
  const mins = Math.floor(diff / 60)
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.floor(mins / 60)
  if (hrs < 24) return `${hrs}h ago`
  const days = Math.floor(hrs / 24)
  return `${days}d ago`
}

export function formatDurationMs(ms: number | undefined | null): string {
  const val = Number(ms || 0)
  if (val < 1000) return `${val}ms`
  const sec = val / 1000
  if (sec < 60) return `${sec.toFixed(1)}s`
  const mins = Math.floor(sec / 60)
  const rem = Math.round(sec % 60)
  return `${mins}m ${rem}s`
}

export function formatDateTime(unixSec: number | undefined | null): string {
  if (!unixSec) return '-'
  const d = new Date(unixSec * 1000)
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}
