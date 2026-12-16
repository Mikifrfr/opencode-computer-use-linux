using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;

namespace OpenCode.Cua;

public static class Overlay
{
    private const int HOTKEY_ID = 0xC0A7;
    private static readonly ManualResetEventSlim Ready = new(false);
    private static Thread? _thread;
    private static OverlayContext? _ctx;
    private static Action? _onHotkey;
    public static string RegisteredHotkey { get; private set; } = "";
    public static bool ExcludedFromCapture { get; private set; }
    public static bool Running => _ctx != null && _thread is { IsAlive: true };

    public static void Start(Action onHotkey)
    {
        if (_thread is { IsAlive: true }) return;
        _onHotkey = onHotkey;
        Ready.Reset();
        _thread = new Thread(() => ThreadMain(onHotkey)) { IsBackground = true, Name = "CuaOverlay" };
        _thread.SetApartmentState(ApartmentState.STA);
        _thread.Start();
        Ready.Wait(3500);
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool SetWindowDisplayAffinity(IntPtr hWnd, uint dwAffinity);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
    [DllImport("user32.dll")] private static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);

    private static void ThreadMain(Action onHotkey)
    {
        try
        {
            Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
            var ctx = new OverlayContext(onHotkey);
            _ctx = ctx;
            Ready.Set();
            Application.Run(ctx);
        }
        catch (Exception ex)
        {
            Paths.Log("overlay thread crashed: " + ex);
            Ready.Set();
        }
        finally
        {
            Input.UninstallPhysicalMonitor();
            _ctx = null;
        }
    }

    public static void ShowActivity(string app, string action, Rectangle? targetBounds, bool busy = true)
    {
        var ctx = _ctx;
        if (ctx == null) return;
        try { ctx.MessageForm.BeginInvoke(new Action(() => ctx.ShowActivity(app, action, targetBounds, busy))); } catch { }
    }

    private static void OnUi(Action action, bool sync)
    {
        var ctx = _ctx;
        if (ctx == null) return;
        try
        {
            var form = ctx.MessageForm;
            if (form.IsDisposed) return;
            if (form.InvokeRequired)
            {
                if (sync) form.Invoke(action); else form.BeginInvoke(action);
            }
            else action();
        }
        catch { }
    }

    public static void SetHalted(bool halted, string? reason = null)
    {
        // Synchronous so an emergency stop / resume is reflected by the indicator before the RPC returns.
        OnUi(() => _ctx?.SetHalted(halted, reason), sync: true);
    }

    public static void Release()
    {
        OnUi(() => _ctx?.ReleaseIndicator(), sync: true);
    }

    // GDI BitBlt (Graphics.CopyFromScreen) still captures WDA_EXCLUDEFROMCAPTURE layered windows. Hide the indicator
    // synchronously only for the few milliseconds of a screen capture, then restore it.
    public static IDisposable SuspendForScreenCapture()
    {
        var ctx = _ctx;
        if (ctx == null) return NoopDisposable.Instance;
        using var done = new ManualResetEventSlim(false);
        bool ok = false;
        try
        {
            ctx.MessageForm.BeginInvoke(new Action(() => { try { ctx.SuspendForCapture(); } finally { done.Set(); } }));
            ok = done.Wait(300);
        }
        catch { }
        if (!ok) return NoopDisposable.Instance;
        return new CaptureRestore(ctx);
    }

    private sealed class NoopDisposable : IDisposable
    {
        public static readonly NoopDisposable Instance = new();
        public void Dispose() { }
    }

    private sealed class CaptureRestore : IDisposable
    {
        private readonly OverlayContext _ctx;
        private int _disposed;
        public CaptureRestore(OverlayContext ctx) { _ctx = ctx; }
        public void Dispose()
        {
            if (Interlocked.Exchange(ref _disposed, 1) != 0) return;
            try { _ctx.MessageForm.BeginInvoke(new Action(() => _ctx.ResumeAfterCapture())); } catch { }
        }
    }

