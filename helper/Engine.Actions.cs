using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Text;
using Microsoft.Win32;

namespace OpenCode.Cua;

public sealed partial class Engine
{
    // ---------- Act ----------
    private void EnsureTextAllowed(string? text, UiElementInfo? el)
    {
        var cfg = _policy.Current;
        if (el != null && el.Password && cfg.Protect.BlockPasswordFields)
            throw new CuaException("PASSWORD_FIELD_BLOCKED", "Typing into password fields is blocked by policy (protect.blockPasswordFields). This protects credentials from being placed into model context or logs.");
        if (!string.IsNullOrEmpty(text) && cfg.Protect.BlockSecretTyping && Sensitive.LooksLikeSecret(text, cfg.Protect.RedactEmails))
            throw new CuaException("SECRET_BLOCKED", "The text looks like a credential, API key, private key, or payment card number. Typing secrets is blocked by policy (protect.blockSecretTyping).");
    }

    private string EnterTextIntoFocused(string? text, string fallbackVia)
    {
        if (string.IsNullOrEmpty(text)) return fallbackVia;
        if (text.Length > 80 && _policy.Current.Protect.UseClipboardForLongText && Input.TryPasteText(text, out _)) return "clipboard-paste";
        Input.TypeText(text);
        return fallbackVia;
    }

    private void ActivateAndVerify(IntPtr hwnd, WindowInfo win)
    {
        if (Native.GetForegroundWindow() == hwnd) { Thread.Sleep(15); return; }
        if (!Native.ActivateWindow(hwnd, 500))
            throw new CuaException("FOREGROUND_FAILED", $"Could not bring {win.App} to the foreground.");
        var fg = Native.GetForegroundWindow();
        if (fg == IntPtr.Zero) throw new CuaException("FOREGROUND_FAILED", "No foreground window after activation.");
        Native.GetWindowThreadProcessId(fg, out uint fpid);
        if ((int)fpid != win.Pid)
            throw new CuaException("FOREGROUND_FAILED", $"Foreground window is {Native.ProcessExe((int)fpid)}, not {win.App}; refusing to send input to the wrong application.");
        Thread.Sleep(40);
    }

    private static (int X, int Y) ElementCenter(UiElementInfo el)
    {
        if (el.Rect[2] < 2 || el.Rect[3] < 2) throw new CuaException("ELEMENT_OFFSCREEN", $"Element #{el.Id} ({el.Role} \"{Clean(el.Name, 60)}\") has no on-screen bounds. Scroll it into view or refresh with desktop_observe.");
        return (el.Rect[0] + el.Rect[2] / 2, el.Rect[1] + el.Rect[3] / 2);
    }

    private static void ValidatePointInWindow(WindowInfo win, int x, int y)
    {
        var bounds = ScreenRect.FromArray(win.Bounds);
        if (bounds.Width <= 0 || bounds.Height <= 0) bounds = ScreenRect.FromArray(win.Rect);
        if (!Rectangle.Inflate(bounds, 28, 28).Contains(x, y))
            throw new CuaException("COORD_OUTSIDE_WINDOW", $"Point ({x},{y}) is outside target window {win.App} bounds {bounds.X},{bounds.Y} {bounds.Width}x{bounds.Height}. Refresh observation or use semantic element targeting.", new() { ["app"] = win.App, ["bounds"] = ScreenRect.ToArray(bounds) });
    }

    // InvokePattern.Invoke marshals synchronously into the provider UI thread. Buttons that open modal dialogs
    // (ShowDialog) keep that UIA call blocked until the dialog closes, so a short timeout means "dispatched" rather
    // than failure; the worker is replaced automatically and the following observation sees the new dialog.
    private (bool Dispatched, string Via) TryInvokePattern(UiElementInfo el)
    {
        if (!el.Actions.Contains("invoke")) return (false, "");
        try { _uia.Invoke(el); return (true, "InvokePattern"); }
        catch (CuaException ex) when (ex.Code == "UIA_TIMEOUT") { return (true, "InvokePattern(async)"); }
        catch (CuaException ex) when (ex.Code is "UIA_ERROR" or "ELEMENT_GONE") { return (false, ""); }
    }

    private string SemanticClick(UiElementInfo el, IntPtr hwnd, WindowInfo win, string action)
    {
        // Explicit pattern-only actions first.
        if (action == "invoke")
        {
            var invoked = TryInvokePattern(el);
            if (invoked.Dispatched) return invoked.Via;
        }
        if (action == "toggle" && el.Actions.Contains("toggle")) { _uia.Toggle(el); return "TogglePattern"; }
        if (action == "select" && el.Actions.Contains("select")) { _uia.Select(el); return "SelectionItemPattern"; }
        if (action == "expand" && el.Actions.Contains("expand")) { _uia.Expand(el); return "ExpandCollapsePattern"; }
        if (action == "collapse" && el.Actions.Contains("expand")) { _uia.Collapse(el); return "ExpandCollapsePattern"; }
        if (action is "click" or "invoke")
        {
            var invoked = TryInvokePattern(el);
            if (invoked.Dispatched) return invoked.Via;
            if (el.Actions.Contains("toggle")) { _uia.Toggle(el); return "TogglePattern"; }
            if (el.Actions.Contains("select")) { _uia.Select(el); return "SelectionItemPattern"; }
            if (el.Actions.Contains("expand") && el.States.Contains("collapsed")) { _uia.Expand(el); return "ExpandCollapsePattern"; }
        }
        // Mouse fallback (also used for double/right/middle click and already-expanded controls).
        ActivateAndVerify(hwnd, win);
        var (x, y) = ElementCenter(el);
        if (action == "right_click") { Input.ClickAt(x, y, "right"); return "SendInput:right_click"; }
        if (action == "middle_click") { Input.ClickAt(x, y, "middle"); return "SendInput:middle_click"; }
        if (action == "double_click") { Input.ClickAt(x, y, "left", 2); return "SendInput:double_click"; }
        Input.ClickAt(x, y, "left");
        return "SendInput:mouse";
    }

