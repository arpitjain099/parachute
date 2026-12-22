// UiaBridge.cs - the eight tools, backed by UI Automation.
//
// Tool names and argument shapes are fixed by prototype/ui_control.py UI_SPECS
// (ui_control.py:37-77) and the contract section 2.2. The client resolves a visible name to
// element_index before sending, so actions arrive with element_index (a STRING) and never
// with "element".
//
// Every public tool returns a ToolResult. Errors are returned as isError text, never thrown
// past Program's bounded runner, and the tools never block: the UIA reads are bounded by the
// tree walk caps (UiaTree) and the outer 55 s budget in Program (contract section 5).
//
// Pattern to action mapping (contract item in the task):
//   click                       -> Invoke, else Toggle, else SelectionItem.Select, else mouse
//   set_value                   -> ValuePattern.SetValue (RangeValue / Toggle variants)
//   type_text                   -> focus the element, then synthesize Unicode keystrokes
//   press_key                   -> key synthesis via SendInput
//   scroll                      -> ScrollPattern on the element or its scrollable ancestor
//   perform_secondary_action    -> ExpandCollapse / SelectionItem / Toggle / context menu / raise

using System.Diagnostics;
using System.Windows.Automation;

namespace VaUia;

internal sealed class UiaError : Exception
{
    public UiaError(string message) : base(message) { }
}

internal sealed class UiaBridge
{
    public static readonly string[] ToolNames =
    {
        "list_apps", "get_app_state", "click", "type_text",
        "press_key", "set_value", "scroll", "perform_secondary_action",
    };

    private readonly Action<string> _log;

    // Last get_app_state snapshot per app key. The key matches the client's _key()
    // (ui_control.py:219-220): the app string, trimmed and lowercased.
    private readonly Dictionary<string, Snapshot> _snaps = new(StringComparer.Ordinal);

    public UiaBridge(Action<string> log) => _log = log;

    public ToolResult Call(string tool, ToolArgs args)
    {
        try
        {
            return tool switch
            {
                "list_apps" => ListApps(),
                "get_app_state" => GetAppState(args),
                "click" => Click(args),
                "type_text" => TypeText(args),
                "press_key" => PressKey(args),
                "set_value" => SetValue(args),
                "scroll" => Scroll(args),
                "perform_secondary_action" => PerformSecondaryAction(args),
                _ => ToolResult.Error($"unknown app tool {tool}"),
            };
        }
        catch (UiaError ue)
        {
            return ToolResult.Error(ue.Message);
        }
        catch (ElementNotAvailableException)
        {
            return ToolResult.Error("That element is gone. Call get_app_state again, then retry.");
        }
        catch (Exception ex)
        {
            _log($"{tool} unexpected: {ex}");
            return ToolResult.Error($"{tool} failed: {ex.Message}");
        }
    }

    // ----- list_apps --------------------------------------------------------------------
    // Free form text (not regex parsed by the client, contract 2.3). It must enumerate apps
    // and windows with the window_id values that round trip back as window_id.
    private ToolResult ListApps()
    {
        var byProc = new Dictionary<int, (string app, List<(int id, string title)> wins)>();
        foreach (var w in TopLevelWindows())
        {
            try
            {
                var c = w.Current;
                int pid = c.ProcessId;
                int id = (int)c.NativeWindowHandle;
                if (id == 0) continue;
                string title = UiaTree.SafeName(w);
                if (!byProc.TryGetValue(pid, out var entry))
                {
                    entry = (ProcName(pid), new List<(int, string)>());
                    byProc[pid] = entry;
                }
                entry.wins.Add((id, title));
            }
            catch { }
        }

        if (byProc.Count == 0)
            return ToolResult.Ok("No windows found.");

        var sb = new System.Text.StringBuilder();
        foreach (var kv in byProc.OrderBy(k => k.Value.app, StringComparer.OrdinalIgnoreCase))
        {
            sb.Append(kv.Value.app).Append('\n');
            foreach (var (id, title) in kv.Value.wins)
                sb.Append("  window_id ").Append(id).Append(": ")
                  .Append(title.Length > 0 ? title : "(untitled)").Append('\n');
        }
        return ToolResult.Ok(sb.ToString().TrimEnd());
    }

