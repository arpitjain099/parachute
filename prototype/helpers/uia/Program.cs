// Program.cs - stdio transport and JSON-RPC 2.0 / MCP dispatch for va-uia.exe.
//
// This is the wire layer. It implements exactly what prototype/ui_control.py's McpStdio
// client assumes (see docs/windows/uia-contract.md, sections 1 and 5):
//
//   * newline delimited JSON-RPC 2.0, one single line object per line, no Content-Length
//     framing. Every response we emit is one line, flushed immediately.
//   * stdout carries ONLY protocol lines. All logging goes to stderr, which the client
//     appends to LOG_DIR/mac-cua.log. A non JSON line on stdout would be silently skipped
//     by the client, so we never print one.
//   * the initialize handshake answered within 30 s, then notifications/initialized
//     accepted as a notification (no reply).
//   * any inbound request we do not recognise but that carries an id gets a reply, so the
//     client never blocks waiting on us.
//   * every tools/call returns within 60 s. We bound each call with a worker thread and a
//     hard timeout, returning isError rather than hanging (contract section 5).
//
// The client is strictly serial (one request at a time under a lock), so we handle one
// line at a time and never pipeline.

using System.IO;
using System.Text;
using System.Text.Json;

namespace VaUia;

internal static class Program
{
    // The contract quotes this exact protocol version string (ui_control.py:141).
    private const string ProtocolVersion = "2025-06-18";

    // Leave headroom under the client's 60 s tools/call timeout so our error line still
    // arrives before the client gives up (contract section 5).
    private static readonly TimeSpan CallBudget = TimeSpan.FromSeconds(55);

    private static TextWriter _log = Console.Error;
    private static StreamWriter _out = null!;

    // MTA is the recommended apartment for the UI Automation client. Worker threads from
    // the thread pool are MTA too, so the cross thread element handoff in UiaBridge is safe.
    [MTAThread]
    private static int Main()
    {
        // Bind raw UTF-8 streams. bufsize=1 on the Python side means it wants prompt lines;
        // we AutoFlush every write to match.
        var stdout = Console.OpenStandardOutput();
        _out = new StreamWriter(stdout, new UTF8Encoding(false)) { AutoFlush = false };

        var stdin = Console.OpenStandardInput();
        using var reader = new StreamReader(stdin, new UTF8Encoding(false));

        // MAC_CUA_SCREENSHOTS=0 and PYINSTALLER_RESET_ENVIRONMENT=1 are set by the client's
        // _child_env (ui_control.py:123-128). They are mac-cua / PyInstaller specific. We
        // never take screenshots regardless, so we only log that we saw the text only intent.
        var shots = Environment.GetEnvironmentVariable("MAC_CUA_SCREENSHOTS");
        Log($"va-uia starting. MAC_CUA_SCREENSHOTS={shots ?? "(unset)"}; text only, no screen capture.");

        var bridge = new UiaBridge(Log);

        string? line;
        while ((line = reader.ReadLine()) != null)
        {
            if (line.Length == 0)
                continue;

            JsonDocument doc;
            try
            {
                doc = JsonDocument.Parse(line);
            }
            catch (JsonException)
            {
                // A non JSON line is not something the client would send; skip it the same
                // way the client skips our non JSON output.
                Log("skipped non JSON input line");
                continue;
            }

            using (doc)
            {
                try
                {
                    Dispatch(doc.RootElement, bridge);
                }
                catch (Exception ex)
                {
                    // Never let one bad request kill the process; the client restarts us on
                    // death but staying alive keeps the session smooth.
                    Log("dispatch error: " + ex);
                }
            }
        }

        Log("stdin closed, exiting");
        return 0;
    }

    private static void Dispatch(JsonElement msg, UiaBridge bridge)
    {
        var method = msg.TryGetProperty("method", out var mEl) && mEl.ValueKind == JsonValueKind.String
            ? mEl.GetString()
            : null;

        var hasId = msg.TryGetProperty("id", out var idEl) &&
                    idEl.ValueKind != JsonValueKind.Null &&
                    idEl.ValueKind != JsonValueKind.Undefined;

        if (method == null)
        {
            // A message with no method and an id is a response to a request we issued. We
            // never depend on those (the client answers any helper request with result {}),
            // so there is nothing to do.
            return;
        }

        switch (method)
        {
            case "initialize":
                if (hasId)
                    WriteResult(idEl, InitializeResult());
                break;

            case "notifications/initialized":
            case "initialized":
                // Notification, no id, no reply.
                break;

            case "ping":
                if (hasId)
                    WriteResult(idEl, EmptyObject());
                break;

            case "tools/list":
                // Optional and unused by the client, but answering is good hygiene.
                if (hasId)
                    WriteResult(idEl, ToolsListResult());
                break;

            case "tools/call":
                if (hasId)
                    HandleToolCall(idEl, msg, bridge);
                break;

            default:
                // Unknown request: reply so the client is never left waiting. Notifications
                // (no id) are simply ignored.
                if (hasId)
                    WriteError(idEl, -32601, $"method not found: {method}");
                break;
        }
    }