    private async Task<Dictionary<string, object?>> ActAsync(ActParams p, string sessionId, List<string>? approved)
    {
        var sw = Stopwatch.StartNew();
        string action = (p.Action ?? "").Trim().ToLowerInvariant();
        if (action.Length == 0) throw new CuaException("BAD_ACTION", "action is required.");
        var ss = GetSession(sessionId);
        UiElementInfo? el = null;
        IntPtr hwnd;
        WindowInfo win;
        if (p.Element.HasValue)
        {
            if (!ss.ElementsById.TryGetValue(p.Element.Value, out var eref))
                throw new CuaException("ELEMENT_NOT_FOUND", $"Element #{p.Element.Value} is not in the current observation for this session. Call desktop_observe and use a fresh #id.");
            hwnd = new IntPtr(eref.Hwnd);
            if (!Native.IsWindow(hwnd)) throw new CuaException("WINDOW_CLOSED", "The window owning this element has closed.");
            win = Native.DescribeWindow(hwnd, _policy, approved) ?? throw new CuaException("WINDOW_CLOSED", "The window owning this element has closed.");
            el = eref.Info;
        }
        else
        {
            (hwnd, win) = ResolveTarget(p.Target, p.WindowId, approved);
        }
        RequirePolicy(win, "input", approved);
        EnsureUserNotActive();
        var cfg = _policy.Current;
        Overlay.ShowActivity(win.App, "act:" + action, OverlayBounds(win), true);
        string via = "";
        string summary = "";
        var swAct = Stopwatch.StartNew();
        var observedWin = win;
        long observedHwnd = hwnd.ToInt64();

        switch (action)
        {
            case "click":
            case "double_click":
            case "right_click":
            case "middle_click":
            case "invoke":
            case "toggle":
            case "select":
            case "expand":
            case "collapse":
            {
                if (el != null)
                {
                    if (action == "toggle" && !el.Actions.Contains("toggle")) { ActivateAndVerify(hwnd, win); var c = ElementCenter(el); Input.ClickAt(c.X, c.Y); via = "SendInput:mouse(fallback)"; }
                    else if (action == "select" && !el.Actions.Contains("select")) { ActivateAndVerify(hwnd, win); var c = ElementCenter(el); Input.ClickAt(c.X, c.Y); via = "SendInput:mouse(fallback)"; }
                    else if (action == "expand" && !el.Actions.Contains("expand")) { ActivateAndVerify(hwnd, win); var c = ElementCenter(el); Input.ClickAt(c.X, c.Y); via = "SendInput:mouse(fallback)"; }
                    else if (action == "collapse" && !el.Actions.Contains("expand")) { ActivateAndVerify(hwnd, win); var c = ElementCenter(el); Input.ClickAt(c.X, c.Y); via = "SendInput:mouse(fallback)"; }
                    else via = SemanticClick(el, hwnd, win, action);
                    summary = $"element=#{el.Id} ({el.Role} \"{Clean(el.Name, 60)}\")";
                }
                else
                {
                    if (!p.X.HasValue || !p.Y.HasValue) throw new CuaException("BAD_PARAMS", $"{action} requires either element or x,y coordinates.");
                    ValidatePointInWindow(win, p.X.Value, p.Y.Value);
                    ActivateAndVerify(hwnd, win);
                    if (action == "right_click") { Input.ClickAt(p.X.Value, p.Y.Value, "right"); via = "SendInput:right_click"; }
                    else if (action == "middle_click") { Input.ClickAt(p.X.Value, p.Y.Value, "middle"); via = "SendInput:middle_click"; }
                    else if (action == "double_click") { Input.ClickAt(p.X.Value, p.Y.Value, "left", 2); via = "SendInput:double_click"; }
                    else if (action == "click") { Input.ClickAt(p.X.Value, p.Y.Value, "left"); via = "SendInput:mouse"; }
                    else { Input.ClickAt(p.X.Value, p.Y.Value, "left"); via = "SendInput:mouse(fallback)"; }
                    summary = $"at=({p.X.Value},{p.Y.Value})";
                }
                break;
            }
            case "hover":
            case "move":
            {
                int x, y;
                if (el != null) (x, y) = ElementCenter(el);
                else if (p.X.HasValue && p.Y.HasValue) { x = p.X.Value; y = p.Y.Value; }
                else throw new CuaException("BAD_PARAMS", "hover requires element or x,y.");
                ValidatePointInWindow(win, x, y);
                ActivateAndVerify(hwnd, win);
                Input.MoveTo(x, y);
                via = "SendInput:hover"; summary = $"at=({x},{y})";
                break;
            }
            case "focus":
            {
                if (el == null) throw new CuaException("BAD_PARAMS", "focus requires element.");
                ActivateAndVerify(hwnd, win);
                _uia.Focus(el);
                via = "UIA.SetFocus"; summary = $"element=#{el.Id} ({el.Role} \"{Clean(el.Name, 60)}\")";
                break;
            }
            case "scroll_into_view":
            {
                if (el == null) throw new CuaException("BAD_PARAMS", "scroll_into_view requires element.");
                if (!el.Actions.Contains("scroll_into_view")) throw new CuaException("PATTERN_UNAVAILABLE", $"Element #{el.Id} does not support ScrollItemPattern.");
                _uia.ScrollIntoView(el);
                via = "ScrollItemPattern"; summary = $"element=#{el.Id}";
                break;
            }
            case "set_value":
            {
                if (el == null) throw new CuaException("BAD_PARAMS", "set_value requires element.");
                if (p.Text == null) throw new CuaException("BAD_PARAMS", "set_value requires text.");
                EnsureTextAllowed(p.Text, el);
                Overlay.ShowActivity(win.App, "act:set_value", OverlayBounds(win), true);
                if (el.Actions.Contains("set_value") && !el.ReadOnly)
                {
                    _uia.SetValue(el, p.Text);
                    via = "ValuePattern";
                }
                else
                {
                    ActivateAndVerify(hwnd, win);
                    if (el.Actions.Contains("focus")) _uia.Focus(el); else { var c = ElementCenter(el); Input.ClickAt(c.X, c.Y); }
                    Thread.Sleep(30);
                    Input.PressHotkey("ctrl+a");
                    Thread.Sleep(20);
                    via = EnterTextIntoFocused(p.Text, "SendInput:keyboard-fallback");
                }
                summary = $"element=#{el.Id} chars={p.Text.Length}";
                break;
            }
            case "type":
            {
                if (p.Text == null) throw new CuaException("BAD_PARAMS", "type requires text.");
                EnsureTextAllowed(p.Text, el);
                ActivateAndVerify(hwnd, win);
                if (el != null)
                {
                    if (p.Element.HasValue && el.Rect[2] > 2 && el.Rect[3] > 2)
                    {
                        try { if (el.Actions.Contains("focus")) _uia.Focus(el); else { var c = ElementCenter(el); Input.ClickAt(c.X, c.Y); } }
                        catch (CuaException ex) when (ex.Code == "UIA_ERROR") { var c = ElementCenter(el); Input.ClickAt(c.X, c.Y); }
                    }
                    Thread.Sleep(25);
                }
                bool clear = p.Clear == true;
                if (clear)
                {
                    Input.PressHotkey("ctrl+a");
                    Thread.Sleep(20);
                    if (p.Text.Length == 0) Input.PressHotkey("delete");
                }
                via = EnterTextIntoFocused(p.Text, "SendInput:unicode");
                if (clear && p.Text.Length == 0) via = "SendInput:delete";
                summary = (el != null ? $"element=#{el.Id} " : "") + $"chars={p.Text.Length}" + (clear ? " cleared-first" : "");
                break;
            }
            case "key":
            case "hotkey":
            {
                if (string.IsNullOrWhiteSpace(p.Key)) throw new CuaException("BAD_PARAMS", "key requires a key expression, e.g. 'ctrl+s', 'enter', or 'tab tab enter'.");
                ActivateAndVerify(hwnd, win);
                Input.PressKeyExpression(p.Key);
                via = "SendInput:key"; summary = $"key={p.Key}";
                break;
            }
            case "scroll":
            {
                string dir = (p.Direction ?? "down").Trim().ToLowerInvariant();
                if (dir is not ("down" or "up" or "left" or "right")) throw new CuaException("BAD_PARAMS", "direction must be up, down, left, or right.");
                int amount = Math.Clamp(p.Amount ?? 3, 1, 20);
                bool usedPattern = false;
                if (el != null && el.Actions.Contains("scroll"))
                {
                    try { usedPattern = _uia.Scroll(el, dir, amount); }
                    catch (CuaException ex) when (ex.Code is "UIA_ERROR") { usedPattern = false; }
                    if (usedPattern) { via = "ScrollPattern"; summary = $"element=#{el.Id} dir={dir} amount={amount}"; }
                }
                if (!usedPattern)
                {
                    int x, y;
                    if (el != null) (x, y) = ElementCenter(el);
                    else if (p.X.HasValue && p.Y.HasValue) (x, y) = (p.X.Value, p.Y.Value);
                    else { var b = ScreenRect.FromArray(win.Bounds); x = b.X + b.Width / 2; y = b.Y + b.Height / 2; }
                    ValidatePointInWindow(win, x, y);
                    ActivateAndVerify(hwnd, win);
                    int vertical = dir switch { "down" => -amount, "up" => amount, _ => 0 };
                    int horizontal = dir switch { "right" => amount, "left" => -amount, _ => 0 };
                    Input.ScrollAt(x, y, vertical, horizontal);
                    via = "SendInput:wheel"; summary = $"at=({x},{y}) dir={dir} amount={amount}";
                }
                break;
            }
            case "drag":
            {
                int x1, y1;
                if (el != null) (x1, y1) = ElementCenter(el);
                else if (p.X.HasValue && p.Y.HasValue) (x1, y1) = (p.X.Value, p.Y.Value);
                else throw new CuaException("BAD_PARAMS", "drag requires element or x,y as the start point.");
                if (!p.ToX.HasValue || !p.ToY.HasValue) throw new CuaException("BAD_PARAMS", "drag requires to_x and to_y.");
                ValidatePointInWindow(win, x1, y1);
                ActivateAndVerify(hwnd, win);
                Input.Drag(x1, y1, p.ToX.Value, p.ToY.Value);
                via = "SendInput:drag"; summary = $"from=({x1},{y1}) to=({p.ToX.Value},{p.ToY.Value})";
                break;
            }
            case "click_text":
            {
                if (string.IsNullOrWhiteSpace(p.Text)) throw new CuaException("BAD_PARAMS", "click_text requires text to find.");
                var found = await FindTextTargetAsync(ss, hwnd, win, p.Text!, approved).ConfigureAwait(false);
                if (found.Element != null)
                {
                    el = found.Element;
                    hwnd = new IntPtr(found.Hwnd);
                    win = Native.DescribeWindow(hwnd, _policy, approved) ?? win;
                    via = SemanticClick(el, hwnd, win, "click");
                    summary = $"matched=#{el.Id} ({el.Role} \"{Clean(el.Name, 60)}\")";
                    Overlay.ShowActivity(win.App, "act:click_text", OverlayBounds(win), true);
                }
                else
                {
                    (int x, int y) = (found.X, found.Y);
                    ValidatePointInWindow(win, x, y);
                    ActivateAndVerify(hwnd, win);
                    Input.ClickAt(x, y, "left");
                    via = "OCR-click"; summary = $"at=({x},{y}) text-chars={p.Text!.Length}";
                }
                break;
            }
            default:
                throw new CuaException("BAD_ACTION", $"Unknown action '{action}'. Valid actions: click, double_click, right_click, middle_click, hover, drag, scroll, type, set_value, key, invoke, toggle, select, expand, collapse, focus, scroll_into_view, click_text.");
        }
        swAct.Stop();
        EnsureNotHalted();
        // UI Automation patterns complete synchronously with the provider's UI update; real mouse/keyboard input needs
        // a little more time for the target message loop to process and repaint. An explicit settleMs always wins.
        int defaultSettle = via.StartsWith("SendInput", StringComparison.Ordinal) || via.StartsWith("clipboard", StringComparison.Ordinal)
            ? cfg.SettleMs
            : Math.Min(cfg.SettleMs, 60);
        int settle = Math.Clamp(p.SettleMs ?? defaultSettle, 0, 3000);
        if (settle > 0) await Task.Delay(settle).ConfigureAwait(false);
        EnsureNotHalted();
        Overlay.ShowActivity(win.App, "act:" + action + " done", OverlayBounds(win), false);

        Dictionary<string, object?>? obs = null;
        string? observeNote = null;
        if (p.Observe != false)
        {
            var op = new ObserveParams
            {
                Mode = p.Mode ?? "auto", Full = p.Full, MaxElements = p.MaxElements, MaxWidth = p.MaxWidth,
                IncludeScreenshot = p.IncludeScreenshot, Region = p.Region, TextLimit = p.TextLimit,
            };
            try
            {
                obs = await ObserveCoreAsync(op, sessionId, approved, autoFollow: true, followPid: win.Pid, preferredHwnd: hwnd.ToInt64()).ConfigureAwait(false);
                // Dialog/tab close animations can transiently invalidate the UIA tree. Retry once after it settles.
                bool transient = obs.TryGetValue("meta", out var metaObj) && metaObj is Dictionary<string, object?> mm && mm.TryGetValue("uiaError", out var ue) && ue != null;
                if (transient)
                {
                    await Task.Delay(260).ConfigureAwait(false);
                    obs = await ObserveCoreAsync(op, sessionId, approved, autoFollow: true, followPid: win.Pid, preferredHwnd: hwnd.ToInt64()).ConfigureAwait(false);
                }
            }
            catch (CuaException ex) when (ex.Code is "WINDOW_CLOSED" or "WINDOW_MINIMIZED")
            {
                var currentFg = Native.GetForegroundWindow();
                string fgApp = "none";
                if (currentFg != IntPtr.Zero)
                {
                    Native.GetWindowThreadProcessId(currentFg, out uint fpid);
                    fgApp = Native.ProcessExe((int)fpid);
                }
                observeNote = ex.Code == "WINDOW_CLOSED" ? $"observation: target window closed after action (foreground now: {fgApp})." : "observation: " + ex.Message;
            }
        }
        sw.Stop();
        var sb = new StringBuilder();
        sb.Append($"act: {action} via {via} on {win.App} \"{Clean(win.Title, 70)}\"");
        if (summary.Length > 0) sb.Append(' ').Append(summary);
        sb.Append($" ({swAct.ElapsedMilliseconds}ms act, {sw.ElapsedMilliseconds}ms total)");
        if (obs != null) { sb.AppendLine(); sb.Append(obs["text"]); }
        if (observeNote != null) { sb.AppendLine(); sb.Append(observeNote); }
        var result = new Dictionary<string, object?>
        {
            ["ok"] = true, ["action"] = action, ["via"] = via, ["app"] = win.App, ["element"] = el?.Id,
            ["window"] = obs?.GetValueOrDefault("window") ?? win, ["text"] = sb.ToString(),
            ["meta"] = new Dictionary<string, object?> { ["actMs"] = Math.Round(swAct.Elapsed.TotalMilliseconds, 1), ["totalMs"] = sw.ElapsedMilliseconds, ["observation"] = obs?.GetValueOrDefault("meta") },
        };
        if (obs != null)
        {
            if (obs.TryGetValue("image", out var img) && img != null) result["image"] = img;
            if (obs.TryGetValue("state", out var st)) result["state"] = st;
        }
        return result;
    }

