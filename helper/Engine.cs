using System.Collections.Concurrent;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;

namespace OpenCode.Cua;

public sealed class ElementRef
{
    public long Hwnd { get; set; }
    public UiElementInfo Info { get; set; } = new();
}

public sealed class WindowState
{
    public long Hwnd { get; set; }
    public Dictionary<long, UiElementInfo> Elements { get; set; } = new();
    public Dictionary<string, long> KeyToId { get; set; } = new();
    public bool HasObservedTree { get; set; }
    public int ObservationCount { get; set; }
    public byte[]? LastPixels { get; set; }
    public int LastW { get; set; }
    public int LastH { get; set; }
    public Rectangle LastRegion { get; set; }
    public List<string> LastOcrLines { get; set; } = new();
    public bool HasObservedOcr { get; set; }
    public DateTime LastSeen { get; set; } = DateTime.UtcNow;
}

public sealed class SessionState
{
    public string Id { get; set; } = "default";
    public long NextElementId { get; set; } = 1;
    public Dictionary<long, WindowState> Windows { get; set; } = new();
    public Dictionary<long, ElementRef> ElementsById { get; set; } = new();
    public DateTime LastSeen { get; set; } = DateTime.UtcNow;
}

public sealed class Metric
{
    private readonly object _lock = new();
    private readonly List<double> _values = new();
    public long Count, Errors;
    public double TotalMs, MaxMs;
    public void Record(double ms, bool ok)
    {
        lock (_lock)
        {
            Count++; TotalMs += ms; MaxMs = Math.Max(MaxMs, ms); if (!ok) Errors++;
            _values.Add(ms);
            if (_values.Count > 1024) _values.RemoveRange(0, _values.Count - 512);
        }
    }
    public Dictionary<string, object?> Snapshot()
    {
        lock (_lock)
        {
            var sorted = _values.OrderBy(v => v).ToList();
            double P(double q) => sorted.Count == 0 ? 0 : sorted[Math.Min(sorted.Count - 1, (int)Math.Round((sorted.Count - 1) * q))];
            return new() { ["count"] = Count, ["errors"] = Errors, ["meanMs"] = Count == 0 ? 0 : Math.Round(TotalMs / Count, 2), ["p50Ms"] = Math.Round(P(0.5), 2), ["p95Ms"] = Math.Round(P(0.95), 2), ["maxMs"] = Math.Round(MaxMs, 2) };
        }
    }
}

public sealed partial class Engine
{
    public const string Version = "1.0.0";
    private readonly PolicyService _policy = EngineHost.Policy;
    private readonly UiaService _uia = new();
    private readonly OcrService _ocr = new();
    private readonly ConcurrentDictionary<string, SessionState> _sessions = new();
    private readonly ConcurrentDictionary<string, Metric> _metrics = new();
    private readonly SemaphoreSlim _gate = new(1, 1);
    private readonly object _auditLock = new();
    private readonly DateTime _startedUtc = DateTime.UtcNow;
    private volatile bool _halted;
    private string _haltReason = "";
    private long _haltedAtTick;
    private int _port;
    private int _activeCalls;

    public Engine(int port)
    {
        _port = port;
        Input.ShouldAbort = () => _halted;
        try
        {
            Paths.EnsureDirs();
            if (File.Exists(Paths.HaltPath))
            {
                _halted = true;
                _haltReason = File.ReadAllText(Paths.HaltPath).Trim();
                if (_haltReason.Length == 0) _haltReason = "previous emergency stop";
                _haltedAtTick = Environment.TickCount64;
            }
        }
        catch { }
    }

    public PolicyService Policy => _policy;
    public bool Halted => _halted;
    public string HaltReason => _haltReason;
    public UiaService Uia => _uia;
    public void SyncOverlayAfterStart()
    {
        if (_halted) Overlay.SetHalted(true, _haltReason);
    }
    public async Task<T> GatedAsync<T>(Func<Task<T>> action)
    {
        await _gate.WaitAsync().ConfigureAwait(false);
        try { return await action().ConfigureAwait(false); }
        finally { _gate.Release(); }
    }

    public T Gated<T>(Func<T> action)
    {
        _gate.Wait();
        try { return action(); }
        finally { _gate.Release(); }
    }

    public async Task<Dictionary<string, object?>> HandleAsync(RpcRequest req)
    {
        var sw = Stopwatch.StartNew();
        bool ok = true;
        string? errCode = null;
        try
        {
            await _gate.WaitAsync().ConfigureAwait(false);
            try { return await DispatchUnderGateAsync(req).ConfigureAwait(false); }
            finally { _gate.Release(); }
        }
        catch (CuaException ex) { ok = false; errCode = ex.Code; throw; }
        catch (Exception ex) { ok = false; errCode = "INTERNAL"; Paths.Log("RPC crash: " + ex); throw new CuaException("INTERNAL", ex.Message); }
        finally
        {
            sw.Stop();
            Metric(req.Method).Record(sw.Elapsed.TotalMilliseconds, ok);
            try { Audit(req, sw.Elapsed.TotalMilliseconds, ok, errCode); } catch { }
        }
    }

    private async Task<Dictionary<string, object?>> DispatchUnderGateAsync(RpcRequest req)
    {
        _activeCalls++;
        try
        {
            var session = string.IsNullOrWhiteSpace(req.Session) ? "default" : req.Session!.Trim();
            if (session.Length > 120) session = session[..120];
            ReloadPolicy();
            var approved = req.ApprovedApps ?? new List<string>();
            switch (req.Method.ToLowerInvariant())
            {
                case "control":
                {
                    var p = Deserialize<ControlParams>(req.Params);
                    if ((p.Action ?? "status").Equals("resume", StringComparison.OrdinalIgnoreCase))
                    {
                        Resume();
                        return ControlStatusResult("resumed");
                    }
                    return HandleControl(p);
                }
                case "windows":
                {
                    EnsureNotHalted();
                    return ListWindows();
                }
                case "observe":
                {
                    EnsureNotHalted();
                    var p = Deserialize<ObserveParams>(req.Params);
                    return await ObserveCoreAsync(p, session, approved).ConfigureAwait(false);
                }
                case "act":
                {
                    EnsureNotHalted();
                    var p = Deserialize<ActParams>(req.Params);
                    return await ActAsync(p, session, approved).ConfigureAwait(false);
                }
                case "window":
                {
                    EnsureNotHalted();
                    var p = Deserialize<WindowParams>(req.Params);
                    return await WindowAsync(p, session, approved).ConfigureAwait(false);
                }
                case "launch":
                {
                    EnsureNotHalted();
                    var p = Deserialize<LaunchParams>(req.Params);
                    return await LaunchAsync(p, session, approved).ConfigureAwait(false);
                }
                case "wait":
                {
                    EnsureNotHalted();
                    var p = Deserialize<WaitParams>(req.Params);
                    return await WaitAsync(p, session, approved).ConfigureAwait(false);
                }
                default:
                    throw new CuaException("BAD_METHOD", $"Unknown method '{req.Method}'.");
            }
        }
        finally { _activeCalls--; }
    }

