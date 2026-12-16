using System.Drawing;
using System.Text.Json;
using System.Text.Json.Serialization;
using System.Windows.Automation;

namespace OpenCode.Cua;

public static class Json
{
    public static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        PropertyNameCaseInsensitive = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        WriteIndented = false,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };
}

public sealed class RpcRequest
{
    public string Method { get; set; } = "";
    public JsonElement Params { get; set; }
    public string? Session { get; set; }
    public List<string>? ApprovedApps { get; set; }
}

public sealed class ObserveParams
{
    public string? Target { get; set; }
    public long? WindowId { get; set; }
    public string Mode { get; set; } = "auto"; // auto | ax | vision | both
    public bool? Full { get; set; }
    public bool? IncludeScreenshot { get; set; }
    public bool? Annotate { get; set; }
    public int[]? Region { get; set; } // x, y, w, h in virtual desktop pixels
    public int? MaxElements { get; set; }
    public int? MaxWidth { get; set; }
    public bool? Diff { get; set; }
    public int? TextLimit { get; set; }
    public bool? ForceFullImage { get; set; }
    public bool? Activate { get; set; }
}

public sealed class ActParams
{
    public string Action { get; set; } = "";
    public string? Target { get; set; }
    public long? WindowId { get; set; }
    public long? Element { get; set; }
    public string? Text { get; set; }
    public string? Key { get; set; }
    public string? Role { get; set; }
    public string? Name { get; set; }
    public int? X { get; set; }
    public int? Y { get; set; }
    public int? ToX { get; set; }
    public int? ToY { get; set; }
    public int? Amount { get; set; }
    public string? Direction { get; set; }
    public bool? Clear { get; set; }
    public bool? Observe { get; set; }
    public string? Mode { get; set; }
    public bool? Full { get; set; }
    public int? MaxElements { get; set; }
    public int? MaxWidth { get; set; }
    public int? SettleMs { get; set; }
    public bool? IncludeScreenshot { get; set; }
    public int[]? Region { get; set; }
    public int? TextLimit { get; set; }
}

public sealed class WindowParams
{
    public string Action { get; set; } = "";
    public string? Target { get; set; }
    public long? WindowId { get; set; }
    public int? X { get; set; }
    public int? Y { get; set; }
    public int? Width { get; set; }
    public int? Height { get; set; }
    public bool? Observe { get; set; }
    public string? Mode { get; set; }
    public int? MaxElements { get; set; }
    public int? MaxWidth { get; set; }
    public int? SettleMs { get; set; }
}

public sealed class LaunchParams
{
    public string App { get; set; } = "";
    public string? Args { get; set; }
    public string? WorkingDirectory { get; set; }
    public int? WaitMs { get; set; }
    public bool? Observe { get; set; }
    public int? MaxWidth { get; set; }
    public string? Mode { get; set; }
}

public sealed class WaitParams
{
    public string? Target { get; set; }
    public long? WindowId { get; set; }
    public string For { get; set; } = "text"; // text | window | change | time | focus
    public string? Text { get; set; }
    public bool? Ocr { get; set; }
    public int? TimeoutMs { get; set; }
    public int? PollMs { get; set; }
    public int[]? Region { get; set; }
    public bool? Observe { get; set; }
    public bool? Full { get; set; }
    public string? Mode { get; set; }
    public int? MaxElements { get; set; }
    public int? MaxWidth { get; set; }
    public bool? IncludeScreenshot { get; set; }
}

public sealed class ControlParams
{
    public string Action { get; set; } = "status";
}

public sealed class PolicyConfig
{
    public int Version { get; set; } = 1;
    public string DefaultEffect { get; set; } = "ask";
    public Dictionary<string, AppRule> Apps { get; set; } = new();
    public ProtectConfig Protect { get; set; } = new();
    public string EmergencyHotkey { get; set; } = "Ctrl+Alt+Shift+F12";
    public int UserTakeoverMs { get; set; } = 650;
    public int SettleMs { get; set; } = 140;
    public int OverlayLingerMs { get; set; } = 1800;
    public int Port { get; set; } = 47839;
    public int MaxImageWidth { get; set; } = 1280;
    public int MaxImageHeight { get; set; } = 1000;
    public int MaxElements { get; set; } = 160;
    public List<string> ExtraDeniedApps { get; set; } = new();
}