    private sealed class TextTargetResult
    {
        public UiElementInfo? Element { get; set; }
        public long Hwnd { get; set; }
        public int X { get; set; }
        public int Y { get; set; }
    }

    private static UiElementInfo? SearchElementsForText(IEnumerable<UiElementInfo> elements, string text)
    {
        var q = text.Trim();
        UiElementInfo? best = null; int bestScore = int.MinValue;
        foreach (var e in elements)
        {
            if (e.Password || e.Redacted || !e.Enabled) continue;
            if (e.Rect[2] < 2 || e.Rect[3] < 2) continue;
            if (e.Role == "window") continue;
            bool nameExact = e.Name.Equals(q, StringComparison.OrdinalIgnoreCase);
            bool nameHas = e.Name.Contains(q, StringComparison.OrdinalIgnoreCase);
            bool valHas = e.Value.Contains(q, StringComparison.OrdinalIgnoreCase);
            if (!nameExact && !nameHas && !valHas) continue;
            int score = (nameExact ? 100 : nameHas ? 55 : 20) + (e.Actions.Any(a => a is "invoke" or "toggle" or "select" or "expand") ? 30 : 0) + (e.Actions.Contains("click") ? 5 : 0) - (e.Role is "document" or "edit" or "text" ? 25 : 0);
            if (score > bestScore) { best = e; bestScore = score; }
        }
        return best;
    }

