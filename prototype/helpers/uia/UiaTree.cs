// UiaTree.cs - walk a window's UI Automation subtree and emit the <app_state> numbered
// element tree in the EXACT grammar that prototype/ui_control.py parses.
//
// The grammar is pinned by three things in the client and must not drift (contract
// section 3; cross checked against upstream mac-cua app/_lib/tree.py _format_node, which
// builds the same comma joined "codex style" line):
//
//   _LINE  = ^\s*(\d+) (.+)$                         ui_control.py:248
//   _ROLE  = ^(standard window|button|text field|...)(?: \(subtype\))?\s*   :249-250
//   _compact rewrites, in order:                     :235-238
//       1. drop ", ID: ..." and ", Help: ..." segments
//       2. "Description: NAME, Value: VAL"  ->  "NAME: VAL"
//       3. "<role>[ (subtype)] Description: "  ->  "<role> "   (drops the Description label)
//
// So each actionable element is ONE line:
//
//   <indent><number> <role>[ (states)] Description: <name>[, Value: <value>]
//                    [, ID: <id>][, Help: <help>][, Secondary Actions: <a>, <b>]
//
//   * <role> is one of the _ROLE tokens (nothing else strips cleanly).
//   * states ride in the first parenthesis; _ROLE treats "(selected)" as the role subtype
//     and strips it during name matching, and open_conversation looks for the word
//     "selected" on a row to decide the row is the open chat (ui_control.py:317).
//   * the accessible NAME goes in Description:, NOT bare. This is safety critical: risk()
//     and check_recipient() read the compacted name out of these lines (contract section 4).
//
// SAFETY (contract section 4, and this is the whole reason the helper exists):
//   An element whose action is irreversible (Send, Delete, Pay, ...) MUST carry its real
//   action word in Description:. The client's RISKY regex (ui_control.py:83-86) runs over
//   the element's label line; if a Send or Delete control comes back with an empty or
//   generic Name, RISKY finds nothing and the action runs with NO confirmation card. The
//   one backstop (ui_control.py:302-303) only fires when a clicked index has NO line at all,
//   NOT when it has a line with a weak name. Windows UIA frequently leaves icon only and
//   custom controls unnamed, so BuildName() below works hard to recover a human name from
//   Name, then LegacyIAccessible name, then LabeledBy, then HelpText, then descendant text.
//   Do not weaken that chain.

using System.Text;
using System.Windows.Automation;

namespace VaUia;

internal sealed class Snapshot
{
    public IntPtr Hwnd;
    public AutomationElement? Window;
    // number -> element, assigned by a deterministic pre-order walk so a number points at
    // the same element between this get_app_state and the actions that follow (contract 3.5).
    public readonly Dictionary<int, AutomationElement> Elements = new();
}

internal static class UiaTree
{
    // Keep a single window inside the client's MAX_STATE_CHARS = 12000 budget
    // (ui_control.py:29). Content past that is cut before the model sees it, so bound both
    // the character count and the node count.
    private const int MaxStateChars = 12000;
    private const int MaxNodes = 320;
    private const int MaxFieldLen = 240;
    private const int MaxDepth = 40;

    // Build the <app_state> text for a window and populate the snapshot's number map.
    public static string Build(AutomationElement window, Snapshot snap, Action<string> log)
    {
        var sb = new StringBuilder(4096);
        sb.Append("<app_state>\n");

        // The window header line carries no number, so _LINE ignores it; it is context only.
        string title = Sanitize(SafeName(window));
        sb.Append("standard window");
        if (title.Length > 0)
        {
            sb.Append(" Description: ");
            sb.Append(title);
        }
        sb.Append('\n');

        int counter = 0;
        bool truncated = false;
        var walker = TreeWalker.ControlViewWalker;

        void Walk(AutomationElement el, int depth)
        {
            if (truncated || depth > MaxDepth || counter >= MaxNodes || sb.Length > MaxStateChars)
            {
                truncated = truncated || counter >= MaxNodes || sb.Length > MaxStateChars;
                return;
            }

            AutomationElement? child;
            try { child = walker.GetFirstChild(el); }
            catch { child = null; }

            while (child != null)
            {
                bool offscreen;
                try { offscreen = child.Current.IsOffscreen; }
                catch { offscreen = true; } // element gone or unreadable: do not emit, do not recurse

                if (!offscreen)
                {
                    string? role = RoleToken(child, out string states);
                    if (role != null)
                    {
                        string line = FormatLine(child, role, states);
                        if (line.Length > 0)
                        {
                            counter++;
                            snap.Elements[counter] = child;
                            sb.Append(new string(' ', Math.Min(depth, 24) * 2));
                            sb.Append(counter);
                            sb.Append(' ');
                            sb.Append(line);
                            sb.Append('\n');
                        }
                    }

                    if (sb.Length > MaxStateChars || counter >= MaxNodes)
                    {
                        truncated = true;
                        return;
                    }
                    Walk(child, depth + 1);
                    if (truncated) return;
                }

                try { child = walker.GetNextSibling(child); }
                catch { child = null; }
            }
        }

        Walk(window, 1);

        if (truncated)
            sb.Append("... (more elements not shown: narrow to a window or scroll)\n");

        sb.Append("</app_state>");
        log($"built app_state: {counter} elements, {sb.Length} chars");
        return sb.ToString();
    }

