using System.Collections.Concurrent;
using System.Drawing;
using System.Runtime.ExceptionServices;
using System.Runtime.InteropServices;
using System.Windows.Automation;

namespace OpenCode.Cua;

public sealed class UiaSnapshot
{
    public List<UiElementInfo> Elements { get; set; } = new();
    public bool Truncated { get; set; }
    public int TotalSeen { get; set; }
    public string? Error { get; set; }
    public long TraversalMs { get; set; }
}

public sealed class UiaWorker
{
    private readonly object _gate = new();
    private BlockingCollection<WorkItem>? _queue;
    private Thread? _thread;

    private abstract class WorkItem
    {
        public readonly ManualResetEventSlim Done = new(false);
        public Exception? Error;
        public abstract void Run();
        public void SetError(Exception ex) { Error = ex; Done.Set(); }
        public void WaitAndThrow(int timeoutMs)
        {
            if (!Done.Wait(timeoutMs)) throw new TimeoutException("UI Automation provider did not respond in time.");
            if (Error != null) ExceptionDispatchInfo.Capture(Error).Throw();
        }
    }

    private sealed class WorkItem<T> : WorkItem
    {
        private readonly Func<T> _func;
        public T Result = default!;
        public WorkItem(Func<T> func) { _func = func; }
        public override void Run() { Result = _func(); }
    }

    public UiaWorker()
    {
        lock (_gate) StartLocked();
    }

    private void StartLocked()
    {
        var queue = new BlockingCollection<WorkItem>();
        _queue = queue;
        var thread = new Thread(() =>
        {
            try
            {
                foreach (var item in queue.GetConsumingEnumerable())
                {
                    try { item.Run(); item.Done.Set(); }
                    catch (Exception ex) { item.SetError(ex); }
                }
            }
            catch { }
        })
        { IsBackground = true, Name = "CuaUiaWorker" };
        thread.SetApartmentState(ApartmentState.MTA);
        thread.Start();
        _thread = thread;
    }

    public T Run<T>(Func<T> func, int timeoutMs = 4500)
    {
        WorkItem<T> item = new(func);
        BlockingCollection<WorkItem>? queue;
        lock (_gate)
        {
            if (_queue == null || _queue.IsAddingCompleted) StartLocked();
            queue = _queue;
            try { queue!.Add(item); }
            catch (InvalidOperationException) { StartLocked(); queue = _queue; queue!.Add(item); }
        }
        try
        {
            item.WaitAndThrow(timeoutMs);
        }
        catch (TimeoutException)
        {
            // Abandon the stuck provider call and replace the worker thread. The old thread is a background thread and cannot be aborted safely.
            lock (_gate)
            {
                if (ReferenceEquals(_queue, queue))
                {
                    try { queue!.CompleteAdding(); } catch { }
                    _queue = null;
                }
            }
            Paths.Log($"UIA worker timed out after {timeoutMs}ms; replacing worker thread");
            throw new CuaException("UIA_TIMEOUT", $"UI Automation provider did not respond within {timeoutMs}ms.");
        }
        item.Done.Dispose();
        return item.Result;
    }

    public void Stop()
    {
        lock (_gate)
        {
            try { _queue?.CompleteAdding(); } catch { }
            _queue = null;
        }
    }
}

public sealed class UiaService
{
    private UiaWorker _worker = new();
    public bool RedactSecrets { get; set; } = true;
    public bool RedactEmails { get; set; } = false;

    private T Run<T>(Func<T> f, int timeoutMs = 4500)
    {
        try { return _worker.Run(f, timeoutMs); }
        catch (CuaException) { throw; }
        catch (ElementNotAvailableException ex) { throw new CuaException("ELEMENT_GONE", "UI element is no longer available: " + ex.Message); }
        catch (Exception ex) { throw new CuaException("UIA_ERROR", "UI Automation error: " + ex.Message); }
    }

    public UiaSnapshot GetTree(IntPtr hwnd, int maxElements, int textLimit, Rectangle? scope, bool redactSecrets, bool redactEmails)
    {
        var sw = System.Diagnostics.Stopwatch.StartNew();
        try
        {
            var result = Run(() => BuildTree(hwnd, maxElements, textLimit, scope, redactSecrets, redactEmails), 5000);
            result.TraversalMs = sw.ElapsedMilliseconds;
            return result;
        }
        catch (CuaException ex)
        {
            return new UiaSnapshot { Error = ex.Code + ": " + ex.Message, TraversalMs = sw.ElapsedMilliseconds };
        }
        catch (Exception ex)
        {
            return new UiaSnapshot { Error = "UIA_ERROR: " + ex.Message, TraversalMs = sw.ElapsedMilliseconds };
        }
    }

