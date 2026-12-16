using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;

namespace OpenCode.Cua;

public static class Native
{
    // ---------- Window / monitor ----------
    public const int GWL_EXSTYLE = -20, GWL_STYLE = -16;
    public const long WS_EX_TOOLWINDOW = 0x00000080L, WS_EX_TRANSPARENT = 0x00000020L, WS_EX_LAYERED = 0x00080000L,
        WS_EX_NOACTIVATE = 0x08000000L, WS_EX_TOPMOST = 0x00000008L, WS_EX_APPWINDOW = 0x00040000L;
    public const uint SW_HIDE = 0, SW_SHOWNORMAL = 1, SW_SHOWMINIMIZED = 2, SW_SHOWMAXIMIZED = 3, SW_SHOWNOACTIVATE = 4,
        SW_SHOW = 5, SW_MINIMIZE = 6, SW_RESTORE = 9, SW_SHOWDEFAULT = 10;
    public const uint SWP_NOSIZE = 0x0001, SWP_NOMOVE = 0x0002, SWP_NOZORDER = 0x0004, SWP_NOACTIVATE = 0x0010,
        SWP_FRAMECHANGED = 0x0020, SWP_SHOWWINDOW = 0x0040;
    public const uint WM_CLOSE = 0x0010, WM_HOTKEY = 0x0312, WM_NULL = 0,
        WM_KEYDOWN = 0x0100, WM_KEYUP = 0x0101, WM_SYSKEYDOWN = 0x0104, WM_SYSKEYUP = 0x0105,
        WM_MOUSEMOVE = 0x0200, WM_LBUTTONDOWN = 0x0201, WM_LBUTTONUP = 0x0202, WM_RBUTTONDOWN = 0x0204, WM_RBUTTONUP = 0x0205,
        WM_MBUTTONDOWN = 0x0207, WM_MBUTTONUP = 0x0208, WM_MOUSEWHEEL = 0x020A, WM_MOUSEHWHEEL = 0x020E,
        WM_XBUTTONDOWN = 0x020B, WM_XBUTTONUP = 0x020C;
    public const uint WH_KEYBOARD_LL = 13, WH_MOUSE_LL = 14, LLKHF_INJECTED = 0x10, LLMHF_INJECTED = 0x01;
    public const uint MOD_ALT = 1, MOD_CONTROL = 2, MOD_SHIFT = 4, MOD_WIN = 8, MOD_NOREPEAT = 0x4000;
    public const int GW_OWNER = 4, GA_ROOT = 2, DWMWA_EXTENDED_FRAME_BOUNDS = 9, DWMWA_CLOAKED = 14;
    public const uint WDA_NONE = 0, WDA_MONITOR = 1, WDA_EXCLUDEFROMCAPTURE = 0x11;
    public const int SM_XVIRTUALSCREEN = 76, SM_YVIRTUALSCREEN = 77, SM_CXVIRTUALSCREEN = 78, SM_CYVIRTUALSCREEN = 79;
    public const uint GW_OWNER_FLAG = 4;
    public const int MF_BYCOMMAND = 0;

    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)] public struct RECT
    {
        public int Left, Top, Right, Bottom;
        public int Width => Right - Left;
        public int Height => Bottom - Top;
        public Rectangle ToRect() => new(Left, Top, Right - Left, Bottom - Top);
        public override string ToString() => $"{Left},{Top},{Right - Left}x{Bottom - Top}";
        public static RECT From(Rectangle r) => new() { Left = r.X, Top = r.Y, Right = r.Right, Bottom = r.Bottom };
    }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct MONITORINFOEX
    {
        public int cbSize;
        public RECT rcMonitor;
        public RECT rcWork;
        public uint dwFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string szDevice;
    }

    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr hWndParent, EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsZoomed(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int maxCount);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder sb, int maxCount);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr SetActiveWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr SetFocus(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, uint cmd);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, uint cmd);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndAfter, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam, uint flags, uint timeout, out IntPtr result);
    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")] public static extern IntPtr GetWindowLongPtr(IntPtr hWnd, int nIndex);
    [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")] public static extern IntPtr SetWindowLongPtr(IntPtr hWnd, int nIndex, IntPtr value);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
    [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr hWnd, uint flags);
    [DllImport("user32.dll")] public static extern IntPtr GetLastActivePopup(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
    [DllImport("user32.dll")] public static extern bool SwitchToThisWindow(IntPtr hWnd, bool altTab);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("kernel32.dll")] public static extern IntPtr GetCurrentProcess();
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
    [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr hWnd, ref POINT lpPoint);
    [DllImport("user32.dll")] public static extern int GetSystemMetrics(int nIndex);
    [DllImport("user32.dll")] public static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint flags);
    [DllImport("user32.dll")] public static extern IntPtr MonitorFromRect(ref RECT lprc, uint flags);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFOEX lpmi);
    [DllImport("user32.dll")] public static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr lprcClip, MonitorEnumProc lpfnEnum, IntPtr dwData);
    public delegate bool MonitorEnumProc(IntPtr hMonitor, IntPtr hdc, ref RECT lprc, IntPtr data);
    [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern uint RegisterWindowMessage(string lpString);
    [DllImport("user32.dll")] public static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);
    [DllImport("user32.dll")] public static extern bool UnregisterHotKey(IntPtr hWnd, int id);
    [DllImport("user32.dll")] public static extern IntPtr SetWindowsHookEx(int idHook, LowLevelProc lpfn, IntPtr hMod, uint dwThreadId);
    [DllImport("user32.dll")] public static extern bool UnhookWindowsHookEx(IntPtr hhk);
    [DllImport("user32.dll")] public static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] public static extern int GetMessage(out MSG lpMsg, IntPtr hWnd, uint wMsgFilterMin, uint wMsgFilterMax);
    [DllImport("user32.dll")] public static extern bool TranslateMessage(ref MSG lpMsg);
    [DllImport("user32.dll")] public static extern IntPtr DispatchMessage(ref MSG lpMsg);
    [DllImport("user32.dll")] public static extern bool PostThreadMessage(uint idThread, uint msg, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool DestroyIcon(IntPtr hIcon);
    [DllImport("user32.dll")] public static extern bool DrawIconEx(IntPtr hdc, int xLeft, int yTop, IntPtr hIcon, int cxWidth, int cyWidth, uint istepIfAniCur, IntPtr hbrFlickerFreeDraw, uint diFlags);
    [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint uCode, uint uMapType);
    [DllImport("user32.dll")] public static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);
    [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
    [DllImport("user32.dll")] public static extern short GetAsyncKeyState(int vKey);
    [DllImport("user32.dll")] public static extern bool GetGUIThreadInfo(uint idThread, ref GUITHREADINFO lpgui);
    public delegate IntPtr LowLevelProc(int nCode, IntPtr wParam, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential)] public struct MSG
    {
        public IntPtr hwnd; public uint message; public UIntPtr wParam; public IntPtr lParam; public uint time; public POINT pt;
    }
    [StructLayout(LayoutKind.Sequential)] public struct KBDLLHOOKSTRUCT { public uint vkCode, scanCode, flags, time; public UIntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Sequential)] public struct MSLLHOOKSTRUCT { public POINT pt; public uint mouseData, flags, time; public UIntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Sequential)] public struct GUITHREADINFO
    {
        public int cbSize; public uint flags; public IntPtr hwndActive, hwndFocus, hwndCapture, hwndMenuOwner, hwndMoveSize, hwndCaret; public RECT rcCaret;
    }

    [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public InputUnion U; }
    [StructLayout(LayoutKind.Explicit)] public struct InputUnion
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
        [FieldOffset(0)] public HARDWAREINPUT hi;
    }
    [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int dx, dy; public uint mouseData, dwFlags, time; public UIntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort wVk, wScan; public uint dwFlags, time; public UIntPtr dwExtraInfo; }
    [StructLayout(LayoutKind.Sequential)] public struct HARDWAREINPUT { public uint uMsg; public ushort wParamL, wParamH; }

    [DllImport("user32.dll")] public static extern bool OpenClipboard(IntPtr hWndNewOwner);
    [DllImport("user32.dll")] public static extern bool CloseClipboard();
    [DllImport("user32.dll")] public static extern bool EmptyClipboard();
    [DllImport("user32.dll")] public static extern uint EnumClipboardFormats(uint format);
    [DllImport("user32.dll")] public static extern IntPtr GetClipboardData(uint uFormat);
    [DllImport("user32.dll")] public static extern IntPtr SetClipboardData(uint uFormat, IntPtr hMem);
    [DllImport("kernel32.dll")] public static extern IntPtr GlobalAlloc(uint uFlags, UIntPtr dwBytes);
    [DllImport("kernel32.dll")] public static extern IntPtr GlobalLock(IntPtr hMem);
    [DllImport("kernel32.dll")] public static extern bool GlobalUnlock(IntPtr hMem);
    [DllImport("kernel32.dll")] public static extern IntPtr GlobalFree(IntPtr hMem);
    [DllImport("kernel32.dll")] public static extern UIntPtr GlobalSize(IntPtr hMem);

    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out RECT pvAttribute, int cbAttribute);
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);
    [DllImport("user32.dll")] public static extern bool SetWindowDisplayAffinity(IntPtr hWnd, uint dwAffinity);

    // ---------- Helpers ----------
    public static Rectangle VirtualScreen
    {
        get
        {
            int x = GetSystemMetrics(SM_XVIRTUALSCREEN), y = GetSystemMetrics(SM_YVIRTUALSCREEN);
            int w = GetSystemMetrics(SM_CXVIRTUALSCREEN), h = GetSystemMetrics(SM_CYVIRTUALSCREEN);
            return new Rectangle(x, y, w, h);
        }
    }

    public static string WindowTitle(IntPtr hwnd)
    {
        int len = GetWindowTextLength(hwnd);
        if (len <= 0) return "";
        var sb = new StringBuilder(Math.Min(len + 2, 4096));
        GetWindowText(hwnd, sb, sb.Capacity);
        return sb.ToString();
    }

    public static string ClassName(IntPtr hwnd)
    {
        var sb = new StringBuilder(256);
        GetClassName(hwnd, sb, sb.Capacity);
        return sb.ToString();
    }

    public static string ProcessExe(int pid)
    {
        try { return Process.GetProcessById(pid).ProcessName + ".exe"; }
        catch { return "unknown.exe"; }
    }

    public static Rectangle FrameBounds(IntPtr hwnd)
    {
        try
        {
            var hr = DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, out RECT r, Marshal.SizeOf<RECT>());
            if (hr == 0 && r.Width > 0 && r.Height > 0) return r.ToRect();
        }
        catch { }
        return GetWindowRect(hwnd, out RECT raw) ? raw.ToRect() : Rectangle.Empty;
    }

    public static bool IsCloaked(IntPtr hwnd)
    {
        try
        {
            if (DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, out int cloaked, sizeof(int)) == 0) return cloaked != 0;
        }
        catch { }
        return false;
    }

    // UWP/WinUI apps (Calculator, Settings, Paint, ...) are hosted in a top-level ApplicationFrameHost.exe window.
    // The inner Windows.UI.Core.CoreWindow belongs to the real app process; resolve it so policy, launch matching and
    // permissions apply to the real application rather than the shared host.
    public static string ResolveAppExe(IntPtr hwnd, int pid)
    {
        var exe = ProcessExe(pid);
        if (!exe.Equals("ApplicationFrameHost.exe", StringComparison.OrdinalIgnoreCase)) return exe;
        string? hosted = null;
        try
        {
            EnumChildWindows(hwnd, (child, _) =>
            {
                GetWindowThreadProcessId(child, out uint cpid);
                if (cpid != 0 && cpid != (uint)pid)
                {
                    var ce = ProcessExe((int)cpid);
                    if (!ce.Equals("ApplicationFrameHost.exe", StringComparison.OrdinalIgnoreCase) && !ce.Equals("unknown.exe", StringComparison.OrdinalIgnoreCase))
                    {
                        hosted = ce;
                        return false;
                    }
                }
                return true;
            }, IntPtr.Zero);
        }
        catch { }
        return hosted ?? exe;
    }

    public static bool IsForegroundApp(int pid)
    {
        var fg = GetForegroundWindow();
        if (fg == IntPtr.Zero) return false;
        GetWindowThreadProcessId(fg, out uint fpid);
        return fpid == (uint)pid;
    }

    public static WindowInfo? DescribeWindow(IntPtr hwnd, PolicyService policy, IEnumerable<string>? approved = null)
    {
        if (hwnd == IntPtr.Zero || !IsWindow(hwnd)) return null;
        var title = WindowTitle(hwnd);
        GetWindowThreadProcessId(hwnd, out uint pid);
        var exe = ResolveAppExe(hwnd, (int)pid);
        var rect = GetWindowRect(hwnd, out RECT rr) ? rr.ToRect() : Rectangle.Empty;
        var bounds = FrameBounds(hwnd);
        if (bounds.IsEmpty) bounds = rect;
        var eff = policy.Evaluate(exe, "observe", approved);
        return new WindowInfo
        {
            Id = hwnd.ToInt64(), App = exe, Title = title, Pid = (int)pid, ClassName = ClassName(hwnd),
            Rect = ScreenRect.ToArray(rect), Bounds = ScreenRect.ToArray(bounds),
            Minimized = IsIconic(hwnd), Maximized = IsZoomed(hwnd),
            Foreground = GetForegroundWindow() == hwnd,
            Visible = IsWindowVisible(hwnd), Effect = eff.Effect, RuleReason = eff.Rule?.Reason,
        };
    }

    public static List<(IntPtr Hwnd, string Title, string Exe, int Pid, string ClassName, Rectangle Rect)> EnumTopWindows(bool includeHidden = false, bool includeCloaked = false)
    {
        var raw = new List<(IntPtr, string, int, string)>();
        EnumWindows((h, _) =>
        {
            try
            {
                if (!includeHidden && !IsWindowVisible(h)) return true;
                var title = WindowTitle(h);
                var cls = ClassName(h);
                // Skip our own overlay windows and zero-size helpers.
                if (cls.Contains("CuaOverlay", StringComparison.OrdinalIgnoreCase)) return true;
                if (GetWindowThreadProcessId(h, out uint pid) == 0) return true;
                if (pid == (uint)Environment.ProcessId) return true;
                if (!includeHidden && title.Length == 0) return true;
                if (!includeCloaked && IsCloaked(h)) return true;
                var ex = GetWindowLongPtr(h, GWL_EXSTYLE).ToInt64();
                if ((ex & WS_EX_TOOLWINDOW) != 0 && (ex & WS_EX_APPWINDOW) == 0) return true;
                var owner = GetWindow(h, GW_OWNER);
                // Owned top-level windows are still useful when titled (dialogs/popups); pure tooltips skipped via class.
                if (cls is "#32768" or "tooltips_class32") return true;
                raw.Add((h, title, (int)pid, cls));
                return true;
            }
            catch { return true; }
        }, IntPtr.Zero);
        var list = new List<(IntPtr, string, string, int, string, Rectangle)>();
        foreach (var (h, title, pid, cls) in raw)
        {
            var rect = GetWindowRect(h, out RECT rr) ? rr.ToRect() : Rectangle.Empty;
            if (!includeHidden && (rect.Width <= 0 || rect.Height <= 0)) continue;
            list.Add((h, title, ResolveAppExe(h, pid), pid, cls, rect));
        }
        return list;
    }

    public static List<Dictionary<string, object?>> GetMonitors()
    {
        var result = new List<Dictionary<string, object?>>();
        EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, (IntPtr hMon, IntPtr hdc, ref RECT clip, IntPtr data) =>
        {
            var mi = new MONITORINFOEX { cbSize = Marshal.SizeOf<MONITORINFOEX>() };
            if (GetMonitorInfo(hMon, ref mi))
            {
                result.Add(new()
                {
                    ["handle"] = hMon.ToInt64(),
                    ["device"] = mi.szDevice,
                    ["primary"] = (mi.dwFlags & 1) != 0,
                    ["bounds"] = ScreenRect.ToArray(mi.rcMonitor.ToRect()),
                    ["workArea"] = ScreenRect.ToArray(mi.rcWork.ToRect()),
                });
            }
            return true;
        }, IntPtr.Zero);
        return result;
    }

    public static Rectangle MonitorBounds(IntPtr hwnd)
    {
        try
        {
            var hmon = MonitorFromWindow(hwnd, 2); // MONITOR_DEFAULTTONEAREST
            var mi = new MONITORINFOEX { cbSize = Marshal.SizeOf<MONITORINFOEX>() };
            if (GetMonitorInfo(hmon, ref mi)) return mi.rcMonitor.ToRect();
        }
        catch { }
        return new Rectangle(0, 0, GetSystemMetrics(0), GetSystemMetrics(1));
    }

    public static bool ActivateWindow(IntPtr hwnd, int waitMs = 450)
    {
        if (hwnd == IntPtr.Zero || !IsWindow(hwnd)) return false;
        if (IsIconic(hwnd)) { ShowWindow(hwnd, SW_RESTORE); Thread.Sleep(80); }
        if (!IsWindowVisible(hwnd)) ShowWindow(hwnd, SW_SHOW);
        var fg = GetForegroundWindow();
        if (fg == hwnd) return true;
        uint fgThread = GetWindowThreadProcessId(fg, out _);
        uint curThread = GetCurrentThreadId();
        bool attached = false;
        try
        {
            if (fgThread != 0 && fgThread != curThread) attached = AttachThreadInput(curThread, fgThread, true);
            BringWindowToTop(hwnd);
            SetForegroundWindow(hwnd);
            SetActiveWindow(hwnd);
        }
        finally
        {
            if (attached) AttachThreadInput(curThread, fgThread, false);
        }
        var sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < waitMs)
        {
            var cur = GetForegroundWindow();
            if (cur == hwnd) return true;
            if (cur != IntPtr.Zero)
            {
                GetWindowThreadProcessId(cur, out uint p1);
                GetWindowThreadProcessId(hwnd, out uint p2);
                if (p1 == p2) return true; // app popup / owned dialog got foreground
            }
            if (sw.ElapsedMilliseconds == 0 || sw.ElapsedMilliseconds > 120)
            {
                // Nudge the foreground lock with an Alt tap, then retry.
                keybd_event(0x12, 0, 0, UIntPtr.Zero);
                keybd_event(0x12, 0, 2, UIntPtr.Zero);
                ShowWindow(hwnd, SW_SHOW);
                BringWindowToTop(hwnd);
                SetForegroundWindow(hwnd);
                SwitchToThisWindow(hwnd, true);
            }
            Thread.Sleep(25);
        }
        var final = GetForegroundWindow();
        if (final == hwnd) return true;
        if (final != IntPtr.Zero)
        {
            GetWindowThreadProcessId(final, out uint p1);
            GetWindowThreadProcessId(hwnd, out uint p2);
            if (p1 == p2) return true;
        }
        return false;
    }
}
