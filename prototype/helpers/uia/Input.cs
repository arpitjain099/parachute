// Input.cs - keyboard and mouse synthesis via Win32 SendInput, plus foreground handling.
//
// Used by type_text, press_key, click, and the context menu path of
// perform_secondary_action. UIA patterns (Invoke, SetValue, ...) are preferred everywhere
// they apply; this is the fallback for raw keystrokes and for controls with no actionable
// pattern.
//
// Key string syntax (contract section 7 leaves this to the helper): modifiers joined with
// '+', the key last, for example "Return", "Tab", "Escape", "ctrl+f", "ctrl+shift+t".
// macOS style "cmd+..." is accepted and mapped to Ctrl, because the tool descriptions in
// ui_control.py were written for macOS and the model may still emit cmd. The client side
// risk gate RISKY_KEYS (ui_control.py:87) matches cmd|command|super|ctrl plus a destructive
// key set, so a destructive chord is escalated before it ever reaches this helper.

using System.Runtime.InteropServices;

namespace VaUia;

internal static class Input
{
    // ----- public API -------------------------------------------------------------------

    public static IntPtr ForegroundWindow() => GetForegroundWindow();

    public static void Foreground(IntPtr hwnd)
    {
        if (hwnd == IntPtr.Zero) return;
        try
        {
            if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
            SetForegroundWindow(hwnd);
            Thread.Sleep(60); // let focus settle before synthesizing input
        }
        catch { }
    }

    public static void TypeUnicode(string text)
    {
        // Send each UTF-16 code unit as a Unicode key event. Surrogate pairs are sent as two
        // units, which is exactly what KEYEVENTF_UNICODE expects.
        foreach (char ch in text)
        {
            if (ch == '\n' || ch == '\r')
            {
                KeyTap(VK_RETURN, false);
                continue;
            }
            SendUnicode(ch);
        }
    }

