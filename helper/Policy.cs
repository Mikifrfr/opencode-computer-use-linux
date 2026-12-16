using System.IO;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace OpenCode.Cua;

public static class Paths
{
    public static string ConfigDir => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".config", "opencode", "computer-use");
    public static string PolicyPath => Environment.GetEnvironmentVariable("OPENCODE_CUA_POLICY") ?? Path.Combine(ConfigDir, "policy.json");
    public static string StateDir => Environment.GetEnvironmentVariable("OPENCODE_CUA_STATE_DIR") ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "opencode-computer-use");
    public static string TokenPath => Path.Combine(StateDir, "token");
    public static string AuditPath => Path.Combine(StateDir, "audit.jsonl");
    public static string LogPath => Path.Combine(StateDir, "helper.log");
    public static string HaltPath => Path.Combine(StateDir, "HALT");

    public static void EnsureDirs()
    {
        Directory.CreateDirectory(ConfigDir);
        Directory.CreateDirectory(StateDir);
    }

    public static void Log(string msg)
    {
        try
        {
            EnsureDirs();
            var line = $"{DateTime.UtcNow:O} {msg}{Environment.NewLine}";
            File.AppendAllText(LogPath, line);
            if (new FileInfo(LogPath).Length > 2_000_000) File.WriteAllText(LogPath, "");
        }
        catch { }
    }
}

public static class Sensitive
{
    private static readonly Regex[] Patterns =
    {
        new(@"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_\-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{30,}|xox[baprs]-[A-Za-z0-9\-]{10,}|hf_[A-Za-z0-9]{20,})\b", RegexOptions.Compiled),
        new(@"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}", RegexOptions.Compiled),
        new(@"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", RegexOptions.Compiled),
        new(@"(?i)\b(?:password|passwd|pwd|passcode|hasło|haslo|secret|api[_\- ]?key|access[_\- ]?token|refresh[_\- ]?token|auth[_\- ]?token|session[_\- ]?token|token|client[_\- ]?secret)\s*[:=]\s*\S{3,}", RegexOptions.Compiled),
        new(@"(?i)\b(?:bearer\s+)[A-Za-z0-9_\-\.=]{16,}", RegexOptions.Compiled),
    };
    private static readonly Regex EmailRegex = new(@"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b", RegexOptions.Compiled);
    private static readonly Regex LongNumberRegex = new(@"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)", RegexOptions.Compiled);

    public static bool LooksLikeSecret(string text, bool includeEmails = false)
    {
        if (string.IsNullOrEmpty(text)) return false;
        foreach (var p in Patterns)
            if (p.IsMatch(text)) return true;
        foreach (Match m in LongNumberRegex.Matches(text))
            if (Luhn(m.Value)) return true;
        if (includeEmails && EmailRegex.IsMatch(text)) return true;
        return false;
    }

    public static string Redact(string text, bool includeEmails = false)
    {
        if (string.IsNullOrEmpty(text)) return text;
        var result = text;
        foreach (var p in Patterns)
            result = p.Replace(result, m =>
            {
                // Keep the human-readable key name for assignments, hide the value.
                var raw = m.Value;
                var idx = raw.IndexOfAny(new[] { ':', '=' });
                return idx > 0 ? raw[..(idx + 1)] + " [REDACTED]" : "[REDACTED]";
            });
        result = LongNumberRegex.Replace(result, m => Luhn(m.Value) ? "[REDACTED-CARD]" : m.Value);
        if (includeEmails) result = EmailRegex.Replace(result, "[REDACTED-EMAIL]");
        return result;
    }

    private static bool Luhn(string s)
    {
        var digits = new List<int>();
        foreach (var c in s) if (char.IsDigit(c)) digits.Add(c - '0');
        if (digits.Count < 13 || digits.Count > 19) return false;
        int sum = 0; bool dbl = false;
        for (int i = digits.Count - 1; i >= 0; i--)
        {
            int d = digits[i];
            if (dbl) { d *= 2; if (d > 9) d -= 9; }
            sum += d; dbl = !dbl;
        }
        return sum % 10 == 0;
    }
}