    private static void HandleToolCall(JsonElement id, JsonElement msg, UiaBridge bridge)
    {
        string toolName = "(unknown)";
        try
        {
            if (!msg.TryGetProperty("params", out var pars) || pars.ValueKind != JsonValueKind.Object)
            {
                WriteToolResult(id, "tools/call missing params", isError: true);
                return;
            }

            toolName = pars.TryGetProperty("name", out var nEl) && nEl.ValueKind == JsonValueKind.String
                ? nEl.GetString() ?? ""
                : "";

            // Copy arguments out of the JsonDocument before it is disposed by the caller.
            var args = pars.TryGetProperty("arguments", out var aEl) && aEl.ValueKind == JsonValueKind.Object
                ? ToolArgs.From(aEl)
                : new ToolArgs();

            ToolResult result = RunBounded(() => bridge.Call(toolName, args), toolName);
            WriteToolResult(id, result.Text, result.IsError);
        }
        catch (Exception ex)
        {
            Log($"tool {toolName} threw: {ex}");
            WriteToolResult(id, $"{toolName} failed: {ex.Message}", isError: true);
        }
    }

    // Run a tool on a worker thread and give up after CallBudget so we never block the
    // transport past the client's 60 s window. If it overruns we abandon the worker (a UIA
    // COM call cannot be force aborted cleanly) and return an error; the process stays alive.
    private static ToolResult RunBounded(Func<ToolResult> work, string toolName)
    {
        ToolResult captured = ToolResult.Error($"{toolName}: internal error");
        var done = new ManualResetEventSlim(false);

        var t = new Thread(() =>
        {
            try { captured = work(); }
            catch (Exception ex) { captured = ToolResult.Error($"{toolName} failed: {ex.Message}"); }
            finally { done.Set(); }
        })
        { IsBackground = true, Name = $"uia-{toolName}" };
        t.Start();

        if (!done.Wait(CallBudget))
        {
            Log($"tool {toolName} exceeded {CallBudget.TotalSeconds:0}s budget; returning error");
            return ToolResult.Error("The app is not responding. Try again, or pick another window.");
        }
        return captured;
    }

    // ----- response writers -------------------------------------------------------------

    private static void WriteResult(JsonElement id, object result)
    {
        var payload = new Dictionary<string, object?>
        {
            ["jsonrpc"] = "2.0",
            ["id"] = IdValue(id),
            ["result"] = result,
        };
        WriteLine(payload);
    }

    private static void WriteError(JsonElement id, int code, string message)
    {
        var payload = new Dictionary<string, object?>
        {
            ["jsonrpc"] = "2.0",
            ["id"] = IdValue(id),
            ["error"] = new Dictionary<string, object?> { ["code"] = code, ["message"] = message },
        };
        WriteLine(payload);
    }

    // Every tool answer uses the MCP content shape the client concatenates
    // (ui_control.py:206-208): {"content":[{"type":"text","text":...}], "isError":bool}.
    private static void WriteToolResult(JsonElement id, string text, bool isError)
    {
        var result = new Dictionary<string, object?>
        {
            ["content"] = new object[]
            {
                new Dictionary<string, object?> { ["type"] = "text", ["text"] = text },
            },
            ["isError"] = isError,
        };
        WriteResult(id, result);
    }

    private static object InitializeResult() => new Dictionary<string, object?>
    {
        ["protocolVersion"] = ProtocolVersion,
        // The client discards this body beyond checking it is not an error, but declaring a
        // tools capability and serverInfo is correct MCP hygiene.
        ["capabilities"] = new Dictionary<string, object?> { ["tools"] = new Dictionary<string, object?>() },
        ["serverInfo"] = new Dictionary<string, object?> { ["name"] = "va-uia", ["version"] = "0.1" },
    };

    private static object EmptyObject() => new Dictionary<string, object?>();

    private static object ToolsListResult() => new Dictionary<string, object?>
    {
        ["tools"] = UiaBridge.ToolNames.Select(n => (object)new Dictionary<string, object?>
        {
            ["name"] = n,
            ["description"] = "See prototype/ui_control.py UI_SPECS.",
            ["inputSchema"] = new Dictionary<string, object?>
            {
                ["type"] = "object",
                ["properties"] = new Dictionary<string, object?>(),
            },
        }).ToArray(),
    };

    // JSON-RPC ids are echoed back with their original type (number or string).
    private static object? IdValue(JsonElement id) => id.ValueKind switch
    {
        JsonValueKind.Number => id.TryGetInt64(out var l) ? l : id.GetDouble(),
        JsonValueKind.String => id.GetString(),
        _ => null,
    };

    private static readonly object _writeLock = new();

    private static void WriteLine(object payload)
    {
        // JsonSerializer writes compact (no newlines) by default, so one object is one line.
        var json = JsonSerializer.Serialize(payload, JsonOpts);
        lock (_writeLock)
        {
            _out.Write(json);
            _out.Write('\n');
            _out.Flush();
        }
    }

    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        WriteIndented = false,
        // Keep text content readable; do not escape every non ASCII char into \uXXXX.
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    internal static void Log(string s)
    {
        try { _log.WriteLine($"[va-uia] {s}"); _log.Flush(); }
        catch { /* logging must never throw into the transport */ }
    }
}