    private static UiaSnapshot BuildTree(IntPtr hwnd, int maxElements, int textLimit, Rectangle? scope, bool redactSecrets, bool redactEmails)
    {
        var snap = new UiaSnapshot();
        AutomationElement root = AutomationElement.FromHandle(hwnd);
        if (root == null) { snap.Error = "UIA_UNAVAILABLE"; return snap; }

        var cr = new CacheRequest { TreeFilter = Automation.ControlViewCondition, AutomationElementMode = AutomationElementMode.Full };
        AutomationProperty[] props =
        {
            AutomationElement.NameProperty, AutomationElement.AutomationIdProperty, AutomationElement.ClassNameProperty,
            AutomationElement.ControlTypeProperty, AutomationElement.BoundingRectangleProperty, AutomationElement.IsEnabledProperty,
            AutomationElement.IsOffscreenProperty, AutomationElement.HasKeyboardFocusProperty, AutomationElement.IsPasswordProperty,
            AutomationElement.IsKeyboardFocusableProperty,
            AutomationElement.IsInvokePatternAvailableProperty, AutomationElement.IsValuePatternAvailableProperty,
            AutomationElement.IsTogglePatternAvailableProperty, AutomationElement.IsSelectionItemPatternAvailableProperty,
            AutomationElement.IsExpandCollapsePatternAvailableProperty, AutomationElement.IsScrollItemPatternAvailableProperty,
            AutomationElement.IsScrollPatternAvailableProperty, AutomationElement.IsWindowPatternAvailableProperty,
            AutomationElement.IsTextPatternAvailableProperty,
            ValuePattern.ValueProperty, ValuePattern.IsReadOnlyProperty,
            TogglePattern.ToggleStateProperty, SelectionItemPattern.IsSelectedProperty,
            ExpandCollapsePattern.ExpandCollapseStateProperty,
            ScrollPattern.VerticallyScrollableProperty, ScrollPattern.HorizontallyScrollableProperty,
        };
        foreach (var p in props) { try { cr.Add(p); } catch { } }
        // Cache the pattern objects themselves so TryGetCachedPattern succeeds without extra cross-process calls.
        foreach (var pat in new AutomationPattern[] { InvokePattern.Pattern, ValuePattern.Pattern, TogglePattern.Pattern, SelectionItemPattern.Pattern, ExpandCollapsePattern.Pattern, ScrollItemPattern.Pattern, ScrollPattern.Pattern, WindowPattern.Pattern })
        {
            try { cr.Add(pat); } catch { }
        }

        AutomationElementCollection all;
        AutomationElement cachedRoot;
        using (cr.Activate())
        {
            cachedRoot = root.GetUpdatedCache(cr);
            all = root.FindAll(TreeScope.Subtree, Condition.TrueCondition);
        }

        var filtered = new List<UiElementInfo>();
        int seen = 0;
        int total = all.Count;
        var expandedScope = scope.HasValue ? Rectangle.Inflate(scope.Value, 8, 8) : (Rectangle?)null;

        for (int i = -1; i < total; i++)
        {
            AutomationElement e;
            bool isRoot = i == -1;
            if (isRoot) e = cachedRoot; else { try { e = all[i]; } catch { continue; } }
            try
            {
                seen++;
                var info = ReadElement(e, i, isRoot, textLimit, redactSecrets, redactEmails);
                if (info == null) continue;
                if (!isRoot && info.Rect[0] < -20000 || info.Rect[1] < -20000) continue;
                if (!isRoot && info.Offscreen && !info.Focused) continue;
                var r = ScreenRect.FromArray(info.Rect);
                if (!isRoot && expandedScope.HasValue && r.Width > 0 && r.Height > 0 && !r.IntersectsWith(expandedScope.Value)) continue;
                filtered.Add(info);
            }
            catch (ElementNotAvailableException) { }
            catch (InvalidOperationException) { }
            catch (COMException) { }
            catch { }
        }
        snap.TotalSeen = seen;
        // Window/menubar/ancestor panes often report HasKeyboardFocus alongside the real focused control. Keep only the
        // most specific, smallest focused control so focus deltas and screenshots are meaningful.
        int FocusRank(string role) => role switch
        {
            "window" or "titlebar" => 50, "menubar" => 45, "pane" => 40, "group" or "custom" => 35,
            "toolbar" => 30, "menu" => 25, "text" => 15, _ => 0,
        };
        var primaryFocus = filtered.Where(x => x.Focused)
            .OrderBy(x => FocusRank(x.Role))
            .ThenBy(x => (long)Math.Max(1, x.Rect[2]) * Math.Max(1, x.Rect[3]))
            .FirstOrDefault();
        foreach (var el in filtered)
        {
            bool isPrimary = ReferenceEquals(el, primaryFocus);
            if (el.Focused == isPrimary) continue;
            el.Focused = isPrimary;
            el.States.Remove("focused");
            if (isPrimary) el.States.Add("focused");
        }
        if (filtered.Count > maxElements)
        {
            snap.Truncated = true;
            // Keep the most actionable elements: focus, interactive, named, then spatial order.
            var keep = filtered.Select((el, idx) => (el, idx))
                .OrderByDescending(x => x.el.Focused ? 100 : 0)
                .ThenByDescending(x => x.el.Actions.Count > 0 ? 50 : 0)
                .ThenByDescending(x => x.el.Value.Length > 0 ? 20 : 0)
                .ThenByDescending(x => x.el.Name.Length > 0 ? 10 : 0)
                .ThenBy(x => RectOrder(x.el.Rect))
                .ThenBy(x => x.idx)
                .Take(maxElements).Select(x => x.el).ToList();
            keep.Sort((a, b) => { int c = RectOrder(a.Rect).CompareTo(RectOrder(b.Rect)); return c != 0 ? c : keptIndex(filtered, a).CompareTo(keptIndex(filtered, b)); });
            snap.Elements = keep;
        }
        else snap.Elements = filtered;
        return snap;
    }

