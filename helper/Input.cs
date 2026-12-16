using System.Collections.Concurrent;
using System.Runtime.InteropServices;

namespace OpenCode.Cua;

public static class Input
{
    public const uint INPUT_MOUSE = 0, INPUT_KEYBOARD = 1;
    public const uint KEYEVENTF_EXTENDEDKEY = 0x0001, KEYEVENTF_KEYUP = 0x0002, KEYEVENTF_UNICODE = 0x0004, KEYEVENTF_SCANCODE = 0x0008;
    public const uint MOUSEEVENTF_MOVE = 0x0001, MOUSEEVENTF_LEFTDOWN = 0x0002, MOUSEEVENTF_LEFTUP = 0x0004,
        MOUSEEVENTF_RIGHTDOWN = 0x0008, MOUSEEVENTF_RIGHTUP = 0x0010, MOUSEEVENTF_MIDDLEDOWN = 0x0020, MOUSEEVENTF_MIDDLEUP = 0x0040,
        MOUSEEVENTF_WHEEL = 0x0800, MOUSEEVENTF_HWHEEL = 0x01000, MOUSEEVENTF_ABSOLUTE = 0x8000, MOUSEEVENTF_VIRTUALDESK = 0x4000;

    private static long _lastPhysicalTick = long.MinValue;
    private static long _lastInjectedTick = 0;
    private static readonly object HookLock = new();
    private static IntPtr _kbdHook = IntPtr.Zero, _mouseHook = IntPtr.Zero;
    private static Native.LowLevelProc? _kbdProc, _mouseProc;

    public static Func<bool>? ShouldAbort { get; set; }
    public static long LastPhysicalTick => Interlocked.Read(ref _lastPhysicalTick);
    public static long LastInjectedTick => Interlocked.Read(ref _lastInjectedTick);
    public static long MsSincePhysical => _lastPhysicalTick == long.MinValue ? long.MaxValue : Environment.TickCount64 - _lastPhysicalTick;
    public static void NoteInjected() => Interlocked.Exchange(ref _lastInjectedTick, Environment.TickCount64);
    public static bool HooksInstalled => _kbdHook != IntPtr.Zero || _mouseHook != IntPtr.Zero;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr GetModuleHandle(string? lpModuleName);

    public static void InstallPhysicalMonitor()
    {
        lock (HookLock)
        {
            if (_kbdHook != IntPtr.Zero) return;
            _kbdProc = KeyboardHook;
            _mouseProc = MouseHook;
            var mod = GetModuleHandle(null);
            _kbdHook = Native.SetWindowsHookEx((int)Native.WH_KEYBOARD_LL, _kbdProc, mod, 0);
            _mouseHook = Native.SetWindowsHookEx((int)Native.WH_MOUSE_LL, _mouseProc, mod, 0);
            if (_kbdHook == IntPtr.Zero || _mouseHook == IntPtr.Zero)
                Paths.Log($"physical input hooks: kbd={_kbdHook != IntPtr.Zero} mouse={_mouseHook != IntPtr.Zero}");
        }
    }

    public static void UninstallPhysicalMonitor()
    {
        lock (HookLock)
        {
            if (_kbdHook != IntPtr.Zero) { Native.UnhookWindowsHookEx(_kbdHook); _kbdHook = IntPtr.Zero; }
            if (_mouseHook != IntPtr.Zero) { Native.UnhookWindowsHookEx(_mouseHook); _mouseHook = IntPtr.Zero; }
        }
    }