    public static void Stop()
    {
        var ctx = _ctx;
        if (ctx == null) return;
        try { ctx.MessageForm.BeginInvoke(new Action(() => { ctx.Shutdown(); })); } catch { }
    }

    private sealed class OverlayContext : ApplicationContext
    {
        public MessageForm MessageForm { get; }
        private readonly HudForm _hud;
        private readonly BorderForm _border;
        private readonly System.Windows.Forms.Timer _timer;
        private readonly Action _onHotkey;
        private long _lastActivityTick = 0;
        private bool _captureSuspended, _hudWasVisible, _borderWasVisible;
        private bool _halted;
        private string _haltReason = "";
        private string _app = "", _action = "";
        private Rectangle? _target;
        private int _lingerMs = 1800;
        private int _tick;

        public OverlayContext(Action onHotkey)
        {
            _onHotkey = onHotkey;
            _lingerMs = EngineHost.Policy.Current.OverlayLingerMs;
            _hud = new HudForm();
            _border = new BorderForm();
            MessageForm = new MessageForm(OnHotkey);
            // Force handle creation on the UI thread so hotkeys/hooks are bound before returning.
            _ = MessageForm.Handle;
            _ = _hud.Handle;
            _ = _border.Handle;
            ExcludedFromCapture = TryExclude(_hud.Handle) && TryExclude(_border.Handle) && TryExclude(MessageForm.Handle);
            if (!ExcludedFromCapture) Paths.Log("warning: WDA_EXCLUDEFROMCAPTURE failed for one or more overlay windows");
            _timer = new System.Windows.Forms.Timer { Interval = 100 };
            _timer.Tick += OnTimer;
            _timer.Start();
        }

        private static bool TryExclude(IntPtr h)
        {
            try { return SetWindowDisplayAffinity(h, Native.WDA_EXCLUDEFROMCAPTURE); }
            catch { return false; }
        }

        private void OnHotkey()
        {
            try { _onHotkey(); } catch (Exception ex) { Paths.Log("hotkey callback failed: " + ex.Message); }
        }

        public void ShowActivity(string app, string action, Rectangle? target, bool busy)
        {
            _app = app;
            _action = action;
            if (target.HasValue && target.Value.Width > 0 && target.Value.Height > 0) _target = target;
            _lastActivityTick = Environment.TickCount64;
            if (_halted) { _hud.Invalidate(); return; }
            _hud.UpdateState(_app, _action, false, "", RegisteredHotkey, _tick);
            PlaceHud(target);
            if (!_hud.Visible) { _hud.Show(); Exclude(); }
            _hud.SetTopMostNoActivate();
            if (_target.HasValue && busy)
            {
                _border.SetBounds(_target.Value);
                _border.SetColor(Color.FromArgb(255, 190, 60));
                if (!_border.Visible) { _border.Show(); Exclude(); }
                _border.SetTopMostNoActivate();
            }
        }

        public void SetHalted(bool halted, string? reason)
        {
            _halted = halted;
            _haltReason = reason ?? "";
            if (halted)
            {
                _hud.UpdateState(_app, _action, true, _haltReason, RegisteredHotkey, _tick);
                PlaceHud(_target);
                if (!_hud.Visible) { _hud.Show(); Exclude(); }
                _hud.SetTopMostNoActivate();
                _border.Hide();
            }
            else
            {
                _lastActivityTick = Environment.TickCount64;
                _hud.UpdateState(_app, _action, false, "", RegisteredHotkey, _tick);
                _hud.Invalidate();
            }
        }

        private void PlaceHud(Rectangle? target)
        {
            Rectangle area;
            try
            {
                var screen = target.HasValue ? Screen.FromRectangle(target.Value) : Screen.FromPoint(Cursor.Position);
                area = screen.WorkingArea;
            }
            catch { area = new Rectangle(0, 0, 1920, 1080); }
            int x = area.Left + (area.Width - _hud.Width) / 2;
            int y = area.Top + 10;
            if (_hud.Left != x || _hud.Top != y) _hud.Location = new Point(x, y);
        }