    public void ReloadPolicy()
    {
        _policy.ReloadIfChanged();
        var pr = _policy.Current.Protect;
        _uia.RedactSecrets = pr.RedactSecretsInOutput;
        _uia.RedactEmails = pr.RedactEmails;
    }

    public static T Deserialize<T>(JsonElement el) where T : new()
    {
        if (el.ValueKind is JsonValueKind.Undefined or JsonValueKind.Null) return new T();
        if (el.ValueKind != JsonValueKind.Object) throw new CuaException("BAD_PARAMS", "RPC params must be a JSON object.");
        try { return JsonSerializer.Deserialize<T>(el.GetRawText(), Json.Options) ?? new T(); }
        catch (JsonException ex) { throw new CuaException("BAD_PARAMS", "Invalid parameters: " + ex.Message); }
    }

    private Metric Metric(string method) => _metrics.GetOrAdd(method.ToLowerInvariant(), _ => new Metric());

    private void EnsureNotHalted()
    {
        if (_halted) throw new CuaException("HALTED", "Emergency stop is active" + (_haltReason.Length > 0 ? $" ({_haltReason})" : "") + ". Call desktop_control with action='resume' to re-arm.");
    }

    private void EnsureUserNotActive()
    {
        var since = Input.MsSincePhysical;
        var threshold = _policy.Current.UserTakeoverMs;
        if (since < threshold)
            throw new CuaException("USER_ACTIVE", $"Physical mouse/keyboard input was detected {since}ms ago. The agent will not fight the user; wait a moment and retry.", new() { ["idleMs"] = since, ["requiredIdleMs"] = threshold });
    }

    public void EmergencyStop(string reason)
    {
        if (_halted) return;
        _halted = true;
        _haltReason = string.IsNullOrWhiteSpace(reason) ? "emergency stop" : reason;
        _haltedAtTick = Environment.TickCount64;
        // Reflect the stop visibly before slower cleanup so status/indicator agree immediately.
        Overlay.SetHalted(true, _haltReason);
        try { Paths.EnsureDirs(); File.WriteAllText(Paths.HaltPath, _haltReason); } catch { }
        Input.ReleaseAll();
        Paths.Log("EMERGENCY STOP: " + _haltReason);
        try
        {
            lock (_auditLock)
                File.AppendAllText(Paths.AuditPath, JsonSerializer.Serialize(new { ts = DateTime.UtcNow.ToString("O"), method = "estop", ok = true, reason = _haltReason }, Json.Options) + "\n");
        }
        catch { }
    }

    private void Resume()
    {
        _halted = false;
        _haltReason = "";
        try { if (File.Exists(Paths.HaltPath)) File.Delete(Paths.HaltPath); } catch { }
        Overlay.SetHalted(false);
        Paths.Log("resumed after emergency stop");
    }

    private void Audit(RpcRequest req, double ms, bool ok, string? errCode)
    {
        try
        {
            Paths.EnsureDirs();
            string? action = null;
            JsonElement prm = req.Params;
            if (prm.ValueKind == JsonValueKind.Object)
            {
                if (prm.TryGetProperty("action", out var a) && a.ValueKind == JsonValueKind.String) action = a.GetString();
                else if (prm.TryGetProperty("for", out var f) && f.ValueKind == JsonValueKind.String) action = "for:" + f.GetString();
            }
            // Never log typed text, element values, keys or window titles.
            var entry = new Dictionary<string, object?>
            {
                ["ts"] = DateTime.UtcNow.ToString("O"),
                ["method"] = req.Method,
                ["action"] = action,
                ["ok"] = ok,
                ["error"] = errCode,
                ["ms"] = Math.Round(ms, 1),
                ["session"] = string.IsNullOrEmpty(req.Session) ? null : req.Session,
                ["approved"] = req.ApprovedApps is { Count: > 0 } ? req.ApprovedApps : null,
            };
            var line = JsonSerializer.Serialize(entry, Json.Options) + "\n";
            lock (_auditLock)
            {
                File.AppendAllText(Paths.AuditPath, line);
                var fi = new FileInfo(Paths.AuditPath);
                if (fi.Length > 4_000_000)
                {
                    var keep = File.ReadLines(Paths.AuditPath).TakeLast(500);
                    File.WriteAllLines(Paths.AuditPath, keep);
                }
            }
        }
        catch { }
    }

    public Dictionary<string, object?> HandleControlBypass(JsonElement prm)
    {
        var p = Deserialize<ControlParams>(prm);
        var action = (p.Action ?? "status").Trim().ToLowerInvariant();
        switch (action)
        {
            case "status": return ControlStatusResult("status");
            case "stop":
                EmergencyStop("tool:desktop_control.stop");
                return ControlStatusResult("stopped");
            case "policy": ReloadPolicy(); return PolicyResult();
            case "release":
                Overlay.Release();
                return new() { ["ok"] = true, ["action"] = "release", ["text"] = "Activity indicator released (no halt)." };
            default:
                return null!;
        }
    }

    private Dictionary<string, object?> PolicyResult()
    {
        ReloadPolicy();
        var s = _policy.Summary();
        var sb = new StringBuilder();
        sb.AppendLine($"Policy file: {Paths.PolicyPath} (live-reloaded)");
        sb.AppendLine($"Default for unknown apps: {s["defaultEffect"]}. Deny rules always win; 'ask' apps prompt through OpenCode permissions.");
        sb.AppendLine("Applications:");
        if (s["apps"] is Dictionary<string, object?> apps)
        {
            foreach (var kv in apps.OrderBy(k => k.Key))
            {
                if (kv.Value is not null)
                {
                    var json = JsonSerializer.SerializeToElement(kv.Value, Json.Options);
                    var eff = json.GetProperty("effect").GetString();
                    var ob = json.GetProperty("observe").GetBoolean();
                    var inp = json.GetProperty("input").GetBoolean();
                    var reason = json.TryGetProperty("reason", out var r) ? r.GetString() : null;
                    sb.AppendLine($"- {kv.Key}: {eff}{(eff == "allow" && (!ob || !inp) ? $" (observe={ob}, input={inp})" : "")}{(string.IsNullOrEmpty(reason) ? "" : " — " + reason)}");
                }
            }
        }
        var p = _policy.Current.Protect;
        sb.AppendLine($"Protection: redactSecrets={p.RedactSecretsInOutput}, blockPasswordFields={p.BlockPasswordFields}, blockSecretTyping={p.BlockSecretTyping}, redactScreenshotRegions={p.RedactScreenshotRegions}, redactEmails={p.RedactEmails}.");
        if (s["lastError"] is string err) sb.AppendLine("Policy warning: " + err);
        sb.AppendLine("Edit the policy file directly to change app permissions or protections; changes apply on the next call.");
        return new() { ["ok"] = true, ["action"] = "policy", ["text"] = sb.ToString().TrimEnd(), ["policy"] = s };
    }

