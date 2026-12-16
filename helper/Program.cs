using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace OpenCode.Cua;

public static class Program
{
    public static async Task<int> Main(string[] args)
    {
        Console.OutputEncoding = Encoding.UTF8;
        try
        {
            return await RunAsync(args).ConfigureAwait(false);
        }
        catch (CuaException ex)
        {
            Console.Error.WriteLine($"error [{ex.Code}]: {ex.Message}");
            return 1;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("error: " + ex.Message);
            return 1;
        }
    }

    private static int ArgInt(string[] args, string name, int fallback)
    {
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == name && i + 1 < args.Length && int.TryParse(args[i + 1], out int v)) return v;
            if (args[i].StartsWith(name + "=", StringComparison.OrdinalIgnoreCase) && int.TryParse(args[i][(name.Length + 1)..], out int v2)) return v2;
        }
        return fallback;
    }

    private static string? ArgStr(string[] args, string name)
    {
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == name && i + 1 < args.Length) return args[i + 1];
            if (args[i].StartsWith(name + "=", StringComparison.OrdinalIgnoreCase)) return args[i][(name.Length + 1)..];
        }
        return null;
    }

    private static bool HasFlag(string[] args, string name) => args.Any(a => a.Equals(name, StringComparison.OrdinalIgnoreCase));

    private static int ResolvePort(string[] args)
    {
        int p = ArgInt(args, "--port", 0);
        if (p > 0) return p;
        var env = Environment.GetEnvironmentVariable("OPENCODE_CUA_PORT");
        if (int.TryParse(env, out int ep) && ep > 0) return ep;
        try
        {
            if (File.Exists(Paths.PolicyPath))
            {
                var cfg = JsonSerializer.Deserialize<PolicyConfig>(File.ReadAllText(Paths.PolicyPath), Json.Options);
                if (cfg != null && cfg.Port > 0) return cfg.Port;
            }
        }
        catch { }
        return 47839;
    }

    public static void EnsureDefaultPolicyFile()
    {
        if (File.Exists(Paths.PolicyPath)) return;
        Paths.EnsureDirs();
        var indented = new JsonSerializerOptions(Json.Options) { WriteIndented = true };
        File.WriteAllText(Paths.PolicyPath, JsonSerializer.Serialize(PolicyService.Defaults(), indented) + Environment.NewLine);
        Paths.Log("created default policy file at " + Paths.PolicyPath);
    }

    private static HttpClient NewClient(int timeoutMs = 5000)
    {
        var handler = new SocketsHttpHandler { UseProxy = false, ConnectTimeout = TimeSpan.FromMilliseconds(1500), PooledConnectionLifetime = TimeSpan.FromMinutes(2) };
        return new HttpClient(handler) { Timeout = TimeSpan.FromMilliseconds(timeoutMs) };
    }

    private static async Task<JsonDocument?> HealthAsync(int port, int timeoutMs = 1200)
    {
        try
        {
            using var client = NewClient(timeoutMs);
            using var res = await client.GetAsync($"http://127.0.0.1:{port}/health").ConfigureAwait(false);
            if (!res.IsSuccessStatusCode) return null;
            var text = await res.Content.ReadAsStringAsync().ConfigureAwait(false);
            var doc = JsonDocument.Parse(text);
            if (doc.RootElement.TryGetProperty("product", out var prod) && prod.GetString() == RpcServer.Product) return doc;
            doc.Dispose();
            return null;
        }
        catch { return null; }
    }

    private static async Task<Dictionary<string, object?>> EnsureDaemonAsync(int port)
    {
        EnsureDefaultPolicyFile();
        using (var h = await HealthAsync(port).ConfigureAwait(false))
        {
            if (h != null)
                return new() { ["ok"] = true, ["started"] = false, ["port"] = port, ["pid"] = h.RootElement.TryGetProperty("pid", out var pid) ? pid.GetInt32() : 0 };
        }
        // Something else may be listening on the port without our health product.
        try
        {
            using var probe = new System.Net.Sockets.TcpClient();
            var t = probe.ConnectAsync("127.0.0.1", port);
            if (await Task.WhenAny(t, Task.Delay(250)).ConfigureAwait(false) == t && probe.Connected)
                throw new CuaException("PORT_IN_USE", $"Port {port} is already in use by another process. Set a different port in policy.json or plugin options.");
        }
        catch (CuaException) { throw; }
        catch { }
        var exe = Environment.ProcessPath ?? Path.Combine(AppContext.BaseDirectory, "DesktopHelper.exe");
        var psi = new ProcessStartInfo { FileName = exe, Arguments = $"serve --port {port}", UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = AppContext.BaseDirectory };
        var proc = Process.Start(psi) ?? throw new CuaException("START_FAILED", "Could not start the desktop helper process.");
        var sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < 9000)
        {
            await Task.Delay(100).ConfigureAwait(false);
            using var h = await HealthAsync(port, 600).ConfigureAwait(false);
            if (h != null)
                return new() { ["ok"] = true, ["started"] = true, ["port"] = port, ["pid"] = h.RootElement.TryGetProperty("pid", out var pid) ? pid.GetInt32() : proc.Id };
            try { if (proc.HasExited && sw.ElapsedMilliseconds > 1500) break; } catch { }
        }
        throw new CuaException("START_FAILED", $"Desktop helper did not become healthy on port {port}. See {Paths.LogPath}.");
    }

    private static async Task<string> RpcRawAsync(int port, string method, JsonNode? parms, string session = "cli", string? path = "/rpc", int timeoutMs = 120000)
    {
        var token = RpcServer.LoadOrCreateToken();
        using var client = NewClient(timeoutMs);
        if (path == "/stop")
        {
            using var reqStop = new HttpRequestMessage(HttpMethod.Post, $"http://127.0.0.1:{port}/stop");
            reqStop.Headers.Add("X-CUA-Token", token);
            reqStop.Content = new StringContent("{}", Encoding.UTF8, "application/json");
            using var resStop = await client.SendAsync(reqStop).ConfigureAwait(false);
            return await resStop.Content.ReadAsStringAsync().ConfigureAwait(false);
        }
        var payload = new JsonObject { ["method"] = method, ["params"] = parms ?? new JsonObject(), ["session"] = session };
        using var req = new HttpRequestMessage(HttpMethod.Post, $"http://127.0.0.1:{port}/rpc");
        req.Headers.Add("X-CUA-Token", token);
        req.Content = new StringContent(payload.ToJsonString(), Encoding.UTF8, "application/json");
        using var res = await client.SendAsync(req).ConfigureAwait(false);
        var text = await res.Content.ReadAsStringAsync().ConfigureAwait(false);
        if (!res.IsSuccessStatusCode) throw new CuaException("HTTP_" + (int)res.StatusCode, text);
        return text;
    }

    private static string SanitizeForConsole(string raw, string? imageOut)
    {
        try
        {
            var node = JsonNode.Parse(raw) as JsonObject;
            if (node == null) return raw;
            if (node["image"] is JsonObject img && img["data"] is JsonValue dv && dv.TryGetValue<string>(out var b64))
            {
                if (!string.IsNullOrEmpty(imageOut))
                {
                    var bytes = Convert.FromBase64String(b64);
                    File.WriteAllBytes(imageOut, bytes);
                    img["data"] = $"[saved {bytes.Length} bytes to {imageOut}]";
                }
                else img["data"] = $"[base64 image omitted: {b64.Length} chars; use --image-out <file> to save]";
            }
            return node.ToJsonString(new JsonSerializerOptions(Json.Options) { WriteIndented = true });
        }
        catch { return raw; }
    }

    private static async Task<int> RunAsync(string[] args)
    {
        // Per-monitor v2 DPI awareness before any window/capture is created.
        try { Native.SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch { }
        var cmd = args.Length == 0 ? "serve" : args[0].TrimStart('-').ToLowerInvariant();
        var port = ResolvePort(args);
        switch (cmd)
        {
            case "serve":
            {
                EnsureDefaultPolicyFile();
                var engine = new Engine(port);
                var server = new RpcServer(port, engine);
                server.Start();
                Console.WriteLine($"OpenCode desktop helper v{Engine.Version} listening on 127.0.0.1:{port} pid={Environment.ProcessId}");
                var tcs = new TaskCompletionSource();
                Console.CancelKeyPress += (_, e) => { e.Cancel = true; server.Stop(); tcs.TrySetResult(); };
                AppDomain.CurrentDomain.ProcessExit += (_, _) => { try { server.Stop(); } catch { } };
                await tcs.Task.ConfigureAwait(false);
                return 0;
            }
            case "ensure":
            {
                var r = await EnsureDaemonAsync(port).ConfigureAwait(false);
                Console.WriteLine(JsonSerializer.Serialize(r, Json.Options));
                return 0;
            }
            case "call":
            {
                if (args.Length < 2) throw new CuaException("USAGE", "call requires a method: DesktopHelper call observe '{\"target\":\"notepad.exe\"}' [--port N] [--session S] [--image-out file]");
                var method = args[1];
                string? paramsArg = null;
                for (int i = 2; i < args.Length; i++)
                {
                    if (args[i].StartsWith("{")) { paramsArg = args[i]; if (i + 1 < args.Length && !args[i + 1].StartsWith("--") && args[i + 1].EndsWith("}")) paramsArg += " " + args[i + 1]; break; }
                }
                // Windows PowerShell splits JSON args containing spaces; prefer a params file for complex calls.
                var paramsFile = ArgStr(args, "--params-file");
                if (paramsFile != null) paramsArg = File.ReadAllText(paramsFile);
                JsonNode? parms;
                try { parms = string.IsNullOrWhiteSpace(paramsArg) ? new JsonObject() : JsonNode.Parse(paramsArg); }
                catch (JsonException ex) { throw new CuaException("BAD_JSON", "Invalid JSON params: " + ex.Message); }
                await EnsureDaemonAsync(port).ConfigureAwait(false);
                var session = ArgStr(args, "--session") ?? "cli";
                var raw = await RpcRawAsync(port, method, parms, session).ConfigureAwait(false);
                var pretty = SanitizeForConsole(raw, ArgStr(args, "--image-out"));
                if (HasFlag(args, "--text-only"))
                {
                    var node = JsonNode.Parse(raw) as JsonObject;
                    Console.WriteLine(node?["text"]?.GetValue<string>() ?? pretty);
                }
                else Console.WriteLine(pretty);
                return 0;
            }
            case "estop":
            case "stop":
            {
                using var h = await HealthAsync(port).ConfigureAwait(false);
                if (h == null) { Console.Error.WriteLine("Desktop helper is not running; nothing to stop."); return 1; }
                var raw = await RpcRawAsync(port, "", null, "cli", "/stop").ConfigureAwait(false);
                Console.WriteLine(SanitizeForConsole(raw, null));
                return 0;
            }
            case "status":
            case "resume":
            case "policy":
            case "release":
            {
                await EnsureDaemonAsync(port).ConfigureAwait(false);
                var action = cmd;
                var parms = new JsonObject { ["action"] = action };
                var raw = await RpcRawAsync(port, "control", parms, "cli").ConfigureAwait(false);
                Console.WriteLine(SanitizeForConsole(raw, null));
                return 0;
            }
            case "install-policy":
            {
                Paths.EnsureDirs();
                if (File.Exists(Paths.PolicyPath) && !HasFlag(args, "--force"))
                {
                    Console.WriteLine("Policy already exists: " + Paths.PolicyPath + " (use --force to overwrite)");
                    return 0;
                }
                if (File.Exists(Paths.PolicyPath)) File.Copy(Paths.PolicyPath, Paths.PolicyPath + ".bak", true);
                File.Delete(Paths.PolicyPath);
                EnsureDefaultPolicyFile();
                Console.WriteLine("Wrote default policy: " + Paths.PolicyPath);
                return 0;
            }
            case "version":
                Console.WriteLine(Engine.Version);
                return 0;
            case "help":
            default:
                Console.WriteLine("OpenCode computer-use desktop helper");
                Console.WriteLine("  serve [--port N]                 Run the persistent helper");
                Console.WriteLine("  ensure [--port N]                Ensure the helper is running");
                Console.WriteLine("  call <method> <json> [--port N] [--session S] [--image-out FILE] [--text-only]");
                Console.WriteLine("  status | estop | resume | policy | release [--port N]");
                Console.WriteLine("  install-policy [--force]         Write default app-scoped policy.json");
                Console.WriteLine("  version");
                return cmd is "help" or "--help" ? 0 : 2;
        }
    }
}