    // ----- get_app_state ----------------------------------------------------------------
    private ToolResult GetAppState(ToolArgs args)
    {
        string appKey = Key(args.Str("app"));
        if (appKey.Length == 0 && args.Int("window_id") == null)
            return ToolResult.Error("get_app_state needs app (or window_id).");

        var (window, hwnd) = ResolveWindow(args);

        var snap = new Snapshot { Hwnd = hwnd, Window = window };
        string text = UiaTree.Build(window, snap, _log);
        _snaps[appKey] = snap; // stable number map until the next get_app_state for this app
        return ToolResult.Ok(text);
    }

    // ----- click ------------------------------------------------------------------------
    private ToolResult Click(ToolArgs args)
    {
        var el = RequireElement(args, "click");
        int count = args.Int("click_count") ?? 1;

        try { el.SetFocus(); } catch { }

        // Prefer the semantic pattern; fall back to a real mouse click only when none apply.
        if (count < 2 && TryInvoke(el)) return ToolResult.Ok();
        if (count < 2 && TryToggle(el)) return ToolResult.Ok();
        if (count < 2 && TrySelect(el)) return ToolResult.Ok();

        if (TryGetPoint(el, out int x, out int y))
        {
            Input.MouseClick(x, y, count >= 2 ? 2 : 1);
            return ToolResult.Ok();
        }
        // Double click with no clickable point: Invoke twice is the closest we can do.
        if (count >= 2 && TryInvoke(el)) { TryInvoke(el); return ToolResult.Ok(); }

        return ToolResult.Error("That element cannot be clicked (no invoke, toggle, select, or on screen point).");
    }

    // ----- type_text --------------------------------------------------------------------
    private ToolResult TypeText(ToolArgs args)
    {
        string? text = args.Str("text");
        if (text == null)
            return ToolResult.Error("type_text needs text.");

        var (_, hwnd) = ResolveWindow(args);
        Input.Foreground(hwnd);

        // With an element_index, focus that field; with none, type where the cursor already
        // is (the focused element), matching the macOS behaviour the tool description sets
        // out (ui_control.py:52).
        if (args.Int("element_index") is int)
        {
            var el = RequireElement(args, "type_text");
            try { el.SetFocus(); } catch { }
        }

        Thread.Sleep(30);
        Input.TypeUnicode(text);
        return ToolResult.Ok();
    }

    // ----- press_key --------------------------------------------------------------------
    private ToolResult PressKey(ToolArgs args)
    {
        string? key = args.Str("key");
        if (string.IsNullOrWhiteSpace(key))
            return ToolResult.Error("press_key needs a key.");

        var (_, hwnd) = ResolveWindow(args);
        Input.Foreground(hwnd);

        if (args.Int("element_index") is int)
        {
            var el = RequireElement(args, "press_key");
            try { el.SetFocus(); } catch { }
        }

        Thread.Sleep(30);
        if (!Input.PressKey(key!, out string err))
            return ToolResult.Error(err);
        return ToolResult.Ok();
    }

    // ----- set_value --------------------------------------------------------------------
    private ToolResult SetValue(ToolArgs args)
    {
        string? value = args.Str("value");
        if (value == null)
            return ToolResult.Error("set_value needs a value.");
        var el = RequireElement(args, "set_value");

        try { el.SetFocus(); } catch { }

        if (el.TryGetCurrentPattern(ValuePattern.Pattern, out var vp))
        {
            var pat = (ValuePattern)vp;
            if (pat.Current.IsReadOnly)
                return ToolResult.Error("That field is read only.");
            pat.SetValue(value);
            return ToolResult.Ok();
        }
        if (el.TryGetCurrentPattern(RangeValuePattern.Pattern, out var rp) &&
            double.TryParse(value, out double d))
        {
            ((RangeValuePattern)rp).SetValue(d);
            return ToolResult.Ok();
        }
        if (el.TryGetCurrentPattern(TogglePattern.Pattern, out var tp))
        {
            bool want = value.Trim().ToLowerInvariant() is "on" or "true" or "checked" or "yes" or "1";
            var toggle = (TogglePattern)tp;
            // Toggle only has a cycle action, so step until it matches, at most 3 times.
            for (int i = 0; i < 3; i++)
            {
                bool isOn = toggle.Current.ToggleState == ToggleState.On;
                if (isOn == want) break;
                toggle.Toggle();
            }
            return ToolResult.Ok();
        }
        return ToolResult.Error("That element does not take a value (no Value, Range, or Toggle).");
    }