        public void ReleaseIndicator()
        {
            if (_halted) return;
            _lastActivityTick = Environment.TickCount64 - _lingerMs - 1000;
            _hud.Hide();
            _border.Hide();
        }

        public void SuspendForCapture()
        {
            _captureSuspended = true;
            _hudWasVisible = _hud.Visible;
            _borderWasVisible = _border.Visible;
            if (_hudWasVisible) _hud.Hide();
            if (_borderWasVisible) _border.Hide();
        }

        public void ResumeAfterCapture()
        {
            _captureSuspended = false;
            if (_halted)
            {
                if (!_hud.Visible) { _hud.Show(); Exclude(); }
                _hud.SetTopMostNoActivate();
                return;
            }
            if (_hudWasVisible && !_hud.Visible)
            {
                _hud.Show(); Exclude(); _hud.SetTopMostNoActivate();
            }
            if (_borderWasVisible && !_border.Visible)
            {
                _border.Show(); Exclude(); _border.SetTopMostNoActivate();
            }
            _hudWasVisible = _borderWasVisible = false;
        }

        private void OnTimer(object? sender, EventArgs e)
        {
            _tick++;
            if (_captureSuspended) return;
            if (!_hud.Visible && !_border.Visible) return;
            if (_halted)
            {
                if (_tick % 5 == 0) _hud.Invalidate();
                return;
            }
            long idle = Environment.TickCount64 - _lastActivityTick;
            if (idle > _lingerMs)
            {
                _hud.Hide();
                _border.Hide();
            }
            else if (_hud.Visible)
            {
                _hud.Invalidate();
            }
        }

        private void Exclude()
        {
            if (!ExcludedFromCapture) return;
            TryExclude(_hud.Handle);
            TryExclude(_border.Handle);
        }

        public void Shutdown()
        {
            _timer.Stop();
            _hud.Close();
            _border.Close();
            MessageForm.Close();
            ExitThreadCore();
        }
    }

    private sealed class MessageForm : Form
    {
        private readonly Action _onHotkey;
        private readonly uint _msg;
        public MessageForm(Action onHotkey)
        {
            _onHotkey = onHotkey;
            _msg = Native.RegisterWindowMessage("CuaOverlayWndProc");
            ShowInTaskbar = false;
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.Manual;
            Bounds = new Rectangle(-32000, -32000, 1, 1);
            Opacity = 0;
        }
        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            var cfg = EngineHost.Policy.Current;
            var attempts = new List<string> { cfg.EmergencyHotkey, "Ctrl+Alt+Shift+F12", "Ctrl+Alt+Shift+F11", "Ctrl+Alt+Shift+F10" };
            foreach (var chord in attempts.Distinct(StringComparer.OrdinalIgnoreCase))
            {
                if (TryRegister(chord, out var used))
                {
                    RegisteredHotkey = used;
                    break;
                }
            }
            if (RegisteredHotkey.Length == 0) Paths.Log("failed to register any global emergency hotkey");
            Input.InstallPhysicalMonitor();
        }
        private bool TryRegister(string chord, out string used)
        {
            used = "";
            if (!TryParseHotkey(chord, out uint mods, out uint vk)) return false;
            if (Native.RegisterHotKey(Handle, HOTKEY_ID, mods | Native.MOD_NOREPEAT, vk))
            {
                used = chord;
                return true;
            }
            return false;
        }
        public static bool TryParseHotkey(string chord, out uint mods, out uint vk)
        {
            mods = 0; vk = 0;
            var parts = chord.Split('+', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
            if (parts.Length == 0) return false;
            for (int i = 0; i < parts.Length - 1; i++)
            {
                switch (parts[i].ToLowerInvariant())
                {
                    case "ctrl": case "control": mods |= Native.MOD_CONTROL; break;
                    case "alt": mods |= Native.MOD_ALT; break;
                    case "shift": mods |= Native.MOD_SHIFT; break;
                    case "win": case "windows": mods |= Native.MOD_WIN; break;
                    default: return false;
                }
            }
            if (!Input.TryParseKeyName(parts[^1], out int parsedVk, out _)) return false;
            vk = (uint)parsedVk;
            return vk != 0;
        }
        protected override void WndProc(ref Message m)
        {
            if (m.Msg == (int)Native.WM_HOTKEY && m.WParam.ToInt32() == HOTKEY_ID)
            {
                _onHotkey();
                return;
            }
            base.WndProc(ref m);
        }
        protected override void OnFormClosed(FormClosedEventArgs e)
        {
            try { Native.UnregisterHotKey(Handle, HOTKEY_ID); } catch { }
            base.OnFormClosed(e);
        }
    }