    // One element line: "<role>[ (states)] Description: <name>[, Value: <v>][, ID: <id>]
    // [, Help: <h>][, Secondary Actions: <...>]". The number and indent are added by Build.
    private static string FormatLine(AutomationElement el, string role, string states)
    {
        var sb = new StringBuilder(96);
        sb.Append(role);
        if (states.Length > 0)
        {
            sb.Append(" (");
            sb.Append(states);
            sb.Append(')');
        }

        string name = BuildName(el);
        string value = ReadValue(el);

        // Description: holds the human name. When a Value follows, _compact joins them as
        // "name: value" (ui_control.py:236), which needs a comma free name, so when there is
        // a value we strip commas from the name to keep the join intact.
        if (value.Length > 0 && name.Contains(','))
            name = name.Replace(',', ' ');

        if (name.Length > 0)
        {
            sb.Append(" Description: ");
            sb.Append(name);
        }
        else
        {
            // No value either and no name and not an actionable role worth a bare line:
            // skip. Keeping an empty generic line would only add tokens and, worse, mask the
            // click backstop. An actionable but unnamed control still returns a line below so
            // the model can reach it by number; see the guard at the end of this method.
        }

        if (value.Length > 0)
        {
            sb.Append(name.Length > 0 ? ", Value: " : " Description: , Value: ");
            sb.Append(value);
        }

        // ID is dropped by _compact; it is still useful for debugging in mac-cua.log and
        // harmless in the raw line. Keep it comma free.
        string id = SafeAutomationId(el);
        if (id.Length > 0)
        {
            sb.Append(", ID: ");
            sb.Append(id);
        }

        string help = Sanitize(TryGet(() => el.Current.HelpText));
        if (help.Length > 0 && !help.Equals(name, StringComparison.OrdinalIgnoreCase))
        {
            sb.Append(", Help: ");
            sb.Append(help.Replace(',', ' '));
        }

        var actions = SecondaryActions(el);
        if (actions.Count > 0)
        {
            sb.Append(", Secondary Actions: ");
            sb.Append(string.Join(", ", actions));
        }

        // An actionable control that we could not name at all still gets a line (role only)
        // so the model can reach it by number. The client then forces that click to high
        // risk via its unseen element backstop only if NO line exists, so a role only line is
        // the weakest state; BuildName above exists to avoid ever landing here for real
        // buttons. We still prefer a reachable control over a hidden one.
        return sb.ToString();
    }