    private static IntPtr KeyboardHook(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0)
        {
            var info = Marshal.PtrToStructure<Native.KBDLLHOOKSTRUCT>(lParam);
            if ((info.flags & Native.LLKHF_INJECTED) == 0)
                Interlocked.Exchange(ref _lastPhysicalTick, Environment.TickCount64);
        }
        return Native.CallNextHookEx(_kbdHook, nCode, wParam, lParam);
    }

    private static IntPtr MouseHook(int nCode, IntPtr wParam, IntPtr lParam)
    {
        if (nCode >= 0)
        {
            var info = Marshal.PtrToStructure<Native.MSLLHOOKSTRUCT>(lParam);
            if ((info.flags & Native.LLMHF_INJECTED) == 0)
                Interlocked.Exchange(ref _lastPhysicalTick, Environment.TickCount64);
        }
        return Native.CallNextHookEx(_mouseHook, nCode, wParam, lParam);
    }

    // ---------- Key names ----------
    private static readonly Dictionary<string, (int Vk, bool Extended)> KeyMap = BuildKeyMap();
    private static Dictionary<string, (int Vk, bool Extended)> BuildKeyMap()
    {
        var d = new Dictionary<string, (int, bool)>(StringComparer.OrdinalIgnoreCase);
        void Add(int vk, bool ext, params string[] names) { foreach (var n in names) d[n] = (vk, ext); }
        Add(0x08, false, "backspace", "back", "bksp");
        Add(0x09, false, "tab");
        Add(0x0D, false, "enter", "return");
        Add(0x10, false, "shift");
        Add(0x11, false, "ctrl", "control");
        Add(0x12, false, "alt", "menu");
        Add(0x13, false, "pause", "break");
        Add(0x14, false, "capslock", "caps");
        Add(0x1B, false, "esc", "escape");
        Add(0x20, false, "space", "spacebar");
        Add(0x21, true, "pageup", "pgup");
        Add(0x22, true, "pagedown", "pgdn");
        Add(0x23, true, "end");
        Add(0x24, true, "home");
        Add(0x25, true, "left", "leftarrow", "arrowleft");
        Add(0x26, true, "up", "uparrow", "arrowup");
        Add(0x27, true, "right", "rightarrow", "arrowright");
        Add(0x28, true, "down", "downarrow", "arrowdown");
        Add(0x2C, true, "printscreen", "prtsc", "prtscr");
        Add(0x2D, true, "insert", "ins");
        Add(0x2E, true, "delete", "del");
        Add(0x5B, true, "win", "lwin", "windows", "super", "meta");
        Add(0x5C, true, "rwin");
        Add(0x5D, true, "apps", "contextmenu");
        Add(0x90, false, "numlock");
        Add(0x91, false, "scrolllock");
        Add(0x2E, true, "decimal");
        Add(0x6B, false, "add");
        Add(0x6D, false, "subtract");
        Add(0x6A, false, "multiply");
        Add(0x6F, false, "divide");
        for (int i = 1; i <= 24; i++) Add(0x70 + i - 1, false, "f" + i);
        for (int i = 0; i <= 9; i++) Add(0x60 + i, false, "num" + i, "numpad" + i);
        for (char c = 'a'; c <= 'z'; c++) Add(char.ToUpperInvariant(c), false, c.ToString());
        for (char c = '0'; c <= '9'; c++) Add(c, false, c.ToString());
        Add(0xBA, false, ";", "semicolon");
        Add(0xBB, false, "=", "equals", "plus");
        Add(0xBC, false, ",", "comma");
        Add(0xBD, false, "-", "minus");
        Add(0xBE, false, ".", "period", "dot");
        Add(0xBF, false, "/", "slash");
        Add(0xC0, false, "`", "backtick", "grave");
        Add(0xDB, false, "[", "leftbracket", "lbracket");
        Add(0xDC, false, "\\", "backslash");
        Add(0xDD, false, "]", "rightbracket", "rbracket");
        Add(0xDE, false, "'", "quote", "apostrophe");
        return d;
    }

    public static bool TryParseKeyName(string name, out int vk, out bool extended)
    {
        vk = 0; extended = false;
        if (!KeyMap.TryGetValue(name.Trim(), out var v)) return false;
        vk = v.Vk; extended = v.Extended;
        return vk != 0;
    }

    private static (int Vk, bool Extended) ResolveKey(string name)
    {
        var n = name.Trim();
        if (n.Length == 1)
        {
            char c = n[0];
            if (KeyMap.TryGetValue(c.ToString(), out var m)) return m;
        }
        if (KeyMap.TryGetValue(n, out var hit)) return hit;
        if (n.StartsWith("0x", StringComparison.OrdinalIgnoreCase) && int.TryParse(n[2..], System.Globalization.NumberStyles.HexNumber, null, out int hex))
            return (hex, false);
        throw new CuaException("BAD_KEY", $"Unknown key name: '{name}'. Use names like enter, tab, esc, ctrl+a, alt+f4, f5, or 0xNN.");
    }

    // ---------- Keyboard ----------
    private static Native.INPUT KeyInput(int vk, int scan, uint flags) => new()
    {
        type = INPUT_KEYBOARD,
        U = new Native.InputUnion { ki = new Native.KEYBDINPUT { wVk = (ushort)vk, wScan = (ushort)scan, dwFlags = flags, dwExtraInfo = UIntPtr.Zero } }
    };

    private static void SendInputs(Native.INPUT[] inputs)
    {
        if (inputs.Length == 0) return;
        NoteInjected();
        uint sent = Native.SendInput((uint)inputs.Length, inputs, Marshal.SizeOf<Native.INPUT>());
        if (sent != inputs.Length)
        {
            int err = Marshal.GetLastWin32Error();
            throw new CuaException("INPUT_FAILED", $"SendInput injected {sent}/{inputs.Length} events (Win32 error {err}).");
        }
    }

    private static Native.INPUT KeyEvent(int vk, bool extended, bool up)
    {
        int scan = (int)Native.MapVirtualKey((uint)vk, 0);
        uint flags = up ? KEYEVENTF_KEYUP : 0;
        if (extended) flags |= KEYEVENTF_EXTENDEDKEY;
        return KeyInput(vk, scan, flags);
    }

    public static void KeyDown(int vk, bool extended = false) => SendInputs(new[] { KeyEvent(vk, extended, false) });
    public static void KeyUp(int vk, bool extended = false) => SendInputs(new[] { KeyEvent(vk, extended, true) });

    public static void PressHotkey(string chord)
    {
        var rawParts = chord.Split('+', StringSplitOptions.None).Select(p => p.Trim()).ToList();
        var parts = new List<string>();
        for (int i = 0; i < rawParts.Count; i++)
        {
            if (rawParts[i].Length == 0 && i > 0 && i < rawParts.Count - 1 && rawParts[i - 1].Length > 0) { parts.Add("+"); continue; }
            if (rawParts[i].Length == 0 && rawParts.Count == 1) { parts.Add("+"); continue; }
            if (rawParts[i].Length > 0) parts.Add(rawParts[i]);
        }
        if (parts.Count == 0) throw new CuaException("BAD_KEY", "Empty key chord.");
        var resolved = parts.Select(ResolveKey).ToList();
        var modifiers = new List<(int Vk, bool Ext)>();
        int last = resolved.Count - 1;
        for (int i = 0; i < last; i++)
        {
            var key = resolved[i].Vk;
            if (key is 0x10 or 0x11 or 0x12 or 0x5B or 0x5C) modifiers.Add(resolved[i]);
            else throw new CuaException("BAD_KEY", $"'{parts[i]}' is not a modifier in chord '{chord}'.");
        }
        var events = new List<Native.INPUT>();
        foreach (var m in modifiers) events.Add(KeyEvent(m.Vk, m.Ext, false));
        events.Add(KeyEvent(resolved[last].Vk, resolved[last].Extended, false));
        events.Add(KeyEvent(resolved[last].Vk, resolved[last].Extended, true));
        for (int i = modifiers.Count - 1; i >= 0; i--) events.Add(KeyEvent(modifiers[i].Vk, modifiers[i].Ext, true));
        SendInputs(events.ToArray());
    }

    public static void PressKeyExpression(string expr)
    {
        var trimmed = expr.Trim();
        if (trimmed.Length == 0) throw new CuaException("BAD_KEY", "Empty key expression.");
        // "down down enter" means sequential presses; "ctrl+shift+s" is one chord.
        if (trimmed.Contains(' ') && !trimmed.Contains('+'))
        {
            foreach (var token in trimmed.Split(' ', StringSplitOptions.RemoveEmptyEntries))
            {
                PressHotkey(token);
                Thread.Sleep(30);
            }
            return;
        }
        PressHotkey(trimmed);
    }

    // WinUI/TSF apps (including Windows 11 Notepad) coalesce Unicode keystrokes when many events are
    // injected quickly; sending one character per SendInput call with ~16ms pacing is reliable.
    public static void TypeText(string text, int delayMs = 20)
    {
        if (string.IsNullOrEmpty(text)) return;
        foreach (char ch in text)
        {
            if (ShouldAbort?.Invoke() == true) throw new CuaException("HALTED", "Emergency stop interrupted typing.");
            if (ch == '\r') continue;
            if (ch == '\n') SendInputs(new[] { KeyEvent(0x0D, false, false), KeyEvent(0x0D, false, true) });
            else if (ch == '\t') SendInputs(new[] { KeyEvent(0x09, false, false), KeyEvent(0x09, false, true) });
            else SendInputs(new[] { KeyInput(0, ch, KEYEVENTF_UNICODE), KeyInput(0, ch, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP) });
            if (delayMs > 0) Thread.Sleep(delayMs);
        }
    }

    // ---------- Clipboard-assisted paste (long text only, with restoration) ----------
    private const uint CF_TEXT = 1, CF_OEMTEXT = 7, CF_UNICODETEXT = 13, CF_LOCALE = 16, GMEM_MOVEABLE = 0x0002;

    private static bool OpenClipboardRetry()
    {
        for (int i = 0; i < 8; i++)
        {
            if (Native.OpenClipboard(IntPtr.Zero)) return true;
            Thread.Sleep(18);
        }
        return false;
    }

    private static bool SetClipboardUnicodeLocked(string text)
    {
        if (!Native.EmptyClipboard()) return false;
        int bytes = (text.Length + 1) * 2;
        IntPtr h = Native.GlobalAlloc(GMEM_MOVEABLE, (UIntPtr)(uint)bytes);
        if (h == IntPtr.Zero) return false;
        IntPtr p = Native.GlobalLock(h);
        if (p == IntPtr.Zero) { Native.GlobalFree(h); return false; }
        try
        {
            var chars = text.ToCharArray();
            Marshal.Copy(chars, 0, p, chars.Length);
            Marshal.WriteInt16(p, chars.Length * 2, 0);
        }
        finally { Native.GlobalUnlock(h); }
        if (Native.SetClipboardData(CF_UNICODETEXT, h) == IntPtr.Zero) { Native.GlobalFree(h); return false; }
        return true;
    }

    private sealed class ClipFormat { public uint Format; public byte[] Data = Array.Empty<byte>(); }

    // Clipboard formats that are handles other than HGLOBAL (bitmap/palette/metafile) cannot be copied by value.
    private static readonly HashSet<uint> HandleFormats = new() { 2, 3, 9, 14, 18 };
    // OLE/private and delayed-render formats are skipped or rejected; shell file lists and text are preserved by value.
    private static readonly HashSet<uint> SkipFormats = new() { 49161 /* DataObject */, 49171 /* Ole Private Data */, 49284 /* FileContents */ };

    private static List<ClipFormat>? SnapshotClipboardLocked(out string reason)
    {
        reason = "";
        var result = new List<ClipFormat>();
        long total = 0;
        uint f = 0;
        while (true)
        {
            f = Native.EnumClipboardFormats(f);
            if (f == 0) break;
            if (SkipFormats.Contains(f)) continue;
            if (HandleFormats.Contains(f)) { reason = $"clipboard format {f} is a GDI handle"; return null; }
            IntPtr h = Native.GetClipboardData(f);
            if (h == IntPtr.Zero) continue; // synthesized/delayed format we cannot lock; shell formats will re-synthesize from restored data
            UIntPtr size = Native.GlobalSize(h);
            if (size == UIntPtr.Zero) continue;
            ulong sz = size.ToUInt64();
            if (sz > 16_000_000 || total + (long)sz > 48_000_000) { reason = "clipboard data too large to snapshot safely"; return null; }
            IntPtr p = Native.GlobalLock(h);
            if (p == IntPtr.Zero) continue;
            try
            {
                var bytes = new byte[(int)sz];
                Marshal.Copy(p, bytes, 0, bytes.Length);
                result.Add(new ClipFormat { Format = f, Data = bytes });
                total += bytes.Length;
            }
            finally { Native.GlobalUnlock(h); }
        }
        return result;
    }

    private static int RestoreClipboardLocked(List<ClipFormat> snapshot)
    {
        if (!Native.EmptyClipboard()) return -1;
        int restored = 0;
        foreach (var item in snapshot)
        {
            IntPtr h = Native.GlobalAlloc(GMEM_MOVEABLE, (UIntPtr)(uint)item.Data.Length);
            if (h == IntPtr.Zero) continue;
            IntPtr p = Native.GlobalLock(h);
            if (p == IntPtr.Zero) { Native.GlobalFree(h); continue; }
            try { Marshal.Copy(item.Data, 0, p, item.Data.Length); }
            finally { Native.GlobalUnlock(h); }
            if (Native.SetClipboardData(item.Format, h) == IntPtr.Zero) { Native.GlobalFree(h); continue; }
            restored++;
        }
        return restored;
    }

    public static bool TryPasteText(string text, out string reason)
    {
        reason = "";
        if (string.IsNullOrEmpty(text)) return false;
        var sw = System.Diagnostics.Stopwatch.StartNew();
        List<ClipFormat>? snapshot = null;
        bool setOk = false;
        if (!OpenClipboardRetry()) { reason = "clipboard busy"; return false; }
        try
        {
            snapshot = SnapshotClipboardLocked(out reason);
            if (snapshot == null) return false;
            setOk = SetClipboardUnicodeLocked(text);
            if (!setOk) reason = "could not set clipboard";
        }
        finally { Native.CloseClipboard(); }
        if (!setOk) return false;
        try
        {
            PressHotkey("ctrl+v");
            Thread.Sleep(Math.Clamp(260 + text.Length / 8, 380, 900));
        }
        catch { setOk = false; }
        long afterPaste = sw.ElapsedMilliseconds;
        bool restored = false; int restoredCount = 0;
        for (int attempt = 0; attempt < 10; attempt++)
        {
            if (!OpenClipboardRetry()) { Thread.Sleep(25); continue; }
            try
            {
                if (snapshot.Count == 0) { restored = Native.EmptyClipboard(); restoredCount = 0; }
                else { restoredCount = RestoreClipboardLocked(snapshot); restored = restoredCount >= 0; }
                break;
            }
            finally { Native.CloseClipboard(); }
        }
        if (!restored) Paths.Log("warning: clipboard restore failed after paste-assisted typing");
        if (!setOk) { reason = "paste keystroke failed"; return false; }
        reason = restored ? "clipboard paste; previous clipboard restored" : "clipboard paste; WARNING previous clipboard restore failed";
        return true;
    }

    // ---------- Mouse ----------
    private static Native.INPUT MouseInput(uint flags, int dx = 0, int dy = 0, int data = 0) => new()
    {
        type = INPUT_MOUSE,
        U = new Native.InputUnion { mi = new Native.MOUSEINPUT { dx = dx, dy = dy, mouseData = unchecked((uint)data), dwFlags = flags, dwExtraInfo = UIntPtr.Zero } }
    };

    private static void SendMouse(params Native.INPUT[] inputs) => SendInputs(inputs);

    public static void MoveTo(int x, int y)
    {
        if (!Native.SetCursorPos(x, y))
            throw new CuaException("INPUT_FAILED", $"SetCursorPos({x},{y}) failed (Win32 error {Marshal.GetLastWin32Error()}).");
        // Also inject a zero-delta move so apps that only listen to raw/mouse input observe activity.
        try { SendMouse(MouseInput(MOUSEEVENTF_MOVE, 0, 0)); } catch { }
    }

    public static void ClickAt(int x, int y, string button = "left", int count = 1)
    {
        MoveTo(x, y);
        Thread.Sleep(25);
        for (int i = 0; i < count; i++)
        {
            switch (button)
            {
                case "right":
                    SendMouse(MouseInput(MOUSEEVENTF_RIGHTDOWN), MouseInput(MOUSEEVENTF_RIGHTUP));
                    break;
                case "middle":
                    SendMouse(MouseInput(MOUSEEVENTF_MIDDLEDOWN), MouseInput(MOUSEEVENTF_MIDDLEUP));
                    break;
                default:
                    SendMouse(MouseInput(MOUSEEVENTF_LEFTDOWN), MouseInput(MOUSEEVENTF_LEFTUP));
                    break;
            }
            if (i + 1 < count) Thread.Sleep(70);
        }
    }

    public static void ScrollAt(int x, int y, int verticalNotches, int horizontalNotches = 0)
    {
        MoveTo(x, y);
        Thread.Sleep(15);
        if (verticalNotches != 0)
        {
            int remaining = verticalNotches;
            while (remaining != 0)
            {
                int step = Math.Sign(remaining) * Math.Min(Math.Abs(remaining), 3);
                SendMouse(MouseInput(MOUSEEVENTF_WHEEL, data: step * 120));
                remaining -= step;
                Thread.Sleep(25);
            }
        }
        if (horizontalNotches != 0)
        {
            int remaining = horizontalNotches;
            while (remaining != 0)
            {
                int step = Math.Sign(remaining) * Math.Min(Math.Abs(remaining), 3);
                SendMouse(MouseInput(MOUSEEVENTF_HWHEEL, data: step * 120));
                remaining -= step;
                Thread.Sleep(25);
            }
        }
    }

    public static void Drag(int x1, int y1, int x2, int y2, string button = "left", int durationMs = 300)
    {
        MoveTo(x1, y1);
        Thread.Sleep(30);
        uint down = button switch { "right" => MOUSEEVENTF_RIGHTDOWN, "middle" => MOUSEEVENTF_MIDDLEDOWN, _ => MOUSEEVENTF_LEFTDOWN };
        uint up = button switch { "right" => MOUSEEVENTF_RIGHTUP, "middle" => MOUSEEVENTF_MIDDLEUP, _ => MOUSEEVENTF_LEFTUP };
        SendMouse(MouseInput(down));
        try
        {
            int steps = Math.Clamp(durationMs / 15, 4, 60);
            for (int i = 1; i <= steps; i++)
            {
                double t = (double)i / steps;
                // Ease-in-out for natural drag behavior.
                double e = t < 0.5 ? 2 * t * t : 1 - Math.Pow(-2 * t + 2, 2) / 2;
                int x = (int)Math.Round(x1 + (x2 - x1) * e);
                int y = (int)Math.Round(y1 + (y2 - y1) * e);
                Native.SetCursorPos(x, y);
                SendMouse(MouseInput(MOUSEEVENTF_MOVE, 0, 0));
                Thread.Sleep(Math.Max(8, durationMs / steps));
            }
            SendMouse(MouseInput(up));
        }
        catch
        {
            try { SendMouse(MouseInput(up)); } catch { }
            throw;
        }
    }

    public static void ReleaseAll()
    {
        try
        {
            var events = new List<Native.INPUT>();
            foreach (var vk in new[] { 0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA2, 0xA3, 0xA0, 0xA1, 0xA4, 0xA5 })
                events.Add(KeyEvent(vk, vk is 0x5B or 0x5C, true));
            events.Add(MouseInput(MOUSEEVENTF_LEFTUP));
            events.Add(MouseInput(MOUSEEVENTF_RIGHTUP));
            events.Add(MouseInput(MOUSEEVENTF_MIDDLEUP));
            NoteInjected();
            Native.SendInput((uint)events.Count, events.ToArray(), Marshal.SizeOf<Native.INPUT>());
        }
        catch { }
    }

    public static (int X, int Y) CursorPos() => Native.GetCursorPos(out var p) ? (p.X, p.Y) : (0, 0);
}