    private sealed class HudForm : Form
    {
        private readonly Font _titleFont = new("Segoe UI", 10.5f, FontStyle.Bold, GraphicsUnit.Point);
        private readonly Font _detailFont = new("Segoe UI", 9.5f, FontStyle.Regular, GraphicsUnit.Point);
        private readonly Font _pillFont = new("Segoe UI", 8.5f, FontStyle.Bold, GraphicsUnit.Point);
        private string _app = "", _action = "", _haltReason = "", _hotkey = "";
        private bool _halted;
        private int _tick;

        public HudForm()
        {
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            StartPosition = FormStartPosition.Manual;
            ClientSize = new Size(740, 44);
            BackColor = Color.FromArgb(20, 24, 34);
            DoubleBuffered = true;
            Opacity = 0.96;
            using var path = Rounded(new Rectangle(0, 0, Width, Height), 14);
            Region = new Region(path);
        }
        public void UpdateState(string app, string action, bool halted, string reason, string hotkey, int tick)
        {
            _app = app; _action = action; _halted = halted; _haltReason = reason; _hotkey = hotkey; _tick = tick;
            Invalidate();
        }
        public void SetTopMostNoActivate()
        {
            try { SetWindowPos(Handle, new IntPtr(-1), Left, Top, Width, Height, Native.SWP_NOACTIVATE | Native.SWP_NOMOVE | Native.SWP_NOSIZE); } catch { }
        }
        protected override bool ShowWithoutActivation => true;
        protected override CreateParams CreateParams
        {
            get
            {
                var cp = base.CreateParams;
                cp.ExStyle |= (int)(Native.WS_EX_TOOLWINDOW | Native.WS_EX_NOACTIVATE | Native.WS_EX_LAYERED | Native.WS_EX_TOPMOST);
                return cp;
            }
        }
        private static GraphicsPath Rounded(Rectangle r, int radius)
        {
            int d = radius * 2;
            var p = new GraphicsPath();
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;
            var full = new Rectangle(0, 0, Width - 1, Height - 1);
            using (var bg = new SolidBrush(Color.FromArgb(244, 20, 24, 34))) g.FillRectangle(bg, full);
            Color accent = _halted ? Color.FromArgb(255, 82, 82) : Color.FromArgb(255, 184, 48);
            using (var border = new Pen(Color.FromArgb(140, accent), 1f)) g.DrawRectangle(border, 0, 0, Width - 1, Height - 1);
            // Pulse dot
            int phase = _tick % 10;
            int glow = _halted ? 18 : 18 + (phase < 5 ? phase * 2 : (9 - phase) * 2);
            using (var glowBrush = new SolidBrush(Color.FromArgb(50, accent))) g.FillEllipse(glowBrush, 18 - glow / 2, 22 - glow / 2, 20 + glow, 20 + glow);
            using (var dot = new SolidBrush(accent)) g.FillEllipse(dot, 18, 12, 20, 20);
            float x = 48;
            string title = _halted ? "AUTOMATION STOPPED" : "OPENCODE DESKTOP";
            using (var tb = new SolidBrush(_halted ? Color.FromArgb(255, 235, 235) : Color.FromArgb(245, 247, 250))) g.DrawString(title, _titleFont, tb, x, 11);
            x += g.MeasureString(title, _titleFont).Width + 10;
            string rightText = _halted ? "resume with desktop_control" : (_hotkey.Length > 0 ? $"{_hotkey}  STOP" : "emergency stop unavailable");
            var rightSize = g.MeasureString(rightText, _pillFont);
            int pillW = (int)Math.Ceiling(rightSize.Width) + 22;
            var pill = new Rectangle(Width - pillW - 12, 9, pillW, 26);
            using (var pillBrush = new SolidBrush(_halted ? Color.FromArgb(95, 24, 28) : Color.FromArgb(48, 42, 30)))
            using (var pillPath = Rounded(pill, 8))
            {
                g.FillPath(pillBrush, pillPath);
                if (_halted) using (var pp = new Pen(Color.FromArgb(200, 255, 82, 82), 1f)) g.DrawPath(pp, pillPath);
            }
            using (var pb = new SolidBrush(_halted ? Color.FromArgb(255, 160, 160) : Color.FromArgb(255, 205, 115))) g.DrawString(rightText, _pillFont, pb, pill.X + 11, pill.Y + 6);
            float avail = pill.X - 8 - x;
            string detail = _halted ? (_haltReason.Length > 0 ? $"Emergency stop: {_haltReason}" : "Emergency stop active") : (_app.Length > 0 ? $"{_app}  ·  {_action}" : "active");
            var detailSize = g.MeasureString(detail, _detailFont);
            if (detailSize.Width > avail)
            {
                while (detail.Length > 4 && g.MeasureString(detail + "…", _detailFont).Width > avail) detail = detail[..^1];
                detail += "…";
            }
            using (var db = new SolidBrush(Color.FromArgb(205, 213, 225))) g.DrawString(detail, _detailFont, db, x, 13);
        }
        protected override void Dispose(bool disposing)
        {
            if (disposing) { _titleFont.Dispose(); _detailFont.Dispose(); _pillFont.Dispose(); }
            base.Dispose(disposing);
        }
    }