    private async Task<TextTargetResult> FindTextTargetAsync(SessionState ss, IntPtr hwnd, WindowInfo win, string text, List<string>? approved)
    {
        var ws = GetWindowState(ss, hwnd);
        var found = SearchElementsForText(ws.Elements.Values, text);
        if (found != null) return new TextTargetResult { Element = found, Hwnd = hwnd.ToInt64() };
        // Refresh tree semantically if nothing cached matched.
        var cfg = _policy.Current;
        var tree = await Task.Run(() => _uia.GetTree(hwnd, Math.Max(cfg.MaxElements, 220), 420, null, cfg.Protect.RedactSecretsInOutput, cfg.Protect.RedactEmails)).ConfigureAwait(false);
        if (tree.Error == null)
        {
            ProcessTree(ss, ws, tree, hwnd.ToInt64());
            ws.HasObservedTree = true;
            found = SearchElementsForText(ws.Elements.Values, text);
            if (found != null) return new TextTargetResult { Element = found, Hwnd = hwnd.ToInt64() };
        }
        // OCR fallback.
        try
        {
            using var cap = Vision.CaptureWindow(hwnd);
            var (lines, _, _) = await _ocr.RecognizeAsync(cap.Bitmap, cap.Region, 0, 0).ConfigureAwait(false);
            var q = text.Trim();
            foreach (var line in lines)
            {
                var raw = line.Text;
                if (cfg.Protect.RedactSecretsInOutput && Sensitive.Redact(raw, cfg.Protect.RedactEmails) != raw) continue; // never click redacted text
                if (!raw.Contains(q, StringComparison.OrdinalIgnoreCase)) continue;
                var words = line.Words.Where(w => !string.IsNullOrEmpty(w.Text)).ToList();
                var matched = words.Where(w => q.Contains(w.Text, StringComparison.OrdinalIgnoreCase) || w.Text.Contains(q, StringComparison.OrdinalIgnoreCase)).ToList();
                if (matched.Count == 0) matched = words;
                int minX = matched.Min(w => w.Rect[0]), minY = matched.Min(w => w.Rect[1]);
                int maxX = matched.Max(w => w.Rect[0] + w.Rect[2]), maxY = matched.Max(w => w.Rect[1] + w.Rect[3]);
                return new TextTargetResult { Hwnd = hwnd.ToInt64(), X = (minX + maxX) / 2, Y = (minY + maxY) / 2 };
            }
        }
        catch (CuaException) { throw; }
        catch { }
        throw new CuaException("TEXT_NOT_FOUND", $"No accessible control or OCR text matching \"{Clean(text, 80)}\" was found in {win.App}. Observe or scroll the content into view first.");
    }

