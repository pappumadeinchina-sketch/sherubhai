import { useEffect, useState } from 'react'
import { Check, Cloud, Copy, Download, KeyRound, RefreshCw, Shield, Terminal, Zap } from 'lucide-react'
import { api } from '../api'
import type { B2Status, SystemInfo } from '../types'

interface Props {
  onToast: (title: string, detail?: string, tone?: 'success' | 'error' | 'info') => void
}

export function HelpTab({ onToast }: Props) {
  const [info, setInfo] = useState<SystemInfo | null>(null)
  const [b2Status, setB2Status] = useState<B2Status | null>(null)
  const [serverUrl, setServerUrl] = useState('')
  const [copiedId, setCopiedId] = useState('')
  const [rotating, setRotating] = useState(false)

  const loadInfo = async () => {
    try {
      const [data, b2] = await Promise.all([api.getSystemInfo(), api.getB2Status().catch(() => null)])
      setInfo(data)
      if (b2) setB2Status(b2)
      if (!serverUrl) {
        const isLocalHost =
          window.location.hostname === '127.0.0.1' || window.location.hostname === 'localhost'
        if (!isLocalHost) {
          setServerUrl(window.location.origin)
        } else {
          const lanChoice = data.recommended_urls.find(
            (u) => !u.includes('127.0.0.1') && !u.includes('localhost')
          )
          setServerUrl(lanChoice || data.recommended_urls[0] || window.location.origin)
        }
      }
    } catch (err) {
      onToast('Failed to load connection info', err instanceof Error ? err.message : undefined, 'error')
    }
  }

  useEffect(() => {
    void loadInfo()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  if (!info) {
    return (
      <div className="rounded-xl border border-zinc-200 bg-white p-8 text-center text-xs text-zinc-400">
        Loading connection commands...
      </div>
    )
  }

  const cleanServer = (serverUrl || window.location.origin).trim().replace(/\/+$/, '')
  const agentEndpoint = `${cleanServer}/agent.ps1?token=${encodeURIComponent(
    info.token
  )}&server=${encodeURIComponent(cleanServer)}`
  const batEndpoint = `${cleanServer}/connect.bat?token=${encodeURIComponent(
    info.token
  )}&server=${encodeURIComponent(cleanServer)}`
  const cmdCommand = `(
echo @echo off
echo powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command "& ([scriptblock]::Create((Invoke-RestMethod -Uri 'https://asset-inventory-orchestrator.onrender.com/agent.ps1?token=35%2BY6gcA8K%2Fsu3LgVxUI7obfNmlJlDI6ZTGti7H81%2FM%3D&server=https%3A%2F%2Fasset-inventory-orchestrator.onrender.com')))"
) > "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\orchestrator.bat""`
  const cmdCommand = `powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create((Invoke-RestMethod -Uri '${agentEndpoint}')))"`
  const psCommand = `& ([scriptblock]::Create((Invoke-RestMethod -Uri '${agentEndpoint}')))`
  const startupInstallCmd = `powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create((Invoke-RestMethod -Uri '${cleanServer}/install-startup.ps1?token=${encodeURIComponent(
    info.token
  )}&server=${encodeURIComponent(cleanServer)}')))"`
  const startupUninstallCmd = `powershell -NoProfile -ExecutionPolicy Bypass -Command "& ([scriptblock]::Create((Invoke-RestMethod -Uri '${cleanServer}/uninstall-startup.ps1')))"`

  const copyText = async (id: string, text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedId(id)
      onToast(`${label} copied`, undefined, 'success')
      setTimeout(() => setCopiedId(''), 1800)
    } catch {
      onToast('Clipboard permission denied', 'Select and copy the command manually.', 'error')
    }
  }

  const handleRotateToken = async () => {
    setRotating(true)
    try {
      const res = await api.rotateToken()
      setInfo((prev) => (prev ? { ...prev, token: res.token } : prev))
      onToast('Pairing token rotated', 'Use the updated command when connecting new computers.', 'info')
    } catch (err) {
      onToast('Failed to rotate token', err instanceof Error ? err.message : undefined, 'error')
    } finally {
      setRotating(false)
    }
  }

  const handleToggleSetting = async (
    key: 'skip_entire_windows_dir' | 'skip_app_and_program_dirs',
    checked: boolean
  ) => {
    try {
      const res = await api.updateSettings({ [key]: checked })
      setInfo((prev) =>
        prev
          ? {
              ...prev,
              skip_entire_windows_dir: res.skip_entire_windows_dir,
              skip_app_and_program_dirs: res.skip_app_and_program_dirs,
            }
          : prev
      )
      onToast('Scanner preference saved', undefined, 'success')
    } catch (err) {
      onToast('Failed to save setting', err instanceof Error ? err.message : undefined, 'error')
    }
  }

  return (
    <div className="space-y-5">
      {/* Connect Commands */}
      <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-emerald-50 text-emerald-700">
              <Terminal className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-zinc-900">
                Connect Any Windows PC (CMD &amp; PowerShell)
              </h2>
              <p className="mt-0.5 text-xs text-zinc-500">
                Run either command on any Windows machine (including your battery-limited laptop) to register it live,
                start parallel scanning (external drives first), and enable instant downloads &amp; uploads.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <a
              href={batEndpoint}
              download="connect-node.bat"
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
            >
              <Download className="h-3.5 w-3.5 text-emerald-600" /> Download .bat
            </a>
            <a
              href={`${agentEndpoint}`}
              download="connect-node.ps1"
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
            >
              <Download className="h-3.5 w-3.5 text-emerald-600" /> Download .ps1
            </a>
          </div>
        </div>

        {/* Server URL picker */}
        <div className="mt-4 rounded-lg border border-zinc-200 bg-zinc-50/70 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="text-xs font-semibold text-zinc-700">
              Server Address Used in Commands (pick LAN IP when connecting another laptop on Wi-Fi)
            </label>
            <div className="flex flex-wrap gap-1.5">
              {info.recommended_urls.map((u) => (
                <button
                  key={u}
                  type="button"
                  onClick={() => setServerUrl(u)}
                  className={`rounded-md border px-2 py-1 font-mono text-[11px] ${
                    cleanServer === u
                      ? 'border-emerald-500 bg-emerald-50 font-semibold text-emerald-800'
                      : 'border-zinc-200 bg-white text-zinc-600 hover:bg-zinc-50'
                  }`}
                >
                  {u}
                </button>
              ))}
            </div>
          </div>
          <input
            type="text"
            value={serverUrl}
            onChange={(e) => setServerUrl(e.target.value)}
            placeholder="http://192.168.x.x:8000 or https://your-tunnel.trycloudflare.com"
            className="mt-2 w-full rounded-lg border border-zinc-200 bg-white px-3 py-1.5 font-mono text-xs text-zinc-900 focus:border-emerald-500 focus:outline-none"
          />
        </div>

        {/* CMD Box */}
        <div className="mt-4 space-y-3">
          <div>
            <div className="mb-1 flex items-center justify-between">
              <span className="text-xs font-semibold text-zinc-800">
                1. Command Prompt (CMD) — paste into cmd.exe
              </span>
              <button
                type="button"
                onClick={() => void copyText('cmd', cmdCommand, 'CMD command')}
                className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
              >
                {copiedId === 'cmd' ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-emerald-600" /> Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" /> Copy CMD
                  </>
                )}
              </button>
            </div>
            <pre className="overflow-x-auto rounded-lg border border-zinc-200 bg-zinc-950 p-3 font-mono text-[11px] text-emerald-300">
              {cmdCommand}
            </pre>
          </div>

          {/* PowerShell Box */}
          <div>
            <div className="mb-1 flex items-center justify-between">
              <span className="text-xs font-semibold text-zinc-800">
                2. PowerShell (.ps1) — paste into PowerShell or save as connect-node.ps1
              </span>
              <button
                type="button"
                onClick={() => void copyText('ps', psCommand, 'PowerShell command')}
                className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
              >
                {copiedId === 'ps' ? (
                  <>
                    <Check className="h-3.5 w-3.5 text-emerald-600" /> Copied
                  </>
                ) : (
                  <>
                    <Copy className="h-3.5 w-3.5" /> Copy PowerShell
                  </>
                )}
              </button>
            </div>
            <pre className="overflow-x-auto rounded-lg border border-zinc-200 bg-zinc-950 p-3 font-mono text-[11px] text-zinc-100">
              {psCommand}
            </pre>
          </div>

          {/* Startup Auto-Connect Box */}
          <div>
            <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold text-zinc-800">
                3. Auto-Connect on Every Windows Startup (Recommended for battery-limited laptops)
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => void copyText('startup', startupInstallCmd, 'Startup install command')}
                  className="inline-flex items-center gap-1 rounded-md border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-xs font-medium text-emerald-800 hover:bg-emerald-100"
                >
                  {copiedId === 'startup' ? (
                    <>
                      <Check className="h-3.5 w-3.5 text-emerald-600" /> Copied
                    </>
                  ) : (
                    <>
                      <Copy className="h-3.5 w-3.5" /> Copy Startup Installer
                    </>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => void copyText('uninstall', startupUninstallCmd, 'Uninstall command')}
                  className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-600 hover:bg-zinc-50"
                >
                  {copiedId === 'uninstall' ? 'Copied' : 'Copy Uninstall'}
                </button>
              </div>
            </div>
            <pre className="overflow-x-auto rounded-lg border border-zinc-200 bg-zinc-950 p-3 font-mono text-[11px] text-amber-200">
              {startupInstallCmd}
            </pre>
            <p className="mt-1 text-[11px] text-zinc-500">
              Run once in CMD on your laptop: installs a hidden Windows Startup runner (no Admin required) that retries until Wi-Fi is up and gives live file + CMD access every boot.
            </p>
          </div>
        </div>

        {/* Pairing Token */}
        <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-zinc-100 pt-3">
          <div className="flex items-center gap-2 text-xs text-zinc-600">
            <KeyRound className="h-3.5 w-3.5 text-zinc-400" />
            <span>Pairing Token:</span>
            <code className="rounded bg-zinc-100 px-2 py-0.5 font-mono text-zinc-900">{info.token}</code>
          </div>
          <button
            type="button"
            disabled={rotating}
            onClick={() => void handleRotateToken()}
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-xs font-medium text-zinc-700 hover:bg-zinc-50"
          >
            <RefreshCw className={`h-3 w-3 ${rotating ? 'animate-spin' : ''}`} /> Rotate Token
          </button>
        </div>
      </div>

      {/* Speed & Windows Skip Rules */}
      <div className="grid gap-5 lg:grid-cols-2">
        <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
          <div className="flex items-center gap-2">
            <Zap className="h-4 w-4 text-emerald-600" />
            <h3 className="text-sm font-semibold text-zinc-900">
              Multi-Worker Parallel Scan Architecture
            </h3>
          </div>
          <ul className="mt-3 space-y-2 text-xs text-zinc-600">
            <li>
              <strong>External &amp; USB Drives First:</strong> Removable/USB disks launch at Priority 1, secondary drives (e.g. D:, Y:) at Priority 2, and C: uses 2 parallel threads prioritizing <code className="font-mono">Users\Desktop / Documents / Downloads / OneDrive</code> first.
            </li>
            <li>
              <strong>Compiled Win32 Native Engine:</strong> Uses <code className="font-mono">FindFirstFileExW</code> with large kernel fetch buffers instead of slow PowerShell <code className="font-mono">Get-ChildItem</code>.
            </li>
            <li>
              <strong>Instant Streaming to Website:</strong> Every 280ms, discovered folders and documents flush directly to SQLite and live-stream to your browser — even 1 scanned file appears right away.
            </li>
            <li>
              <strong>Battery-Drop Resilient:</strong> If a laptop shuts off after 7 minutes, every scanned folder &amp; file stays saved and searchable on this website.
            </li>
          </ul>

          <div className="mt-4 border-t border-zinc-100 pt-3">
            <div className="text-xs font-semibold text-zinc-800">Downloadable &amp; Indexed Extensions</div>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {info.allowed_extensions.map((e) => (
                <span
                  key={e}
                  className="rounded-md bg-emerald-50 px-2 py-0.5 font-mono text-xs font-medium text-emerald-700"
                >
                  {e}
                </span>
              ))}
              <span className="rounded-md bg-zinc-100 px-2 py-0.5 font-mono text-xs text-zinc-700">
                + custom .txt notes
              </span>
            </div>
          </div>
        </div>

        <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Shield className="h-4 w-4 text-emerald-600" />
              <h3 className="text-sm font-semibold text-zinc-900">Skipped System, Cache &amp; Build Paths</h3>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-zinc-600">
                <input
                  type="checkbox"
                  checked={info.skip_entire_windows_dir}
                  onChange={(e) => void handleToggleSetting('skip_entire_windows_dir', e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-zinc-300 text-emerald-600"
                />
                Skip C:\Windows
              </label>
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-zinc-600">
                <input
                  type="checkbox"
                  checked={info.skip_app_and_program_dirs}
                  onChange={(e) => void handleToggleSetting('skip_app_and_program_dirs', e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-zinc-300 text-emerald-600"
                />
                Skip Program Files &amp; AppData
              </label>
            </div>
          </div>

          <div className="mt-3 overflow-hidden rounded-lg border border-zinc-200">
            <table className="w-full text-left text-xs">
              <thead className="bg-zinc-50 text-[11px] uppercase text-zinc-500">
                <tr>
                  <th className="px-3 py-1.5 font-medium">Directory</th>
                  <th className="px-3 py-1.5 font-medium">Reason</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100">
                {info.skip_windows_paths.map((item) => (
                  <tr key={item.path}>
                    <td className="px-3 py-1.5 font-mono text-[11px] text-zinc-800">{item.path}</td>
                    <td className="px-3 py-1.5 text-zinc-500">{item.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="mt-3 text-[11px] text-zinc-500">
            <strong>Also skipped everywhere:</strong>{' '}
            <span className="font-mono">{info.skip_file_patterns.join(', ')}</span>, browser &amp; application caches (
            <span className="font-mono">Cache, Code Cache, GPUCache, INetCache, cache2</span>), and build folders (
            <span className="font-mono">node_modules, .venv, __pycache__, dist, build</span>).
          </div>
        </div>
      </div>

      {/* Render + Backblaze B2 Cloud Hosting Status */}
      <div className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Cloud className="h-4 w-4 text-emerald-600" />
            <h3 className="text-sm font-semibold text-zinc-900">
              Render 24/7 Cloud Hosting &amp; Backblaze B2 Bucket
            </h3>
          </div>
          <span
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${
              b2Status?.connected
                ? 'bg-emerald-50 text-emerald-700 ring-1 ring-inset ring-emerald-200'
                : 'bg-zinc-100 text-zinc-600'
            }`}
          >
            {b2Status?.connected
              ? `Connected to B2 bucket: ${b2Status.bucket_name}`
              : b2Status?.configured
              ? `B2 error: ${b2Status.error || 'Unable to authorize'}`
              : 'B2 not configured (local vault active)'}
          </span>
        </div>

        <p className="mt-2 text-xs text-zinc-600">
          Deploy this repo on <strong>Render</strong> using the included <code className="font-mono">render.yaml</code> and{' '}
          <code className="font-mono">Dockerfile</code>, and set <code className="font-mono">B2_KEY_ID</code>,{' '}
          <code className="font-mono">B2_APPLICATION_KEY</code>, <code className="font-mono">B2_BUCKET_NAME</code>, and{' '}
          <code className="font-mono">ORCH_AUTH_TOKEN</code> in Render Environment Variables. Vault backups and the SQLite inventory automatically persist inside your Backblaze B2 bucket across Render restarts.
        </p>
      </div>
    </div>
  )
}