    private static int keptIndex(List<UiElementInfo> list, UiElementInfo el) => list.IndexOf(el);
    private static long RectOrder(int[] r) => ((long)Math.Max(0, r[1]) << 32) | (uint)Math.Max(0, r[0]);

    private static UiElementInfo? ReadElement(AutomationElement e, int index, bool isRoot, int textLimit, bool redactSecrets, bool redactEmails)
    {
        var cached = e.Cached;
        string role = "";
        try { role = (cached.ControlType?.ProgrammaticName ?? "ControlType.Custom").Replace("ControlType.", ""); } catch { role = "Custom"; }
        string name = "";
        try { name = cached.Name ?? ""; } catch { }
        string autId = "", cls = "";
        try { autId = cached.AutomationId ?? ""; } catch { }
        try { cls = cached.ClassName ?? ""; } catch { }
        double rx = 0, ry = 0, rw = 0, rh = 0;
        try { var r = cached.BoundingRectangle; if (!r.IsEmpty) { rx = r.X; ry = r.Y; rw = r.Width; rh = r.Height; } } catch { }
        var rect = new[] { (int)Math.Round(rx), (int)Math.Round(ry), Math.Max(0, (int)Math.Round(rw)), Math.Max(0, (int)Math.Round(rh)) };
        bool enabled = true, offscreen = false, focused = false, password = false, keyboardFocusable = false;
        try { enabled = cached.IsEnabled; } catch { }
        try { offscreen = cached.IsOffscreen; } catch { }
        try { focused = cached.HasKeyboardFocus; } catch { }
        try { password = cached.IsPassword; } catch { }
        try { keyboardFocusable = cached.IsKeyboardFocusable; } catch { }

        bool hasInvoke = TryCachedPattern(e, InvokePattern.Pattern, out _);
        bool hasValue = TryCachedPattern(e, ValuePattern.Pattern, out var valuePatternObj);
        bool hasToggle = TryCachedPattern(e, TogglePattern.Pattern, out var togglePatternObj);
        bool hasSelect = TryCachedPattern(e, SelectionItemPattern.Pattern, out var selectPatternObj);
        bool hasExpand = TryCachedPattern(e, ExpandCollapsePattern.Pattern, out var expandPatternObj);
        bool hasScrollItem = TryCachedPattern(e, ScrollItemPattern.Pattern, out _);
        bool hasScroll = TryCachedPattern(e, ScrollPattern.Pattern, out _);
        bool hasWindow = TryCachedPattern(e, WindowPattern.Pattern, out _);

        string value = "";
        bool readOnly = false;
        if (password) value = "••••••";
        else if (hasValue && textLimit > 0 && valuePatternObj is ValuePattern vp)
        {
            try
            {
                value = vp.Cached.Value ?? "";
                readOnly = vp.Cached.IsReadOnly;
                if (value.Length > textLimit) value = value[..textLimit] + "…";
            }
            catch { value = ""; }
        }
        // Rich edit / document controls (including Windows 11 Notepad) often expose their text only through TextPattern.
        if (!password && value.Length == 0 && textLimit > 0 && role is "Document" or "Edit")
        {
            try
            {
                if (e.TryGetCurrentPattern(TextPattern.Pattern, out var textPatternObj) && textPatternObj is TextPattern tp)
                {
                    var range = tp.DocumentRange;
                    var textRange = (range.GetText(textLimit + 1) ?? "").Replace("\r", "");
                    if (textRange.Length > textLimit) textRange = textRange[..textLimit] + "…";
                    value = textRange;
                }
            }
            catch { }
        }
        var actions = new List<string>();
        var states = new List<string>();
        string preferred = "";
        if (hasInvoke) { actions.Add("invoke"); preferred = "invoke"; }
        if (hasToggle)
        {
            actions.Add("toggle");
            try
            {
                var ts = ((TogglePattern)togglePatternObj!).Cached.ToggleState;
                string toggleState = ts switch { ToggleState.On => "checked", ToggleState.Off => "unchecked", ToggleState.Indeterminate => "indeterminate", _ => "" };
                if (toggleState.Length > 0) states.Add(toggleState);
                if (preferred.Length == 0) preferred = "toggle";
            }
            catch { }
        }
        if (hasSelect)
        {
            actions.Add("select");
            try
            {
                if (((SelectionItemPattern)selectPatternObj!).Cached.IsSelected) states.Add("selected");
                if (preferred.Length == 0) preferred = "select";
            }
            catch { }
        }
        if (hasExpand)
        {
            actions.Add("expand");
            try
            {
                var es = ((ExpandCollapsePattern)expandPatternObj!).Cached.ExpandCollapseState;
                if (es == ExpandCollapseState.Expanded) states.Add("expanded"); else if (es == ExpandCollapseState.Collapsed) states.Add("collapsed"); else if (es == ExpandCollapseState.PartiallyExpanded) states.Add("partial");
                if (preferred.Length == 0) preferred = "expand";
            }
            catch { }
        }
        if (hasValue) { if (!readOnly) actions.Add("set_value"); }
        if (hasScrollItem) actions.Add("scroll_into_view");
        if (hasScroll)
        {
            actions.Add("scroll");
            if (preferred.Length == 0) preferred = "scroll";
        }
        if (keyboardFocusable) actions.Add("focus");
        if (hasWindow) actions.Add("window");
        if (rect[2] > 0 && rect[3] > 0) actions.Add("click");

        if (!enabled) states.Add("disabled");
        if (focused) states.Add("focused");
        if (password) states.Add("password");
        if (readOnly && hasValue) states.Add("readonly");

        bool hasName = name.Length > 0, hasText = value.Length > 0;
        if (!isRoot)
        {
            if (!hasName && !hasText && !focused) return null;
            // Drop anonymous layout panes that have no content, focus, or actionable pattern.
            if (!hasName && !hasText && !focused) return null;
        }

        bool wasRedacted = false;
        if (redactSecrets)
        {
            var redactedName = Sensitive.Redact(name, redactEmails);
            var redactedValue = password ? value : Sensitive.Redact(value, redactEmails);
            wasRedacted = redactedName != name || redactedValue != value;
            name = redactedName;
            value = redactedValue;
        }
        if (name.Length > 300) name = name[..300] + "…";

        var info = new UiElementInfo
        {
            Role = role.ToLowerInvariant(), Name = name, Value = value, AutomationId = autId, ClassName = cls, Rect = rect,
            Enabled = enabled, Offscreen = offscreen, Focused = focused, Password = password, ReadOnly = readOnly, Redacted = password || wasRedacted,
            Actions = actions, States = states, Pattern = preferred, Native = e,
        };
        info.RuntimeKey = ReadRuntimeKey(e, index, info);
        return info;
    }