public sealed class PolicyService
{
    private PolicyConfig _current = Defaults();
    private DateTime _lastWrite = DateTime.MinValue;
    private long _lastLength = -1;
    private string _lastError = "";

    public string PathFile => Paths.PolicyPath;

    public static PolicyConfig Defaults() => new()
    {
        Version = 1,
        DefaultEffect = "ask",
        Apps = new(StringComparer.OrdinalIgnoreCase)
        {
            ["notepad.exe"] = new AppRule { Effect = "allow" },
            ["calculatorapp.exe"] = new AppRule { Effect = "allow" },
            ["mspaint.exe"] = new AppRule { Effect = "allow" },
            ["firefox.exe"] = new AppRule { Effect = "allow" },
            ["msedge.exe"] = new AppRule { Effect = "allow" },
            ["chrome.exe"] = new AppRule { Effect = "allow" },
            ["systemsettings.exe"] = new AppRule { Effect = "allow" },
            ["cuafixtureapp.exe"] = new AppRule { Effect = "allow", Reason = "Local deterministic computer-use test fixture" },
            ["explorer.exe"] = new AppRule { Effect = "ask", Reason = "File Explorer and shell surfaces can launch other programs" },
            ["windowsterminal.exe"] = new AppRule { Effect = "deny", Reason = "Terminal can bypass application-scoped permissions" },
            ["cmd.exe"] = new AppRule { Effect = "deny", Reason = "Shell can bypass application-scoped permissions" },
            ["powershell.exe"] = new AppRule { Effect = "deny", Reason = "Shell can bypass application-scoped permissions" },
            ["pwsh.exe"] = new AppRule { Effect = "deny", Reason = "Shell can bypass application-scoped permissions" },
            ["wsl.exe"] = new AppRule { Effect = "deny", Reason = "Shell can bypass application-scoped permissions" },
            ["opencode.exe"] = new AppRule { Effect = "deny", Reason = "Recursive self-interaction is blocked" },
            ["keepass.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["keepassxc.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["1password.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["bitwarden.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["dashlane.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["lastpass.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["protonpass.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["nordpass.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["roboform.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["enpass.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["keeper.exe"] = new AppRule { Effect = "deny", Reason = "Password manager" },
            ["regedit.exe"] = new AppRule { Effect = "deny", Reason = "System configuration tool" },
            ["mmc.exe"] = new AppRule { Effect = "deny", Reason = "System configuration tool" },
            ["credentialuibroker.exe"] = new AppRule { Effect = "deny", Reason = "Credential UI" },
            ["consent.exe"] = new AppRule { Effect = "deny", Reason = "Windows security prompt" },
        },
        Protect = new ProtectConfig(),
    };

    public PolicyConfig Current
    {
        get { ReloadIfChanged(); return _current; }
    }

    public string LastError => _lastError;

    public void ReloadIfChanged(bool force = false)
    {
        try
        {
            var path = Paths.PolicyPath;
            if (!File.Exists(path))
            {
                if (force || _lastLength != -2)
                {
                    _current = Defaults();
                    _lastLength = -2;
                    _lastError = "";
                }
                return;
            }
            var fi = new FileInfo(path);
            if (!force && fi.LastWriteTimeUtc == _lastWrite && fi.Length == _lastLength) return;
            var text = File.ReadAllText(path);
            var parsed = JsonSerializer.Deserialize<PolicyConfig>(text, Json.Options);
            if (parsed == null) throw new Exception("empty policy");
            _current = Normalize(parsed);
            _lastWrite = fi.LastWriteTimeUtc;
            _lastLength = fi.Length;
            _lastError = "";
        }
        catch (Exception ex)
        {
            _lastError = "policy reload failed (using last good policy): " + ex.Message;
            Paths.Log(_lastError);
        }
    }

    private static PolicyConfig Normalize(PolicyConfig c)
    {
        var normalized = new Dictionary<string, AppRule>(StringComparer.OrdinalIgnoreCase);
        foreach (var kv in c.Apps ?? new()) normalized[NormalizeApp(kv.Key)] = kv.Value;
        c.Apps = normalized;
        c.Protect ??= new ProtectConfig();
        c.DefaultEffect = NormalizeEffect(c.DefaultEffect, "ask");
        if (string.IsNullOrWhiteSpace(c.EmergencyHotkey)) c.EmergencyHotkey = "Ctrl+Alt+Shift+F12";
        if (c.Port <= 0 || c.Port > 65535) c.Port = 47839;
        c.MaxImageWidth = Math.Clamp(c.MaxImageWidth, 320, 3000);
        c.MaxImageHeight = Math.Clamp(c.MaxImageHeight, 240, 2400);
        c.MaxElements = Math.Clamp(c.MaxElements, 20, 600);
        c.SettleMs = Math.Clamp(c.SettleMs, 0, 2000);
        c.UserTakeoverMs = Math.Clamp(c.UserTakeoverMs, 100, 10000);
        c.OverlayLingerMs = Math.Clamp(c.OverlayLingerMs, 0, 30000);
        foreach (var r in c.Apps.Values) r.Effect = NormalizeEffect(r.Effect, "ask");
        return c;
    }

    private static string NormalizeEffect(string? effect, string fallback) =>
        (effect ?? "").Trim().ToLowerInvariant() switch { "allow" => "allow", "deny" => "deny", "ask" => "ask", _ => fallback };

    public static string NormalizeApp(string? app)
    {
        var s = (app ?? "").Trim().ToLowerInvariant();
        var slash = s.LastIndexOfAny(new[] { '\\', '/' });
        if (slash >= 0) s = s[(slash + 1)..];
        return s;
    }

    public (string Effect, AppRule? Rule) Evaluate(string app, string capability, IEnumerable<string>? approved = null)
    {
        // Callers pass either a List<string> or HashSet<string>; matching normalizes exe names.
        // (Signature intentionally accepts any string enumerable.)
        var cfg = Current;
        var exe = NormalizeApp(app);
        if (exe.Length == 0) return ("deny", new AppRule { Effect = "deny", Reason = "Unknown application" });
        if (cfg.ExtraDeniedApps.Any(x => NormalizeApp(x) == exe)) return ("deny", new AppRule { Effect = "deny", Reason = "Listed in extraDeniedApps" });
        AppRule? rule = null;
        cfg.Apps.TryGetValue(exe, out rule);
        var effect = rule?.Effect ?? cfg.DefaultEffect;
        if (effect == "deny") return ("deny", rule);
        if (rule != null && capability == "observe" && !rule.Observe) return ("deny", new AppRule { Effect = "deny", Reason = rule.Reason ?? "Observation disabled for this app" });
        if (rule != null && capability == "input" && !rule.Input) return ("deny", new AppRule { Effect = "deny", Reason = rule.Reason ?? "Input disabled for this app" });
        if (effect == "ask" && approved != null && approved.Any(a => NormalizeApp(a) == exe)) effect = "allow";
        return (effect, rule);
    }

    public Dictionary<string, object?> Summary()
    {
        var cfg = Current;
        return new()
        {
            ["policyPath"] = Paths.PolicyPath,
            ["defaultEffect"] = cfg.DefaultEffect,
            ["apps"] = cfg.Apps.OrderBy(k => k.Key).ToDictionary(k => k.Key, v => (object?)new { effect = v.Value.Effect, observe = v.Value.Observe, input = v.Value.Input, reason = v.Value.Reason }),
            ["protect"] = cfg.Protect,
            ["emergencyHotkey"] = cfg.EmergencyHotkey,
            ["settleMs"] = cfg.SettleMs,
            ["overlayLingerMs"] = cfg.OverlayLingerMs,
            ["lastError"] = string.IsNullOrEmpty(_lastError) ? null : _lastError,
        };
    }
}