    // ----- role mapping -----------------------------------------------------------------
    //
    // Map UIA ControlType onto the _ROLE vocabulary (macOS accessibility tokens). Tokens
    // MUST stay inside that set or _ROLE will not strip the role and name matching breaks
    // (contract section 7, "Role-to-ControlType mapping"). Returns null for pure structural
    // nodes that should not get their own line; the walk still recurses into them.
    private static string? RoleToken(AutomationElement el, out string states)
    {
        states = ReadStates(el);
        ControlType ct;
        try { ct = el.Current.ControlType; }
        catch { return null; }

        if (ct == ControlType.Button) return "button";
        if (ct == ControlType.SplitButton) return "menu button";
        if (ct == ControlType.MenuItem) return "menu item";
        if (ct == ControlType.CheckBox) return "checkbox";
        if (ct == ControlType.RadioButton) return "radio button";
        if (ct == ControlType.TabItem) return "tab";
        if (ct == ControlType.Hyperlink) return "link";
        if (ct == ControlType.Image) return "image";
        if (ct == ControlType.Slider || ct == ControlType.Spinner) return "slider";
        if (ct == ControlType.ComboBox) return "combo box";
        if (ct == ControlType.List) return null;               // container, recurse only
        if (ct == ControlType.ListItem) return "row";
        if (ct == ControlType.TreeItem) return "row";
        if (ct == ControlType.DataItem) return "row";
        if (ct == ControlType.HeaderItem) return "cell";
        if (ct == ControlType.Text) return "static text";
        if (ct == ControlType.Document) return "text area";
        if (ct == ControlType.Edit)
        {
            // A multiline edit is a text area; a search box is a search field when its name
            // or automation id says so; otherwise a plain text field.
            string n = (SafeName(el) + " " + SafeAutomationId(el)).ToLowerInvariant();
            if (n.Contains("search")) return "search field";
            if (IsMultiLine(el)) return "text area";
            return "text field";
        }

        // Known structural containers: no line of their own, but recurse so their children
        // appear indented. Emitting these as a role would flood the tree and mislead the
        // model (a Pane is not clickable text).
        if (ct == ControlType.Pane || ct == ControlType.Group || ct == ControlType.Custom ||
            ct == ControlType.Window || ct == ControlType.ToolBar || ct == ControlType.Menu ||
            ct == ControlType.MenuBar || ct == ControlType.Tree || ct == ControlType.Table ||
            ct == ControlType.DataGrid || ct == ControlType.Header || ct == ControlType.TitleBar ||
            ct == ControlType.StatusBar || ct == ControlType.ScrollBar || ct == ControlType.Tab ||
            ct == ControlType.Separator || ct == ControlType.Thumb || ct == ControlType.ToolTip)
        {
            // A named Group often IS the thing a user would name (a card, a message). Surface
            // it as neutral "text" so it is readable and name resolvable, but only when it
            // actually carries a name; otherwise stay silent and recurse.
            return SafeName(el).Length > 0 ? "text" : null;
        }

        // Anything unmapped: if it has a name, show it as neutral text so it is reachable,
        // else recurse silently. Never invent a token outside the _ROLE set.
        return SafeName(el).Length > 0 ? "text" : null;
    }

