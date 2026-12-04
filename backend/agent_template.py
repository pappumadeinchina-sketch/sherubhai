"""Generates the self-contained Windows PowerShell + C# parallel node agent."""

from __future__ import annotations

from .config import ALLOWED_EXTENSIONS, SKIP_DIR_NAMES


def render_agent_script(
    default_server_url: str = "",
    default_token: str = "",
    skip_entire_windows: bool = True,
    skip_app_and_program_dirs: bool = True,
) -> str:
    exts_cs = ", ".join(f'"{e}"' for e in ALLOWED_EXTENSIONS)
    skip_dirs_cs = ", ".join(f'"{d}"' for d in SKIP_DIR_NAMES)
    win_flag = "$true" if skip_entire_windows else "$false"
    app_flag = "$true" if skip_app_and_program_dirs else "$false"

    # Use explicit placeholder replacement instead of Python f-string braces everywhere.
    script = r'''param(
    [string]$ServerUrl = "__DEFAULT_SERVER_URL__",
    [string]$Token = "__DEFAULT_TOKEN__",
    [switch]$SkipScanOnConnect,
    [bool]$SkipWindowsDir = __WIN_FLAG__,
    [bool]$SkipAppAndProgramDirs = __APP_FLAG__
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Net.ServicePointManager]::DefaultConnectionLimit = 32
[Net.ServicePointManager]::Expect100Continue = $false

if (-not $ServerUrl -or -not $Token) {
    Write-Host "ERROR: ServerUrl and Token are required." -ForegroundColor Red
    exit 1
}

$ServerUrl = $ServerUrl.TrimEnd("/")

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  Asset Inventory Fast Parallel Node Agent" -ForegroundColor Cyan
Write-Host "  Node   : $env:COMPUTERNAME" -ForegroundColor White
Write-Host "  Server : $ServerUrl" -ForegroundColor White
Write-Host "==========================================================" -ForegroundColor Cyan

# Compile native Win32 FindFirstFileExW + multi-worker parallel scanner + streaming HTTP helper.
# Written strictly in C# 5 syntax so it compiles identically on Windows PowerShell 5.1 and PS 7+.
$csharpSource = @'
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

namespace AssetAgent
{
    public class DriveWorkItem
    {
        public string Root;
        public string Label;
        public int Priority; // 1 = External/USB, 2 = Data drive, 3 = System drive (C:\)
        public bool IsSystemDrive;
    }

    public class FoundFile
    {
        public string Path;
        public long Size;
        public double Mtime;
    }

    public class WorkerState
    {
        public int WorkerId;
        public string Drive;
        public string PriorityTag;
        public string Status; // queued | scanning | done | error
        public string CurrentPath;
        public long DirsScanned;
        public long FilesFound;
        public long ElapsedMs;
    }

    internal static class Win32Native
    {
        public const uint FILE_ATTRIBUTE_HIDDEN = 0x2;
        public const uint FILE_ATTRIBUTE_SYSTEM = 0x4;
        public const uint FILE_ATTRIBUTE_DIRECTORY = 0x10;
        public const uint FILE_ATTRIBUTE_REPARSE_POINT = 0x400;
        public const uint IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003;
        public const uint IO_REPARSE_TAG_SYMLINK = 0xA000000C;
        public const int FIND_FIRST_EX_LARGE_FETCH = 2;
        public static readonly IntPtr INVALID_HANDLE_VALUE = new IntPtr(-1);

        public enum FINDEX_INFO_LEVELS
        {
            FindExInfoStandard = 0,
            FindExInfoBasic = 1
        }

        public enum FINDEX_SEARCH_OPS
        {
            FindExSearchNameMatch = 0
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        public struct WIN32_FIND_DATAW
        {
            public uint dwFileAttributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME ftCreationTime;
            public System.Runtime.InteropServices.ComTypes.FILETIME ftLastAccessTime;
            public System.Runtime.InteropServices.ComTypes.FILETIME ftLastWriteTime;
            public uint nFileSizeHigh;
            public uint nFileSizeLow;
            public uint dwReserved0;
            public uint dwReserved1;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
            public string cFileName;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)]
            public string cAlternateFileName;
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr FindFirstFileExW(
            string lpFileName,
            FINDEX_INFO_LEVELS fInfoLevelId,
            out WIN32_FIND_DATAW lpFindFileData,
            FINDEX_SEARCH_OPS fSearchOp,
            IntPtr lpSearchFilter,
            int dwAdditionalFlags);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern bool FindNextFileW(IntPtr hFindFile, out WIN32_FIND_DATAW lpFindFileData);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool FindClose(IntPtr hFindFile);
    }

    public static class JsonUtil
    {
        public static string Escape(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            StringBuilder sb = new StringBuilder(s.Length + 8);
            for (int i = 0; i < s.Length; i++)
            {
                char c = s[i];
                switch (c)
                {
                    case '\\': sb.Append("\\\\"); break;
                    case '"': sb.Append("\\\""); break;
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 32)
                        {
                            sb.Append("\\u");
                            sb.Append(((int)c).ToString("x4"));
                        }
                        else
                        {
                            sb.Append(c);
                        }
                        break;
                }
            }
            return sb.ToString();
        }
    }

    public class FastScanner
    {
        private static readonly HashSet<string> AllowedExts = new HashSet<string>(
            new string[] { __EXTS_CS__ },
            StringComparer.OrdinalIgnoreCase);

        private static readonly HashSet<string> SkipDirNames = new HashSet<string>(
            new string[] { __SKIP_DIRS_CS__ },
            StringComparer.OrdinalIgnoreCase);

        private static readonly string[] SkipRelativeSubpaths = new string[]
        {
            "\\appdata\\local\\temp",
            "\\appdata\\locallow",
            "\\appdata\\local\\microsoft\\windows\\inetcache",
            "\\appdata\\local\\microsoft\\windows\\webcache",
            "\\appdata\\local\\microsoft\\windows\\explorer",
            "\\appdata\\local\\microsoft\\windows\\caches",
            "\\appdata\\local\\microsoft\\office\\16.0\\wef",
            "\\appdata\\local\\microsoft\\edge",
            "\\appdata\\local\\google\\chrome",
            "\\appdata\\local\\mozilla",
            "\\appdata\\local\\bravesoftware",
            "\\appdata\\local\\opera software",
            "\\appdata\\local\\programs",
            "\\appdata\\local\\d3dscache",
            "\\appdata\\local\\squirreltemp",
            "\\appdata\\local\\package cache",
            "\\appdata\\local\\crashdumps",
            "\\appdata\\local\\pip\\cache",
            "\\appdata\\local\\npm-cache",
            "\\appdata\\local\\yarn\\cache",
            "\\appdata\\local\\nuget"
        };

        private static readonly DateTime UnixEpoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);

        private readonly string _serverUrl;
        private readonly string _token;
        private readonly string _hostname;
        private readonly bool _skipEntireWindows;
        private readonly bool _skipAppAndPrograms;

        private readonly ConcurrentQueue<string> _dirOutQueue = new ConcurrentQueue<string>();
        private readonly ConcurrentQueue<FoundFile> _fileOutQueue = new ConcurrentQueue<FoundFile>();
        private readonly List<WorkerState> _workers = new List<WorkerState>();
        private readonly object _workersLock = new object();

        private volatile bool _running = false;
        private volatile bool _cancelRequested = false;
        private int _scanGen = 0;
        private long _totalDirs = 0;
        private long _totalFiles = 0;
        private Stopwatch _sw = new Stopwatch();
        private Thread _coordinatorThread;

        public FastScanner(string serverUrl, string token, string hostname, bool skipEntireWindows, bool skipAppAndPrograms)
        {
            _serverUrl = serverUrl.TrimEnd('/');
            _token = token;
            _hostname = hostname;
            _skipEntireWindows = skipEntireWindows;
            _skipAppAndPrograms = skipAppAndPrograms;
        }

        public bool IsRunning { get { return _running; } }

        public void Stop()
        {
            _cancelRequested = true;
        }

        public void Start(DriveWorkItem[] drives)
        {
            if (_running) return;
            _cancelRequested = false;
            _running = true;
            Interlocked.Exchange(ref _totalDirs, 0);
            Interlocked.Exchange(ref _totalFiles, 0);

            // Clear any leftover queues
            string dTmp;
            while (_dirOutQueue.TryDequeue(out dTmp)) { }
            FoundFile fTmp;
            while (_fileOutQueue.TryDequeue(out fTmp)) { }

            _sw = Stopwatch.StartNew();
            _coordinatorThread = new Thread(delegate() { RunCoordinator(drives); });
            _coordinatorThread.IsBackground = true;
            _coordinatorThread.Start();
        }

        private HashSet<string> BuildSkipExactPaths(DriveWorkItem[] drives)
        {
            HashSet<string> set = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            for (int i = 0; i < drives.Length; i++)
            {
                string r = drives[i].Root.TrimEnd('\\');
                set.Add(r + "\\$Recycle.Bin");
                set.Add(r + "\\System Volume Information");
                set.Add(r + "\\Recovery");
                set.Add(r + "\\$WinREAgent");
                set.Add(r + "\\Config.Msi");
                set.Add(r + "\\MSOCache");
                set.Add(r + "\\PerfLogs");
                set.Add(r + "\\Windows\\Temp");
                set.Add(r + "\\Windows\\SoftwareDistribution");
                set.Add(r + "\\Windows\\WinSxS");
                set.Add(r + "\\Windows\\Logs");
                set.Add(r + "\\Windows\\Installer");
                set.Add(r + "\\Windows\\servicing");
                set.Add(r + "\\Windows\\System32");
                set.Add(r + "\\Windows\\SysWOW64");
                set.Add(r + "\\Windows\\Prefetch");
                set.Add(r + "\\Windows\\Assembly");
                set.Add(r + "\\Windows\\Microsoft.NET");
                set.Add(r + "\\ProgramData\\Microsoft\\Windows\\WER");
                set.Add(r + "\\ProgramData\\Package Cache");
                set.Add(r + "\\ProgramData\\Microsoft");
                set.Add(r + "\\Program Files\\WindowsApps");
                set.Add(r + "\\Program Files (x86)\\WindowsApps");
                set.Add(r + "\\Program Files\\Common Files");
                set.Add(r + "\\Program Files (x86)\\Common Files");
                if (_skipEntireWindows)
                {
                    set.Add(r + "\\Windows");
                }
                if (_skipAppAndPrograms)
                {
                    set.Add(r + "\\Program Files");
                    set.Add(r + "\\Program Files (x86)");
                    set.Add(r + "\\ProgramData");
                }
            }
            return set;
        }

        private void RunCoordinator(DriveWorkItem[] drives)
        {
            try
            {
                // Sort drives: Priority 1 (External/USB) -> Priority 2 (Data) -> Priority 3 (C:\)
                List<DriveWorkItem> ordered = new List<DriveWorkItem>(drives);
                ordered.Sort(delegate(DriveWorkItem a, DriveWorkItem b)
                {
                    int cmp = a.Priority.CompareTo(b.Priority);
                    if (cmp != 0) return cmp;
                    return string.Compare(a.Root, b.Root, StringComparison.OrdinalIgnoreCase);
                });

                HashSet<string> skipExact = BuildSkipExactPaths(drives);
                _scanGen = NotifyScanStart();

                lock (_workersLock)
                {
                    _workers.Clear();
                    for (int i = 0; i < ordered.Count; i++)
                    {
                        DriveWorkItem dw = ordered[i];
                        WorkerState ws = new WorkerState();
                        ws.WorkerId = i + 1;
                        ws.Drive = dw.Root;
                        ws.PriorityTag = dw.Priority == 1 ? "External" : (dw.Priority == 2 ? "Data" : "System");
                        ws.Status = "queued";
                        ws.CurrentPath = dw.Root;
                        _workers.Add(ws);
                    }
                }

                // Start background HTTP streamer right away so first scanned file shows up immediately
                volatile_streamer_running = true;
                Thread streamer = new Thread(StreamerLoop);
                streamer.IsBackground = true;
                streamer.Start();

                // Launch external & secondary drive workers immediately (1 thread per drive),
                // then launch C:\ with 2 work-stealing threads prioritizing C:\Users first.
                List<Thread> workerThreads = new List<Thread>();
                List<DriveWorkItem> tier1And2 = new List<DriveWorkItem>();
                List<DriveWorkItem> tier3 = new List<DriveWorkItem>();
                for (int i = 0; i < ordered.Count; i++)
                {
                    if (ordered[i].Priority <= 2) tier1And2.Add(ordered[i]);
                    else tier3.Add(ordered[i]);
                }

                for (int i = 0; i < ordered.Count; i++)
                {
                    final_launch_worker(ordered, i, skipExact, workerThreads);
                }

                for (int i = 0; i < workerThreads.Count; i++)
                {
                    workerThreads[i].Join();
                }

                volatile_streamer_running = false;
                streamer.Join(15000);
                FlushRemainingBatches();

                if (!_cancelRequested)
                {
                    for (int i = 0; i < ordered.Count; i++)
                    {
                        NotifyDriveComplete(ordered[i].Root);
                    }
                    NotifyScanComplete("completed");
                }
                else
                {
                    NotifyScanComplete("paused");
                }
            }
            catch (Exception ex)
            {
                Console.WriteLine("[Scanner Error] " + ex.Message);
                try { NotifyScanComplete("error"); } catch { }
            }
            finally
            {
                _running = false;
            }
        }

        private void final_launch_worker(List<DriveWorkItem> ordered, int idx, HashSet<string> skipExact, List<Thread> threads)
        {
            DriveWorkItem dw = ordered[idx];
            WorkerState ws;
            lock (_workersLock) { ws = _workers[idx]; }

            Thread t = new Thread(delegate()
            {
                ScanDriveWorker(dw, ws, skipExact);
            });
            t.IsBackground = true;
            t.Start();
            threads.Add(t);
        }

        private volatile bool volatile_streamer_running = false;

        private void ScanDriveWorker(DriveWorkItem dw, WorkerState ws, HashSet<string> skipExact)
        {
            Stopwatch driveSw = Stopwatch.StartNew();
            ws.Status = "scanning";
            try
            {
                string rootClean = dw.Root.TrimEnd('\\');
                if (dw.IsSystemDrive)
                {
                    ScanSystemDriveParallel(rootClean, dw.Root, ws, skipExact, driveSw);
                }
                else
                {
                    Stack<string> stack = new Stack<string>();
                    stack.Push(rootClean);
                    _dirOutQueue.Enqueue(dw.Root);
                    ProcessStack(stack, ws, skipExact, driveSw, false);
                }

                ws.ElapsedMs = driveSw.ElapsedMilliseconds;
                if (_cancelRequested)
                {
                    ws.Status = "paused";
                }
                else
                {
                    ws.Status = "done";
                }
            }
            catch (Exception ex)
            {
                ws.Status = "error";
                ws.CurrentPath = ex.Message;
            }
        }

        private void ScanSystemDriveParallel(string rootClean, string rootWithSlash, WorkerState ws, HashSet<string> skipExact, Stopwatch driveSw)
        {
            // Seed C:\ top-level carefully so C:\Users (and Desktop/Documents/Downloads/OneDrive)
            // are scanned BEFORE Program Files / ProgramData, using 2 worker threads on C:\.
            _dirOutQueue.Enqueue(rootWithSlash);
            ConcurrentQueue<string> workQueue = new ConcurrentQueue<string>();
            List<string> topDirs = EnumerateDirectSubdirsOnly(rootClean, ws, skipExact);

            // Put C:\Users first, then non-Program dirs, then Program Files / ProgramData
            List<string> priorityFirst = new List<string>();
            List<string> normal = new List<string>();
            List<string> heavyLast = new List<string>();
            for (int i = 0; i < topDirs.Count; i++)
            {
                string d = topDirs[i];
                string name = Path.GetFileName(d);
                if (string.Equals(name, "Users", StringComparison.OrdinalIgnoreCase))
                {
                    priorityFirst.Add(d);
                }
                else if (name.StartsWith("Program", StringComparison.OrdinalIgnoreCase))
                {
                    heavyLast.Add(d);
                }
                else
                {
                    normal.Add(d);
                }
            }

            // Expand C:\Users\* immediately so Desktop/Documents/Downloads/OneDrive queue at the very front!
            for (int i = 0; i < priorityFirst.Count; i++)
            {
                List<string> userProfiles = EnumerateDirectSubdirsOnly(priorityFirst[i], ws, skipExact);
                for (int u = 0; u < userProfiles.Count; u++)
                {
                    List<string> profileKids = EnumerateDirectSubdirsOnly(userProfiles[u], ws, skipExact);
                    List<string> hotFolders = new List<string>();
                    List<string> otherUserFolders = new List<string>();
                    for (int k = 0; k < profileKids.Count; k++)
                    {
                        string kn = Path.GetFileName(profileKids[k]);
                        if (string.Equals(kn, "Desktop", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(kn, "Documents", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(kn, "Downloads", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(kn, "Pictures", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(kn, "Videos", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(kn, "OneDrive", StringComparison.OrdinalIgnoreCase))
                        {
                            hotFolders.Add(profileKids[k]);
                        }
                        else
                        {
                            otherUserFolders.Add(profileKids[k]);
                        }
                    }
                    for (int h = 0; h < hotFolders.Count; h++) workQueue.Enqueue(hotFolders[h]);
                    for (int o = 0; o < otherUserFolders.Count; o++) workQueue.Enqueue(otherUserFolders[o]);
                }
            }

            for (int i = 0; i < normal.Count; i++) workQueue.Enqueue(normal[i]);
            for (int i = 0; i < heavyLast.Count; i++) workQueue.Enqueue(heavyLast[i]);

            // Run 2 threads on C:\ workQueue (each pops one subtree and traverses with a local LIFO stack)
            Thread helper = new Thread(delegate()
            {
                string nextRoot;
                Stack<string> local = new Stack<string>();
                while (!_cancelRequested && workQueue.TryDequeue(out nextRoot))
                {
                    local.Push(nextRoot);
                    ProcessStack(local, ws, skipExact, driveSw, true);
                }
            });
            helper.IsBackground = true;
            helper.Start();

            string mainNext;
            Stack<string> mainLocal = new Stack<string>();
            while (!_cancelRequested && workQueue.TryDequeue(out mainNext))
            {
                mainLocal.Push(mainNext);
                ProcessStack(mainLocal, ws, skipExact, driveSw, true);
            }

            helper.Join();
        }

        private List<string> EnumerateDirectSubdirsOnly(string dirClean, WorkerState ws, HashSet<string> skipExact)
        {
            List<string> subdirs = new List<string>();
            ScanSingleDirectory(dirClean, ws, skipExact, subdirs);
            return subdirs;
        }

        private void ProcessStack(Stack<string> stack, WorkerState ws, HashSet<string> skipExact, Stopwatch driveSw, bool threadSafeCounters)
        {
            List<string> subdirs = new List<string>(32);
            while (stack.Count > 0 && !_cancelRequested)
            {
                string current = stack.Pop();
                subdirs.Clear();
                ScanSingleDirectory(current, ws, skipExact, subdirs);
                for (int i = subdirs.Count - 1; i >= 0; i--)
                {
                    stack.Push(subdirs[i]);
                }
                ws.ElapsedMs = driveSw.ElapsedMilliseconds;
            }
        }

        private bool ShouldSkipDirectory(string fullPath, string dirName, uint attrs, uint reparseTag, HashSet<string> skipExact)
        {
            if (SkipDirNames.Contains(dirName)) return true;
            if (_skipAppAndPrograms && string.Equals(dirName, "AppData", StringComparison.OrdinalIgnoreCase)) return true;
            if (skipExact.Contains(fullPath)) return true;

            // Skip hidden + system protected directories (e.g., $Recycle.Bin, System Volume Information)
            bool isHiddenAndSystem = ((attrs & Win32Native.FILE_ATTRIBUTE_HIDDEN) != 0) &&
                                     ((attrs & Win32Native.FILE_ATTRIBUTE_SYSTEM) != 0);
            if (isHiddenAndSystem) return true;

            // Skip NTFS junctions and symlinks to prevent directory loops, while keeping cloud folders
            if ((attrs & Win32Native.FILE_ATTRIBUTE_REPARSE_POINT) != 0)
            {
                if (reparseTag == Win32Native.IO_REPARSE_TAG_MOUNT_POINT ||
                    reparseTag == Win32Native.IO_REPARSE_TAG_SYMLINK)
                {
                    return true;
                }
            }

            string lower = fullPath.ToLowerInvariant();
            for (int i = 0; i < SkipRelativeSubpaths.Length; i++)
            {
                if (lower.EndsWith(SkipRelativeSubpaths[i], StringComparison.Ordinal))
                {
                    return true;
                }
            }
            return false;
        }

        private void ScanSingleDirectory(string dirClean, WorkerState ws, HashSet<string> skipExact, List<string> outSubdirs)
        {
            ws.CurrentPath = dirClean;
            Interlocked.Increment(ref ws.DirsScanned);
            Interlocked.Increment(ref _totalDirs);

            string searchPattern = "\\\\?\\" + dirClean + "\\*";
            Win32Native.WIN32_FIND_DATAW fd;
            IntPtr hFind = Win32Native.FindFirstFileExW(
                searchPattern,
                Win32Native.FINDEX_INFO_LEVELS.FindExInfoBasic,
                out fd,
                Win32Native.FINDEX_SEARCH_OPS.FindExSearchNameMatch,
                IntPtr.Zero,
                Win32Native.FIND_FIRST_EX_LARGE_FETCH);

            if (hFind == Win32Native.INVALID_HANDLE_VALUE)
            {
                return;
            }

            try
            {
                do
                {
                    string name = fd.cFileName;
                    if (name == "." || name == "..") continue;

                    uint attrs = fd.dwFileAttributes;
                    bool isDir = (attrs & Win32Native.FILE_ATTRIBUTE_DIRECTORY) != 0;
                    string childFull = dirClean + "\\" + name;

                    if (isDir)
                    {
                        if (!ShouldSkipDirectory(childFull, name, attrs, fd.dwReserved0, skipExact))
                        {
                            _dirOutQueue.Enqueue(childFull);
                            outSubdirs.Add(childFull);
                        }
                    }
                    else
                    {
                        // Skip hidden+system OS files and Office lock temp files (~$...)
                        if (name.StartsWith("~$", StringComparison.Ordinal)) continue;
                        if (string.Equals(name, "Thumbs.db", StringComparison.OrdinalIgnoreCase)) continue;
                        if (string.Equals(name, "desktop.ini", StringComparison.OrdinalIgnoreCase)) continue;
                        if (((attrs & Win32Native.FILE_ATTRIBUTE_SYSTEM) != 0) &&
                            ((attrs & Win32Native.FILE_ATTRIBUTE_HIDDEN) != 0)) continue;

                        int dotIdx = name.LastIndexOf('.');
                        if (dotIdx < 0) continue;
                        string ext = name.Substring(dotIdx);
                        if (!AllowedExts.Contains(ext)) continue;

                        long size = ((long)fd.nFileSizeHigh << 32) | (long)fd.nFileSizeLow;
                        long ft = ((long)fd.ftLastWriteTime.dwHighDateTime << 32) | (uint)fd.ftLastWriteTime.dwLowDateTime;
                        double mtime = 0;
                        if (ft > 0)
                        {
                            try
                            {
                                mtime = (DateTime.FromFileTimeUtc(ft) - UnixEpoch).TotalSeconds;
                            }
                            catch { mtime = 0; }
                        }

                        FoundFile ff = new FoundFile();
                        ff.Path = childFull;
                        ff.Size = size;
                        ff.Mtime = mtime;
                        _fileOutQueue.Enqueue(ff);
                        Interlocked.Increment(ref ws.FilesFound);
                        Interlocked.Increment(ref _totalFiles);
                    }
                } while (!_cancelRequested && Win32Native.FindNextFileW(hFind, out fd));
            }
            finally
            {
                Win32Native.FindClose(hFind);
            }
        }

        private void StreamerLoop()
        {
            while (volatile_streamer_running)
            {
                if (_fileOutQueue.Count >= 120 || _dirOutQueue.Count >= 400)
                {
                    FlushOnce(500, 1200);
                }
                else if (!_fileOutQueue.IsEmpty || !_dirOutQueue.IsEmpty)
                {
                    FlushOnce(120, 400);
                    Thread.Sleep(180);
                }
                else
                {
                    Thread.Sleep(180);
                }
            }
        }

        private void FlushRemainingBatches()
        {
            while (!_dirOutQueue.IsEmpty || !_fileOutQueue.IsEmpty)
            {
                FlushOnce(600, 1500);
            }
        }

        private void FlushOnce(int maxFiles, int maxDirs)
        {
            List<string> dirs = new List<string>(maxDirs);
            List<FoundFile> files = new List<FoundFile>(maxFiles);

            string d;
            while (dirs.Count < maxDirs && _dirOutQueue.TryDequeue(out d))
            {
                dirs.Add(d);
            }
            FoundFile f;
            while (files.Count < maxFiles && _fileOutQueue.TryDequeue(out f))
            {
                files.Add(f);
            }

            if (dirs.Count == 0 && files.Count == 0) return;

            StringBuilder sb = new StringBuilder(4096);
            sb.Append("{\"scan_gen\":");
            sb.Append(_scanGen);
            sb.Append(",\"dirs\":[");
            for (int i = 0; i < dirs.Count; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append('"').Append(JsonUtil.Escape(dirs[i])).Append('"');
            }
            sb.Append("],\"files\":[");
            for (int i = 0; i < files.Count; i++)
            {
                if (i > 0) sb.Append(',');
                sb.Append("{\"path\":\"").Append(JsonUtil.Escape(files[i].Path)).Append('"');
                sb.Append(",\"size\":").Append(files[i].Size);
                sb.Append(",\"mtime\":").Append(files[i].Mtime.ToString(System.Globalization.CultureInfo.InvariantCulture));
                sb.Append('}');
            }
            sb.Append("],\"progress\":");
            sb.Append(GetProgressJson());
            sb.Append('}');

            PostJson("/api/agent/scan-batch?hostname=" + Uri.EscapeDataString(_hostname), sb.ToString());
        }

        public string GetProgressJson()
        {
            StringBuilder sb = new StringBuilder(1024);
            sb.Append("{\"running\":").Append(_running ? "true" : "false");
            sb.Append(",\"scan_gen\":").Append(_scanGen);
            sb.Append(",\"dirs_scanned\":").Append(Interlocked.Read(ref _totalDirs));
            sb.Append(",\"files_found\":").Append(Interlocked.Read(ref _totalFiles));
            sb.Append(",\"elapsed_ms\":").Append(_sw != null ? _sw.ElapsedMilliseconds : 0);
            sb.Append(",\"workers\":[");
            lock (_workersLock)
            {
                for (int i = 0; i < _workers.Count; i++)
                {
                    if (i > 0) sb.Append(',');
                    WorkerState w = _workers[i];
                    sb.Append("{\"id\":").Append(w.WorkerId);
                    sb.Append(",\"drive\":\"").Append(JsonUtil.Escape(w.Drive)).Append('"');
                    sb.Append(",\"priority\":\"").Append(JsonUtil.Escape(w.PriorityTag)).Append('"');
                    sb.Append(",\"status\":\"").Append(JsonUtil.Escape(w.Status)).Append('"');
                    sb.Append(",\"current_path\":\"").Append(JsonUtil.Escape(w.CurrentPath)).Append('"');
                    sb.Append(",\"dirs_scanned\":").Append(Interlocked.Read(ref w.DirsScanned));
                    sb.Append(",\"files_found\":").Append(Interlocked.Read(ref w.FilesFound));
                    sb.Append(",\"elapsed_ms\":").Append(w.ElapsedMs);
                    sb.Append('}');
                }
            }
            sb.Append("]}");
            return sb.ToString();
        }

        private int NotifyScanStart()
        {
            string body = "{\"progress\":" + GetProgressJson() + "}";
            string resp = PostJson("/api/agent/scan-start?hostname=" + Uri.EscapeDataString(_hostname), body);
            if (!string.IsNullOrEmpty(resp))
            {
                int idx = resp.IndexOf("\"scan_gen\"", StringComparison.Ordinal);
                if (idx >= 0)
                {
                    int colon = resp.IndexOf(':', idx);
                    if (colon > idx)
                    {
                        int end = colon + 1;
                        while (end < resp.Length && (resp[end] == ' ' || char.IsDigit(resp[end]))) end++;
                        string num = resp.Substring(colon + 1, end - colon - 1).Trim();
                        int val;
                        if (int.TryParse(num, out val)) return val;
                    }
                }
            }
            return 1;
        }

        private void NotifyDriveComplete(string driveRoot)
        {
            string body = "{\"drive\":\"" + JsonUtil.Escape(driveRoot) + "\",\"scan_gen\":" + _scanGen + ",\"progress\":" + GetProgressJson() + "}";
            PostJson("/api/agent/drive-complete?hostname=" + Uri.EscapeDataString(_hostname), body);
        }

        private void NotifyScanComplete(string status)
        {
            string body = "{\"status\":\"" + JsonUtil.Escape(status) + "\",\"scan_gen\":" + _scanGen + ",\"progress\":" + GetProgressJson() + "}";
            PostJson("/api/agent/scan-complete?hostname=" + Uri.EscapeDataString(_hostname), body);
        }

        private string PostJson(string pathAndQuery, string json)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(_serverUrl + pathAndQuery);
                req.Method = "POST";
                req.ContentType = "application/json; charset=utf-8";
                req.Headers["X-Node-Token"] = _token;
                req.Timeout = 45000;
                byte[] bytes = Encoding.UTF8.GetBytes(json);
                req.ContentLength = bytes.Length;
                using (Stream s = req.GetRequestStream())
                {
                    s.Write(bytes, 0, bytes.Length);
                }
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (Stream rs = resp.GetResponseStream())
                using (StreamReader sr = new StreamReader(rs, Encoding.UTF8))
                {
                    return sr.ReadToEnd();
                }
            }
            catch (Exception ex)
            {
                Console.WriteLine("[HTTP Batch Warn] " + ex.Message);
                return "";
            }
        }
    }

    public static class StreamTransfer
    {
        public static void PullFileAsync(string serverUrl, string token, string transferId, string winPath)
        {
            Thread t = new Thread(delegate()
            {
                string baseUrl = serverUrl.TrimEnd('/');
                try
                {
                    if (!File.Exists(winPath))
                    {
                        ReportPullError(baseUrl, token, transferId, "File not found: " + winPath);
                        return;
                    }
                    FileInfo fi = new FileInfo(winPath);
                    long totalSize = fi.Length;
                    int chunkSize = 4 * 1024 * 1024; // 4 MB chunks avoid Render/Cloudflare 100s single-POST timeouts
                    byte[] buf = new byte[chunkSize];

                    using (FileStream fs = new FileStream(winPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                    {
                        if (totalSize == 0)
                        {
                            PostChunkWithRetry(baseUrl, token, transferId, totalSize, buf, 0, true);
                        }
                        else
                        {
                            long sentBytes = 0;
                            while (sentBytes < totalSize)
                            {
                                int read = fs.Read(buf, 0, buf.Length);
                                if (read <= 0) break;
                                sentBytes += read;
                                bool isEof = (sentBytes >= totalSize);
                                PostChunkWithRetry(baseUrl, token, transferId, totalSize, buf, read, isEof);
                            }
                        }
                    }
                }
                catch (Exception ex)
                {
                    ReportPullError(baseUrl, token, transferId, ex.Message);
                }
            });
            t.IsBackground = true;
            t.Start();
        }

        private static void PostChunkWithRetry(string baseUrl, string token, string transferId, long totalSize, byte[] buf, int count, bool isEof)
        {
            Exception lastErr = null;
            for (int attempt = 0; attempt < 3; attempt++)
            {
                try
                {
                    string url = baseUrl + "/api/agent/transfers/" + transferId + "/chunk?eof=" + (isEof ? "1" : "0");
                    HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                    req.Method = "POST";
                    req.ContentType = "application/octet-stream";
                    req.Headers["X-Node-Token"] = token;
                    req.Headers["X-File-Size"] = totalSize.ToString();
                    req.ServicePoint.Expect100Continue = false;
                    req.AllowWriteStreamBuffering = false;
                    req.ContentLength = count;
                    req.Timeout = 90000;
                    req.ReadWriteTimeout = 60000;

                    if (count > 0)
                    {
                        using (Stream reqStream = req.GetRequestStream())
                        {
                            reqStream.Write(buf, 0, count);
                        }
                    }
                    using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse()) { }
                    return;
                }
                catch (Exception ex)
                {
                    lastErr = ex;
                    Thread.Sleep(400 * (attempt + 1));
                }
            }
            if (lastErr != null) throw lastErr;
        }

        private static void ReportPullError(string baseUrl, string token, string transferId, string err)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(baseUrl + "/api/agent/transfers/" + transferId + "/error");
                req.Method = "POST";
                req.ContentType = "application/json";
                req.Headers["X-Node-Token"] = token;
                byte[] bytes = Encoding.UTF8.GetBytes("{\"error\":\"" + JsonUtil.Escape(err) + "\"}");
                req.ContentLength = bytes.Length;
                using (Stream s = req.GetRequestStream()) { s.Write(bytes, 0, bytes.Length); }
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse()) { }
            }
            catch { }
        }

        public static string PushFileSync(string serverUrl, string token, string transferId, string dirPath, string filename, bool createDir)
        {
            string baseUrl = serverUrl.TrimEnd('/');
            if (createDir && !Directory.Exists(dirPath))
            {
                Directory.CreateDirectory(dirPath);
            }
            if (!Directory.Exists(dirPath))
            {
                throw new DirectoryNotFoundException("Target folder does not exist: " + dirPath);
            }
            string dest = Path.Combine(dirPath, filename);
            string temp = dest + ".part_" + transferId;

            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(baseUrl + "/api/agent/transfers/" + transferId + "/download");
            req.Method = "GET";
            req.Headers["X-Node-Token"] = token;
            req.Timeout = 300000;

            long written = 0;
            byte[] buf = new byte[262144];
            using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
            using (Stream rs = resp.GetResponseStream())
            using (FileStream fs = new FileStream(temp, FileMode.Create, FileAccess.Write, FileShare.None))
            {
                int read;
                while ((read = rs.Read(buf, 0, buf.Length)) > 0)
                {
                    fs.Write(buf, 0, read);
                    written += read;
                }
            }
            if (File.Exists(dest)) File.Delete(dest);
            File.Move(temp, dest);
            return dest + "|" + written.ToString();
        }
    }

    public static class CmdRunner
    {
        private static string Truncate(string s, int maxLen)
        {
            if (string.IsNullOrEmpty(s)) return "";
            if (s.Length <= maxLen) return s;
            return s.Substring(0, maxLen) + "\r\n... [output truncated at 256 KB]";
        }

        public static void RunAsync(string command, string cwd, int timeoutSec, string requestId, ConcurrentQueue<string> outQueue)
        {
            Thread t = new Thread(delegate()
            {
                Stopwatch sw = Stopwatch.StartNew();
                string stdout = "";
                string stderr = "";
                int exitCode = -1;
                string usedCwd = string.IsNullOrEmpty(cwd) || !Directory.Exists(cwd)
                    ? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile)
                    : cwd;
                if (timeoutSec < 3) timeoutSec = 3;
                if (timeoutSec > 120) timeoutSec = 120;

                try
                {
                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = "cmd.exe";
                    psi.Arguments = "/c " + command;
                    psi.WorkingDirectory = usedCwd;
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.RedirectStandardOutput = true;
                    psi.RedirectStandardError = true;

                    using (Process p = new Process())
                    {
                        p.StartInfo = psi;
                        p.Start();
                        System.Threading.Tasks.Task<string> outTask = p.StandardOutput.ReadToEndAsync();
                        System.Threading.Tasks.Task<string> errTask = p.StandardError.ReadToEndAsync();

                        if (!p.WaitForExit(timeoutSec * 1000))
                        {
                            try { p.Kill(); } catch { }
                            stderr = "Command timed out after " + timeoutSec.ToString() + "s.";
                            exitCode = -1;
                        }
                        else
                        {
                            exitCode = p.ExitCode;
                        }
                        try { if (outTask.Wait(1500)) stdout = outTask.Result; } catch { }
                        try { if (errTask.Wait(1500)) stderr = string.IsNullOrEmpty(stderr) ? errTask.Result : (stderr + "\r\n" + errTask.Result); } catch { }
                    }
                }
                catch (Exception ex)
                {
                    stderr = ex.Message;
                    exitCode = -1;
                }

                sw.Stop();
                StringBuilder sb = new StringBuilder(512);
                sb.Append("{\"type\":\"run_cmd_result\"");
                sb.Append(",\"request_id\":\"").Append(JsonUtil.Escape(requestId)).Append('"');
                sb.Append(",\"exit_code\":").Append(exitCode);
                sb.Append(",\"duration_ms\":").Append(sw.ElapsedMilliseconds);
                sb.Append(",\"cwd\":\"").Append(JsonUtil.Escape(usedCwd)).Append('"');
                sb.Append(",\"stdout\":\"").Append(JsonUtil.Escape(Truncate(stdout, 262144))).Append('"');
                sb.Append(",\"stderr\":\"").Append(JsonUtil.Escape(Truncate(stderr, 65536))).Append('"');
                sb.Append('}');
                outQueue.Enqueue(sb.ToString());
            });
            t.IsBackground = true;
            t.Start();
        }
    }
}
'@

$csharpSource = $csharpSource.Replace("__EXTS_CS__", '__EXTS_CS_VALUE__').Replace("__SKIP_DIRS_CS__", '__SKIP_DIRS_CS_VALUE__')

Add-Type -TypeDefinition $csharpSource -Language CSharp

function Get-NodeDrives {
    $usbDriveLetters = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    try {
        $usbDisks = Get-CimInstance Win32_DiskDrive -ErrorAction SilentlyContinue | Where-Object {
            $_.InterfaceType -eq 'USB' -or $_.MediaType -match 'External'
        }
        foreach ($disk in $usbDisks) {
            $parts = Get-CimInstance -Query "ASSOCIATORS OF {Win32_DiskDrive.DeviceID='$($disk.DeviceID.Replace('\','\\'))'} WHERE AssocClass=Win32_DiskDriveToDiskPartition" -ErrorAction SilentlyContinue
            foreach ($part in $parts) {
                $lds = Get-CimInstance -Query "ASSOCIATORS OF {Win32_DiskPartition.DeviceID='$($part.DeviceID)'} WHERE AssocClass=Win32_LogicalDiskToPartition" -ErrorAction SilentlyContinue
                foreach ($ld in $lds) {
                    [void]$usbDriveLetters.Add($ld.DeviceID.TrimEnd(':') + ":\")
                }
            }
        }
    } catch {}

    $sysDrive = ($env:SystemDrive.TrimEnd('\') + "\").ToUpper()
    $drivesOut = @()
    $workItems = New-Object 'System.Collections.Generic.List[AssetAgent.DriveWorkItem]'

    foreach ($di in [System.IO.DriveInfo]::GetDrives()) {
        try {
            if (-not $di.IsReady) { continue }
            if ($di.DriveType -eq [System.IO.DriveType]::CDRom) { continue }
            $root = $di.Name.ToUpper()
            $isRemovable = ($di.DriveType -eq [System.IO.DriveType]::Removable) -or $usbDriveLetters.Contains($root)
            $isSystem = ($root -eq $sysDrive)
            $priority = if ($isRemovable) { 1 } elseif (-not $isSystem) { 2 } else { 3 }
            $label = try { $di.VolumeLabel } catch { "" }

            $drivesOut += [PSCustomObject]@{
                root        = $root
                label       = $label
                drive_type  = $di.DriveType.ToString()
                is_external = $isRemovable
                is_system   = $isSystem
                priority    = $priority
                total_bytes = [int64]$di.TotalSize
                free_bytes  = [int64]$di.AvailableFreeSpace
            }

            $wi = New-Object AssetAgent.DriveWorkItem
            $wi.Root = $root
            $wi.Label = $label
            $wi.Priority = $priority
            $wi.IsSystemDrive = $isSystem
            $workItems.Add($wi)
        } catch {}
    }

    return @{
        Metadata = $drivesOut
        WorkItems = ($workItems.ToArray())
    }
}

function Get-LocalIPv4 {
    try {
        $addrs = [System.Net.Dns]::GetHostAddresses([System.Net.Dns]::GetHostName()) |
            Where-Object { $_.AddressFamily -eq 'InterNetwork' -and -not $_.ToString().StartsWith('127.') -and -not $_.ToString().StartsWith('169.254.') }
        if ($addrs) { return ($addrs | Select-Object -First 1).ToString() }
    } catch {}
    return ""
}

$scanner = New-Object AssetAgent.FastScanner($ServerUrl, $Token, $env:COMPUTERNAME, $SkipWindowsDir, $SkipAppAndProgramDirs)
$wsSendLock = New-Object System.Threading.SemaphoreSlim(1, 1)
$outboundWsQueue = New-Object 'System.Collections.Concurrent.ConcurrentQueue[string]'

function Send-WsRaw($ws, [string]$json) {
    if ($ws.State -ne [System.Net.WebSockets.WebSocketState]::Open) { return }
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    $seg = New-Object System.ArraySegment[byte](,$bytes)
    $wsSendLock.Wait()
    try {
        if ($ws.State -eq [System.Net.WebSockets.WebSocketState]::Open) {
            [void]$ws.SendAsync($seg, [System.Net.WebSockets.WebSocketMessageType]::Text, $true, [System.Threading.CancellationToken]::None).GetAwaiter().GetResult()
        }
    } finally {
        [void]$wsSendLock.Release()
    }
}

function Send-WsJson($ws, $obj) {
    $json = ($obj | ConvertTo-Json -Depth 8 -Compress)
    Send-WsRaw $ws $json
}

function Build-WsUri($baseUrl, $token, $hostname) {
    if ($baseUrl.StartsWith("https://", [StringComparison]::OrdinalIgnoreCase)) {
        $wsBase = "wss://" + $baseUrl.Substring(8)
    } elseif ($baseUrl.StartsWith("http://", [StringComparison]::OrdinalIgnoreCase)) {
        $wsBase = "ws://" + $baseUrl.Substring(7)
    } else {
        $wsBase = "ws://" + $baseUrl
    }
    return "$wsBase/ws/agent?token=$([Uri]::EscapeDataString($token))&hostname=$([Uri]::EscapeDataString($hostname))"
}

$osDesc = [System.Environment]::OSVersion.VersionString
$psVer = "PowerShell " + $PSVersionTable.PSVersion.ToString()
$localIp = Get-LocalIPv4

# Auto-start parallel scan right away on first connect unless -SkipScanOnConnect
$firstConnect = $true

while ($true) {
    $ws = New-Object System.Net.WebSockets.ClientWebSocket
    $ws.Options.KeepAliveInterval = [TimeSpan]::FromSeconds(15)
    $cts = New-Object System.Threading.CancellationTokenSource
    try {
        $wsUri = [Uri](Build-WsUri $ServerUrl $Token $env:COMPUTERNAME)
        Write-Host "[$(Get-Date -Format 'HH:mm:ss')] Connecting to $ServerUrl ..." -ForegroundColor Yellow
        [void]$ws.ConnectAsync($wsUri, $cts.Token).GetAwaiter().GetResult()

        $driveData = Get-NodeDrives
        Send-WsJson $ws @{
            type       = "hello"
            hostname   = $env:COMPUTERNAME
            os_info    = $osDesc
            ps_version = $psVer
            local_ip   = $localIp
            drives     = $driveData.Metadata
            scanning   = $scanner.IsRunning
        }
        Write-Host "[$(Get-Date -Format 'HH:mm:ss')] Connected! Drives: $(($driveData.Metadata | ForEach-Object { $_.root }) -join ', ')" -ForegroundColor Green

        if ($firstConnect -and -not $SkipScanOnConnect.IsPresent) {
            $firstConnect = $false
            Write-Host "[$(Get-Date -Format 'HH:mm:ss')] Starting parallel multi-worker scan (External drives first)..." -ForegroundColor Cyan
            $scanner.Start($driveData.WorkItems)
        }

        # Background heartbeat & live progress ticker via Runspace / Timer? No, we loop ReceiveAsync with a 4s poll using a pending Receive task!
        $buf = New-Object byte[] 65536
        $ms = New-Object System.IO.MemoryStream
        $recvSeg = New-Object System.ArraySegment[byte](,$buf)
        $recvTask = $ws.ReceiveAsync($recvSeg, $cts.Token)
        $lastHb = [DateTime]::UtcNow

        while ($ws.State -eq [System.Net.WebSockets.WebSocketState]::Open) {
            $finishedInWait = $recvTask.Wait(350)

            $queuedJson = $null
            while ($outboundWsQueue.TryDequeue([ref]$queuedJson)) {
                Send-WsRaw $ws $queuedJson
            }

            $now = [DateTime]::UtcNow
            if (($now - $lastHb).TotalSeconds -ge 4 -or ($scanner.IsRunning -and ($now - $lastHb).TotalSeconds -ge 1.5)) {
                $lastHb = $now
                $progObj = $scanner.GetProgressJson() | ConvertFrom-Json
                $msgType = if ($scanner.IsRunning) { "scan_progress" } else { "heartbeat" }
                Send-WsJson $ws @{
                    type          = $msgType
                    scan_progress = $progObj
                }
            }

            if (-not $finishedInWait) {
                continue
            }

            $res = $recvTask.GetAwaiter().GetResult()
            if ($res.MessageType -eq [System.Net.WebSockets.WebSocketMessageType]::Close) {
                break
            }

            $ms.Write($buf, 0, $res.Count)
            if ($res.EndOfMessage) {
                $rawText = [System.Text.Encoding]::UTF8.GetString($ms.ToArray())
                $ms.SetLength(0)

                try {
                    $cmd = $rawText | ConvertFrom-Json
                    $ctype = $cmd.type
                    $reqId = $cmd.request_id

                    if ($ctype -eq "start_scan") {
                        $freshDrives = Get-NodeDrives
                        $targets = $freshDrives.WorkItems
                        if ($cmd.drive) {
                            $targetDrive = ($cmd.drive.TrimEnd('\') + "\").ToUpper()
                            $targets = @($targets | Where-Object { $_.Root.ToUpper() -eq $targetDrive })
                        }
                        if ($targets.Count -gt 0) {
                            $scanner.Start($targets)
                            Send-WsJson $ws @{ type = "start_scan_result"; request_id = $reqId; status = "started" }
                        } else {
                            Send-WsJson $ws @{ type = "start_scan_result"; request_id = $reqId; status = "error"; error = "Target drive not ready" }
                        }
                    }
                    elseif ($ctype -eq "stop_scan") {
                        $scanner.Stop()
                        Send-WsJson $ws @{ type = "stop_scan_result"; request_id = $reqId; status = "stopping" }
                    }
                    elseif ($ctype -eq "pull_file") {
                        [AssetAgent.StreamTransfer]::PullFileAsync($ServerUrl, $Token, [string]$cmd.transfer_id, [string]$cmd.path)
                    }
                    elseif ($ctype -eq "push_file") {
                        try {
                            $outInfo = [AssetAgent.StreamTransfer]::PushFileSync(
                                $ServerUrl, $Token, [string]$cmd.transfer_id,
                                [string]$cmd.dir_path, [string]$cmd.filename, [bool]$cmd.create_dir
                            )
                            $parts = $outInfo.Split("|")
                            Send-WsJson $ws @{
                                type       = "push_file_result"
                                request_id = $reqId
                                status     = "ok"
                                path       = $parts[0]
                                size       = [int64]$parts[1]
                            }
                        } catch {
                            Send-WsJson $ws @{
                                type       = "push_file_result"
                                request_id = $reqId
                                status     = "error"
                                error      = $_.Exception.Message
                            }
                        }
                    }
                    elseif ($ctype -eq "write_note") {
                        try {
                            $dirPath = [string]$cmd.dir_path
                            $fname = [string]$cmd.filename
                            $content = [string]$cmd.content
                            if (-not (Test-Path -LiteralPath $dirPath)) {
                                New-Item -ItemType Directory -Path $dirPath -Force | Out-Null
                            }
                            $targetPath = [System.IO.Path]::Combine($dirPath, $fname)
                            $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
                            [System.IO.File]::WriteAllText($targetPath, $content, $utf8NoBom)
                            $fi = Get-Item -LiteralPath $targetPath
                            Send-WsJson $ws @{
                                type       = "write_note_result"
                                request_id = $reqId
                                status     = "ok"
                                path       = $targetPath
                                size       = [int64]$fi.Length
                            }
                        } catch {
                            Send-WsJson $ws @{
                                type       = "write_note_result"
                                request_id = $reqId
                                status     = "error"
                                error      = $_.Exception.Message
                            }
                        }
                    }
                    elseif ($ctype -eq "run_cmd") {
                        $cmdText = [string]$cmd.command
                        $cwd = if ($cmd.cwd) { [string]$cmd.cwd } else { "" }
                        $timeoutSec = if ($cmd.timeout_sec) { [int]$cmd.timeout_sec } else { 30 }
                        [AssetAgent.CmdRunner]::RunAsync($cmdText, $cwd, $timeoutSec, [string]$reqId, $outboundWsQueue)
                    }
                    elseif ($ctype -eq "ping") {
                        Send-WsJson $ws @{ type = "pong"; request_id = $reqId }
                    }
                } catch {
                    Write-Host "[Command Error] $($_.Exception.Message)" -ForegroundColor Red
                }
            }

            $recvSeg = New-Object System.ArraySegment[byte](,$buf)
            $recvTask = $ws.ReceiveAsync($recvSeg, $cts.Token)
        }
    } catch {
        Write-Host "[$(Get-Date -Format 'HH:mm:ss')] Connection lost: $($_.Exception.Message)" -ForegroundColor DarkYellow
    } finally {
        try { $cts.Cancel() } catch {}
        try { $ws.Dispose() } catch {}
    }
    Start-Sleep -Seconds 3
}
'''
    script = script.replace("__DEFAULT_SERVER_URL__", default_server_url)
    script = script.replace("__DEFAULT_TOKEN__", default_token)
    script = script.replace("__WIN_FLAG__", win_flag)
    script = script.replace("__APP_FLAG__", app_flag)
    script = script.replace("__EXTS_CS_VALUE__", exts_cs)
    script = script.replace("__SKIP_DIRS_CS_VALUE__", skip_dirs_cs)
    return script