    private sealed class BorderForm : Form
    {
        private Color _color = Color.FromArgb(255, 190, 60);
        public BorderForm()
        {
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            StartPosition = FormStartPosition.Manual;
            BackColor = Color.Magenta;
            TransparencyKey = Color.Magenta;
            DoubleBuffered = true;
        }
        public void SetColor(Color c) { _color = c; Invalidate(); }
        public void SetBounds(Rectangle target)
        {
            var r = Rectangle.Inflate(target, 4, 4);
            Bounds = r;
            Invalidate();
        }
        public void SetTopMostNoActivate()
        {
            try { SetWindowPos(Handle, new IntPtr(-1), Left, Top, Width, Height, Native.SWP_NOACTIVATE | Native.SWP_NOMOVE | Native.SWP_NOSIZE); } catch { }
        }
        protected override bool ShowWithoutActivation => true;
        protected override CreateParams CreateParams
        {
            get
            {
                var cp = base.CreateParams;
                cp.ExStyle |= (int)(Native.WS_EX_TOOLWINDOW | Native.WS_EX_TRANSPARENT | Native.WS_EX_NOACTIVATE | Native.WS_EX_LAYERED | Native.WS_EX_TOPMOST);
                return cp;
            }
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(Color.Magenta);
            using var pen = new Pen(_color, 3f);
            g.DrawRectangle(pen, 1.5f, 1.5f, Width - 4, Height - 4);
        }
    }
}

// A tiny indirection so Overlay can read policy without depending on construction order.
public static class EngineHost
{
    public static PolicyService Policy { get; } = new();
}