    private Dictionary<string, object?> ControlStatusResult(string action)
    {
        ReloadPolicy();
        var cfg = _policy.Current;
        var sb = new StringBuilder();
        sb.AppendLine(_halted
            ? $"EMERGENCY STOP ACTIVE since {(_haltedAtTick > 0 ? ((Environment.TickCount64 - _haltedAtTick) / 1000.0).ToString("0.0", CultureInfo.InvariantCulture) + "s" : "?")}: {_haltReason}. Resume with desktop_control action='resume' after resolving the cause."
            : "Armed: no emergency stop active.");
        var hotkey = Overlay.RegisteredHotkey.Length > 0 ? Overlay.RegisteredHotkey : "(not registered)";
        sb.AppendLine($"Indicator: overlay={(Overlay.Running ? "running" : "unavailable")}, captureExcluded={(Overlay.ExcludedFromCapture ? "yes" : "no")}; emergency hotkey: {hotkey}.");
        sb.AppendLine($"Physical takeover guard: {(Input.HooksInstalled ? "active" : "unavailable")}; required idle {cfg.UserTakeoverMs}ms.");
        sb.AppendLine($"Helper v{Version}, pid={Environment.ProcessId}, port={_port}, uptime={(DateTime.UtcNow - _startedUtc).TotalSeconds.ToString("0", CultureInfo.InvariantCulture)}s, sessions={_sessions.Count}, UIA worker ready, OCR language={(string.IsNullOrEmpty(_ocr.EngineLanguage) ? "lazy" : _ocr.EngineLanguage)}.");
        sb.AppendLine($"Policy: default={cfg.DefaultEffect}, apps={cfg.Apps.Count}, allow={cfg.Apps.Values.Count(a => a.Effect == "allow")}, ask={cfg.Apps.Values.Count(a => a.Effect == "ask")}, deny={cfg.Apps.Values.Count(a => a.Effect == "deny")}; secrets redacted={cfg.Protect.RedactSecretsInOutput}.");
        var metrics = _metrics.OrderBy(k => k.Key).ToDictionary(k => k.Key, v => v.Value.Snapshot());
        return new()
        {
            ["ok"] = true, ["action"] = action, ["halted"] = _halted, ["haltReason"] = _halted ? _haltReason : null,
            ["armed"] = !_halted, ["overlay"] = Overlay.Running, ["overlayExcludedFromCapture"] = Overlay.ExcludedFromCapture,
            ["hotkey"] = hotkey, ["hooks"] = Input.HooksInstalled, ["policy"] = _policy.Summary(),
            ["metrics"] = metrics, ["text"] = sb.ToString().TrimEnd(),
        };
    }

    // ---------- Window resolution / helpers ----------
    private Rectangle? OverlayBounds(WindowInfo w)
    {
        if (w.Minimized) return null;
        var r = ScreenRect.FromArray(w.Bounds);
        if (r.Width <= 10 || r.Height <= 10) return null;
        if (r.X < -20000 || r.Y < -20000) return null;
        return r;
    }

    private static bool IsOverlayOrSelf(IntPtr h)
    {
        if (h == IntPtr.Zero) return true;
        Native.GetWindowThreadProcessId(h, out uint pid);
        if (pid == (uint)Environment.ProcessId) return true;
        var cls = Native.ClassName(h);
        return cls.Contains("CuaOverlay", StringComparison.OrdinalIgnoreCase);
    }

    private (IntPtr Hwnd, WindowInfo Info) ResolveTarget(string? target, long? windowId, List<string>? approved, bool autoFollow = false, int followPid = 0, long preferredHwnd = 0, bool requireWindow = true)
    {
        IntPtr chosen = IntPtr.Zero;
        bool UsableWindow(IntPtr h)
        {
            if (h == IntPtr.Zero || !Native.IsWindow(h) || !Native.IsWindowVisible(h)) return false;
            if (!Native.GetWindowRect(h, out Native.RECT rr)) return false;
            return rr.Width >= 20 && rr.Height >= 20;
        }
        if (autoFollow && followPid != 0)
        {
            var fg = Native.GetForegroundWindow();
            if (UsableWindow(fg) && !IsOverlayOrSelf(fg))
            {
                Native.GetWindowThreadProcessId(fg, out uint fpid);
                if ((int)fpid == followPid) chosen = fg;
            }
            if (chosen == IntPtr.Zero && preferredHwnd != 0)
            {
                var pref = new IntPtr(preferredHwnd);
                if (UsableWindow(pref))
                {
                    GetWindowThreadProcessIdPref(ref pref, out int ppid);
                    if (ppid == followPid) chosen = pref;
                }
            }
            if (chosen == IntPtr.Zero)
            {
                foreach (var w in Native.EnumTopWindows(includeHidden: false))
                {
                    if (w.Pid == followPid && UsableWindow(w.Hwnd)) { chosen = w.Hwnd; break; }
                }
            }
            if (chosen == IntPtr.Zero)
                throw new CuaException("WINDOW_CLOSED", "The target window closed.");
            var info = Native.DescribeWindow(chosen, _policy, approved) ?? throw new CuaException("WINDOW_CLOSED", "The target window closed.");
            return (chosen, info);
        }
        if (windowId.HasValue)
        {
            var h = new IntPtr(windowId.Value);
            if (!Native.IsWindow(h) || IsOverlayOrSelf(h)) throw new CuaException("WINDOW_NOT_FOUND", $"No window with hwnd={windowId.Value}.");
            chosen = h;
        }
        else if (string.IsNullOrWhiteSpace(target) || target.Trim().Equals("active", StringComparison.OrdinalIgnoreCase) || target.Trim().Equals("foreground", StringComparison.OrdinalIgnoreCase))
        {
            chosen = Native.GetForegroundWindow();
            if (chosen == IntPtr.Zero || IsOverlayOrSelf(chosen))
                throw new CuaException("NO_FOREGROUND_WINDOW", "No foreground application window is available. Specify target (application exe or window title).");
        }
        else
        {
            var t = target.Trim();
            var norm = PolicyService.NormalizeApp(t);
            var normNoExe = norm.EndsWith(".exe") ? norm[..^4] : norm;
            var fg = Native.GetForegroundWindow();
            WindowInfo? fgInfo = null;
            if (fg != IntPtr.Zero && !IsOverlayOrSelf(fg)) fgInfo = Native.DescribeWindow(fg, _policy, approved);
            if (fgInfo != null)
            {
                var fexe = PolicyService.NormalizeApp(fgInfo.App);
                var fexeNo = fexe.EndsWith(".exe") ? fexe[..^4] : fexe;
                if (fexe == norm || fexeNo == normNoExe || (!string.IsNullOrEmpty(fgInfo.Title) && fgInfo.Title.Contains(t, StringComparison.OrdinalIgnoreCase)))
                {
                    // Foreground window (including same-process popup menus/dialogs without titles) wins.
                    return (fg, fgInfo);
                }
            }
            var candidates = Native.EnumTopWindows(includeHidden: false);
            var exactExe = candidates.Where(w =>
            {
                var e = PolicyService.NormalizeApp(w.Exe);
                var eNo = e.EndsWith(".exe") ? e[..^4] : e;
                return e == norm || eNo == normNoExe;
            }).ToList();
            List<(IntPtr Hwnd, string Title, string Exe, int Pid, string ClassName, Rectangle Rect)> matches;
            if (exactExe.Count > 0) matches = exactExe;
            else matches = candidates.Where(w => w.Title.Contains(t, StringComparison.OrdinalIgnoreCase)).ToList();
            if (matches.Count == 0)
                throw new CuaException("WINDOW_NOT_FOUND", $"No open window matches target '{t}'. Use desktop_windows or desktop_launch first.", new() { ["target"] = t });
            // EnumWindows returns z-order; prefer titled, unowned top-level windows, then largest.
            var best = matches.OrderByDescending(w => w.Hwnd == Native.GetForegroundWindow() ? 1000 : 0)
                .ThenByDescending(w => w.Title.Length > 0 && Native.GetWindow(w.Hwnd, Native.GW_OWNER) == IntPtr.Zero ? 100 : 0)
                .ThenByDescending(w => (long)w.Rect.Width * w.Rect.Height)
                .First();
            chosen = best.Hwnd;
        }
        if (chosen == IntPtr.Zero || !Native.IsWindow(chosen)) throw new CuaException("WINDOW_NOT_FOUND", "Target window is no longer valid.");
        var info2 = Native.DescribeWindow(chosen, _policy, approved) ?? throw new CuaException("WINDOW_NOT_FOUND", "Target window is no longer valid.");
        return (chosen, info2);
    }