def render_connect_bat(server_url: str, token: str) -> str:
    """Generate a double-clickable Windows .bat launcher for quick USB / laptop connection."""
    return (
        "@echo off\r\n"
        "title Asset Inventory Node Agent\r\n"
        "echo Connecting %COMPUTERNAME% to Asset Inventory Orchestrator...\r\n"
        f'powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-Expression (Invoke-RestMethod -Uri \'{server_url}/agent.ps1?token={token}&server={server_url}\')"\r\n'
        "pause\r\n"
    )


def render_install_startup_ps1(server_url: str, token: str) -> str:
    """Install a persistent hidden Windows Startup runner so the laptop auto-connects every boot."""
    clean_url = server_url.rstrip("/")
    return f'''$ErrorActionPreference = "Stop"
$dir = Join-Path $env:LOCALAPPDATA "AssetInventoryAgent"
New-Item -ItemType Directory -Path $dir -Force | Out-Null

$runnerPath = Join-Path $dir "run-agent.ps1"
$cachedAgentPath = Join-Path $dir "agent-cached.ps1"
$startupDir = [Environment]::GetFolderPath("Startup")
$vbsPath = Join-Path $startupDir "AssetInventoryAgent.vbs"

$runnerContent = @'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$serverUrl = "{clean_url}"
$token = "{token}"
$cachedPath = "{clean_url}"
$dir = Join-Path $env:LOCALAPPDATA "AssetInventoryAgent"
$cachedAgent = Join-Path $dir "agent-cached.ps1"
$agentUri = "$serverUrl/agent.ps1?token=$([Uri]::EscapeDataString($token))&server=$([Uri]::EscapeDataString($serverUrl))"

while ($true) {{
    try {{
        $scriptText = Invoke-RestMethod -Uri $agentUri -TimeoutSec 20
        if ($scriptText -and $scriptText.Contains("AssetAgent")) {{
            [System.IO.File]::WriteAllText($cachedAgent, $scriptText, (New-Object System.Text.UTF8Encoding($false)))
        }}
    }} catch {{}}

    if (Test-Path $cachedAgent) {{
        try {{
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $cachedAgent -ServerUrl $serverUrl -Token $token
        }} catch {{}}
    }}
    Start-Sleep -Seconds 5
}}
'@

$utf8 = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($runnerPath, $runnerContent, $utf8)

$vbsContent = "Set objShell = CreateObject(`"WScript.Shell`")`r`nobjShell.Run `"powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"`"$runnerPath`"`"`", 0, False`r`n"
[System.IO.File]::WriteAllText($vbsPath, $vbsContent, $utf8)

# Pre-cache agent.ps1 right now and start immediately in background
try {{
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $agentUri = "{clean_url}/agent.ps1?token=$([Uri]::EscapeDataString('{token}'))&server=$([Uri]::EscapeDataString('{clean_url}'))"
    $txt = Invoke-RestMethod -Uri $agentUri -TimeoutSec 20
    if ($txt -and $txt.Contains("AssetAgent")) {{
        [System.IO.File]::WriteAllText($cachedAgentPath, $txt, $utf8)
    }}
}} catch {{}}

Start-Process -FilePath "wscript.exe" -ArgumentList "`"$vbsPath`""
Write-Host "Installed! $env:COMPUTERNAME will now auto-connect on every Windows startup and is starting in the background now." -ForegroundColor Green
'''


def render_uninstall_startup_ps1() -> str:
    return r'''$startupDir = [Environment]::GetFolderPath("Startup")
$vbsPath = Join-Path $startupDir "AssetInventoryAgent.vbs"
$dir = Join-Path $env:LOCALAPPDATA "AssetInventoryAgent"
if (Test-Path $vbsPath) { Remove-Item $vbsPath -Force }
if (Test-Path $dir) { Remove-Item $dir -Recurse -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'AssetInventoryAgent' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Host "Uninstalled AssetInventoryAgent startup runner." -ForegroundColor Yellow
'''

