// Native Windows 10/11 WebView2 desktop shell for Paper RAG Studio.
// Written in pure C# 5.0 so Windows' built-in .NET Framework 4.x csc.exe
// compiles it directly with zero Visual Studio / .NET SDK prerequisites.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32.SafeHandles;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace PaperRAGDesktop
{
    [DataContract]
    internal sealed class DesktopConfig
    {
        [DataMember(Name = "app_name")]
        public string AppName;

        [DataMember(Name = "app_user_model_id")]
        public string AppUserModelId;

        [DataMember(Name = "port")]
        public int Port;

        [DataMember(Name = "project_root")]
        public string ProjectRoot;

        [DataMember(Name = "config_path")]
        public string ConfigPath;

        [DataMember(Name = "backend_script")]
        public string BackendScript;

        [DataMember(Name = "python_exe")]
        public string PythonExe;

        [DataMember(Name = "user_data_dir")]
        public string UserDataDir;

        [DataMember(Name = "compat_launcher")]
        public string CompatLauncher;
    }

    [DataContract]
    internal sealed class HealthPayload
    {
        [DataMember(Name = "ok")]
        public bool Ok;

        [DataMember(Name = "app")]
        public string App;

        [DataMember(Name = "config_path")]
        public string ConfigPath;
    }

    internal enum HealthStatus
    {
        Healthy,
        Unreachable,
        WrongBackend
    }

    internal enum NavigationDecision
    {
        Allow,
        OpenSnapshot,
        OpenExternal,
        Block
    }

    internal static class NativeMethods
    {
        internal const uint ASFW_ANY = 0xFFFFFFFF;
        internal const int SW_RESTORE = 9;
        internal const uint WM_SETICON = 0x0080;
        internal static readonly IntPtr ICON_SMALL = new IntPtr(0);
        internal static readonly IntPtr ICON_BIG = new IntPtr(1);
        internal static readonly IntPtr HWND_BROADCAST = new IntPtr(0xFFFF);
        internal static readonly IntPtr DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = new IntPtr(-4);
        internal const int PROCESS_PER_MONITOR_DPI_AWARE = 2;

        internal const ushort IMAGE_FILE_MACHINE_UNKNOWN = 0x0000;
        internal const ushort IMAGE_FILE_MACHINE_I386 = 0x014C;
        internal const ushort IMAGE_FILE_MACHINE_AMD64 = 0x8664;
        internal const ushort IMAGE_FILE_MACHINE_ARM64 = 0xAA64;

        internal const uint FILE_SHARE_READ = 0x00000001;
        internal const uint FILE_SHARE_WRITE = 0x00000002;
        internal const uint FILE_SHARE_DELETE = 0x00000004;
        internal const uint OPEN_EXISTING = 3;
        internal const uint FILE_FLAG_BACKUP_SEMANTICS = 0x02000000;
        internal const uint FILE_NAME_NORMALIZED = 0x0;

        [DllImport("shell32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern uint RegisterWindowMessage(string lpString);

        [DllImport("user32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool AllowSetForegroundWindow(uint dwProcessId);

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        internal static extern IntPtr SendMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        [DllImport("kernel32.dll")]
        internal static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool IsWow64Process2(
            IntPtr hProcess,
            out ushort pProcessMachine,
            out ushort pNativeMachine);

        [DllImport("user32.dll")]
        [return: MarshalAs(UnmanagedType.Bool)]
        internal static extern bool SetProcessDPIAware();

        [DllImport("user32.dll")]
        internal static extern IntPtr SetProcessDpiAwarenessContext(IntPtr value);

        [DllImport("shcore.dll")]
        internal static extern int SetProcessDpiAwareness(int value);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern SafeFileHandle CreateFile(
            string lpFileName,
            uint dwDesiredAccess,
            uint dwShareMode,
            IntPtr lpSecurityAttributes,
            uint dwCreationDisposition,
            uint dwFlagsAndAttributes,
            IntPtr hTemplateFile);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        internal static extern uint GetFinalPathNameByHandle(
            SafeFileHandle hFile,
            StringBuilder lpszFilePath,
            uint cchFilePath,
            uint dwFlags);

        internal static void EnableHighDpi()
        {
            try
            {
                if (SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) != IntPtr.Zero)
                {
                    return;
                }
            }
            catch (EntryPointNotFoundException)
            {
            }
            catch (DllNotFoundException)
            {
            }

            try
            {
                if (SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE) == 0)
                {
                    return;
                }
            }
            catch (EntryPointNotFoundException)
            {
            }
            catch (DllNotFoundException)
            {
            }

            try
            {
                SetProcessDPIAware();
            }
            catch (Exception)
            {
            }
        }

        internal static string GetProcessRuntimeIdentifier()
        {
            try
            {
                ushort processMachine;
                ushort nativeMachine;
                if (IsWow64Process2(GetCurrentProcess(), out processMachine, out nativeMachine))
                {
                    ushort effective = processMachine != IMAGE_FILE_MACHINE_UNKNOWN ? processMachine : nativeMachine;
                    if (effective == IMAGE_FILE_MACHINE_ARM64)
                    {
                        return "win-arm64";
                    }
                    if (effective == IMAGE_FILE_MACHINE_AMD64)
                    {
                        return "win-x64";
                    }
                    if (effective == IMAGE_FILE_MACHINE_I386)
                    {
                        return "win-x86";
                    }
                }
            }
            catch (EntryPointNotFoundException)
            {
            }
            catch (DllNotFoundException)
            {
            }
            catch (Exception)
            {
            }
            return Environment.Is64BitProcess ? "win-x64" : "win-x86";
        }
    }

    internal static class PathHelper
    {
        internal static string NormalizeWindowsPath(string path)
        {
            if (string.IsNullOrWhiteSpace(path))
            {
                return string.Empty;
            }
            string candidate = path.Trim();
            if (!Path.IsPathRooted(candidate))
            {
                return string.Empty;
            }
            string full;
            try
            {
                full = Path.GetFullPath(candidate);
            }
            catch (Exception)
            {
                return string.Empty;
            }

            string resolved = TryGetFinalPath(full);
            if (!string.IsNullOrEmpty(resolved))
            {
                full = resolved;
            }

            string root = Path.GetPathRoot(full);
            if (!string.IsNullOrEmpty(root) && full.Length > root.Length)
            {
                full = full.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            }
            return full;
        }

        private static string TryGetFinalPath(string fullPath)
        {
            if (!File.Exists(fullPath) && !Directory.Exists(fullPath))
            {
                return null;
            }
            try
            {
                using (SafeFileHandle handle = NativeMethods.CreateFile(
                    fullPath,
                    0,
                    NativeMethods.FILE_SHARE_READ | NativeMethods.FILE_SHARE_WRITE | NativeMethods.FILE_SHARE_DELETE,
                    IntPtr.Zero,
                    NativeMethods.OPEN_EXISTING,
                    NativeMethods.FILE_FLAG_BACKUP_SEMANTICS,
                    IntPtr.Zero))
                {
                    if (handle == null || handle.IsInvalid)
                    {
                        return null;
                    }
                    StringBuilder sb = new StringBuilder(512);
                    uint len = NativeMethods.GetFinalPathNameByHandle(
                        handle,
                        sb,
                        (uint)sb.Capacity,
                        NativeMethods.FILE_NAME_NORMALIZED);
                    if (len == 0)
                    {
                        return null;
                    }
                    if (len >= sb.Capacity)
                    {
                        sb = new StringBuilder((int)len + 2);
                        len = NativeMethods.GetFinalPathNameByHandle(
                            handle,
                            sb,
                            (uint)sb.Capacity,
                            NativeMethods.FILE_NAME_NORMALIZED);
                        if (len == 0 || len >= sb.Capacity)
                        {
                            return null;
                        }
                    }
                    string result = sb.ToString(0, (int)len);
                    if (result.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase))
                    {
                        result = @"\\" + result.Substring(8);
                    }
                    else if (result.StartsWith(@"\\?\", StringComparison.Ordinal))
                    {
                        result = result.Substring(4);
                    }
                    return result;
                }
            }
            catch (Exception)
            {
                return null;
            }
        }

        internal static string ComputeInstanceKey(string configPath)
        {
            string normalized = NormalizeWindowsPath(configPath);
            if (string.IsNullOrEmpty(normalized))
            {
                normalized = (configPath ?? string.Empty).Trim();
            }
            byte[] bytes = Encoding.UTF8.GetBytes(normalized.ToLowerInvariant());
            using (SHA256 sha = SHA256.Create())
            {
                byte[] hash = sha.ComputeHash(bytes);
                StringBuilder sb = new StringBuilder(16);
                for (int i = 0; i < 8; i++)
                {
                    sb.Append(hash[i].ToString("x2"));
                }
                return sb.ToString();
            }
        }
    }

    internal static class NavigationPolicy
    {
        internal static bool IsLoopbackHost(string host)
        {
            if (string.IsNullOrEmpty(host))
            {
                return false;
            }
            return string.Equals(host, "127.0.0.1", StringComparison.OrdinalIgnoreCase)
                || string.Equals(host, "localhost", StringComparison.OrdinalIgnoreCase)
                || string.Equals(host, "::1", StringComparison.OrdinalIgnoreCase)
                || string.Equals(host, "[::1]", StringComparison.OrdinalIgnoreCase);
        }

        internal static bool IsSameOriginStudio(Uri uri, int port)
        {
            if (uri == null || !uri.IsAbsoluteUri)
            {
                return false;
            }
            return string.Equals(uri.Scheme, "http", StringComparison.OrdinalIgnoreCase)
                && string.Equals(uri.Host, "127.0.0.1", StringComparison.OrdinalIgnoreCase)
                && string.IsNullOrEmpty(uri.UserInfo)
                && uri.Port == port;
        }

        internal static bool IsExternalHttpUri(Uri uri)
        {
            if (uri == null || !uri.IsAbsoluteUri)
            {
                return false;
            }
            bool isHttp = string.Equals(uri.Scheme, "http", StringComparison.OrdinalIgnoreCase)
                || string.Equals(uri.Scheme, "https", StringComparison.OrdinalIgnoreCase);
            return isHttp && !IsLoopbackHost(uri.Host);
        }

        private static string SafeUnescape(string raw)
        {
            if (string.IsNullOrEmpty(raw))
            {
                return string.Empty;
            }
            string replaced = raw.Replace('+', ' ');
            try
            {
                return Uri.UnescapeDataString(replaced);
            }
            catch (UriFormatException)
            {
                return replaced;
            }
        }

        internal static bool HasQueryFlag(Uri uri, string key, string expectedValue)
        {
            if (uri == null || string.IsNullOrEmpty(uri.Query))
            {
                return false;
            }
            string q = uri.Query;
            if (q.StartsWith("?", StringComparison.Ordinal))
            {
                q = q.Substring(1);
            }
            string[] parts = q.Split('&');
            for (int i = 0; i < parts.Length; i++)
            {
                string part = parts[i];
                if (string.IsNullOrEmpty(part))
                {
                    continue;
                }
                int eq = part.IndexOf('=');
                string k;
                string v;
                if (eq >= 0)
                {
                    k = SafeUnescape(part.Substring(0, eq));
                    v = SafeUnescape(part.Substring(eq + 1));
                }
                else
                {
                    k = SafeUnescape(part);
                    v = string.Empty;
                }
                if (string.Equals(k, key, StringComparison.Ordinal)
                    && string.Equals(v, expectedValue, StringComparison.Ordinal))
                {
                    return true;
                }
            }
            return false;
        }

        internal static bool IsSnapshotEndpoint(Uri uri, int port)
        {
            return IsSameOriginStudio(uri, port)
                && string.Equals(uri.AbsolutePath, "/api/file/snapshot", StringComparison.Ordinal);
        }

        internal static bool IsSnapshotPreviewUri(Uri uri, int port)
        {
            return IsSnapshotEndpoint(uri, port) && !HasQueryFlag(uri, "download", "1");
        }

        internal static bool IsAllowedDownloadSource(string rawUri, int port)
        {
            if (string.IsNullOrWhiteSpace(rawUri))
            {
                return false;
            }
            string blobPrefix = string.Format("blob:http://127.0.0.1:{0}/", port);
            if (rawUri.StartsWith(blobPrefix, StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
            Uri uri;
            if (!Uri.TryCreate(rawUri, UriKind.Absolute, out uri))
            {
                return false;
            }
            return IsSameOriginStudio(uri, port);
        }

        internal static NavigationDecision EvaluateMainNavigation(
            string rawUri,
            int port,
            bool isUserInitiated,
            bool allowRecoveryDocument)
        {
            if (string.IsNullOrWhiteSpace(rawUri))
            {
                return NavigationDecision.Block;
            }
            if (allowRecoveryDocument
                && string.Equals(rawUri, "about:blank", StringComparison.OrdinalIgnoreCase))
            {
                return NavigationDecision.Allow;
            }

            Uri uri;
            if (!Uri.TryCreate(rawUri, UriKind.Absolute, out uri))
            {
                return NavigationDecision.Block;
            }
            if (IsSnapshotPreviewUri(uri, port))
            {
                return NavigationDecision.OpenSnapshot;
            }
            if (IsSameOriginStudio(uri, port))
            {
                return NavigationDecision.Allow;
            }
            if (IsExternalHttpUri(uri))
            {
                return isUserInitiated ? NavigationDecision.OpenExternal : NavigationDecision.Block;
            }
            return NavigationDecision.Block;
        }

        internal static NavigationDecision EvaluateMainNewWindow(
            string rawUri,
            int port,
            bool isUserInitiated)
        {
            Uri uri;
            if (string.IsNullOrWhiteSpace(rawUri) || !Uri.TryCreate(rawUri, UriKind.Absolute, out uri))
            {
                return NavigationDecision.Block;
            }
            if (IsSnapshotPreviewUri(uri, port))
            {
                return NavigationDecision.OpenSnapshot;
            }
            if (isUserInitiated && IsExternalHttpUri(uri))
            {
                return NavigationDecision.OpenExternal;
            }
            return NavigationDecision.Block;
        }

        internal static NavigationDecision EvaluateSnapshotNavigation(
            string rawUri,
            Uri archiveUri,
            int port,
            bool alreadyStarted,
            bool isRedirected,
            bool isUserInitiated)
        {
            Uri uri;
            if (string.IsNullOrWhiteSpace(rawUri) || !Uri.TryCreate(rawUri, UriKind.Absolute, out uri))
            {
                return NavigationDecision.Block;
            }

            if (!alreadyStarted && !isRedirected && archiveUri != null)
            {
                bool exactMatch = IsSnapshotPreviewUri(uri, port)
                    && Uri.Compare(
                        uri,
                        archiveUri,
                        UriComponents.SchemeAndServer | UriComponents.PathAndQuery,
                        UriFormat.UriEscaped,
                        StringComparison.Ordinal) == 0;
                if (exactMatch)
                {
                    return NavigationDecision.Allow;
                }
                return NavigationDecision.Block;
            }

            if (isUserInitiated && IsExternalHttpUri(uri))
            {
                return NavigationDecision.OpenExternal;
            }
            return NavigationDecision.Block;
        }

        internal static NavigationDecision EvaluateSnapshotNewWindow(string rawUri, bool isUserInitiated)
        {
            Uri uri;
            if (string.IsNullOrWhiteSpace(rawUri) || !Uri.TryCreate(rawUri, UriKind.Absolute, out uri))
            {
                return NavigationDecision.Block;
            }
            if (isUserInitiated && IsExternalHttpUri(uri))
            {
                return NavigationDecision.OpenExternal;
            }
            return NavigationDecision.Block;
        }

        internal static bool IsHtmlContentType(string contentType)
        {
            if (string.IsNullOrWhiteSpace(contentType))
            {
                return false;
            }
            string mediaType = contentType;
            int semi = mediaType.IndexOf(';');
            if (semi >= 0)
            {
                mediaType = mediaType.Substring(0, semi);
            }
            return string.Equals(mediaType.Trim(), "text/html", StringComparison.OrdinalIgnoreCase);
        }

        internal static string SanitizeDownloadFilename(string suggested)
        {
            // Path.GetFileName on .NET Framework treats ':' as a volume separator
            // even inside a filename. Strip only the directory before sanitizing.
            string name = (suggested ?? string.Empty).Trim();
            int split = Math.Max(name.LastIndexOf('\\'), name.LastIndexOf('/'));
            name = name.Substring(split + 1);
            if (string.IsNullOrWhiteSpace(name))
            {
                return "download";
            }
            char[] invalid = Path.GetInvalidFileNameChars();
            StringBuilder sb = new StringBuilder(name.Length);
            for (int i = 0; i < name.Length; i++)
            {
                char ch = name[i];
                if (ch < 0x20 || Array.IndexOf(invalid, ch) >= 0)
                {
                    sb.Append('_');
                }
                else
                {
                    sb.Append(ch);
                }
            }
            string cleaned = sb.ToString().Trim().TrimEnd('.', ' ');
            if (string.IsNullOrEmpty(cleaned) || cleaned == "." || cleaned == "..")
            {
                return "download";
            }
            string stem = cleaned.Split('.')[0].TrimEnd().ToUpperInvariant();
            if (stem == "CON" || stem == "NUL" || stem == "AUX" || stem == "PRN"
                || (stem.Length == 4 && (stem.StartsWith("COM") || stem.StartsWith("LPT"))
                    && char.IsDigit(stem[3])))
            {
                return "_" + cleaned;
            }
            return cleaned;
        }

        internal static void OpenExternalUrl(string rawUri)
        {
            Uri uri;
            if (string.IsNullOrWhiteSpace(rawUri) || !Uri.TryCreate(rawUri, UriKind.Absolute, out uri))
            {
                return;
            }
            if (!IsExternalHttpUri(uri))
            {
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(uri.AbsoluteUri);
                psi.UseShellExecute = true;
                Process proc = Process.Start(psi);
                if (proc != null)
                {
                    proc.Dispose();
                }
            }
            catch (Exception)
            {
            }
        }
    }

    internal static class HealthChecker
    {
        internal static HealthStatus Check(int port, string expectedConfigPath, int timeoutMs)
        {
            string normalizedExpected = PathHelper.NormalizeWindowsPath(expectedConfigPath);
            if (string.IsNullOrEmpty(normalizedExpected) || !File.Exists(normalizedExpected))
            {
                return HealthStatus.WrongBackend;
            }

            string healthUrl = string.Format("http://127.0.0.1:{0}/api/health", port);
            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(healthUrl);
            req.Method = "GET";
            req.Proxy = null;
            req.AllowAutoRedirect = false;
            req.Timeout = timeoutMs;
            req.ReadWriteTimeout = timeoutMs;
            req.KeepAlive = false;
            req.Headers["Cache-Control"] = "no-store";

            try
            {
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    if (resp.StatusCode != HttpStatusCode.OK)
                    {
                        return HealthStatus.WrongBackend;
                    }
                    using (Stream stream = resp.GetResponseStream())
                    {
                        if (stream == null)
                        {
                            return HealthStatus.WrongBackend;
                        }
                        DataContractJsonSerializer serializer = new DataContractJsonSerializer(typeof(HealthPayload));
                        HealthPayload payload = serializer.ReadObject(stream) as HealthPayload;
                        if (payload == null
                            || !payload.Ok
                            || !string.Equals(payload.App, "Paper RAG Studio", StringComparison.Ordinal)
                            || string.IsNullOrWhiteSpace(payload.ConfigPath)
                            || !Path.IsPathRooted(payload.ConfigPath))
                        {
                            return HealthStatus.WrongBackend;
                        }
                        string actualNormalized = PathHelper.NormalizeWindowsPath(payload.ConfigPath);
                        if (string.IsNullOrEmpty(actualNormalized))
                        {
                            return HealthStatus.WrongBackend;
                        }
                        if (!string.Equals(actualNormalized, normalizedExpected, StringComparison.OrdinalIgnoreCase))
                        {
                            return HealthStatus.WrongBackend;
                        }
                        return HealthStatus.Healthy;
                    }
                }
            }
            catch (WebException ex)
            {
                HttpWebResponse errorResponse = ex.Response as HttpWebResponse;
                if (errorResponse != null)
                {
                    try
                    {
                        return HealthStatus.WrongBackend;
                    }
                    finally
                    {
                        errorResponse.Close();
                    }
                }
                return HealthStatus.Unreachable;
            }
            catch (SerializationException)
            {
                return HealthStatus.WrongBackend;
            }
            catch (Exception)
            {
                return HealthStatus.Unreachable;
            }
        }
    }

    internal static class UiPages
    {
        internal const string DefaultAppName = "\u4e2a\u4ebarag\u77e5\u8bc6\u5e93";
        internal const string ConnectingTitle = "\u6b63\u5728\u8fde\u63a5\u672c\u673a\u5de5\u4f5c\u53f0\u2026";
        internal const string FailedHeading = "\u5de5\u4f5c\u53f0\u6682\u65f6\u65e0\u6cd5\u6253\u5f00";
        internal const string DefaultFailureMessage =
            "\u8bf7\u70b9\u300c\u91cd\u65b0\u8fde\u63a5\u300d\u3002\u82e5\u4ecd\u672a\u6253\u5f00\uff0c\u8bf7\u68c0\u67e5\u5b89\u88c5\u76ee\u5f55\u662f\u5426\u5df2\u79fb\u52a8\u3002";
        internal const string WrongBackendMessage =
            "\u65e0\u6cd5\u786e\u8ba4\u5f53\u524d\u540e\u53f0\u8fde\u63a5\u7684\u662f\u8fd9\u4efd\u77e5\u8bc6\u5e93\u3002\u8bf7\u5148\u5173\u95ed\u5176\u4ed6\u5b89\u88c5\u76ee\u5f55\u7684\u540e\u53f0\uff0c\u518d\u70b9\u300c\u91cd\u65b0\u8fde\u63a5\u300d\u3002";
        internal const string CrashFailureMessage =
            "\u754c\u9762\u6e32\u67d3\u610f\u5916\u4e2d\u65ad\uff0c\u5df2\u4fdd\u5b58\u7684\u8d44\u6599\u4e0d\u53d7\u5f71\u54cd\u3002\u8bf7\u70b9\u300c\u91cd\u65b0\u8fde\u63a5\u300d\u6062\u590d\u663e\u793a\u3002";
        internal const string SnapshotWindowTitle = "\u91c7\u96c6\u65f6\u7684\u9875\u9762";
        internal const string RetryLabel = "\u91cd\u65b0\u8fde\u63a5";
        internal const string CloseLabel = "\u5173\u95ed\u7a97\u53e3";
        internal const string DownloadFailedTitle = "\u6587\u4ef6\u672a\u80fd\u4fdd\u5b58";
        internal const string DownloadFailedBody =
            "\u8bf7\u68c0\u67e5\u5269\u4f59\u7a7a\u95f4\uff0c\u6362\u4e00\u4e2a\u6587\u4ef6\u540d\u6216\u4fdd\u5b58\u4f4d\u7f6e\u540e\u91cd\u65b0\u4e0b\u8f7d\u3002";

        internal static string HtmlEscape(string input)
        {
            if (string.IsNullOrEmpty(input))
            {
                return string.Empty;
            }
            StringBuilder sb = new StringBuilder(input.Length + 16);
            for (int i = 0; i < input.Length; i++)
            {
                char ch = input[i];
                switch (ch)
                {
                    case '&':
                        sb.Append("&amp;");
                        break;
                    case '<':
                        sb.Append("&lt;");
                        break;
                    case '>':
                        sb.Append("&gt;");
                        break;
                    case '"':
                        sb.Append("&quot;");
                        break;
                    case '\'':
                        sb.Append("&#39;");
                        break;
                    default:
                        sb.Append(ch);
                        break;
                }
            }
            return sb.ToString();
        }

        internal static string JsonStringLiteral(string input)
        {
            if (input == null)
            {
                return "null";
            }
            StringBuilder sb = new StringBuilder(input.Length + 8);
            sb.Append('"');
            for (int i = 0; i < input.Length; i++)
            {
                char ch = input[i];
                switch (ch)
                {
                    case '\\':
                        sb.Append("\\\\");
                        break;
                    case '"':
                        sb.Append("\\\"");
                        break;
                    case '\r':
                        sb.Append("\\r");
                        break;
                    case '\n':
                        sb.Append("\\n");
                        break;
                    case '\t':
                        sb.Append("\\t");
                        break;
                    default:
                        if (ch < 0x20 || ch == '<' || ch == '>' || ch == '\u2028' || ch == '\u2029')
                        {
                            sb.AppendFormat("\\u{0:x4}", (int)ch);
                        }
                        else
                        {
                            sb.Append(ch);
                        }
                        break;
                }
            }
            sb.Append('"');
            return sb.ToString();
        }

        internal static string BuildLoadingHtml(string statusText)
        {
            string safeStatus = HtmlEscape(string.IsNullOrWhiteSpace(statusText) ? ConnectingTitle : statusText);
            return "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                + "<title>" + safeStatus + "</title>"
                + "<style>"
                + "html,body{margin:0;height:100%;background:#faf8f4;color:#27241f;"
                + "font-family:'Microsoft YaHei UI','Segoe UI',sans-serif;}"
                + "body{display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box;}"
                + ".card{max-width:440px;width:100%;background:#fffdf9;border:1px solid #e2ddd3;"
                + "border-radius:14px;padding:30px 28px;text-align:center;box-shadow:0 8px 24px rgba(39,36,31,.05);}"
                + ".dot{width:28px;height:28px;margin:0 auto 16px;border-radius:50%;"
                + "border:3px solid #e2ddd3;border-top-color:#3b668c;animation:spin .9s linear infinite;}"
                + "h1{margin:0 0 8px;font-size:18px;font-weight:600;}"
                + "p{margin:0;font-size:14px;line-height:1.65;color:#5c564c;}"
                + "@keyframes spin{to{transform:rotate(360deg);}}"
                + "</style></head><body><main class=\"card\">"
                + "<div class=\"dot\" aria-hidden=\"true\"></div>"
                + "<h1>" + safeStatus + "</h1>"
                + "<p>\u6b63\u5728\u6838\u5bf9\u672c\u673a\u670d\u52a1\u4e0e\u77e5\u8bc6\u5e93\u914d\u7f6e\uff0c\u8bf7\u7a0d\u5019\u2026</p>"
                + "</main></body></html>";
        }

        internal static string BuildRecoveryHtml(string heading, string message)
        {
            string safeHeading = HtmlEscape(string.IsNullOrWhiteSpace(heading) ? FailedHeading : heading);
            string safeMessage = HtmlEscape(string.IsNullOrWhiteSpace(message) ? DefaultFailureMessage : message);
            return "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                + "<title>" + safeHeading + "</title>"
                + "<style>"
                + "html,body{margin:0;height:100%;background:#faf8f4;color:#27241f;"
                + "font-family:'Microsoft YaHei UI','Segoe UI',sans-serif;}"
                + "body{display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box;}"
                + ".card{max-width:460px;width:100%;background:#fffdf9;border:1px solid #e2ddd3;"
                + "border-radius:14px;padding:30px 28px;box-shadow:0 8px 24px rgba(39,36,31,.05);}"
                + "h1{margin:0 0 12px;font-size:19px;font-weight:600;color:#27241f;}"
                + "p{margin:0 0 22px;font-size:14px;line-height:1.7;color:#5c564c;}"
                + ".actions{display:flex;flex-wrap:wrap;gap:10px;}"
                + "button{appearance:none;border-radius:8px;padding:9px 18px;font-size:14px;cursor:pointer;"
                + "font-family:inherit;line-height:1.3;}"
                + ".primary{background:#3b668c;color:#ffffff;border:1px solid #3b668c;}"
                + ".primary:hover{background:#315676;}"
                + ".secondary{background:#faf8f4;color:#27241f;border:1px solid #d6d0c4;}"
                + ".secondary:hover{background:#f0ece3;}"
                + "</style></head><body><main class=\"card\">"
                + "<h1>" + safeHeading + "</h1>"
                + "<p>" + safeMessage + "</p>"
                + "<div class=\"actions\">"
                + "<button type=\"button\" class=\"primary\" id=\"retryBtn\" autofocus>" + HtmlEscape(RetryLabel) + "</button>"
                + "<button type=\"button\" class=\"secondary\" id=\"closeBtn\">" + HtmlEscape(CloseLabel) + "</button>"
                + "</div>"
                + "<script>"
                + "document.getElementById('retryBtn').addEventListener('click',function(){"
                + "if(window.chrome&&window.chrome.webview){window.chrome.webview.postMessage('retry');}});"
                + "document.getElementById('closeBtn').addEventListener('click',function(){"
                + "if(window.chrome&&window.chrome.webview){window.chrome.webview.postMessage('close');}});"
                + "</script>"
                + "</main></body></html>";
        }
    }

    internal sealed class SnapshotPreviewForm : Form
    {
        private readonly CoreWebView2Environment _environment;
        private readonly Uri _archiveUri;
        private readonly int _port;
        private readonly Action<SnapshotPreviewForm> _onClosed;
        private WebView2 _webView;
        private bool _started;
        private bool _disposedWebView;
        private bool _archiveRequested;

        internal SnapshotPreviewForm(
            CoreWebView2Environment environment,
            Uri archiveUri,
            int port,
            Icon appIcon,
            Action<SnapshotPreviewForm> onClosed)
        {
            _environment = environment;
            _archiveUri = archiveUri;
            _port = port;
            _onClosed = onClosed;

            Text = UiPages.SnapshotWindowTitle;
            MinimumSize = new Size(760, 520);
            Size = ComputeDefaultWindowSize();
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(250, 248, 244);
            if (appIcon != null)
            {
                Icon = appIcon;
            }

            _webView = new WebView2();
            _webView.Dock = DockStyle.Fill;
            Controls.Add(_webView);

            Shown += OnFormShown;
            FormClosing += OnFormClosing;
        }

        private static Size ComputeDefaultWindowSize()
        {
            Rectangle area = Screen.PrimaryScreen != null
                ? Screen.PrimaryScreen.WorkingArea
                : new Rectangle(0, 0, 1360, 880);
            int width = Math.Min(1280, Math.Max(800, area.Width - 60));
            int height = Math.Min(840, Math.Max(560, area.Height - 60));
            return new Size(width, height);
        }

        private async void OnFormShown(object sender, EventArgs e)
        {
            try
            {
                CoreWebView2ControllerOptions controllerOptions = _environment.CreateCoreWebView2ControllerOptions();
                controllerOptions.IsInPrivateModeEnabled = true;
                await _webView.EnsureCoreWebView2Async(_environment, controllerOptions);
                if (IsDisposed || _webView == null || _webView.CoreWebView2 == null)
                {
                    return;
                }

                CoreWebView2 core = _webView.CoreWebView2;
                core.Settings.IsScriptEnabled = false;
                core.Settings.AreDefaultScriptDialogsEnabled = false;
                core.Settings.AreHostObjectsAllowed = false;
                core.Settings.IsWebMessageEnabled = false;
                core.Settings.AreDevToolsEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsBuiltInErrorPageEnabled = false;

                core.NavigationStarting += OnNavigationStarting;
                core.FrameNavigationStarting += OnFrameNavigationStarting;
                core.NewWindowRequested += OnNewWindowRequested;
                core.DownloadStarting += OnDownloadStarting;
                core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
                core.WebResourceRequested += OnArchiveResourceRequested;
                core.WebResourceResponseReceived += OnWebResourceResponseReceived;
                core.DocumentTitleChanged += OnDocumentTitleChanged;

                core.Navigate(_archiveUri.AbsoluteUri);
            }
            catch (Exception)
            {
                if (!IsDisposed)
                {
                    Close();
                }
            }
        }

        private void OnNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            NavigationDecision decision = NavigationPolicy.EvaluateSnapshotNavigation(
                e.Uri,
                _archiveUri,
                _port,
                _started,
                e.IsRedirected,
                e.IsUserInitiated);
            _started = true;
            if (decision == NavigationDecision.Allow)
            {
                return;
            }
            e.Cancel = true;
            if (decision == NavigationDecision.OpenExternal)
            {
                NavigationPolicy.OpenExternalUrl(e.Uri);
            }
        }

        private void OnFrameNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            // Align with macOS PaperRAGDesktop.m: offline snapshot previews block all subframe navigations.
            e.Cancel = true;
        }

        private void OnNewWindowRequested(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            NavigationDecision decision = NavigationPolicy.EvaluateSnapshotNewWindow(e.Uri, e.IsUserInitiated);
            if (decision == NavigationDecision.OpenExternal)
            {
                NavigationPolicy.OpenExternalUrl(e.Uri);
            }
        }

        private void OnDownloadStarting(object sender, CoreWebView2DownloadStartingEventArgs e)
        {
            e.Cancel = true;
            e.Handled = true;
        }

        private void OnArchiveResourceRequested(object sender, CoreWebView2WebResourceRequestedEventArgs e)
        {
            // Snapshots are self-contained. No network requests for scripts, subframes,
            // images or a second navigation, even before the navigation event fires.
            Uri url;
            if (Uri.TryCreate(e.Request.Uri, UriKind.Absolute, out url))
            {
                if (url.Scheme == "data" && e.ResourceContext == CoreWebView2WebResourceContext.Image)
                {
                    return;
                }
                if (!_archiveRequested && e.ResourceContext == CoreWebView2WebResourceContext.Document
                    && e.Request.Method == "GET" && url.AbsoluteUri == _archiveUri.AbsoluteUri)
                {
                    _archiveRequested = true;
                    return;
                }
            }
            e.Response = _environment.CreateWebResourceResponse(null, 403, "Forbidden", "Content-Type: text/plain");
        }

        private void OnWebResourceResponseReceived(object sender, CoreWebView2WebResourceResponseReceivedEventArgs e)
        {
            if (e == null || e.Request == null || e.Response == null)
            {
                return;
            }
            Uri reqUri;
            if (!Uri.TryCreate(e.Request.Uri, UriKind.Absolute, out reqUri))
            {
                return;
            }
            bool isArchiveRequest = Uri.Compare(
                reqUri,
                _archiveUri,
                UriComponents.SchemeAndServer | UriComponents.PathAndQuery,
                UriFormat.UriEscaped,
                StringComparison.Ordinal) == 0;
            if (!isArchiveRequest)
            {
                return;
            }
            string contentType = string.Empty;
            try
            {
                if (e.Response.Headers != null && e.Response.Headers.Contains("Content-Type"))
                {
                    contentType = e.Response.Headers.GetHeader("Content-Type");
                }
            }
            catch (Exception)
            {
                contentType = string.Empty;
            }
            if (e.Response.StatusCode != 200 || !NavigationPolicy.IsHtmlContentType(contentType))
            {
                if (_webView != null && _webView.CoreWebView2 != null)
                {
                    _webView.CoreWebView2.Stop();
                }
                BeginInvoke(new Action(delegate
                {
                    if (!IsDisposed)
                    {
                        Close();
                    }
                }));
            }
        }

        private void OnDocumentTitleChanged(object sender, object e)
        {
            if (_webView == null || _webView.CoreWebView2 == null)
            {
                return;
            }
            string docTitle = _webView.CoreWebView2.DocumentTitle;
            if (!string.IsNullOrWhiteSpace(docTitle))
            {
                Text = docTitle.Trim() + " - " + UiPages.SnapshotWindowTitle;
            }
        }

        private void CleanupWebView()
        {
            if (_disposedWebView)
            {
                return;
            }
            _disposedWebView = true;
            if (_webView != null)
            {
                try
                {
                    if (_webView.CoreWebView2 != null)
                    {
                        CoreWebView2 core = _webView.CoreWebView2;
                        core.NavigationStarting -= OnNavigationStarting;
                        core.FrameNavigationStarting -= OnFrameNavigationStarting;
                        core.NewWindowRequested -= OnNewWindowRequested;
                        core.DownloadStarting -= OnDownloadStarting;
                        core.WebResourceRequested -= OnArchiveResourceRequested;
                        core.WebResourceResponseReceived -= OnWebResourceResponseReceived;
                        core.DocumentTitleChanged -= OnDocumentTitleChanged;
                        core.Stop();
                    }
                }
                catch (Exception)
                {
                }
                try
                {
                    Controls.Remove(_webView);
                    _webView.Dispose();
                }
                catch (Exception)
                {
                }
                _webView = null;
            }
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            CleanupWebView();
            if (_onClosed != null)
            {
                _onClosed(this);
            }
        }
    }

    internal sealed class MainStudioForm : Form
    {
        private static bool _loaderFolderConfigured;

        private readonly DesktopConfig _config;
        private readonly uint _activateMessageId;
        private readonly Uri _homeUri;
        private readonly string _appName;
        private readonly HashSet<SnapshotPreviewForm> _previewWindows;
        private Icon _ownedIcon;
        private Icon _bigIcon;
        private Icon _smallIcon;
        private Font _headingFont;
        private Font _bodyFont;

        private CoreWebView2Environment _environment;
        private WebView2 _webView;
        private Panel _recoveryPanel;
        private Label _recoveryHeadingLabel;
        private Label _recoveryBodyLabel;
        private Button _recoveryRetryButton;
        private Button _recoveryCloseButton;

        private CancellationTokenSource _startupCts;
        private bool _connecting;
        private bool _reloading;
        private bool _downloadDialogOpen;
        private bool _allowingRecoveryHtml;
        private bool _inRecoveryState;
        private bool _closing;

        internal MainStudioForm(DesktopConfig config, uint activateMessageId)
        {
            _config = config;
            _activateMessageId = activateMessageId;
            _appName = string.IsNullOrWhiteSpace(config.AppName) ? UiPages.DefaultAppName : config.AppName.Trim();
            int port = (config.Port >= 1 && config.Port <= 65535) ? config.Port : 8765;
            _config.Port = port;
            _homeUri = new Uri(string.Format("http://127.0.0.1:{0}/", port));
            _previewWindows = new HashSet<SnapshotPreviewForm>();

            Text = _appName;
            MinimumSize = new Size(800, 560);
            Size = ComputeInitialWindowSize();
            StartPosition = FormStartPosition.CenterScreen;
            WindowState = FormWindowState.Maximized;
            BackColor = Color.FromArgb(250, 248, 244);

            LoadApplicationIcon();
            BuildNativeRecoveryPanel();

            Shown += OnMainFormShown;
            FormClosing += OnMainFormClosing;
        }

        private static Size ComputeInitialWindowSize()
        {
            Rectangle area = Screen.PrimaryScreen != null
                ? Screen.PrimaryScreen.WorkingArea
                : new Rectangle(0, 0, 1360, 880);
            int width = Math.Min(1360, Math.Max(800, area.Width));
            int height = Math.Min(880, Math.Max(560, area.Height - 24));
            return new Size(width, height);
        }

        private void LoadApplicationIcon()
        {
            try
            {
                // Prefer the multi-resolution AppIcon.ico for crisp HiDPI taskbar and Alt+Tab icons.
                string icoPath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "AppIcon.ico");
                if (File.Exists(icoPath))
                {
                    _ownedIcon = new Icon(icoPath);
                    _bigIcon = new Icon(icoPath, SystemInformation.IconSize);
                    _smallIcon = new Icon(icoPath, SystemInformation.SmallIconSize);
                }
                else
                {
                    string exePath = Application.ExecutablePath;
                    if (!string.IsNullOrEmpty(exePath) && File.Exists(exePath))
                    {
                        _ownedIcon = Icon.ExtractAssociatedIcon(exePath);
                    }
                }
                if (_ownedIcon != null)
                {
                    Icon = _ownedIcon;
                }
            }
            catch (Exception)
            {
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            ApplyWindowIcons();
        }

        private void ApplyWindowIcons()
        {
            if (!IsHandleCreated)
            {
                return;
            }
            try
            {
                if (_bigIcon != null)
                {
                    NativeMethods.SendMessage(Handle, NativeMethods.WM_SETICON, NativeMethods.ICON_BIG, _bigIcon.Handle);
                }
                if (_smallIcon != null)
                {
                    NativeMethods.SendMessage(Handle, NativeMethods.WM_SETICON, NativeMethods.ICON_SMALL, _smallIcon.Handle);
                }
            }
            catch (Exception)
            {
            }
        }

        private void BuildNativeRecoveryPanel()
        {
            _recoveryPanel = new Panel();
            _recoveryPanel.Dock = DockStyle.Fill;
            _recoveryPanel.BackColor = Color.FromArgb(250, 248, 244);
            _recoveryPanel.Visible = false;

            Panel card = new Panel();
            card.Size = new Size(460, 220);
            card.BackColor = Color.FromArgb(255, 253, 249);
            card.BorderStyle = BorderStyle.FixedSingle;
            card.Padding = new Padding(24);

            _headingFont = new Font("Microsoft YaHei UI", 13f, FontStyle.Bold);
            _bodyFont = new Font("Microsoft YaHei UI", 9.5f, FontStyle.Regular);

            _recoveryHeadingLabel = new Label();
            _recoveryHeadingLabel.AutoSize = false;
            _recoveryHeadingLabel.Bounds = new Rectangle(24, 24, 410, 32);
            _recoveryHeadingLabel.Font = _headingFont;
            _recoveryHeadingLabel.ForeColor = Color.FromArgb(39, 36, 31);
            _recoveryHeadingLabel.Text = UiPages.FailedHeading;

            _recoveryBodyLabel = new Label();
            _recoveryBodyLabel.AutoSize = false;
            _recoveryBodyLabel.Bounds = new Rectangle(24, 66, 410, 76);
            _recoveryBodyLabel.Font = _bodyFont;
            _recoveryBodyLabel.ForeColor = Color.FromArgb(92, 86, 76);
            _recoveryBodyLabel.Text = UiPages.DefaultFailureMessage;

            _recoveryRetryButton = new Button();
            _recoveryRetryButton.Text = UiPages.RetryLabel;
            _recoveryRetryButton.Bounds = new Rectangle(24, 156, 112, 36);
            _recoveryRetryButton.BackColor = Color.FromArgb(59, 102, 140);
            _recoveryRetryButton.ForeColor = Color.White;
            _recoveryRetryButton.FlatStyle = FlatStyle.Flat;
            _recoveryRetryButton.FlatAppearance.BorderSize = 0;
            _recoveryRetryButton.Font = _bodyFont;
            _recoveryRetryButton.Click += delegate
            {
                RetryConnection();
            };

            _recoveryCloseButton = new Button();
            _recoveryCloseButton.Text = UiPages.CloseLabel;
            _recoveryCloseButton.Bounds = new Rectangle(148, 156, 104, 36);
            _recoveryCloseButton.BackColor = Color.FromArgb(250, 248, 244);
            _recoveryCloseButton.ForeColor = Color.FromArgb(39, 36, 31);
            _recoveryCloseButton.FlatStyle = FlatStyle.Flat;
            _recoveryCloseButton.FlatAppearance.BorderColor = Color.FromArgb(214, 208, 196);
            _recoveryCloseButton.Font = _bodyFont;
            _recoveryCloseButton.Click += delegate
            {
                Close();
            };

            card.Controls.Add(_recoveryHeadingLabel);
            card.Controls.Add(_recoveryBodyLabel);
            card.Controls.Add(_recoveryRetryButton);
            card.Controls.Add(_recoveryCloseButton);
            if (!string.IsNullOrWhiteSpace(_config.CompatLauncher) && File.Exists(_config.CompatLauncher))
            {
                Button browser = new Button();
                browser.Text = "\u7528\u6d4f\u89c8\u5668\u6253\u5f00";
                browser.Bounds = new Rectangle(264, 156, 132, 36);
                browser.Font = _bodyFont;
                browser.Click += delegate
                {
                    try
                    {
                        using (Process helper = Process.Start(new ProcessStartInfo(
                            Path.Combine(Environment.SystemDirectory, "wscript.exe"),
                            "\"" + _config.CompatLauncher + "\"") { UseShellExecute = false }))
                        {
                            if (helper != null) Close();
                        }
                    }
                    catch (Exception)
                    {
                        _recoveryBodyLabel.Text = UiPages.DefaultFailureMessage;
                    }
                };
                card.Controls.Add(browser);
            }
            _recoveryPanel.Controls.Add(card);

            _recoveryPanel.Resize += delegate
            {
                int left = Math.Max(16, (_recoveryPanel.ClientSize.Width - card.Width) / 2);
                int top = Math.Max(16, (_recoveryPanel.ClientSize.Height - card.Height) / 2);
                card.Location = new Point(left, top);
            };
            Controls.Add(_recoveryPanel);
        }

        protected override void WndProc(ref Message m)
        {
            if (_activateMessageId != 0 && (uint)m.Msg == _activateMessageId)
            {
                RestoreAndActivate();
                return;
            }
            base.WndProc(ref m);
        }

        private void RestoreAndActivate()
        {
            if (IsDisposed || _closing)
            {
                return;
            }
            if (WindowState == FormWindowState.Minimized)
            {
                NativeMethods.ShowWindow(Handle, NativeMethods.SW_RESTORE);
            }
            Show();
            BringToFront();
            Activate();
            NativeMethods.SetForegroundWindow(Handle);
            if (_inRecoveryState && !_connecting)
            {
                RetryConnection();
            }
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (keyData == (Keys.Control | Keys.R) || keyData == Keys.F5)
            {
                TriggerSafeReload();
                return true;
            }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        private async void OnMainFormShown(object sender, EventArgs e)
        {
            await EnsureWebViewAndConnectAsync();
        }

        private async void RetryConnection()
        {
            await EnsureWebViewAndConnectAsync();
        }

        private async Task EnsureWebViewAndConnectAsync()
        {
            if (_connecting || _closing || IsDisposed)
            {
                return;
            }
            _connecting = true;
            _inRecoveryState = false;
            Text = UiPages.ConnectingTitle;

            try
            {
                bool webViewReady = await EnsureWebViewInitializedAsync();
                if (!webViewReady)
                {
                    ShowNativeRecovery(UiPages.FailedHeading, UiPages.DefaultFailureMessage);
                    return;
                }

                HideNativeRecovery();
                NavigateToBuiltInHtml(UiPages.BuildLoadingHtml(UiPages.ConnectingTitle));

                CancelStartupPolling();
                _startupCts = new CancellationTokenSource();
                CancellationToken token = _startupCts.Token;

                HealthStatus status = await EnsureBackendReadyAsync(token);
                if (_closing || IsDisposed || token.IsCancellationRequested)
                {
                    return;
                }

                if (status == HealthStatus.Healthy)
                {
                    if (_webView != null && _webView.CoreWebView2 != null)
                    {
                        _allowingRecoveryHtml = false;
                        _webView.CoreWebView2.Navigate(_homeUri.AbsoluteUri);
                    }
                    else
                    {
                        ShowNativeRecovery(UiPages.FailedHeading, UiPages.DefaultFailureMessage);
                    }
                }
                else if (status == HealthStatus.WrongBackend)
                {
                    ShowRecovery(UiPages.FailedHeading, UiPages.WrongBackendMessage);
                }
                else
                {
                    ShowRecovery(UiPages.FailedHeading, UiPages.DefaultFailureMessage);
                }
            }
            catch (Exception)
            {
                if (!_closing && !IsDisposed)
                {
                    ShowRecovery(UiPages.FailedHeading, UiPages.DefaultFailureMessage);
                }
            }
            finally
            {
                _connecting = false;
            }
        }

        private static void ConfigureWebView2LoaderFolder()
        {
            if (_loaderFolderConfigured)
            {
                return;
            }
            _loaderFolderConfigured = true;
            try
            {
                string rid = NativeMethods.GetProcessRuntimeIdentifier();
                string loaderDir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "runtimes", rid, "native");
                if (File.Exists(Path.Combine(loaderDir, "WebView2Loader.dll")))
                {
                    CoreWebView2Environment.SetLoaderDllFolderPath(loaderDir);
                }
            }
            catch (InvalidOperationException)
            {
            }
            catch (Exception)
            {
            }
        }

        private async Task<bool> EnsureWebViewInitializedAsync()
        {
            if (_webView != null && _webView.CoreWebView2 != null)
            {
                return true;
            }

            DisposeMainWebView();

            try
            {
                string userDataDir = _config.UserDataDir;
                if (string.IsNullOrWhiteSpace(userDataDir))
                {
                    userDataDir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "webview2_profile");
                }
                Directory.CreateDirectory(userDataDir);

                ConfigureWebView2LoaderFolder();

                if (_environment == null)
                {
                    CoreWebView2EnvironmentOptions envOptions = new CoreWebView2EnvironmentOptions
                    {
                        AdditionalBrowserArguments = "--no-proxy-server"
                    };
                    _environment = await CoreWebView2Environment.CreateAsync(null, userDataDir, envOptions);
                }

                _webView = new WebView2();
                _webView.Dock = DockStyle.Fill;
                Controls.Add(_webView);
                _webView.BringToFront();

                await _webView.EnsureCoreWebView2Async(_environment);
                if (_closing || IsDisposed || _webView == null || _webView.CoreWebView2 == null)
                {
                    return false;
                }

                CoreWebView2 core = _webView.CoreWebView2;
                core.Settings.AreDevToolsEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsBuiltInErrorPageEnabled = false;
                core.Settings.AreHostObjectsAllowed = false;

                await core.AddScriptToExecuteOnDocumentCreatedAsync("window.paperRagNativeDownloads=true;");

                core.NavigationStarting += OnMainNavigationStarting;
                core.NavigationCompleted += OnMainNavigationCompleted;
                core.NewWindowRequested += OnMainNewWindowRequested;
                core.DownloadStarting += OnMainDownloadStarting;
                core.ProcessFailed += OnMainProcessFailed;
                core.WebMessageReceived += OnMainWebMessageReceived;
                return true;
            }
            catch (Exception)
            {
                DisposeMainWebView();
                _environment = null;
                return false;
            }
        }

        private async Task<HealthStatus> EnsureBackendReadyAsync(CancellationToken token)
        {
            HealthStatus initial = await Task.Run<HealthStatus>(
                () => HealthChecker.Check(_config.Port, _config.ConfigPath, 1500),
                token);

            if (initial == HealthStatus.Healthy || initial == HealthStatus.WrongBackend)
            {
                return initial;
            }

            bool launched = TryStartBackendHidden();
            if (!launched)
            {
                return HealthStatus.Unreachable;
            }

            for (int i = 0; i < 40; i++)
            {
                if (token.IsCancellationRequested)
                {
                    return HealthStatus.Unreachable;
                }
                try
                {
                    await Task.Delay(300, token);
                }
                catch (TaskCanceledException)
                {
                    return HealthStatus.Unreachable;
                }

                HealthStatus current = await Task.Run<HealthStatus>(
                    () => HealthChecker.Check(_config.Port, _config.ConfigPath, 1200),
                    token);

                if (current == HealthStatus.Healthy || current == HealthStatus.WrongBackend)
                {
                    return current;
                }
            }
            return HealthStatus.Unreachable;
        }

        private bool TryStartBackendHidden()
        {
            try
            {
                if (!string.IsNullOrWhiteSpace(_config.ProjectRoot))
                {
                    string logDir = Path.Combine(_config.ProjectRoot, "knowledge_base", ".index");
                    Directory.CreateDirectory(logDir);
                }
            }
            catch (Exception)
            {
            }

            if (!string.IsNullOrWhiteSpace(_config.PythonExe)
                && File.Exists(_config.PythonExe)
                && !string.IsNullOrWhiteSpace(_config.ConfigPath)
                && File.Exists(_config.ConfigPath))
            {
                try
                {
                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = _config.PythonExe;
                    psi.Arguments = string.Format(
                        "-m paper_rag.web_server --host 127.0.0.1 --port {0} --config \"{1}\"",
                        _config.Port,
                        _config.ConfigPath);
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.WindowStyle = ProcessWindowStyle.Hidden;
                    if (!string.IsNullOrWhiteSpace(_config.ProjectRoot) && Directory.Exists(_config.ProjectRoot))
                    {
                        psi.WorkingDirectory = _config.ProjectRoot;
                    }
                    psi.EnvironmentVariables["PAPER_RAG_CONFIG"] = _config.ConfigPath;
                    psi.EnvironmentVariables["HF_HUB_OFFLINE"] = "1";
                    psi.EnvironmentVariables["HF_HUB_DISABLE_PROGRESS_BARS"] = "1";
                    psi.EnvironmentVariables["HF_HUB_DISABLE_XET"] = "1";
                    psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                    Process proc = Process.Start(psi);
                    if (proc != null)
                    {
                        proc.Dispose();
                        return true;
                    }
                }
                catch (Exception)
                {
                }
            }

            if (!string.IsNullOrWhiteSpace(_config.BackendScript) && File.Exists(_config.BackendScript))
            {
                try
                {
                    string sysRoot = Environment.GetEnvironmentVariable("SystemRoot");
                    if (string.IsNullOrWhiteSpace(sysRoot))
                    {
                        sysRoot = @"C:\Windows";
                    }
                    string wscript = Path.Combine(sysRoot, "System32", "wscript.exe");
                    ProcessStartInfo psi = new ProcessStartInfo();
                    psi.FileName = File.Exists(wscript) ? wscript : "wscript.exe";
                    psi.Arguments = "\"" + _config.BackendScript + "\"";
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    psi.WindowStyle = ProcessWindowStyle.Hidden;
                    Process proc = Process.Start(psi);
                    if (proc != null)
                    {
                        proc.Dispose();
                        return true;
                    }
                }
                catch (Exception)
                {
                }
            }
            return false;
        }

        private async void TriggerSafeReload()
        {
            if (_connecting || _reloading || _closing || IsDisposed)
            {
                return;
            }
            if (_inRecoveryState || _webView == null || _webView.CoreWebView2 == null)
            {
                await EnsureWebViewAndConnectAsync();
                return;
            }
            _reloading = true;
            try
            {
                HealthStatus status = await Task.Run<HealthStatus>(
                    () => HealthChecker.Check(_config.Port, _config.ConfigPath, 2000));
                if (_closing || IsDisposed)
                {
                    return;
                }
                if (status == HealthStatus.WrongBackend)
                {
                    ShowRecovery(UiPages.FailedHeading, UiPages.WrongBackendMessage);
                    return;
                }
                if (status != HealthStatus.Healthy)
                {
                    ShowRecovery(UiPages.FailedHeading, UiPages.DefaultFailureMessage);
                    return;
                }
                string checkResult = await _webView.CoreWebView2.ExecuteScriptAsync(
                    "window.prepareStudioReload ? window.prepareStudioReload() : true");
                if (string.Equals(checkResult, "false", StringComparison.OrdinalIgnoreCase))
                {
                    return;
                }
                _webView.CoreWebView2.Reload();
            }
            catch (Exception)
            {
                if (!_closing && !IsDisposed)
                {
                    ShowRecovery(UiPages.FailedHeading, UiPages.DefaultFailureMessage);
                }
            }
            finally
            {
                _reloading = false;
            }
        }

        private void NavigateToBuiltInHtml(string html)
        {
            if (_webView == null || _webView.CoreWebView2 == null)
            {
                return;
            }
            _allowingRecoveryHtml = true;
            _webView.CoreWebView2.NavigateToString(html);
        }

        private void ShowRecovery(string heading, string message)
        {
            _inRecoveryState = true;
            Text = _appName;
            if (_webView != null && _webView.CoreWebView2 != null)
            {
                try
                {
                    HideNativeRecovery();
                    NavigateToBuiltInHtml(UiPages.BuildRecoveryHtml(heading, message));
                    return;
                }
                catch (Exception)
                {
                }
            }
            ShowNativeRecovery(heading, message);
        }

        private void ShowNativeRecovery(string heading, string message)
        {
            _inRecoveryState = true;
            Text = _appName;
            _recoveryHeadingLabel.Text = string.IsNullOrWhiteSpace(heading) ? UiPages.FailedHeading : heading;
            _recoveryBodyLabel.Text = string.IsNullOrWhiteSpace(message) ? UiPages.DefaultFailureMessage : message;
            _recoveryPanel.Visible = true;
            _recoveryPanel.BringToFront();
            _recoveryRetryButton.Focus();
        }

        private void HideNativeRecovery()
        {
            if (_recoveryPanel != null)
            {
                _recoveryPanel.Visible = false;
            }
        }

        private void OnMainNavigationStarting(object sender, CoreWebView2NavigationStartingEventArgs e)
        {
            NavigationDecision decision = NavigationPolicy.EvaluateMainNavigation(
                e.Uri,
                _config.Port,
                e.IsUserInitiated,
                _allowingRecoveryHtml);
            if (decision == NavigationDecision.Allow)
            {
                return;
            }
            e.Cancel = true;
            if (decision == NavigationDecision.OpenSnapshot)
            {
                OpenSnapshotPreview(e.Uri);
            }
            else if (decision == NavigationDecision.OpenExternal)
            {
                NavigationPolicy.OpenExternalUrl(e.Uri);
            }
        }

        private void OnMainNavigationCompleted(object sender, CoreWebView2NavigationCompletedEventArgs e)
        {
            if (_closing || IsDisposed)
            {
                return;
            }
            if (_allowingRecoveryHtml)
            {
                _allowingRecoveryHtml = false;
                return;
            }
            if (e.IsSuccess)
            {
                _inRecoveryState = false;
                Text = _appName;
                return;
            }
            if (e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled)
            {
                return;
            }
            ShowRecovery(UiPages.FailedHeading, UiPages.DefaultFailureMessage);
        }

        private void OnMainNewWindowRequested(object sender, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            NavigationDecision decision = NavigationPolicy.EvaluateMainNewWindow(
                e.Uri,
                _config.Port,
                e.IsUserInitiated);
            if (decision == NavigationDecision.OpenSnapshot)
            {
                OpenSnapshotPreview(e.Uri);
            }
            else if (decision == NavigationDecision.OpenExternal)
            {
                NavigationPolicy.OpenExternalUrl(e.Uri);
            }
        }

        private void OpenSnapshotPreview(string rawUri)
        {
            if (_environment == null || _closing || IsDisposed)
            {
                return;
            }
            Uri archiveUri;
            if (!Uri.TryCreate(rawUri, UriKind.Absolute, out archiveUri)
                || !NavigationPolicy.IsSnapshotPreviewUri(archiveUri, _config.Port))
            {
                return;
            }

            // Defer window creation out of the WebView2 COM callback to avoid re-entrancy.
            BeginInvoke(new Action(delegate
            {
                if (_environment == null || _closing || IsDisposed)
                {
                    return;
                }
                SnapshotPreviewForm preview = new SnapshotPreviewForm(
                    _environment,
                    archiveUri,
                    _config.Port,
                    _ownedIcon,
                    delegate(SnapshotPreviewForm closedForm)
                    {
                        _previewWindows.Remove(closedForm);
                    });
                _previewWindows.Add(preview);
                preview.Show();
            }));
        }

        private void OnMainDownloadStarting(object sender, CoreWebView2DownloadStartingEventArgs e)
        {
            string sourceUri = e.DownloadOperation != null ? e.DownloadOperation.Uri : string.Empty;
            if (_closing || IsDisposed || _downloadDialogOpen
                || !NavigationPolicy.IsAllowedDownloadSource(sourceUri, _config.Port))
            {
                e.Cancel = true;
                e.Handled = true;
                RevokeBlobUrl(sourceUri);
                return;
            }

            CoreWebView2Deferral deferral = e.GetDeferral();
            string suggestedName = NavigationPolicy.SanitizeDownloadFilename(e.ResultFilePath);
            string ext = Path.GetExtension(suggestedName);
            _downloadDialogOpen = true;

            // Show SaveFileDialog on the next UI loop tick so WebView2 never re-enters a COM callback.
            BeginInvoke(new Action(delegate
            {
                try
                {
                    if (_closing || IsDisposed)
                    {
                        e.Cancel = true;
                        e.Handled = true;
                        RevokeBlobUrl(sourceUri);
                        return;
                    }

                    string selectedPath = null;
                    using (SaveFileDialog dlg = new SaveFileDialog())
                    {
                        dlg.FileName = suggestedName;
                        dlg.OverwritePrompt = true;
                        dlg.AddExtension = !string.IsNullOrEmpty(ext);
                        dlg.Filter = BuildSaveDialogFilter(ext);
                        DialogResult answer = dlg.ShowDialog(this);
                        if (answer == DialogResult.OK && !string.IsNullOrWhiteSpace(dlg.FileName))
                        {
                            selectedPath = dlg.FileName;
                        }
                    }

                    if (string.IsNullOrEmpty(selectedPath))
                    {
                        e.Cancel = true;
                        e.Handled = true;
                        RevokeBlobUrl(sourceUri);
                        return;
                    }

                    e.Handled = true;
                    e.ResultFilePath = selectedPath;
                    CoreWebView2DownloadOperation op = e.DownloadOperation;
                    if (op != null)
                    {
                        EventHandler<object> stateHandler = null;
                        stateHandler = delegate
                        {
                            if (op.State == CoreWebView2DownloadState.Completed)
                            {
                                op.StateChanged -= stateHandler;
                                RevokeBlobUrl(sourceUri);
                            }
                            else if (op.State == CoreWebView2DownloadState.Interrupted)
                            {
                                op.StateChanged -= stateHandler;
                                RevokeBlobUrl(sourceUri);
                                if (op.InterruptReason != CoreWebView2DownloadInterruptReason.UserCanceled
                                    && !_closing
                                    && !IsDisposed)
                                {
                                    BeginInvoke(new Action(delegate
                                    {
                                        if (!_closing && !IsDisposed)
                                        {
                                            MessageBox.Show(
                                                this,
                                                UiPages.DownloadFailedBody,
                                                UiPages.DownloadFailedTitle,
                                                MessageBoxButtons.OK,
                                                MessageBoxIcon.Warning);
                                        }
                                    }));
                                }
                            }
                        };
                        op.StateChanged += stateHandler;
                    }
                }
                catch (Exception)
                {
                    e.Cancel = true;
                    e.Handled = true;
                }
                finally
                {
                    _downloadDialogOpen = false;
                    try
                    {
                        deferral.Complete();
                    }
                    catch (Exception)
                    {
                    }
                    try
                    {
                        deferral.Dispose();
                    }
                    catch (Exception)
                    {
                    }
                }
            }));
        }

        private static string BuildSaveDialogFilter(string ext)
        {
            if (string.Equals(ext, ".docx", StringComparison.OrdinalIgnoreCase))
            {
                return "Word \u6587\u6863 (*.docx)|*.docx|\u6240\u6709\u6587\u4ef6 (*.*)|*.*";
            }
            if (string.Equals(ext, ".md", StringComparison.OrdinalIgnoreCase))
            {
                return "Markdown (*.md)|*.md|\u6240\u6709\u6587\u4ef6 (*.*)|*.*";
            }
            if (string.Equals(ext, ".html", StringComparison.OrdinalIgnoreCase)
                || string.Equals(ext, ".htm", StringComparison.OrdinalIgnoreCase))
            {
                return "\u7f51\u9875\u6587\u4ef6 (*.html)|*.html|\u6240\u6709\u6587\u4ef6 (*.*)|*.*";
            }
            if (string.Equals(ext, ".pdf", StringComparison.OrdinalIgnoreCase))
            {
                return "PDF \u6587\u6863 (*.pdf)|*.pdf|\u6240\u6709\u6587\u4ef6 (*.*)|*.*";
            }
            if (string.Equals(ext, ".zip", StringComparison.OrdinalIgnoreCase))
            {
                return "ZIP \u538b\u7f29\u5305 (*.zip)|*.zip|\u6240\u6709\u6587\u4ef6 (*.*)|*.*";
            }
            return "\u6240\u6709\u6587\u4ef6 (*.*)|*.*";
        }

        private void RevokeBlobUrl(string sourceUri)
        {
            if (string.IsNullOrWhiteSpace(sourceUri)
                || !sourceUri.StartsWith("blob:", StringComparison.OrdinalIgnoreCase)
                || _webView == null
                || _webView.CoreWebView2 == null
                || _closing
                || IsDisposed)
            {
                return;
            }
            try
            {
                string script = "try{URL.revokeObjectURL(" + UiPages.JsonStringLiteral(sourceUri) + ");}catch(e){}";
                _webView.CoreWebView2.ExecuteScriptAsync(script);
            }
            catch (Exception)
            {
            }
        }

        private void OnMainProcessFailed(object sender, CoreWebView2ProcessFailedEventArgs e)
        {
            if (_closing || IsDisposed || e == null)
            {
                return;
            }
            CoreWebView2ProcessFailedKind kind = e.ProcessFailedKind;
            if (kind == CoreWebView2ProcessFailedKind.BrowserProcessExited)
            {
                CloseAllPreviewWindows();
                DisposeMainWebView();
                _environment = null;
                ShowNativeRecovery(UiPages.FailedHeading, UiPages.CrashFailureMessage);
                return;
            }
            if (kind == CoreWebView2ProcessFailedKind.RenderProcessExited
                || kind == CoreWebView2ProcessFailedKind.RenderProcessUnresponsive
                || kind == CoreWebView2ProcessFailedKind.FrameRenderProcessExited)
            {
                if (!_inRecoveryState)
                {
                    ShowRecovery(UiPages.FailedHeading, UiPages.CrashFailureMessage);
                }
            }
        }

        private void OnMainWebMessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            if (_closing || IsDisposed || !_inRecoveryState)
            {
                return;
            }
            string message = string.Empty;
            try
            {
                message = e.TryGetWebMessageAsString();
            }
            catch (Exception)
            {
                return;
            }
            if (string.Equals(message, "retry", StringComparison.Ordinal))
            {
                RetryConnection();
            }
            else if (string.Equals(message, "close", StringComparison.Ordinal))
            {
                Close();
            }
        }

        private void CancelStartupPolling()
        {
            if (_startupCts != null)
            {
                try
                {
                    _startupCts.Cancel();
                    _startupCts.Dispose();
                }
                catch (Exception)
                {
                }
                _startupCts = null;
            }
        }

        private void CloseAllPreviewWindows()
        {
            List<SnapshotPreviewForm> open = new List<SnapshotPreviewForm>(_previewWindows);
            _previewWindows.Clear();
            for (int i = 0; i < open.Count; i++)
            {
                try
                {
                    if (!open[i].IsDisposed)
                    {
                        open[i].Close();
                    }
                }
                catch (Exception)
                {
                }
            }
        }

        private void DisposeMainWebView()
        {
            if (_webView == null)
            {
                return;
            }
            try
            {
                if (_webView.CoreWebView2 != null)
                {
                    CoreWebView2 core = _webView.CoreWebView2;
                    core.NavigationStarting -= OnMainNavigationStarting;
                    core.NavigationCompleted -= OnMainNavigationCompleted;
                    core.NewWindowRequested -= OnMainNewWindowRequested;
                    core.DownloadStarting -= OnMainDownloadStarting;
                    core.ProcessFailed -= OnMainProcessFailed;
                    core.WebMessageReceived -= OnMainWebMessageReceived;
                    core.Stop();
                }
            }
            catch (Exception)
            {
            }
            try
            {
                Controls.Remove(_webView);
                _webView.Dispose();
            }
            catch (Exception)
            {
            }
            _webView = null;
        }

        private void OnMainFormClosing(object sender, FormClosingEventArgs e)
        {
            _closing = true;
            CancelStartupPolling();
            CloseAllPreviewWindows();
            DisposeMainWebView();
            if (_smallIcon != null)
            {
                try
                {
                    _smallIcon.Dispose();
                }
                catch (Exception)
                {
                }
                _smallIcon = null;
            }
            if (_bigIcon != null)
            {
                try
                {
                    _bigIcon.Dispose();
                }
                catch (Exception)
                {
                }
                _bigIcon = null;
            }
            if (_ownedIcon != null)
            {
                try
                {
                    _ownedIcon.Dispose();
                }
                catch (Exception)
                {
                }
                _ownedIcon = null;
            }
            if (_headingFont != null)
            {
                try
                {
                    _headingFont.Dispose();
                }
                catch (Exception)
                {
                }
                _headingFont = null;
            }
            if (_bodyFont != null)
            {
                try
                {
                    _bodyFont.Dispose();
                }
                catch (Exception)
                {
                }
                _bodyFont = null;
            }
        }
    }

    internal static class SelfTestRunner
    {
        private static void Check(bool condition, string message)
        {
            if (!condition)
            {
                throw new InvalidOperationException("Self-test failed: " + message);
            }
        }

        internal static int Run(string[] args)
        {
            int port = 0;
            string expectedConfig = string.Empty;
            string wrongConfig = string.Empty;
            int wrongPort = 0;
            int redirectPort = 0;

            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--port" && i + 1 < args.Length)
                {
                    int.TryParse(args[++i], out port);
                }
                else if (args[i] == "--expected-config" && i + 1 < args.Length)
                {
                    expectedConfig = args[++i];
                }
                else if (args[i] == "--wrong-config" && i + 1 < args.Length)
                {
                    wrongConfig = args[++i];
                }
                else if (args[i] == "--wrong-port" && i + 1 < args.Length)
                {
                    int.TryParse(args[++i], out wrongPort);
                }
                else if (args[i] == "--redirect-port" && i + 1 < args.Length)
                {
                    int.TryParse(args[++i], out redirectPort);
                }
            }

            // 1. Navigation & snapshot isolation policy checks (mirrors macOS PaperRAGDesktop.m)
            int testPort = port > 0 ? port : 8765;
            Uri archive = new Uri(string.Format("http://127.0.0.1:{0}/api/file/snapshot?kb=theory&rel_path=demo.md", testPort));

            Check(NavigationPolicy.EvaluateMainNavigation(
                string.Format("http://127.0.0.1:{0}/", testPort), testPort, true, false) == NavigationDecision.Allow,
                "Main window must allow loopback home");
            Check(NavigationPolicy.EvaluateMainNavigation(
                archive.AbsoluteUri, testPort, true, false) == NavigationDecision.OpenSnapshot,
                "Main window direct snapshot nav must route to isolated snapshot window");
            Check(NavigationPolicy.EvaluateMainNavigation(
                archive.AbsoluteUri + "&download=1", testPort, true, false) == NavigationDecision.Allow,
                "Main window snapshot download link must stay allowed for DownloadStarting");
            Check(NavigationPolicy.EvaluateMainNavigation(
                "https://example.com/paper", testPort, true, false) == NavigationDecision.OpenExternal,
                "Main window external https click must open default browser");
            Check(NavigationPolicy.EvaluateMainNavigation(
                "https://example.com/paper", testPort, false, false) == NavigationDecision.Block,
                "Main window non-user-initiated external redirect must be blocked");
            Check(NavigationPolicy.EvaluateMainNavigation(
                "file:///C:/Windows/win.ini", testPort, true, false) == NavigationDecision.Block,
                "Main window must block file:// navigation");
            Check(NavigationPolicy.EvaluateMainNavigation(
                "javascript:alert(1)", testPort, true, false) == NavigationDecision.Block,
                "Main window must block javascript: navigation");
            Check(NavigationPolicy.EvaluateMainNavigation(
                "data:text/html,<script>1</script>", testPort, true, false) == NavigationDecision.Block,
                "Main window must block untrusted data: navigation");
            Check(NavigationPolicy.EvaluateMainNavigation(
                "data:text/html,<script>1</script>", testPort, false, true) == NavigationDecision.Block,
                "Main window must block data:text/html even when recovery document flag is armed");
            Check(NavigationPolicy.EvaluateMainNavigation(
                "about:blank", testPort, false, true) == NavigationDecision.Allow,
                "Main window must allow about:blank recovery document when explicitly armed");

            // Malformed percent-encoding in query strings must never throw UriFormatException
            Uri malformedSnapshot = new Uri(string.Format("http://127.0.0.1:{0}/api/file/snapshot?rel_path=100%", testPort));
            Check(NavigationPolicy.IsSnapshotPreviewUri(malformedSnapshot, testPort),
                "Malformed percent query must be safely parsed without throwing");
            Uri malformedDownload = new Uri(string.Format("http://127.0.0.1:{0}/api/file/snapshot?rel_path=100%&download=1", testPort));
            Check(!NavigationPolicy.IsSnapshotPreviewUri(malformedDownload, testPort),
                "Malformed percent query with download=1 must still detect download flag");

            Check(NavigationPolicy.EvaluateMainNewWindow(archive.AbsoluteUri, testPort, true) == NavigationDecision.OpenSnapshot,
                "Main window target=_blank snapshot must open isolated preview");
            Check(NavigationPolicy.EvaluateMainNewWindow("https://example.org", testPort, true) == NavigationDecision.OpenExternal,
                "Main window target=_blank external link must open system browser");
            Check(NavigationPolicy.EvaluateMainNewWindow(
                string.Format("http://127.0.0.1:{0}/api/health", testPort), testPort, true) == NavigationDecision.Block,
                "Main window must block arbitrary internal popups");

            // Snapshot single-shot & strict isolation
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                archive.AbsoluteUri, archive, testPort, false, false, false) == NavigationDecision.Allow,
                "Snapshot must allow initial exact archive URL once");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                archive.AbsoluteUri, archive, testPort, true, false, false) == NavigationDecision.Block,
                "Snapshot must block second load even of same archive URL");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                archive.AbsoluteUri, archive, testPort, false, true, false) == NavigationDecision.Block,
                "Snapshot must block redirected initial load");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                string.Format("http://127.0.0.1:{0}/", testPort), archive, testPort, true, false, true) == NavigationDecision.Block,
                "Snapshot must block navigation back to local workbench");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                string.Format("http://127.0.0.1:{0}/api/health", testPort), archive, testPort, true, false, true) == NavigationDecision.Block,
                "Snapshot must block navigation to /api/health");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                archive.AbsoluteUri + "&download=1", archive, testPort, true, false, true) == NavigationDecision.Block,
                "Snapshot must block download query escalation");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                "http://localhost:8765/", archive, testPort, true, false, true) == NavigationDecision.Block,
                "Snapshot must block localhost navigation");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                "https://scholar.google.com/paper", archive, testPort, true, false, true) == NavigationDecision.OpenExternal,
                "Snapshot user click on external https must open system browser");
            Check(NavigationPolicy.EvaluateSnapshotNavigation(
                "https://scholar.google.com/paper", archive, testPort, true, false, false) == NavigationDecision.Block,
                "Snapshot non-user external navigation must be blocked");
            Check(NavigationPolicy.EvaluateSnapshotNewWindow("https://example.com", true) == NavigationDecision.OpenExternal,
                "Snapshot target=_blank external link must open system browser");
            Check(NavigationPolicy.EvaluateSnapshotNewWindow(
                string.Format("http://127.0.0.1:{0}/", testPort), true) == NavigationDecision.Block,
                "Snapshot target=_blank loopback link must be blocked");

            // Download source allowlist & filename sanitization
            Check(NavigationPolicy.IsAllowedDownloadSource(
                string.Format("blob:http://127.0.0.1:{0}/abc-123", testPort), testPort),
                "Same-origin blob download must be allowed");
            Check(NavigationPolicy.IsAllowedDownloadSource(
                string.Format("http://127.0.0.1:{0}/api/file/snapshot?download=1", testPort), testPort),
                "Same-origin loopback download must be allowed");
            Check(!NavigationPolicy.IsAllowedDownloadSource("https://evil.example/payload.exe", testPort),
                "External download source must be blocked");
            Check(NavigationPolicy.IsHtmlContentType("text/html; charset=utf-8"),
                "text/html with charset must be accepted");
            Check(!NavigationPolicy.IsHtmlContentType("application/octet-stream"),
                "Non-HTML MIME must be rejected for snapshot");
            Check(NavigationPolicy.SanitizeDownloadFilename(@"C:\tmp\report:v1.docx") == "report_v1.docx",
                "Filename sanitization must strip directory and invalid characters");

            Check(NavigationPolicy.SanitizeDownloadFilename("dir/sub/a?b|c.md. ") == "a_b_c.md",
                "Invalid characters and trailing dots must not discard the basename");
            Check(NavigationPolicy.SanitizeDownloadFilename("CON.docx") == "_CON.docx",
                "Reserved Windows device names cannot be used as export names");

            // 2. Recovery HTML checks
            string recoveryHtml = UiPages.BuildRecoveryHtml(UiPages.FailedHeading, UiPages.WrongBackendMessage);
            Check(recoveryHtml.Contains(UiPages.RetryLabel) && recoveryHtml.Contains("postMessage('retry')"),
                "Recovery HTML must expose retry button");
            Check(!recoveryHtml.Contains("Exception") && !recoveryHtml.Contains("StackTrace"),
                "Recovery HTML must not expose raw exceptions");

            // 3. Named Mutex single-instance check
            string mutexName = "Local\\PaperRAGDesktop_SelfTest_" + Guid.NewGuid().ToString("N");
            bool firstCreated;
            using (Mutex first = new Mutex(true, mutexName, out firstCreated))
            {
                Check(firstCreated, "First mutex must be created");
                bool secondCreated;
                using (Mutex second = new Mutex(true, mutexName, out secondCreated))
                {
                    Check(!secondCreated, "Second mutex must detect existing instance");
                }
                first.ReleaseMutex();
            }

            // 4. Real HTTP loopback health check against test fixture (if supplied)
            if (port > 0 && !string.IsNullOrWhiteSpace(expectedConfig))
            {
                Check(HealthChecker.Check(port, expectedConfig, 2000) == HealthStatus.Healthy,
                    "Healthy fixture must pass health & config_path verification");
                if (!string.IsNullOrWhiteSpace(wrongConfig))
                {
                    Check(HealthChecker.Check(port, wrongConfig, 2000) == HealthStatus.WrongBackend,
                        "Mismatched config_path must return WrongBackend");
                }
            }
            if (wrongPort > 0 && !string.IsNullOrWhiteSpace(expectedConfig))
            {
                Check(HealthChecker.Check(wrongPort, expectedConfig, 2000) == HealthStatus.WrongBackend,
                    "Wrong app response must return WrongBackend");
            }
            if (redirectPort > 0 && !string.IsNullOrWhiteSpace(expectedConfig))
            {
                Check(HealthChecker.Check(redirectPort, expectedConfig, 2000) == HealthStatus.WrongBackend,
                    "Redirecting /api/health must return WrongBackend");
            }

            Console.WriteLine("SELF_TEST_OK");
            return 0;
        }
    }

    internal static class Program
    {
        private static DesktopConfig LoadConfig(string explicitPath)
        {
            string path = explicitPath;
            if (string.IsNullOrWhiteSpace(path))
            {
                path = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "PaperRAGDesktop.json");
            }
            if (!File.Exists(path))
            {
                return null;
            }
            using (FileStream fs = File.OpenRead(path))
            {
                DataContractJsonSerializer serializer = new DataContractJsonSerializer(typeof(DesktopConfig));
                return serializer.ReadObject(fs) as DesktopConfig;
            }
        }

        [STAThread]
        internal static int Main(string[] args)
        {
            if (args != null && args.Length > 0 && string.Equals(args[0], "--self-test", StringComparison.Ordinal))
            {
                try
                {
                    return SelfTestRunner.Run(args);
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine(ex.Message);
                    return 2;
                }
            }

            NativeMethods.EnableHighDpi();

            string explicitConfig = null;
            if (args != null)
            {
                for (int i = 0; i < args.Length - 1; i++)
                {
                    if (string.Equals(args[i], "--config", StringComparison.Ordinal))
                    {
                        explicitConfig = args[i + 1];
                        break;
                    }
                }
            }

            DesktopConfig config = null;
            try
            {
                config = LoadConfig(explicitConfig);
            }
            catch (Exception)
            {
                config = null;
            }

            if (config == null)
            {
                MessageBox.Show(
                    "\u627e\u4e0d\u5230\u5de5\u4f5c\u53f0\u7684\u542f\u52a8\u914d\u7f6e\u3002\u8bf7\u786e\u8ba4\u5b89\u88c5\u6587\u4ef6\u5939\u6ca1\u6709\u88ab\u79fb\u52a8\uff0c\u518d\u91cd\u65b0\u8fd0\u884c\u5b89\u88c5\u7a0b\u5e8f\u3002",
                    UiPages.DefaultAppName,
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning);
                return 1;
            }

            string instanceKey = PathHelper.ComputeInstanceKey(config.ConfigPath);
            string aumid = string.IsNullOrWhiteSpace(config.AppUserModelId)
                ? "PaperRAG.Studio." + instanceKey
                : config.AppUserModelId.Trim();
            try
            {
                NativeMethods.SetCurrentProcessExplicitAppUserModelID(aumid);
            }
            catch (Exception)
            {
            }

            uint activateMsgId = NativeMethods.RegisterWindowMessage("PaperRAGDesktop_Activate_" + instanceKey);
            string mutexName = "Local\\PaperRAGDesktop_" + instanceKey;
            bool createdNew;
            Mutex instanceMutex = new Mutex(true, mutexName, out createdNew);
            if (!createdNew)
            {
                try
                {
                    NativeMethods.AllowSetForegroundWindow(NativeMethods.ASFW_ANY);
                    if (activateMsgId != 0)
                    {
                        NativeMethods.PostMessage(NativeMethods.HWND_BROADCAST, activateMsgId, IntPtr.Zero, IntPtr.Zero);
                    }
                }
                finally
                {
                    instanceMutex.Dispose();
                }
                return 0;
            }

            try
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                using (MainStudioForm mainForm = new MainStudioForm(config, activateMsgId))
                {
                    Application.Run(mainForm);
                }
                return 0;
            }
            finally
            {
                try
                {
                    instanceMutex.ReleaseMutex();
                }
                catch (Exception)
                {
                }
                instanceMutex.Dispose();
                GC.KeepAlive(instanceMutex);
            }
        }
    }
}