    private static void GetWindowThreadProcessIdPref(ref IntPtr h, out int pid)
    {
        Native.GetWindowThreadProcessId(h, out uint p);
        pid = (int)p;
    }

    private void RequirePolicy(WindowInfo win, string capability, List<string>? approved)
    {
        var (effect, rule) = _policy.Evaluate(win.App, capability, approved);
        if (effect == "deny")
            throw new CuaException("APP_DENIED", $"Application '{win.App}' is blocked for {capability} by policy{(rule?.Reason is { Length: > 0 } r ? ": " + r : ".")}", new() { ["app"] = win.App, ["effect"] = "deny", ["capability"] = capability, ["reason"] = rule?.Reason });
        if (effect == "ask")
            throw new CuaException("APPROVAL_REQUIRED", $"Application '{win.App}' requires approval before {capability}.", new() { ["app"] = win.App, ["effect"] = "ask", ["capability"] = capability, ["reason"] = rule?.Reason });
    }

    private SessionState GetSession(string id)
    {
        if (_sessions.Count > 32)
        {
            foreach (var old in _sessions.Values.OrderBy(s => s.LastSeen).Take(_sessions.Count - 24)) _sessions.TryRemove(old.Id, out _);
        }
        var ss = _sessions.GetOrAdd(id, k => new SessionState { Id = k });
        ss.LastSeen = DateTime.UtcNow;
        return ss;
    }

    private WindowState GetWindowState(SessionState ss, IntPtr hwnd)
    {
        var key = hwnd.ToInt64();
        if (!ss.Windows.TryGetValue(key, out var ws))
        {
            ws = new WindowState { Hwnd = key };
            ss.Windows[key] = ws;
        }
        ws.LastSeen = DateTime.UtcNow;
        return ws;
    }