    public static bool PressKey(string spec, out string error)
    {
        error = "";
        var parts = spec.Split('+', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
        if (parts.Length == 0) { error = "empty key"; return false; }

        var mods = new List<ushort>();
        for (int i = 0; i < parts.Length - 1; i++)
        {
            ushort? m = ModVk(parts[i]);
            if (m == null) { error = $"unknown modifier '{parts[i]}'"; return false; }
            mods.Add(m.Value);
        }

        string keyName = parts[^1];
        if (!KeyVk(keyName, out ushort vk, out bool needShift))
        {
            error = $"unknown key '{keyName}'";
            return false;
        }
        if (needShift && !mods.Contains(VK_SHIFT))
            mods.Add(VK_SHIFT);

        foreach (var m in mods) KeyDown(m);
        KeyDown(vk);
        KeyUp(vk);
        for (int i = mods.Count - 1; i >= 0; i--) KeyUp(mods[i]);
        return true;
    }

    public static void MouseClick(int x, int y, int count)
    {
        SetCursorPos(x, y);
        Thread.Sleep(15);
        for (int i = 0; i < Math.Max(1, count); i++)
        {
            MouseButton(MOUSEEVENTF_LEFTDOWN);
            MouseButton(MOUSEEVENTF_LEFTUP);
            if (count >= 2) Thread.Sleep(20);
        }
    }

    public static void MouseRightClick(int x, int y)
    {
        SetCursorPos(x, y);
        Thread.Sleep(15);
        MouseButton(MOUSEEVENTF_RIGHTDOWN);
        MouseButton(MOUSEEVENTF_RIGHTUP);
    }

    // ----- key tables -------------------------------------------------------------------

    private static ushort? ModVk(string m) => m.ToLowerInvariant() switch
    {
        "ctrl" or "control" or "cmd" or "command" => VK_CONTROL, // macOS cmd maps to Ctrl
        "alt" or "opt" or "option" => VK_MENU,
        "shift" => VK_SHIFT,
        "win" or "super" or "meta" or "windows" => VK_LWIN,
        _ => null,
    };

    private static bool KeyVk(string name, out ushort vk, out bool needShift)
    {
        needShift = false;
        string n = name.ToLowerInvariant();

        switch (n)
        {
            case "return": case "enter": vk = VK_RETURN; return true;
            case "kp_enter": vk = VK_RETURN; return true;
            case "tab": vk = 0x09; return true;
            case "escape": case "esc": vk = 0x1B; return true;
            case "space": vk = 0x20; return true;
            case "backspace": case "back": vk = 0x08; return true;
            case "delete": case "del": vk = 0x2E; return true;
            case "insert": case "ins": vk = 0x2D; return true;
            case "home": vk = 0x24; return true;
            case "end": vk = 0x23; return true;
            case "pageup": case "pgup": vk = 0x21; return true;
            case "pagedown": case "pgdn": vk = 0x22; return true;
            case "up": vk = 0x26; return true;
            case "down": vk = 0x28; return true;
            case "left": vk = 0x25; return true;
            case "right": vk = 0x27; return true;
        }

        if (n.Length >= 2 && n[0] == 'f' && int.TryParse(n[1..], out int fn) && fn >= 1 && fn <= 24)
        {
            vk = (ushort)(0x6F + fn); // VK_F1 = 0x70
            return true;
        }

        if (name.Length == 1)
        {
            short scan = VkKeyScan(name[0]);
            if (scan == -1) { vk = 0; return false; }
            vk = (ushort)(scan & 0xFF);
            needShift = (scan & 0x100) != 0;
            return true;
        }

        vk = 0;
        return false;
    }

    // ----- SendInput plumbing -----------------------------------------------------------

    private static void SendUnicode(char ch)
    {
        var down = NewKeybd(0, ch, KEYEVENTF_UNICODE);
        var up = NewKeybd(0, ch, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP);
        Send(down, up);
    }

    private static void KeyDown(ushort vk) => Send(NewKeybd(vk, '\0', 0));
    private static void KeyUp(ushort vk) => Send(NewKeybd(vk, '\0', KEYEVENTF_KEYUP));
    private static void KeyTap(ushort vk, bool _) { KeyDown(vk); KeyUp(vk); }

    private static void MouseButton(uint flags)
    {
        var inp = new INPUT { type = INPUT_MOUSE };
        inp.U.mi = new MOUSEINPUT { dwFlags = flags };
        Send(inp);
    }

    private static INPUT NewKeybd(ushort vk, char scanChar, uint flags)
    {
        var inp = new INPUT { type = INPUT_KEYBOARD };
        inp.U.ki = new KEYBDINPUT
        {
            wVk = (flags & KEYEVENTF_UNICODE) != 0 ? (ushort)0 : vk,
            wScan = (flags & KEYEVENTF_UNICODE) != 0 ? scanChar : (ushort)0,
            dwFlags = flags,
        };
        return inp;
    }

    private static void Send(params INPUT[] inputs)
    {
        SendInput((uint)inputs.Length, inputs, Marshal.SizeOf<INPUT>());
    }

    // ----- constants --------------------------------------------------------------------

    private const ushort VK_SHIFT = 0x10;
    private const ushort VK_CONTROL = 0x11;
    private const ushort VK_MENU = 0x12;
    private const ushort VK_LWIN = 0x5B;
    private const ushort VK_RETURN = 0x0D;

    private const uint INPUT_MOUSE = 0;
    private const uint INPUT_KEYBOARD = 1;

    private const uint KEYEVENTF_KEYUP = 0x0002;
    private const uint KEYEVENTF_UNICODE = 0x0004;

    private const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    private const uint MOUSEEVENTF_LEFTUP = 0x0004;
    private const uint MOUSEEVENTF_RIGHTDOWN = 0x0008;
    private const uint MOUSEEVENTF_RIGHTUP = 0x0010;

    private const int SW_RESTORE = 9;

    // ----- interop ----------------------------------------------------------------------

    [StructLayout(LayoutKind.Sequential)]
    private struct INPUT
    {
        public uint type;
        public InputUnion U;
    }

    [StructLayout(LayoutKind.Explicit)]
    private struct InputUnion
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
        [FieldOffset(0)] public HARDWAREINPUT hi;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MOUSEINPUT
    {
        public int dx;
        public int dy;
        public uint mouseData;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct KEYBDINPUT
    {
        public ushort wVk;
        public ushort wScan;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct HARDWAREINPUT
    {
        public uint uMsg;
        public ushort wParamL;
        public ushort wParamH;
    }

    [DllImport("user32.dll", SetLastError = true)]
    private static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [DllImport("user32.dll")]
    private static extern short VkKeyScan(char ch);

    [DllImport("user32.dll")]
    private static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    private static extern bool SetCursorPos(int x, int y);
}