    // ---------- Window management ----------
    private async Task<Dictionary<string, object?>> WindowAsync(WindowParams p, string sessionId, List<string>? approved)
    {
        string action = (p.Action ?? "").Trim().ToLowerInvariant();
        if (action == "activate") action = "focus";
        if (action is not ("focus" or "minimize" or "maximize" or "restore" or "move" or "resize" or "set_bounds" or "close"))
            throw new CuaException("BAD_ACTION", "window action must be focus, minimize, maximize, restore, move, resize, set_bounds, or close.");
        var sw = Stopwatch.StartNew();
        var (hwnd, win0) = ResolveTarget(p.Target, p.WindowId, approved);
        RequirePolicy(win0, "input", approved);
        EnsureUserNotActive();
        var cfg = _policy.Current;
        Overlay.ShowActivity(win0.App, "window:" + action, OverlayBounds(win0), true);
        var win = win0;
        string via = "";
        string detail = "";
        long useHwnd = hwnd.ToInt64();
        int followPid = win0.Pid;
        switch (action)
        {
            case "focus":
                if (!Native.ActivateWindow(hwnd, 500)) throw new CuaException("FOREGROUND_FAILED", $"Could not focus {win0.App}.");
                via = "SetForegroundWindow"; break;
            case "minimize":
                Native.ShowWindow(hwnd, Native.SW_MINIMIZE); via = "ShowWindow(SW_MINIMIZE)"; break;
            case "maximize":
                if (!Native.ActivateWindow(hwnd, 400)) { /* maximize can still work without foreground */ }
                Native.ShowWindow(hwnd, Native.SW_SHOWMAXIMIZED); via = "ShowWindow(SW_SHOWMAXIMIZED)"; break;
            case "restore":
                Native.ShowWindow(hwnd, Native.SW_RESTORE); via = "ShowWindow(SW_RESTORE)"; break;
            case "move":
            case "resize":
            case "set_bounds":
            {
                var rect = win0.Rect;
                if (Native.IsIconic(hwnd) || Native.IsZoomed(hwnd)) { Native.ShowWindow(hwnd, Native.SW_RESTORE); Thread.Sleep(80); rect = Native.DescribeWindow(hwnd, _policy, approved)?.Rect ?? rect; }
                int x = p.X ?? rect[0], y = p.Y ?? rect[1];
                int w = p.Width ?? rect[2], h = p.Height ?? rect[3];
                if (w < 80 || h < 60) throw new CuaException("BAD_PARAMS", "width/height must be at least 80x60.");
                if (!Native.SetWindowPos(hwnd, IntPtr.Zero, x, y, w, h, Native.SWP_NOZORDER | Native.SWP_NOACTIVATE | Native.SWP_FRAMECHANGED))
                    throw new CuaException("WINDOW_MOVE_FAILED", "SetWindowPos failed.");
                via = "SetWindowPos"; detail = $"bounds=({x},{y} {w}x{h})"; break;
            }
            case "close":
                Native.PostMessage(hwnd, Native.WM_CLOSE, IntPtr.Zero, IntPtr.Zero);
                via = "WM_CLOSE";
                for (int i = 0; i < 20; i++) { Thread.Sleep(40); if (!Native.IsWindow(hwnd)) break; }
                break;
        }
        int settle = Math.Clamp(p.SettleMs ?? cfg.SettleMs, 0, 3000);
        if (settle > 0) await Task.Delay(settle).ConfigureAwait(false);
        var refreshed = Native.DescribeWindow(hwnd, _policy, approved);
        if (refreshed != null) win = refreshed;
        Overlay.ShowActivity(win.App, "window:" + action + " done", OverlayBounds(win), false);

        Dictionary<string, object?>? obs = null;
        string? observeNote = null;
        if (p.Observe != false)
        {
            var op = new ObserveParams { Mode = p.Mode ?? "auto", MaxElements = p.MaxElements, MaxWidth = p.MaxWidth };
            try { obs = await ObserveCoreAsync(op, sessionId, approved, autoFollow: true, followPid: followPid, preferredHwnd: hwnd.ToInt64()).ConfigureAwait(false); }
            catch (CuaException ex) when (ex.Code is "WINDOW_CLOSED" or "WINDOW_MINIMIZED")
            {
                observeNote = ex.Code == "WINDOW_CLOSED" ? "observation: window closed." : "observation: " + ex.Message;
            }
        }
        sw.Stop();
        var sb = new StringBuilder();
        sb.Append($"window: {action} via {via} on {win0.App} \"{Clean(win0.Title, 70)}\" hwnd={useHwnd}");
        if (detail.Length > 0) sb.Append(' ').Append(detail);
        if (refreshed != null) sb.Append($" -> rect={string.Join(",", refreshed.Rect)} minimized={refreshed.Minimized} maximized={refreshed.Maximized}");
        sb.Append($" ({sw.ElapsedMilliseconds}ms total)");
        if (obs != null) { sb.AppendLine(); sb.Append(obs["text"]); }
        if (observeNote != null) { sb.AppendLine(); sb.Append(observeNote); }
        var result = new Dictionary<string, object?>
        {
            ["ok"] = true, ["action"] = action, ["via"] = via, ["app"] = win0.App, ["text"] = sb.ToString(),
            ["window"] = obs?.GetValueOrDefault("window") ?? refreshed ?? win0, ["meta"] = new Dictionary<string, object?> { ["totalMs"] = sw.ElapsedMilliseconds },
        };
        if (obs != null)
        {
            if (obs.TryGetValue("image", out var img) && img != null) result["image"] = img;
            if (obs.TryGetValue("state", out var st)) result["state"] = st;
        }
        return result;
    }

    // ---------- Launch ----------
    private sealed class LaunchTarget
    {
        public string ExeName { get; set; } = "";
        public string StartFile { get; set; } = "";
        public bool UseShell { get; set; }
    }

    private static string StripQuotes(string s) => s.Trim().Trim('"');