    private static string ReadRuntimeKey(AutomationElement e, int index, UiElementInfo info)
    {
        try
        {
            int[]? rid = e.GetRuntimeId();
            if (rid != null && rid.Length > 0) return "rid:" + string.Join(".", rid);
        }
        catch { }
        return $"idx:{index}:{info.Role}:{info.Name}:{info.AutomationId}:{info.Rect[0]},{info.Rect[1]}";
    }

    private static bool TryCachedPattern(AutomationElement e, AutomationPattern pattern, out object? value)
    {
        value = null;
        try { return e.TryGetCachedPattern(pattern, out value) && value != null; }
        catch { return false; }
    }

    // ---------- Pattern operations (executed on UIA worker) ----------
    public bool HasPattern(UiElementInfo el, AutomationPattern pattern) => Run(() =>
    {
        try { return el.Native != null && el.Native.TryGetCurrentPattern(pattern, out _); }
        catch { return false; }
    }, 1500);

    public void Invoke(UiElementInfo el) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        var p = (InvokePattern)el.Native.GetCurrentPattern(InvokePattern.Pattern);
        p.Invoke();
        return true;
    }, 800);

    public void SetValue(UiElementInfo el, string text) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        var p = (ValuePattern)el.Native.GetCurrentPattern(ValuePattern.Pattern);
        if (p.Current.IsReadOnly) throw new CuaException("READ_ONLY", "Element is read-only.");
        p.SetValue(text);
        return true;
    }, 4000);

    public void Toggle(UiElementInfo el) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        ((TogglePattern)el.Native.GetCurrentPattern(TogglePattern.Pattern)).Toggle();
        return true;
    }, 2500);

    public void Select(UiElementInfo el) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        ((SelectionItemPattern)el.Native.GetCurrentPattern(SelectionItemPattern.Pattern)).Select();
        return true;
    }, 2500);

    public void Expand(UiElementInfo el) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        ((ExpandCollapsePattern)el.Native.GetCurrentPattern(ExpandCollapsePattern.Pattern)).Expand();
        return true;
    }, 2500);

    public void Collapse(UiElementInfo el) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        ((ExpandCollapsePattern)el.Native.GetCurrentPattern(ExpandCollapsePattern.Pattern)).Collapse();
        return true;
    }, 2500);

    public void ScrollIntoView(UiElementInfo el) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        ((ScrollItemPattern)el.Native.GetCurrentPattern(ScrollItemPattern.Pattern)).ScrollIntoView();
        return true;
    }, 2500);

    public void Focus(UiElementInfo el) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        el.Native.SetFocus();
        return true;
    }, 2500);

    public bool Scroll(UiElementInfo el, string direction, int amount) => Run(() =>
    {
        if (el.Native == null) throw new CuaException("ELEMENT_GONE", "Element no longer has a live UI Automation reference.");
        var p = (ScrollPattern)el.Native.GetCurrentPattern(ScrollPattern.Pattern);
        bool vertical = direction is "down" or "up";
        bool positive = direction is "down" or "right";
        if (vertical && !p.Current.VerticallyScrollable) return false;
        if (!vertical && !p.Current.HorizontallyScrollable) return false;
        int steps = Math.Clamp(Math.Abs(amount), 1, 12);
        ScrollAmount amt = steps >= 3 ? ScrollAmount.LargeIncrement : ScrollAmount.SmallIncrement;
        bool moved = false;
        for (int i = 0; i < steps; i++)
        {
            try
            {
                if (vertical) p.Scroll(ScrollAmount.NoAmount, positive ? amt : (amt == ScrollAmount.LargeIncrement ? ScrollAmount.LargeDecrement : ScrollAmount.SmallDecrement));
                else p.Scroll(positive ? amt : (amt == ScrollAmount.LargeIncrement ? ScrollAmount.LargeDecrement : ScrollAmount.SmallDecrement), ScrollAmount.NoAmount);
                moved = true;
            }
            catch (InvalidOperationException) { break; }
            catch (ElementNotAvailableException) { break; }
        }
        return moved;
    }, 3500);
}