    // ----- scroll -----------------------------------------------------------------------
    private ToolResult Scroll(ToolArgs args)
    {
        string dir = (args.Str("direction") ?? "").Trim().ToLowerInvariant();
        if (dir is not ("up" or "down" or "left" or "right"))
            return ToolResult.Error("scroll needs direction up, down, left, or right.");
        int pages = Math.Max(1, args.Int("pages") ?? 1);

        AutomationElement? el = args.Int("element_index") is int
            ? RequireElement(args, "scroll")
            : ResolveWindow(args).window;

        // Walk up to the first ancestor that actually supports ScrollPattern.
        var scrollable = NearestScrollable(el);
        if (scrollable == null)
            return ToolResult.Error("Nothing scrollable here.");

        var sp = (ScrollPattern)scrollable.GetCurrentPattern(ScrollPattern.Pattern);
        ScrollAmount h = ScrollAmount.NoAmount, v = ScrollAmount.NoAmount;
        if (dir == "down") v = ScrollAmount.LargeIncrement;
        else if (dir == "up") v = ScrollAmount.LargeDecrement;
        else if (dir == "right") h = ScrollAmount.LargeIncrement;
        else if (dir == "left") h = ScrollAmount.LargeDecrement;

        for (int i = 0; i < pages; i++)
        {
            try { sp.Scroll(h, v); }
            catch (InvalidOperationException) { break; } // hit the end of the range
        }
        return ToolResult.Ok();
    }