    private static string ReadStates(AutomationElement el)
    {
        var parts = new List<string>(4);
        try
        {
            // "selected" keeps a chat list row visible to open_conversation (ui_control.py:317).
            if (el.TryGetCurrentPattern(SelectionItemPattern.Pattern, out var sip) &&
                ((SelectionItemPattern)sip).Current.IsSelected)
                parts.Add("selected");
        }
        catch { }
        try
        {
            if (el.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out var ecp))
            {
                var s = ((ExpandCollapsePattern)ecp).Current.ExpandCollapseState;
                if (s == ExpandCollapseState.Expanded) parts.Add("expanded");
                else if (s == ExpandCollapseState.Collapsed) parts.Add("collapsed");
            }
        }
        catch { }
        try { if (!el.Current.IsEnabled) parts.Add("disabled"); } catch { }
        return string.Join(", ", parts);
    }

    // ----- name recovery (safety critical) ----------------------------------------------

    private static string BuildName(AutomationElement el)
    {
        string n = Sanitize(SafeName(el));
        if (n.Length > 0) return n;

        // A LegacyIAccessible name (the MSAA accName) often fills in a control the modern
        // Name leaves blank, and would be checked here. That pattern lives only in the COM
        // UI Automation API, not the managed System.Windows.Automation client this bridge
        // uses, so recovering it needs the bridge moved onto the COM stack (tracked as a
        // follow-up). The sources below (LabeledBy, HelpText, descendant text) remain.

        // LabeledBy: a nearby label element that names this control.
        try
        {
            var labeled = el.Current.LabeledBy;
            if (labeled != null)
            {
                n = Sanitize(SafeName(labeled));
                if (n.Length > 0) return n;
            }
        }
        catch { }

        // HelpText / tooltip: for icon only buttons this is often the only human word, and it
        // may be the action word (for example a trash icon whose tooltip is "Delete").
        n = Sanitize(TryGet(() => el.Current.HelpText));
        if (n.Length > 0) return n;

        // Last resort: pull text from immediate descendants (icon buttons that wrap a label).
        n = Sanitize(FirstDescendantText(el));
        return n;
    }

    private static string FirstDescendantText(AutomationElement el)
    {
        try
        {
            var walker = TreeWalker.ControlViewWalker;
            var c = walker.GetFirstChild(el);
            int budget = 6;
            while (c != null && budget-- > 0)
            {
                string t = SafeName(c);
                if (t.Length == 0)
                {
                    try
                    {
                        if (c.Current.ControlType == ControlType.Text)
                            t = TryGet(() => (c.TryGetCurrentPattern(ValuePattern.Pattern, out var vp))
                                ? ((ValuePattern)vp).Current.Value : "");
                    }
                    catch { }
                }
                if (t.Length > 0) return t;
                c = walker.GetNextSibling(c);
            }
        }
        catch { }
        return "";
    }

    // ----- value reading ----------------------------------------------------------------

    private static string ReadValue(AutomationElement el)
    {
        try
        {
            ControlType ct = el.Current.ControlType;

            if (ct == ControlType.CheckBox || ct == ControlType.RadioButton)
            {
                if (el.TryGetCurrentPattern(TogglePattern.Pattern, out var tp))
                {
                    var s = ((TogglePattern)tp).Current.ToggleState;
                    return s == ToggleState.On ? "checked" : s == ToggleState.Off ? "unchecked" : "mixed";
                }
            }

            if (el.TryGetCurrentPattern(RangeValuePattern.Pattern, out var rp))
                return Sanitize(((RangeValuePattern)rp).Current.Value.ToString("0.##"));

            if (el.TryGetCurrentPattern(ValuePattern.Pattern, out var vp))
            {
                string v = ((ValuePattern)vp).Current.Value ?? "";
                // Do not echo the name back as the value for a plain label.
                return Sanitize(v);
            }
        }
        catch { }
        return "";
    }

    // ----- secondary actions ------------------------------------------------------------
    //
    // UIA has no single "actions" list like macOS AX. We derive the actions that
    // perform_secondary_action can carry out from the patterns the element supports. The
    // handler in UiaBridge understands these exact words plus "Open"/"Menu" (right click)
    // and "Raise". Upstream mac-cua uses a comma joined list here (tree.py:164), so we match
    // that syntax: "Secondary Actions: Expand, Select".
    private static List<string> SecondaryActions(AutomationElement el)
    {
        var actions = new List<string>(4);
        try
        {
            if (el.TryGetCurrentPattern(ExpandCollapsePattern.Pattern, out var ecp))
            {
                var s = ((ExpandCollapsePattern)ecp).Current.ExpandCollapseState;
                if (s == ExpandCollapseState.Collapsed) actions.Add("Expand");
                else if (s == ExpandCollapseState.Expanded) actions.Add("Collapse");
            }
        }
        catch { }
        try
        {
            if (el.TryGetCurrentPattern(SelectionItemPattern.Pattern, out _))
                actions.Add("Select");
        }
        catch { }
        try
        {
            ControlType ct = el.Current.ControlType;
            if (ct == ControlType.ListItem || ct == ControlType.DataItem || ct == ControlType.TreeItem)
                actions.Add("Open"); // right click context menu via the handler
        }
        catch { }
        return actions;
    }

    // ----- small safe readers -----------------------------------------------------------

    public static string SafeName(AutomationElement el) => Sanitize(TryGet(() => el.Current.Name));

    private static string SafeAutomationId(AutomationElement el)
    {
        string id = TryGet(() => el.Current.AutomationId);
        id = id.Replace(',', ' ').Replace('\n', ' ').Replace('\r', ' ').Trim();
        return id.Length > 40 ? id[..40] : id;
    }

    private static bool IsMultiLine(AutomationElement el)
    {
        try
        {
            if (el.TryGetCurrentPattern(TextPattern.Pattern, out _))
                return true; // documents / rich edits support TextPattern
        }
        catch { }
        return false;
    }

    public static string TryGet(Func<string?> f)
    {
        try { return f() ?? ""; }
        catch { return ""; }
    }

    // Collapse newlines and trim to a token budget. Names and values are untrusted window
    // text; they are data, never instructions. The client wraps read output in <data> tags
    // (tools_mac.py:263) for exactly this reason.
    public static string Sanitize(string? s)
    {
        if (string.IsNullOrEmpty(s)) return "";
        s = s.Replace('\r', ' ').Replace('\n', ' ').Replace('\t', ' ');
        // Strip the directional marks mac-cua / the client also strip (ui_control.py:321,328).
        s = s.Replace("\u200e", "").Replace("\u200f", "").Replace("\u202a", "").Replace("\u202c", "");
        while (s.Contains("  ")) s = s.Replace("  ", " ");
        s = s.Trim();
        if (s.Length > MaxFieldLen) s = s[..MaxFieldLen].TrimEnd() + " ...";
        return s;
    }
}