    // ---------- Windows list ----------
    private Dictionary<string, object?> ListWindows()
    {
        ReloadPolicy();
        var raw = Native.EnumTopWindows(includeHidden: false);
        var fg = Native.GetForegroundWindow();
        var list = new List<Dictionary<string, object?>>();
        var lines = new List<string>();
        int allowedCount = 0;
        foreach (var w in raw)
        {
            var (effect, rule) = _policy.Evaluate(w.Exe, "observe");
            bool visibleInfo = effect == "allow";
            var title = visibleInfo ? w.Title : $"(title hidden — {effect} policy)";
            if (title.Length > 120) title = title[..120] + "…";
            bool fgWin = w.Hwnd == fg;
            var item = new Dictionary<string, object?>
            {
                ["id"] = w.Hwnd.ToInt64(), ["app"] = w.Exe, ["title"] = title, ["pid"] = w.Pid,
                ["bounds"] = visibleInfo ? new[] { w.Rect.X, w.Rect.Y, w.Rect.Width, w.Rect.Height } : null,
                ["foreground"] = fgWin, ["minimized"] = Native.IsIconic(w.Hwnd), ["maximized"] = Native.IsZoomed(w.Hwnd),
                ["effect"] = effect, ["reason"] = rule?.Reason,
            };
            list.Add(item);
            if (effect == "allow") allowedCount++;
            lines.Add($"- hwnd={w.Hwnd.ToInt64()} app={w.Exe} title=\"{title.Replace("\"", "'")}\" pid={w.Pid}{(fgWin ? " [FOREGROUND]" : "")}{(Native.IsIconic(w.Hwnd) ? " [minimized]" : "")} policy={effect}{(visibleInfo ? "" : " (details hidden)")}");
        }
        var monitors = Native.GetMonitors();
        var sb = new StringBuilder();
        sb.AppendLine($"windows ({list.Count}; {allowedCount} allowed, rest ask/deny):");
        foreach (var l in lines) sb.AppendLine(l);
        sb.AppendLine("monitors:");
        for (int i = 0; i < monitors.Count; i++)
        {
            var m = monitors[i];
            sb.AppendLine($"- [{i}] {m["device"]} bounds={JsonSerializer.Serialize(m["bounds"])} workArea={JsonSerializer.Serialize(m["workArea"])} primary={m["primary"]}");
        }
        sb.AppendLine($"cursor: ({Input.CursorPos().X},{Input.CursorPos().Y})  scale: 100% virtual desktop {Native.VirtualScreen.X},{Native.VirtualScreen.Y} {Native.VirtualScreen.Width}x{Native.VirtualScreen.Height}");
        sb.AppendLine("Titles/bounds of ask and deny apps are hidden until approved. Use target=app exe (e.g. 'notepad.exe') with desktop_observe.");
        return new() { ["ok"] = true, ["text"] = sb.ToString().TrimEnd(), ["windows"] = list, ["monitors"] = monitors, ["foreground"] = fg.ToInt64() };
    }

    // ---------- Observe ----------
    private sealed class TreeDelta
    {
        public List<UiElementInfo> NewElements { get; set; } = new();
        public List<UiElementInfo> Added { get; set; } = new();
        public List<UiElementInfo> Changed { get; set; } = new();
        public List<UiElementInfo> Removed { get; set; } = new();
        public long? OldFocusId { get; set; }
        public long? NewFocusId { get; set; }
        public bool FocusChanged { get; set; }
        public bool Truncated { get; set; }
        public int TotalSeen { get; set; }
    }

    private TreeDelta ProcessTree(SessionState ss, WindowState ws, UiaSnapshot snap, long hwnd)
    {
        var old = ws.Elements;
        var newById = new Dictionary<long, UiElementInfo>();
        var keyToId = new Dictionary<string, long>();
        var ordered = new List<UiElementInfo>();
        var added = new List<UiElementInfo>();
        var changed = new List<UiElementInfo>();
        foreach (var el in snap.Elements)
        {
            string baseKey = el.RuntimeKey;
            string key = baseKey;
            string uniqueKey = key;
            if (keyToId.TryGetValue(key, out _))
            {
                keyToId[key]++;
                uniqueKey = key + "#" + keyToId[key];
            }
            else keyToId[key] = 1;
            long id;
            if (!ws.KeyToId.TryGetValue(uniqueKey, out id))
                id = ss.NextElementId++;
            el.Id = id;
            el.RuntimeKey = uniqueKey;
            newById[id] = el;
            ordered.Add(el);
            if (old.TryGetValue(id, out var prev))
            {
                if (prev.Signature != el.Signature) changed.Add(el);
            }
            else added.Add(el);
        }
        var removed = old.Where(kv => !newById.ContainsKey(kv.Key)).Select(kv => kv.Value).ToList();
        // New KeyToId must map runtime keys to IDs for next observation.
        var nextKeyToId = new Dictionary<string, long>();
        foreach (var el in ordered) nextKeyToId[el.RuntimeKey] = el.Id;

        long? oldFocus = old.Values.FirstOrDefault(e => e.Focused)?.Id;
        long? newFocus = ordered.FirstOrDefault(e => e.Focused)?.Id;

        foreach (var kv in old)
            if (!newById.ContainsKey(kv.Key)) ss.ElementsById.Remove(kv.Key);
        foreach (var el in ordered)
            ss.ElementsById[el.Id] = new ElementRef { Hwnd = hwnd, Info = el };

        ws.Elements = newById;
        ws.KeyToId = nextKeyToId;
        return new TreeDelta
        {
            NewElements = ordered, Added = added, Changed = changed, Removed = removed,
            OldFocusId = oldFocus, NewFocusId = newFocus, FocusChanged = oldFocus != newFocus,
            Truncated = snap.Truncated, TotalSeen = snap.TotalSeen,
        };
    }

    private static string Clean(string s, int max)
    {
        if (string.IsNullOrEmpty(s)) return "";
        var t = s.Replace("\r", "").Replace("\n", "\\n").Replace("\t", " ").Replace("\"", "'");
        if (t.Length > max) t = t[..max] + "…";
        return t;
    }

    public static string FormatElement(UiElementInfo el)
    {
        var sb = new StringBuilder();
        sb.Append('#').Append(el.Id).Append(' ').Append(el.Role);
        if (el.Name.Length > 0) sb.Append(" \"").Append(Clean(el.Name, 100)).Append('"');
        if (el.Value.Length > 0) sb.Append(" value=\"").Append(Clean(el.Value, 420)).Append('"');
        sb.Append(" @").Append(el.Rect[0]).Append(',').Append(el.Rect[1]).Append(' ').Append(el.Rect[2]).Append('x').Append(el.Rect[3]);
        if (el.Actions.Count > 0) sb.Append(" [").Append(string.Join(",", el.Actions)).Append(']');
        if (el.States.Count > 0) sb.Append(" {").Append(string.Join(",", el.States)).Append('}');
        return sb.ToString();
    }

    private static int CountMeaningful(UiaSnapshot? tree)
    {
        if (tree == null || tree.Error != null) return 0;
        return tree.Elements.Count(e => e.Role != "window" && (e.Name.Length > 0 || e.Value.Length > 0 || e.Actions.Any(a => a is "invoke" or "set_value" or "toggle" or "select" or "expand")));
    }

    private static Bitmap CropBitmap(Bitmap raw, Rectangle rawRegion, Rectangle cropScreen)
    {
        var rel = new Rectangle(cropScreen.X - rawRegion.X, cropScreen.Y - rawRegion.Y, cropScreen.Width, cropScreen.Height);
        return raw.Clone(rel, System.Drawing.Imaging.PixelFormat.Format32bppArgb);
    }

    private async Task<Dictionary<string, object?>> ObserveCoreAsync(ObserveParams p, string sessionId, List<string>? approved, bool autoFollow = false, int followPid = 0, long preferredHwnd = 0, string? activityLabel = null, bool suppressAuditMetrics = false)
    {
        var callSw = Stopwatch.StartNew();
        var cfg = _policy.Current;
        string mode = (p.Mode ?? "auto").Trim().ToLowerInvariant();
        if (mode is not ("auto" or "ax" or "vision" or "both" or "ocr")) throw new CuaException("BAD_MODE", "mode must be auto, ax, vision, both, or ocr.");
        bool wantAx = mode is "auto" or "ax" or "both";
        bool wantOcrExplicit = mode is "vision" or "both" or "ocr";
        bool wantVision = mode is "vision" or "both" or "ocr" or "auto";
        bool includeImage = p.IncludeScreenshot ?? (mode is "auto" or "vision" or "both" or "ocr");
        bool wantImage = includeImage && (wantVision || mode == "ax");
        if (mode == "ax" && p.IncludeScreenshot != true) wantImage = false;

        var (hwnd, win) = ResolveTarget(p.Target, p.WindowId, approved, autoFollow, followPid, preferredHwnd);
        RequirePolicy(win, "observe", approved);
        if (p.Activate == true)
        {
            RequirePolicy(win, "input", approved);
            EnsureUserNotActive();
            Overlay.ShowActivity(win.App, "observe+activate", OverlayBounds(win), true);
            if (!Native.ActivateWindow(hwnd)) throw new CuaException("FOREGROUND_FAILED", $"Could not activate {win.App}.");
            Thread.Sleep(80);
            var refreshed = Native.DescribeWindow(hwnd, _policy, approved);
            if (refreshed != null) win = refreshed;
        }
        Overlay.ShowActivity(win.App, activityLabel ?? "observe", OverlayBounds(win), false);

        int maxElements = Math.Clamp(p.MaxElements ?? cfg.MaxElements, 5, 600);
        int textLimit = Math.Clamp(p.TextLimit ?? 420, 0, 2000);
        Rectangle? requestedRegion = null;
        if (p.Region != null)
        {
            if (p.Region.Length != 4) throw new CuaException("BAD_REGION", "region must be [x, y, width, height].");
            requestedRegion = new Rectangle(p.Region[0], p.Region[1], p.Region[2], p.Region[3]);
            if (requestedRegion.Value.Width < 1 || requestedRegion.Value.Height < 1) throw new CuaException("BAD_REGION", "region width/height must be positive.");
        }
        var virt = Native.VirtualScreen;
        var preview = Rectangle.Intersect(Native.FrameBounds(hwnd), virt);
        if (preview.Width < 2 || preview.Height < 2) { preview = Native.IsIconic(hwnd) ? Rectangle.Empty : preview; }
        Rectangle? scopeHint = requestedRegion.HasValue ? (preview.IsEmpty ? requestedRegion : Rectangle.Intersect(preview, requestedRegion.Value)) : (preview.IsEmpty ? (Rectangle?)null : preview);
        if (requestedRegion.HasValue && scopeHint.HasValue && (scopeHint.Value.Width < 1 || scopeHint.Value.Height < 1))
            throw new CuaException("BAD_REGION", "Requested region does not intersect the target window.");

        var ss = GetSession(sessionId);
        var ws = GetWindowState(ss, hwnd);
        bool firstObservation = ws.ObservationCount == 0;
        bool firstTreeObservation = !ws.HasObservedTree;
        bool isMinimized = Native.IsIconic(hwnd);
        bool needCapture = wantVision || wantImage;
        string? captureError = null;
        CaptureResult? cap = null;
        Task<CaptureResult?>? capTask = null;
        if (needCapture)
        {
            if (isMinimized) captureError = "window minimized — no screenshot (restore to capture)";
            else
            {
                capTask = Task.Run(() =>
                {
                    try { return Vision.CaptureWindow(hwnd); }
                    catch (CuaException ex) { captureError = ex.Message; return null; }
                    catch (Exception ex) { captureError = "capture failed: " + ex.Message; return null; }
                });
            }
        }

        UiaSnapshot? tree = null;
        if (wantAx)
        {
            var regionHint = scopeHint;
            tree = await Task.Run(() => _uia.GetTree(hwnd, maxElements, textLimit, regionHint, cfg.Protect.RedactSecretsInOutput, cfg.Protect.RedactEmails)).ConfigureAwait(false);
        }
        if (capTask != null)
        {
            try { cap = await capTask.ConfigureAwait(false); }
            catch (Exception ex) { captureError = ex.Message; }
        }
        Rectangle rawRegion = cap?.Region ?? Rectangle.Empty;
        Rectangle scope = rawRegion;
        if (requestedRegion.HasValue)
        {
            if (!rawRegion.IsEmpty) scope = Rectangle.Intersect(rawRegion, requestedRegion.Value);
            else if (scopeHint.HasValue) scope = scopeHint.Value;
            if (scope.Width < 1 || scope.Height < 1) { cap?.Dispose(); throw new CuaException("BAD_REGION", "Requested region does not intersect the visible window."); }
        }
        if (cap != null && scope != rawRegion)
        {
            // UIA snapshot already filtered to requested scope via scopeHint; ensure any popup/out-of-frame elements are also filtered.
            if (tree != null && tree.Error == null)
            {
                var exp = Rectangle.Inflate(scope, 8, 8);
                tree.Elements = tree.Elements.Where(e => e.Role == "window" || ScreenRect.FromArray(e.Rect).IntersectsWith(exp)).ToList();
            }
        }

        // OCR (explicit or sparse-AX fallback in auto mode)
        bool sparseFallback = mode == "auto" && (tree == null || tree.Error != null || CountMeaningful(tree) < 3);
        bool runOcr = (wantOcrExplicit || sparseFallback) && cap != null;
        var ocrLines = new List<OcrLine>();
        string ocrLanguage = "";
        long ocrMs = 0;
        string? ocrNote = null;
        if (runOcr && cap != null)
        {
            using var ocrBmp = CropBitmap(cap.Bitmap, rawRegion, scope);
            var (lines, lang, ms) = await _ocr.RecognizeAsync(ocrBmp, scope, 0, 0).ConfigureAwait(false);
            ocrLanguage = lang; ocrMs = ms;
            var scan = Rectangle.Inflate(scope, 2, 2);
            foreach (var line in lines)
            {
                if (!ScreenRect.FromArray(line.Rect).IntersectsWith(scan)) continue;
                if (cfg.Protect.RedactSecretsInOutput)
                {
                    var red = Sensitive.Redact(line.Text, cfg.Protect.RedactEmails);
                    if (red != line.Text) { line.Redacted = true; line.Text = red; }
                }
                ocrLines.Add(line);
            }
            if (!_ocr.Available) ocrNote = "OCR unavailable";
            else if (ocrLanguage.Length == 0) ocrNote = "OCR engine unavailable";
        }

        // Tree delta processing
        TreeDelta? td = null;
        if (tree != null && tree.Error == null)
        {
            td = ProcessTree(ss, ws, tree, hwnd.ToInt64());
        }

        // OCR text output / delta
        bool anyOcrChange = false;
        string ocrBlock = "";
        var currentOcrLines = ocrLines.Select(l => (l.Redacted ? "[redacted] " : "") + l.Text).ToList();
        if (runOcr)
        {
            bool hadOcr = ws.HasObservedOcr;
            if (hadOcr && p.Full != true)
            {
                var prevSet = new List<string>(ws.LastOcrLines);
                var curSet = new List<string>(currentOcrLines);
                var added = curSet.Where(x => !prevSet.Contains(x)).ToList();
                var removed = prevSet.Where(x => !curSet.Contains(x)).ToList();
                anyOcrChange = added.Count > 0 || removed.Count > 0;
                if (anyOcrChange)
                {
                    var sbO = new StringBuilder();
                    sbO.AppendLine($"ocr changes (+{added.Count} -{removed.Count}, {currentOcrLines.Count} lines, lang={ocrLanguage}, {ocrMs}ms):");
                    foreach (var l in added) sbO.AppendLine("  + \"" + Clean(l, 240) + "\"");
                    foreach (var l in removed) sbO.AppendLine("  - \"" + Clean(l, 240) + "\"");
                    ocrBlock = sbO.ToString().TrimEnd();
                }
                else ocrBlock = $"ocr unchanged ({currentOcrLines.Count} lines)";
            }
            else
            {
                anyOcrChange = true;
                var sbO = new StringBuilder();
                sbO.AppendLine($"ocr ({currentOcrLines.Count} lines, lang={(ocrLanguage.Length > 0 ? ocrLanguage : "?")}, {ocrMs}ms){(sparseFallback && !wantOcrExplicit ? ", AX-fallback" : "")}:");
                int shown = 0; int chars = 0;
                foreach (var line in ocrLines)
                {
                    var lineText = (line.Redacted ? "[redacted] " : "") + Clean(line.Text, 240);
                    if (shown >= 70 || chars > 8000) { sbO.AppendLine($"  … {ocrLines.Count - shown} more lines omitted"); break; }
                    sbO.Append("  \"").Append(lineText).Append("\" @").Append(line.Rect[0]).Append(',').Append(line.Rect[1]).Append(' ').Append(line.Rect[2]).Append('x').Append(line.Rect[3]).AppendLine();
                    shown++; chars += lineText.Length + 20;
                }
                if (ocrLines.Count == 0) sbO.AppendLine("  (no text recognized)");
                ocrBlock = sbO.ToString().TrimEnd();
            }
            ws.LastOcrLines = currentOcrLines;
            ws.HasObservedOcr = true;
        }
        else if (ocrNote != null) ocrBlock = "ocr: " + ocrNote;

        // Tree text
        bool treeChanges = false;
        bool fullTree = p.Full == true || firstTreeObservation;
        string treeBlock = "";
        if (td != null)
        {
            int changedCount = td.Added.Count + td.Changed.Count + td.Removed.Count;
            if (!fullTree && (changedCount > Math.Max(10, td.NewElements.Count * 55 / 100) || changedCount > 70)) fullTree = true;
            treeChanges = fullTree || changedCount > 0 || td.FocusChanged || tree!.Truncated;
            if (fullTree)
            {
                var sbT = new StringBuilder();
                sbT.AppendLine($"elements ({td.NewElements.Count}{(td.Truncated ? $" of {td.TotalSeen} seen, truncated" : "")}):");
                foreach (var el in td.NewElements) sbT.AppendLine(FormatElement(el));
                if (td.NewElements.Count == 0) sbT.AppendLine("  (no accessible controls)");
                treeBlock = sbT.ToString().TrimEnd();
            }
            else
            {
                var sbT = new StringBuilder();
                if (changedCount > 0 || td.FocusChanged)
                {
                    sbT.AppendLine($"changes: +{td.Added.Count} ~{td.Changed.Count} -{td.Removed.Count} ({td.NewElements.Count} total)");
                    foreach (var el in td.Added) sbT.AppendLine("+ " + FormatElement(el));
                    foreach (var el in td.Changed) sbT.AppendLine("~ " + FormatElement(el));
                    foreach (var el in td.Removed) sbT.AppendLine($"- #{el.Id} {el.Role} \"{Clean(el.Name, 80)}\" (removed)");
                    if (td.FocusChanged)
                    {
                        var nf = td.NewFocusId.HasValue && ws.Elements.TryGetValue(td.NewFocusId.Value, out var nfo) ? FormatElement(nfo) : "none";
                        sbT.AppendLine("focus: " + nf);
                    }
                    treeBlock = sbT.ToString().TrimEnd();
                }
                else treeBlock = $"elements unchanged ({td.NewElements.Count})";
            }
            ws.HasObservedTree = true;
        }
        else if (wantAx && tree?.Error != null)
        {
            treeBlock = $"ax error: {tree.Error}" + (runOcr ? " (OCR fallback used)" : "");
            treeChanges = true;
        }

        // Image diff / render
        ImagePayload? payload = null;
        Vision.RenderResult? render = null;
        Vision.DiffResult? diff = null;
        Rectangle diffRegionScreen = Rectangle.Empty;
        bool captureOk = cap != null;
        string imageNote = "";
        long captureMs = 0, diffMs = 0, renderMs = 0;
        if (cap != null)
        {
            var swImg = Stopwatch.StartNew();
            var curBytes = Vision.GetPixels(cap.Bitmap);
            Rectangle cropRect = scope;
            bool allowDiff = !requestedRegion.HasValue && p.Diff != false && !(p.ForceFullImage == true);
            bool cacheMatch = allowDiff && ws.LastPixels != null && ws.LastW == cap.Bitmap.Width && ws.LastH == cap.Bitmap.Height && ws.LastRegion == rawRegion;
            if (allowDiff && ws.LastPixels != null && ws.LastW == cap.Bitmap.Width && ws.LastH == cap.Bitmap.Height && ws.LastRegion != rawRegion)
            {
                // Window moved but has same dimensions: images represent a different area, treat as changed full image.
                cacheMatch = false;
            }
            bool fullImage = true;
            if (allowDiff && cacheMatch)
            {
                var swD = Stopwatch.StartNew();
                diff = Vision.Diff(ws.LastPixels!, ws.LastW, ws.LastH, curBytes, cap.Bitmap.Width, cap.Bitmap.Height);
                diffMs = swD.ElapsedMilliseconds;
                var mainCluster = diff.Clusters.Count > 0 ? diff.Clusters[0] : diff.CellBBox;
                diffRegionScreen = new Rectangle(rawRegion.X + mainCluster.X, rawRegion.Y + mainCluster.Y, mainCluster.Width, mainCluster.Height);
                if (diff.ChangedCells == 0)
                {
                    fullImage = false;
                    if (wantImage) imageNote = "image unchanged";
                }
                else
                {
                    double clusterFraction = (double)mainCluster.Width * mainCluster.Height / Math.Max(1, cap.Bitmap.Width * cap.Bitmap.Height);
                    bool smallChange = diff.Fraction <= 0.45 && clusterFraction <= 0.6;
                    if (smallChange && wantImage)
                    {
                        // Clusters are bitmap-relative; convert to virtual-desktop coordinates before intersecting the capture region.
                        var mainScreen = new Rectangle(rawRegion.X + mainCluster.X, rawRegion.Y + mainCluster.Y, mainCluster.Width, mainCluster.Height);
                        cropRect = Rectangle.Intersect(Rectangle.Inflate(mainScreen, 14, 14), rawRegion);
                        if (cropRect.Width < 1 || cropRect.Height < 1) cropRect = rawRegion;
                        fullImage = false;
                    }
                    else if (wantImage && p.ForceFullImage != true)
                    {
                        // Large diff: show the whole window, but report the diff metrics for verification.
                        fullImage = true;
                    }
                }
            }
            else if (p.Diff != false)
            {
                // First image or no comparable cache: full image. Compute diff if cache exists but wasn't allowed (e.g. forced full).
                if (ws.LastPixels != null && ws.LastW == cap.Bitmap.Width && ws.LastH == cap.Bitmap.Height && ws.LastRegion == rawRegion && p.ForceFullImage == true)
                {
                    diff = Vision.Diff(ws.LastPixels!, ws.LastW, ws.LastH, curBytes, cap.Bitmap.Width, cap.Bitmap.Height);
                    var mainCluster2 = diff.Clusters.Count > 0 ? diff.Clusters[0] : diff.CellBBox;
                    diffRegionScreen = new Rectangle(rawRegion.X + mainCluster2.X, rawRegion.Y + mainCluster2.Y, mainCluster2.Width, mainCluster2.Height);
                }
            }

            bool visualChanged = diff == null || diff.ChangedCells > 0 || firstObservation;
            if (wantImage && (diff == null || diff.ChangedCells > 0 || firstObservation))
            {
                var swR = Stopwatch.StartNew();
                var redactions = new List<Rectangle>();
                bool redactBoxes = cfg.Protect.RedactScreenshotRegions;
                var elementsForImage = td?.NewElements ?? (ws.HasObservedTree ? ws.Elements.Values.ToList() : new List<UiElementInfo>());
                if (redactBoxes)
                {
                    foreach (var el in elementsForImage)
                    {
                        if ((el.Password || el.Redacted) && el.Rect[2] > 2 && el.Rect[3] > 2) redactions.Add(ScreenRect.FromArray(el.Rect));
                    }
                    foreach (var line in ocrLines)
                        if (line.Redacted) redactions.Add(ScreenRect.FromArray(line.Rect));
                }
                bool annotate = p.Annotate ?? true;
                if (mode is "vision" or "ocr") annotate = false;
                try
                {
                    render = Vision.Render(cap.Bitmap, rawRegion, cropRect, annotate, elementsForImage, redactions, Math.Clamp(p.MaxWidth ?? cfg.MaxImageWidth, 320, 3000), cfg.MaxImageHeight, fullImage, diff, diffRegionScreen);
                    payload = render.Payload;
                    renderMs = swR.ElapsedMilliseconds;
                    if (diff != null)
                        imageNote = fullImage
                            ? $"image: full {payload.Width}x{payload.Height}, changed {diff.ChangedCells}/{diff.TotalCells} cells ({diff.Fraction * 100:0.0}%)"
                            : $"image: diff crop {payload.Width}x{payload.Height} at {cropRect.X},{cropRect.Y} {cropRect.Width}x{cropRect.Height}, changed {diff.ChangedCells}/{diff.TotalCells} cells ({diff.Fraction * 100:0.0}%)";
                    else
                        imageNote = $"image: full {payload.Width}x{payload.Height} (source {cropRect.Width}x{cropRect.Height} at {cropRect.X},{cropRect.Y})";
                    if (diff != null && diff.Clusters.Count > 1)
                        imageNote += fullImage ? $"; {diff.Clusters.Count} changed regions" : $"; showing largest of {diff.Clusters.Count} changed regions";
                    if (render.RedactedCount > 0) imageNote += $", {render.RedactedCount} sensitive region(s) redacted";
                }
                catch (Exception ex)
                {
                    imageNote = "image render failed: " + ex.Message;
                    payload = null;
                }
            }
            captureMs = Math.Max(0, swImg.ElapsedMilliseconds - diffMs - renderMs);
            ws.LastPixels = curBytes; ws.LastW = cap.Bitmap.Width; ws.LastH = cap.Bitmap.Height; ws.LastRegion = rawRegion;
        }
        else if (wantImage)
        {
            imageNote = "image: " + (captureError ?? "not captured");
        }

        ws.ObservationCount++;
        var newState = ws.ObservationCount;
        var focusEl = ws.Elements.Values.FirstOrDefault(e => e.Focused);
        bool anyChange = firstObservation || treeChanges || anyOcrChange || payload != null || (diff != null && diff.ChangedCells > 0);
        var sb = new StringBuilder();
        bool compactNoChange = !anyChange && td != null;
        string title = Clean(win.Title, 100);
        if (compactNoChange)
        {
            sb.Append("state ").Append(newState).Append(" | no changes");
            sb.Append(" | ").Append(win.App).Append(" \"").Append(title).Append("\" hwnd=").Append(hwnd.ToInt64());
            sb.Append(" | elements=").Append(ws.Elements.Count);
            if (focusEl != null) sb.Append(" | focus=#").Append(focusEl.Id).Append(' ').Append(focusEl.Role).Append(" \"").Append(Clean(focusEl.Name, 60)).Append('"');
            sb.Append(" | screenshot unchanged");
            if (sparseFallback && !wantOcrExplicit && ocrLines.Count >= 0) sb.Append(" | ocr unchanged");
        }
        else
        {
            sb.Append("state ").Append(newState).Append(" | ").Append(win.App).Append(" \"").Append(title).Append("\" hwnd=").Append(hwnd.ToInt64());
            if (!capRegionIsEmpty(rawRegion)) sb.Append(" region=").Append(rawRegion.X).Append(',').Append(rawRegion.Y).Append(' ').Append(rawRegion.Width).Append('x').Append(rawRegion.Height);
            sb.AppendLine();
            if (requestedRegion.HasValue) sb.AppendLine($"scope: requested region {scope.X},{scope.Y} {scope.Width}x{scope.Height}");
            if (cap != null) sb.AppendLine($"capture: {cap.Method}; cursor=({Input.CursorPos().X},{Input.CursorPos().Y}); foregroundHwnd={Native.GetForegroundWindow()}");
            if (focusEl != null) sb.AppendLine("focus: " + FormatElement(focusEl));
            if (treeBlock.Length > 0) sb.AppendLine(treeBlock);
            if (ocrBlock.Length > 0) sb.AppendLine(ocrBlock);
            if (imageNote.Length > 0) sb.AppendLine(imageNote);
            if (cap == null && captureError != null) sb.AppendLine("capture note: " + captureError);
            if (!firstTreeObservation && firstObservation) sb.AppendLine();
        }
        var text = sb.ToString().TrimEnd();
        if (text.Length > 30000) text = text[..30000] + "\n… observation text truncated";
        callSw.Stop();
        var result = new Dictionary<string, object?>
        {
            ["ok"] = true, ["action"] = activityLabel ?? "observe", ["text"] = text,
            ["app"] = win.App, ["window"] = win, ["state"] = newState,
            ["first"] = firstObservation, ["changed"] = anyChange,
            ["meta"] = new Dictionary<string, object?>
            {
                ["totalMs"] = callSw.ElapsedMilliseconds, ["captureMs"] = captureMs, ["uiaMs"] = tree?.TraversalMs ?? 0, ["ocrMs"] = ocrMs,
                ["diffMs"] = diffMs, ["renderMs"] = renderMs, ["uiaError"] = tree?.Error, ["uiaControls"] = td?.TotalSeen,
                ["elements"] = ws.Elements.Count, ["imageBytes"] = payload?.RawBytes, ["imageWidth"] = payload?.Width, ["imageHeight"] = payload?.Height,
                ["imageFull"] = payload?.FullImage, ["changedCells"] = diff?.ChangedCells, ["totalCells"] = diff?.TotalCells,
                ["changeFraction"] = diff == null ? (double?)null : Math.Round(diff.Fraction, 4), ["ocrFallback"] = sparseFallback && runOcr && !wantOcrExplicit,
            },
        };
        if (payload != null) result["image"] = payload;
        cap?.Dispose();
        return result;
    }

    private static bool capRegionIsEmpty(Rectangle r) => r.Width <= 0 || r.Height <= 0;
}