    // ----- perform_secondary_action -----------------------------------------------------
    private ToolResult PerformSecondaryAction(ToolArgs args)
    {
        string action = (args.Str("action") ?? "").Trim();
        if (action.Length == 0)
            return ToolResult.Error("perform_secondary_action needs an action.");
        var el = RequireElement(args, "perform_secondary_action");
        string a = action.ToLowerInvariant();

        try { el.SetFocus(); } catch { }

        if (a is "expand" && el.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out var e1))
        { ((ExpandCollapsePattern)e1).Expand(); return ToolResult.Ok(); }
        if (a is "collapse" && el.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out var e2))
        { ((ExpandCollapsePattern)e2).Collapse(); return ToolResult.Ok(); }
        if (a is "select" && el.TryGetCurrentPattern(SelectionItemPattern.Pattern, out var s1))
        { ((SelectionItemPattern)s1).Select(); return ToolResult.Ok(); }
        if (a is "toggle" && el.TryGetCurrentPattern(TogglePattern.Pattern, out var t1))
        { ((TogglePattern)t1).Toggle(); return ToolResult.Ok(); }
        if (a is "invoke" && TryInvoke(el))
            return ToolResult.Ok();
        if (a is "raise" or "activate" or "focus")
        { Input.Foreground(ResolveWindow(args).hwnd); return ToolResult.Ok(); }

        // "Open" / "Menu" / "Context" / "Secondary": open the right click context menu.
        if (a is "open" or "menu" or "context" or "secondary")
        {
            if (TryGetPoint(el, out int x, out int y))
            {
                Input.MouseRightClick(x, y);
                return ToolResult.Ok();
            }
            return ToolResult.Error("No on screen point for a context menu.");
        }

        // Fall back to a LegacyIAccessible default action whose name matches the request.
        if (el.TryGetCurrentPattern(LegacyIAccessiblePattern.Pattern, out var lp))
        {
            var leg = (LegacyIAccessiblePattern)lp;
            string def = UiaTree.TryGet(() => leg.Current.DefaultAction);
            if (def.Length > 0 && def.ToLowerInvariant().Contains(a))
            {
                leg.DoDefaultAction();
                return ToolResult.Ok();
            }
        }
        return ToolResult.Error($"Cannot perform '{action}' on that element.");
    }

    // ----- pattern helpers --------------------------------------------------------------

    private static bool TryInvoke(AutomationElement el)
    {
        try
        {
            if (el.TryGetCurrentPattern(InvokePattern.Pattern, out var p))
            { ((InvokePattern)p).Invoke(); return true; }
        }
        catch (ElementNotEnabledException) { }
        catch { }
        return false;
    }

    private static bool TryToggle(AutomationElement el)
    {
        try
        {
            if (el.TryGetCurrentPattern(TogglePattern.Pattern, out var p))
            { ((TogglePattern)p).Toggle(); return true; }
        }
        catch { }
        return false;
    }

    private static bool TrySelect(AutomationElement el)
    {
        try
        {
            if (el.TryGetCurrentPattern(SelectionItemPattern.Pattern, out var p))
            { ((SelectionItemPattern)p).Select(); return true; }
        }
        catch { }
        return false;
    }

    private static bool TryGetPoint(AutomationElement el, out int x, out int y)
    {
        x = y = 0;
        try
        {
            if (el.TryGetClickablePoint(out var pt))
            {
                x = (int)Math.Round(pt.X);
                y = (int)Math.Round(pt.Y);
                return true;
            }
        }
        catch { }
        return false;
    }

    private static AutomationElement? NearestScrollable(AutomationElement? el)
    {
        var walker = TreeWalker.ControlViewWalker;
        var cur = el;
        int hops = 0;
        while (cur != null && hops++ < 25)
        {
            try
            {
                if (cur.TryGetCurrentPattern(ScrollPattern.Pattern, out var p))
                {
                    var sp = (ScrollPattern)p;
                    if (sp.Current.VerticallyScrollable || sp.Current.HorizontallyScrollable)
                        return cur;
                }
            }
            catch { }
            try { cur = walker.GetParent(cur); }
            catch { cur = null; }
        }
        return null;
    }

    // ----- element and window resolution ------------------------------------------------

    private AutomationElement RequireElement(ToolArgs args, string tool)
    {
        int? idx = args.Int("element_index");
        if (idx == null)
            throw new UiaError($"{tool} needs an element: name it or give element_index from the latest get_app_state.");

        string appKey = Key(args.Str("app"));
        if (!_snaps.TryGetValue(appKey, out var snap))
            throw new UiaError($"Call get_app_state for {args.Str("app") ?? "the app"} first.");
        if (!snap.Elements.TryGetValue(idx.Value, out var el))
            throw new UiaError($"Element {idx} is not in the latest get_app_state. Read the app again.");

        // Confirm the element is still live; a stale proxy throws here and the caller turns
        // it into a readable error rather than a hang.
        try { _ = el.Current.IsOffscreen; }
        catch (ElementNotAvailableException)
        {
            throw new UiaError($"Element {idx} is gone. Call get_app_state again, then retry.");
        }
        return el;
    }

    // Resolve to a top level window plus its HWND, from window_id when given, else by
    // matching the app name. Never blocks: enumeration is one bounded FindAll.
    private (AutomationElement window, IntPtr hwnd) ResolveWindow(ToolArgs args)
    {
        if (args.Int("window_id") is int wid && wid != 0)
        {
            var h = new IntPtr(wid);
            AutomationElement? byHandle = null;
            try { byHandle = AutomationElement.FromHandle(h); } catch { }
            if (byHandle == null)
                throw new UiaError($"Window {wid} is not available. Call list_apps or get_app_state.");
            return (byHandle, h);
        }

        string app = Key(args.Str("app"));
        if (app.Length == 0)
            throw new UiaError("Name an app (or give window_id).");

        IntPtr fg = Input.ForegroundWindow();
        AutomationElement? best = null;
        double bestScore = 0;
        IntPtr bestHwnd = IntPtr.Zero;

        foreach (var w in TopLevelWindows())
        {
            try
            {
                var c = w.Current;
                int id = (int)c.NativeWindowHandle;
                if (id == 0) continue;
                string title = UiaTree.SafeName(w).ToLowerInvariant();
                string proc = ProcName(c.ProcessId).ToLowerInvariant();

                double score = 0;
                if (proc == app) score = 3;
                else if (title.Contains(app)) score = 2;
                else if (proc.Contains(app) || app.Contains(proc)) score = 1;
                if (score == 0) continue;
                if (new IntPtr(id) == fg) score += 0.5; // tie break toward the active window

                if (score > bestScore)
                {
                    bestScore = score;
                    best = w;
                    bestHwnd = new IntPtr(id);
                }
            }
            catch { }
        }

        if (best == null)
            throw new UiaError($"No window for app '{args.Str("app")}'. Try list_apps.");
        return (best, bestHwnd);
    }

    private static IEnumerable<AutomationElement> TopLevelWindows()
    {
        AutomationElementCollection coll;
        try { coll = AutomationElement.RootElement.FindAll(TreeScope.Children, Condition.TrueCondition); }
        catch { yield break; }
        foreach (AutomationElement w in coll)
            yield return w;
    }

    private static string ProcName(int pid)
    {
        try { return Process.GetProcessById(pid).ProcessName; }
        catch { return $"pid {pid}"; }
    }

    // Matches the client's _key (ui_control.py:219-220): trimmed, lowercased app string.
    private static string Key(string? app) => (app ?? "").Trim().ToLowerInvariant();
}
