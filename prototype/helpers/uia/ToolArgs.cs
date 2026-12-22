// ToolArgs.cs - typed, defensive access to the arguments object of a tools/call.
//
// The client rewrites arguments with resolve() before sending (ui_control.py:201-204):
// a human facing "element" (visible name) is turned into "element_index", a STRING holding
// the element number (ui_control.py:258, 284; schema _IDX at :33). So the helper never sees
// "element", only "element_index". All other args pass through unchanged. See contract
// section 2.2 for the per tool shapes.

using System.Text.Json;

namespace VaUia;

internal sealed class ToolArgs
{
    private readonly Dictionary<string, JsonElement> _map = new(StringComparer.Ordinal);

    public static ToolArgs From(JsonElement obj)
    {
        var a = new ToolArgs();
        foreach (var prop in obj.EnumerateObject())
            a._map[prop.Name] = prop.Value.Clone(); // clone: the source document is disposed by the caller
        return a;
    }

    public bool Has(string key) => _map.ContainsKey(key);

    public string? Str(string key)
    {
        if (!_map.TryGetValue(key, out var v))
            return null;
        return v.ValueKind switch
        {
            JsonValueKind.String => v.GetString(),
            JsonValueKind.Number => v.ToString(),
            JsonValueKind.True => "true",
            JsonValueKind.False => "false",
            _ => null,
        };
    }

    // element_index arrives as a string (contract 2.2). Accept a JSON number too, for safety.
    public int? Int(string key)
    {
        if (!_map.TryGetValue(key, out var v))
            return null;
        if (v.ValueKind == JsonValueKind.Number && v.TryGetInt32(out var n))
            return n;
        if (v.ValueKind == JsonValueKind.String && int.TryParse(v.GetString(), out var s))
            return s;
        return null;
    }
}

internal readonly struct ToolResult
{
    public string Text { get; }
    public bool IsError { get; }

    private ToolResult(string text, bool isError)
    {
        Text = text;
        IsError = isError;
    }

    // An empty Ok is fine for action tools: the caller substitutes "Done."
    // (tools_mac.py:263). A short confirmation string is also fine.
    public static ToolResult Ok(string text = "") => new(text, false);

    // isError true turns the text into a ToolError shown to the user and model
    // (ui_control.py:207-208). Use it for app not found, element gone, timed out, etc.
    public static ToolResult Error(string text) => new(text, true);
}