public sealed class AppRule
{
    public string Effect { get; set; } = "allow"; // allow | ask | deny
    public bool Observe { get; set; } = true;
    public bool Input { get; set; } = true;
    public string? Reason { get; set; }
}

public sealed class ProtectConfig
{
    public bool RedactSecretsInOutput { get; set; } = true;
    public bool BlockPasswordFields { get; set; } = true;
    public bool BlockSecretTyping { get; set; } = true;
    public bool RedactTypedTextInLogs { get; set; } = true;
    public bool RedactScreenshotRegions { get; set; } = true;
    public bool RedactEmails { get; set; } = false;
    public bool UseClipboardForLongText { get; set; } = true;
}

public sealed class CuaException : Exception
{
    public string Code { get; }
    public Dictionary<string, object?> Extra { get; }
    public CuaException(string code, string message, Dictionary<string, object?>? extra = null) : base(message)
    {
        Code = code;
        Extra = extra ?? new();
    }
}

public sealed class WindowInfo
{
    public long Id { get; set; }
    public string App { get; set; } = "";
    public string Title { get; set; } = "";
    public int Pid { get; set; }
    public string ClassName { get; set; } = "";
    public int[] Rect { get; set; } = new int[4];
    public int[] Bounds { get; set; } = new int[4]; // visible DWM frame bounds
    public bool Minimized { get; set; }
    public bool Maximized { get; set; }
    public bool Foreground { get; set; }
    public bool Visible { get; set; } = true;
    public string Effect { get; set; } = "ask";
    public string? RuleReason { get; set; }
}

public sealed class UiElementInfo
{
    public long Id { get; set; }
    public string Role { get; set; } = "";
    public string Name { get; set; } = "";
    public string Value { get; set; } = "";
    public string AutomationId { get; set; } = "";
    public string ClassName { get; set; } = "";
    public int[] Rect { get; set; } = new int[4];
    public bool Enabled { get; set; } = true;
    public bool Offscreen { get; set; }
    public bool Focused { get; set; }
    public bool Password { get; set; }
    public bool ReadOnly { get; set; }
    public bool Redacted { get; set; }
    public List<string> Actions { get; set; } = new();
    public List<string> States { get; set; } = new();
    public string Pattern { get; set; } = ""; // preferred semantic action
    [JsonIgnore] public AutomationElement? Native { get; set; }
    [JsonIgnore] public string RuntimeKey { get; set; } = "";
    [JsonIgnore] public string LocatorKey { get; set; } = "";
    public string Signature => string.Join("|", Role, Name, Value, Rect[0], Rect[1], Rect[2], Rect[3], Password, Enabled, Focused, string.Join(",", States));
}

public sealed class OcrWord
{
    public string Text { get; set; } = "";
    public int[] Rect { get; set; } = new int[4];
}

public sealed class OcrLine
{
    public string Text { get; set; } = "";
    public int[] Rect { get; set; } = new int[4];
    public bool Redacted { get; set; }
    public List<OcrWord> Words { get; set; } = new();
}

public sealed class ImagePayload
{
    public string Mime { get; set; } = "image/jpeg";
    public string Data { get; set; } = "";
    public int Width { get; set; }
    public int Height { get; set; }
    public int[] Region { get; set; } = new int[4]; // source pixels shown in the image (virtual desktop coords)
    public int[] DiffRegion { get; set; } = new int[4];
    public bool FullImage { get; set; } = true;
    public bool Changed { get; set; } = true;
    public int ChangedCells { get; set; }
    public int TotalCells { get; set; }
    public double ChangeFraction { get; set; }
    public int RawBytes { get; set; }
}

public sealed class ScreenRect
{
    public static Rectangle FromArray(int[] a) => new(a[0], a[1], a[2], a[3]);
    public static int[] ToArray(Rectangle r) => new[] { r.X, r.Y, r.Width, r.Height };
}