    private static LaunchTarget ResolveLaunchTarget(string app)
    {
        var raw = app.Trim();
        if (raw.Length == 0) throw new CuaException("BAD_PARAMS", "app is required (name such as notepad, paint, calculator, firefox, or an absolute executable path).");
        var lower = raw.ToLowerInvariant();
        var aliases = new Dictionary<string, LaunchTarget>(StringComparer.OrdinalIgnoreCase)
        {
            ["notepad"] = new() { ExeName = "notepad.exe", StartFile = "notepad.exe" },
            ["paint"] = new() { ExeName = "mspaint.exe", StartFile = "mspaint.exe" },
            ["mspaint"] = new() { ExeName = "mspaint.exe", StartFile = "mspaint.exe" },
            ["calculator"] = new() { ExeName = "calculatorapp.exe", StartFile = "calc.exe", UseShell = true },
            ["calc"] = new() { ExeName = "calculatorapp.exe", StartFile = "calc.exe", UseShell = true },
            ["settings"] = new() { ExeName = "systemsettings.exe", StartFile = "ms-settings:", UseShell = true },
            ["firefox"] = new() { ExeName = "firefox.exe", StartFile = "firefox.exe", UseShell = true },
            ["edge"] = new() { ExeName = "msedge.exe", StartFile = "msedge.exe", UseShell = true },
            ["msedge"] = new() { ExeName = "msedge.exe", StartFile = "msedge.exe", UseShell = true },
            ["chrome"] = new() { ExeName = "chrome.exe", StartFile = "chrome.exe", UseShell = true },
            ["explorer"] = new() { ExeName = "explorer.exe", StartFile = "explorer.exe", UseShell = true },
        };
        var aliasKey = lower.EndsWith(".exe") ? lower[..^4] : lower;
        if (aliases.TryGetValue(aliasKey, out var alias))
            return alias;
        if (aliasKey == "systemsettings")
            return new LaunchTarget { ExeName = "systemsettings.exe", StartFile = "ms-settings:", UseShell = true };
        raw = Environment.ExpandEnvironmentVariables(raw);
        if (File.Exists(raw) && raw.EndsWith(".exe", StringComparison.OrdinalIgnoreCase))
            return new LaunchTarget { ExeName = Path.GetFileName(raw), StartFile = Path.GetFullPath(raw) };
        if (raw.Contains('\\') || raw.Contains('/') || lower.EndsWith(".exe"))
            throw new CuaException("APP_NOT_FOUND", $"Executable not found: '{raw}'. Provide an absolute path to an existing .exe or a known app name.");
        var candidateName = lower.EndsWith(".exe") ? raw : raw + ".exe";
        foreach (var hive in new[] { Registry.CurrentUser, Registry.LocalMachine })
        {
            try
            {
                using var key = hive.OpenSubKey($@"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{candidateName}");
                var val = key?.GetValue(null) as string;
                if (!string.IsNullOrWhiteSpace(val))
                {
                    var path = StripQuotes(Environment.ExpandEnvironmentVariables(val));
                    if (File.Exists(path)) return new LaunchTarget { ExeName = Path.GetFileName(path), StartFile = path };
                }
            }
            catch { }
        }
        foreach (var dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries))
        {
            try
            {
                var p = Path.Combine(dir.Trim(), candidateName);
                if (File.Exists(p)) return new LaunchTarget { ExeName = Path.GetFileName(p), StartFile = p };
            }
            catch { }
        }
        throw new CuaException("APP_NOT_FOUND", $"Could not resolve application '{app}'. Use a known alias, an executable name on PATH, or an absolute .exe path.");
    }

    private async Task<Dictionary<string, object?>> LaunchAsync(LaunchParams p, string sessionId, List<string>? approved)
    {
        var sw = Stopwatch.StartNew();
        if (string.IsNullOrWhiteSpace(p.App)) throw new CuaException("BAD_PARAMS", "app is required.");
        var target = ResolveLaunchTarget(p.App);
        var (effect, rule) = _policy.Evaluate(target.ExeName, "input", approved);
        if (effect == "deny") throw new CuaException("APP_DENIED", $"Application '{target.ExeName}' is blocked for launch/input by policy{(rule?.Reason is { Length: > 0 } r ? ": " + r : ".")}", new() { ["app"] = target.ExeName, ["effect"] = "deny", ["reason"] = rule?.Reason });
        if (effect == "ask") throw new CuaException("APPROVAL_REQUIRED", $"Application '{target.ExeName}' requires approval before launch.", new() { ["app"] = target.ExeName, ["effect"] = "ask", ["capability"] = "input", ["reason"] = rule?.Reason });
        EnsureNotHalted();
        EnsureUserNotActive();
        var cfg = _policy.Current;
        Overlay.ShowActivity(target.ExeName, "launch", null, false);
        var psi = new ProcessStartInfo
        {
            FileName = target.StartFile, Arguments = p.Args ?? "", UseShellExecute = target.UseShell,
            WorkingDirectory = string.IsNullOrWhiteSpace(p.WorkingDirectory) ? "" : p.WorkingDirectory!,
        };
        Process? proc = null;
        try { proc = Process.Start(psi); }
        catch (Exception ex) { Paths.Log("launch: Process.Start failed: " + ex.Message); throw new CuaException("LAUNCH_FAILED", $"Failed to launch {target.ExeName}: {ex.Message}"); }
        int pid = 0;
        try { pid = proc?.Id ?? 0; } catch { }
        int waitMs = Math.Clamp(p.WaitMs ?? 5000, 300, 15000);
        var expected = PolicyService.NormalizeApp(target.ExeName);
        var before = Native.EnumTopWindows(false).Select(w => w.Hwnd).ToHashSet();
        (IntPtr Hwnd, string Title, string Exe, int Pid, string ClassName, Rectangle Rect)? found = null;
        var swWait = Stopwatch.StartNew();
        while (swWait.ElapsedMilliseconds < waitMs)
        {
            EnsureNotHalted();
            var wins = Native.EnumTopWindows(false);
            var match = wins.Where(w =>
            {
                var e = PolicyService.NormalizeApp(w.Exe);
                // Ignore transient splash/helper windows (e.g. Firefox briefly creates a tiny untitled window).
                if (w.Rect.Width < 160 || w.Rect.Height < 100 || w.Title.Trim().Length == 0) return false;
                return e == expected || (pid != 0 && w.Pid == pid);
            }).OrderByDescending(w => w.Hwnd == Native.GetForegroundWindow() ? 100 : 0)
              .ThenByDescending(w => before.Contains(w.Hwnd) ? 0 : 10)
              .ThenByDescending(w => (long)w.Rect.Width * w.Rect.Height)
              .FirstOrDefault();
            if (match.Hwnd != IntPtr.Zero)
            {
                // Confirm the candidate is not a transient window that closes immediately.
                await Task.Delay(120).ConfigureAwait(false);
                if (Native.IsWindow(match.Hwnd) && Native.IsWindowVisible(match.Hwnd)) { found = match; break; }
            }
            await Task.Delay(85).ConfigureAwait(false);
        }
        if (found == null)
        {
            sw.Stop();
            var textNo = $"launch: started {target.ExeName}{(pid != 0 ? $" pid={pid}" : "")} via {target.StartFile}, but no visible top-level window appeared within {swWait.ElapsedMilliseconds}ms. Use desktop_wait for='window' target='{target.ExeName}' or desktop_windows to check.";
            return new Dictionary<string, object?> { ["ok"] = true, ["action"] = "launch", ["app"] = target.ExeName, ["launched"] = true, ["windowFound"] = false, ["text"] = textNo, ["meta"] = new Dictionary<string, object?> { ["launchMs"] = swWait.ElapsedMilliseconds, ["pid"] = pid } };
        }
        var hwnd = found.Value.Hwnd;
        Native.ActivateWindow(hwnd, 500);
        await Task.Delay(200).ConfigureAwait(false);
        var win = Native.DescribeWindow(hwnd, _policy, approved) ?? throw new CuaException("WINDOW_CLOSED", "Launched window closed immediately.");
        Overlay.ShowActivity(win.App, "launched", OverlayBounds(win), false);
        Dictionary<string, object?>? obs = null;
        if (p.Observe != false)
        {
            var op = new ObserveParams { Mode = p.Mode ?? "auto", MaxWidth = p.MaxWidth };
            try { obs = await ObserveCoreAsync(op, sessionId, approved, autoFollow: true, followPid: win.Pid, preferredHwnd: hwnd.ToInt64(), activityLabel: "observe").ConfigureAwait(false); }
            catch (CuaException ex) { if (ex.Code is not ("APPROVAL_REQUIRED" or "APP_DENIED" or "HALTED")) obs = null; else throw; }
        }
        sw.Stop();
        var sb = new StringBuilder();
        sb.Append($"launch: started {win.App} pid={win.Pid} hwnd={hwnd.ToInt64()} via {target.StartFile} in {swWait.ElapsedMilliseconds}ms");
        if (obs != null) { sb.AppendLine(); sb.Append(obs["text"]); }
        var result = new Dictionary<string, object?>
        {
            ["ok"] = true, ["action"] = "launch", ["app"] = win.App, ["launched"] = true, ["windowFound"] = true, ["window"] = obs?.GetValueOrDefault("window") ?? win,
            ["text"] = sb.ToString(), ["meta"] = new Dictionary<string, object?> { ["launchMs"] = swWait.ElapsedMilliseconds, ["totalMs"] = sw.ElapsedMilliseconds, ["pid"] = pid, ["observation"] = obs?.GetValueOrDefault("meta") },
        };
        if (obs != null)
        {
            if (obs.TryGetValue("image", out var img) && img != null) result["image"] = img;
            if (obs.TryGetValue("state", out var st)) result["state"] = st;
        }
        return result;
    }

    // ---------- Wait ----------
    private async Task<Dictionary<string, object?>> WaitAsync(WaitParams p, string sessionId, List<string>? approved)
    {
        var sw = Stopwatch.StartNew();
        string waitFor = (p.For ?? "text").Trim().ToLowerInvariant();
        if (waitFor == "timeout") waitFor = "time";
        if (waitFor is not ("text" or "window" or "change" or "time" or "focus"))
            throw new CuaException("BAD_WAIT", "for must be text, window, change, time, or focus.");
        int timeout = Math.Clamp(p.TimeoutMs ?? 5000, 10, 60000);
        int poll = Math.Clamp(p.PollMs ?? 110, 40, 1000);
        var cfg = _policy.Current;
        var ss = GetSession(sessionId);

        if (waitFor == "time")
        {
            // Sleep in small chunks so emergency stop is responsive.
            var swT = Stopwatch.StartNew();
            while (swT.ElapsedMilliseconds < timeout) { EnsureNotHalted(); await Task.Delay(Math.Min(100, timeout - (int)swT.ElapsedMilliseconds)).ConfigureAwait(false); }
            Dictionary<string, object?>? obsT = null;
            if ((!string.IsNullOrWhiteSpace(p.Target) || p.WindowId.HasValue) && p.Observe != false)
            {
                var opT = new ObserveParams { Target = p.Target, WindowId = p.WindowId, Mode = p.Mode ?? "auto", Full = p.Full, MaxElements = p.MaxElements, MaxWidth = p.MaxWidth, IncludeScreenshot = p.IncludeScreenshot };
                obsT = await ObserveCoreAsync(opT, sessionId, approved).ConfigureAwait(false);
            }
            var sbT = new StringBuilder($"wait_for time: waited {timeout}ms");
            if (obsT != null) { sbT.AppendLine(); sbT.Append(obsT["text"]); }
            var resT = new Dictionary<string, object?> { ["ok"] = true, ["action"] = "wait_time", ["satisfied"] = true, ["waitedMs"] = timeout, ["text"] = sbT.ToString() };
            if (obsT != null) { if (obsT.TryGetValue("image", out var it) && it != null) resT["image"] = it; if (obsT.TryGetValue("state", out var st)) resT["state"] = st; if (obsT.TryGetValue("window", out var w)) resT["window"] = w; }
            return resT;
        }

        IntPtr hwnd = IntPtr.Zero;
        WindowInfo? win = null;
        int followPid = 0;
        bool satisfied = false;
        string detail = "";
        byte[]? baselineBytes = null;
        int baselineW = 0, baselineH = 0;
        Rectangle baselineRegion = Rectangle.Empty;
        WindowInfo? foundWindow = null;
        int foundPid = 0;
        long foundHwnd = 0;

        if (waitFor != "window")
        {
            (hwnd, win) = ResolveTarget(p.Target, p.WindowId, approved);
            RequirePolicy(win, "observe", approved);
            followPid = win.Pid;
            Overlay.ShowActivity(win.App, "wait:" + waitFor, OverlayBounds(win), false);
            if (waitFor == "change")
            {
                try
                {
                    using var baseCap = Vision.CaptureWindow(hwnd);
                    baselineBytes = Vision.GetPixels(baseCap.Bitmap); baselineW = baseCap.Bitmap.Width; baselineH = baseCap.Bitmap.Height; baselineRegion = baseCap.Region;
                    var ws0 = GetWindowState(ss, hwnd);
                    ws0.LastPixels = baselineBytes; ws0.LastW = baselineW; ws0.LastH = baselineH; ws0.LastRegion = baselineRegion;
                }
                catch (CuaException ex) { throw new CuaException(ex.Code, "Cannot wait for visual change: " + ex.Message); }
            }
            if (waitFor == "text" && string.IsNullOrEmpty(p.Text)) throw new CuaException("BAD_PARAMS", "wait for='text' requires text.");
        }
        else
        {
            if (string.IsNullOrWhiteSpace(p.Target) && string.IsNullOrWhiteSpace(p.Text)) throw new CuaException("BAD_PARAMS", "wait for='window' requires target (app/title match) and/or text (title substring).");
        }

        var swWait = Stopwatch.StartNew();
        while (swWait.ElapsedMilliseconds < timeout)
        {
            EnsureNotHalted();
            try
            {
                if (waitFor == "text")
                {
                    string q = p.Text!;
                    var qTree = await Task.Run(() => _uia.GetTree(hwnd, 240, Math.Clamp(q.Length + 80, 200, 2000), null, cfg.Protect.RedactSecretsInOutput, cfg.Protect.RedactEmails)).ConfigureAwait(false);
                    bool matched = false;
                    if (qTree.Error == null)
                    {
                        foreach (var e in qTree.Elements)
                        {
                            if (e.Password || e.Redacted) continue;
                            if (e.Name.Contains(q, StringComparison.OrdinalIgnoreCase) || e.Value.Contains(q, StringComparison.OrdinalIgnoreCase)) { matched = true; break; }
                        }
                        if (matched) detail = "text appeared (UI Automation)";
                    }
                    if (!matched && p.Ocr == true)
                    {
                        try
                        {
                            using var cap = Vision.CaptureWindow(hwnd);
                            var (lines, _, _) = await _ocr.RecognizeAsync(cap.Bitmap, cap.Region, 0, 0).ConfigureAwait(false);
                            foreach (var line in lines)
                            {
                                if (cfg.Protect.RedactSecretsInOutput && Sensitive.Redact(line.Text, cfg.Protect.RedactEmails) != line.Text) continue;
                                if (line.Text.Contains(q, StringComparison.OrdinalIgnoreCase)) { matched = true; detail = "text appeared (OCR)"; break; }
                            }
                        }
                        catch (CuaException) { }
                    }
                    if (matched) { satisfied = true; break; }
                }
                else if (waitFor == "focus")
                {
                    var fg = Native.GetForegroundWindow();
                    if (fg != IntPtr.Zero && !IsOverlayOrSelf(fg))
                    {
                        Native.GetWindowThreadProcessId(fg, out uint fpid);
                        if ((int)fpid == win!.Pid) { satisfied = true; detail = "target application is foreground"; break; }
                    }
                }
                else if (waitFor == "change")
                {
                    try
                    {
                        var (hcur, _) = ResolveTarget(null, null, approved, autoFollow: true, followPid: followPid, preferredHwnd: hwnd.ToInt64());
                        using var cur = Vision.CaptureWindow(hcur);
                        var curBytes = Vision.GetPixels(cur.Bitmap);
                        bool changed = cur.Bitmap.Width != baselineW || cur.Bitmap.Height != baselineH || cur.Region != baselineRegion || Vision.Diff(baselineBytes!, baselineW, baselineH, curBytes, cur.Bitmap.Width, cur.Bitmap.Height).ChangedCells > 0;
                        if (changed) { satisfied = true; detail = "screen content changed"; break; }
                    }
                    catch (CuaException ex) { if (ex.Code == "WINDOW_CLOSED") { detail = "target window closed"; break; } }
                }
                else if (waitFor == "window")
                {
                    var wins = Native.EnumTopWindows(false);
                    var matches = new List<(IntPtr Hwnd, string Title, string Exe, int Pid, string ClassName, Rectangle Rect)>();
                    foreach (var w in wins)
                    {
                        bool ok = true;
                        if (!string.IsNullOrWhiteSpace(p.Target))
                        {
                            var t = p.Target!.Trim(); var norm = PolicyService.NormalizeApp(t); var noExe = norm.EndsWith(".exe") ? norm[..^4] : norm; var e = PolicyService.NormalizeApp(w.Exe); var eNo = e.EndsWith(".exe") ? e[..^4] : e;
                            if (!(e == norm || eNo == noExe || w.Title.Contains(t, StringComparison.OrdinalIgnoreCase))) ok = false;
                        }
                        if (!string.IsNullOrWhiteSpace(p.Text) && !w.Title.Contains(p.Text!, StringComparison.OrdinalIgnoreCase)) ok = false;
                        if (ok) matches.Add(w);
                    }
                    if (matches.Count > 0)
                    {
                        // Prefer the newly appearing foreground window, then z-order top.
                        var best = matches.OrderByDescending(w => w.Hwnd == Native.GetForegroundWindow() ? 100 : 0).First();
                        var info = Native.DescribeWindow(best.Hwnd, _policy, approved);
                        if (info != null)
                        {
                            RequirePolicy(info, "observe", approved);
                            satisfied = true; foundWindow = info; foundPid = info.Pid; foundHwnd = info.Id;
                            detail = $"window appeared: {info.App} \"{Clean(info.Title, 60)}\" hwnd={info.Id}";
                            break;
                        }
                    }
                }
            }
            catch (CuaException ex) when (ex.Code is "APPROVAL_REQUIRED" or "APP_DENIED" or "HALTED") { throw; }
            catch (CuaException ex) { detail = ex.Message; }
            await Task.Delay(poll).ConfigureAwait(false);
        }
        swWait.Stop();
        Dictionary<string, object?>? obs = null;
        if (obs == null && p.Observe != false)
        {
            var op = new ObserveParams
            {
                Target = waitFor == "window" ? null : p.Target, WindowId = waitFor == "window" ? null : p.WindowId,
                Mode = p.Mode ?? "auto", Full = p.Full, MaxElements = p.MaxElements, MaxWidth = p.MaxWidth,
                Region = waitFor == "window" ? null : p.Region, IncludeScreenshot = p.IncludeScreenshot,
            };
            try
            {
                if (waitFor == "window")
                {
                    if (foundWindow != null) obs = await ObserveCoreAsync(op, sessionId, approved, autoFollow: true, followPid: foundPid, preferredHwnd: foundHwnd).ConfigureAwait(false);
                }
                else obs = await ObserveCoreAsync(op, sessionId, approved, autoFollow: true, followPid: followPid, preferredHwnd: hwnd.ToInt64()).ConfigureAwait(false);
            }
            catch (CuaException ex) when (ex.Code is "WINDOW_CLOSED" or "WINDOW_MINIMIZED") { detail += (detail.Length > 0 ? "; " : "") + ex.Message; }
        }
        sw.Stop();
        var sb = new StringBuilder();
        sb.Append($"wait_for {waitFor}: {(satisfied ? "satisfied" : "timed out")} after {swWait.ElapsedMilliseconds}ms");
        if (detail.Length > 0) sb.Append(" — " + Clean(detail, 200));
        if (obs != null) { sb.AppendLine(); sb.Append(obs["text"]); }
        var result = new Dictionary<string, object?>
        {
            ["ok"] = true, ["action"] = "wait_for:" + waitFor, ["satisfied"] = satisfied, ["waitedMs"] = swWait.ElapsedMilliseconds,
            ["text"] = sb.ToString(), ["meta"] = new Dictionary<string, object?> { ["totalMs"] = sw.ElapsedMilliseconds, ["observation"] = obs?.GetValueOrDefault("meta") },
        };
        if (obs != null)
        {
            if (obs.TryGetValue("image", out var img) && img != null) result["image"] = img;
            if (obs.TryGetValue("state", out var st)) result["state"] = st;
            if (obs.TryGetValue("window", out var w) && w != null) result["window"] = w;
        }
        else if (foundWindow != null) result["window"] = foundWindow;
        return result;
    }

    // Control methods handled under the gate (resume and unknown fallback).
    private Dictionary<string, object?> HandleControl(ControlParams p)
    {
        var bypass = HandleControlBypass(System.Text.Json.JsonSerializer.SerializeToElement(p, Json.Options));
        if (bypass != null) return bypass;
        throw new CuaException("BAD_ACTION", "control action must be status, stop, resume, release, or policy.");
    }
}
