using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace OpenCode.Cua;

public sealed class RpcServer
{
    public const string Product = "opencode-computer-use";
    private readonly int _port;
    private readonly Engine _engine;
    private readonly TcpListener _listener;
    private readonly CancellationTokenSource _cts = new();
    private string _token = "";

    public RpcServer(int port, Engine engine)
    {
        _port = port;
        _engine = engine;
        _listener = new TcpListener(IPAddress.Loopback, port);
    }

    public static string LoadOrCreateToken()
    {
        Paths.EnsureDirs();
        if (File.Exists(Paths.TokenPath))
        {
            var existing = File.ReadAllText(Paths.TokenPath).Trim();
            if (existing.Length >= 24) return existing;
        }
        var bytes = RandomNumberGenerator.GetBytes(32);
        var token = Convert.ToBase64String(bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=');
        File.WriteAllText(Paths.TokenPath, token);
        return token;
    }

    public void Start()
    {
        Paths.EnsureDirs();
        _token = LoadOrCreateToken();
        _engine.ReloadPolicy();
        Overlay.Start(() => _engine.EmergencyStop("hotkey:" + Overlay.RegisteredHotkey));
        _engine.SyncOverlayAfterStart();
        _listener.Start();
        _ = Task.Run(AcceptLoop);
        Paths.Log($"server started port={_port} pid={Environment.ProcessId} tokenFile={Paths.TokenPath} hotkey={Overlay.RegisteredHotkey} overlay={Overlay.Running} excluded={Overlay.ExcludedFromCapture}");
    }

    private async Task AcceptLoop()
    {
        while (!_cts.IsCancellationRequested)
        {
            try
            {
                var client = await _listener.AcceptTcpClientAsync(_cts.Token).ConfigureAwait(false);
                _ = Task.Run(() => HandleClientAsync(client));
            }
            catch (OperationCanceledException) { break; }
            catch (ObjectDisposedException) { break; }
            catch (Exception ex) { Paths.Log("accept loop: " + ex.Message); }
        }
    }

    public void Stop()
    {
        _cts.Cancel();
        try { _listener.Stop(); } catch { }
        Overlay.Stop();
    }

    private sealed class HttpReader
    {
        private readonly Stream _s;
        private readonly byte[] _buf = new byte[8192];
        private int _pos, _len;
        public HttpReader(Stream s) { _s = s; }
        private async Task<bool> FillAsync()
        {
            _pos = 0; _len = await _s.ReadAsync(_buf.AsMemory(0, _buf.Length)).ConfigureAwait(false);
            return _len > 0;
        }
        public async Task<int> ReadByteAsync()
        {
            if (_pos >= _len && !await FillAsync().ConfigureAwait(false)) return -1;
            return _buf[_pos++];
        }
        public async Task<string?> ReadLineAsync(int max = 32768)
        {
            var sb = new StringBuilder();
            while (sb.Length <= max)
            {
                int b = await ReadByteAsync().ConfigureAwait(false);
                if (b < 0) return sb.Length == 0 ? null : sb.ToString();
                if (b == '\n') break;
                if (b != '\r') sb.Append((char)b);
            }
            return sb.ToString();
        }
        public async Task<byte[]> ReadExactAsync(int count)
        {
            var data = new byte[count];
            int off = 0;
            while (off < count)
            {
                if (_pos < _len)
                {
                    int n = Math.Min(count - off, _len - _pos);
                    Buffer.BlockCopy(_buf, _pos, data, off, n);
                    _pos += n; off += n;
                }
                else
                {
                    if (!await FillAsync().ConfigureAwait(false)) break;
                }
            }
            if (off != count) throw new IOException("unexpected end of request body");
            return data;
        }
    }

    private async Task HandleClientAsync(TcpClient client)
    {
        try
        {
            client.NoDelay = true;
            using (client)
            using (var stream = client.GetStream())
            {
                stream.ReadTimeout = 10000;
                var reader = new HttpReader(stream);
                var reqLine = await reader.ReadLineAsync(4096).ConfigureAwait(false);
                if (string.IsNullOrEmpty(reqLine)) return;
                var parts = reqLine.Split(' ');
                if (parts.Length < 3) { await WriteAsync(stream, 400, Error("BAD_REQUEST", "Malformed HTTP request.")).ConfigureAwait(false); return; }
                string method = parts[0].ToUpperInvariant(), path = parts[1];
                var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                while (true)
                {
                    var line = await reader.ReadLineAsync(16384).ConfigureAwait(false);
                    if (line == null || line.Length == 0) break;
                    int idx = line.IndexOf(':');
                    if (idx > 0) headers[line[..idx].Trim()] = line[(idx + 1)..].Trim();
                    if (headers.Count > 100) { await WriteAsync(stream, 431, Error("BAD_REQUEST", "Too many headers.")).ConfigureAwait(false); return; }
                }
                int contentLength = 0;
                if (headers.TryGetValue("Content-Length", out var cl) && (!int.TryParse(cl, out contentLength) || contentLength < 0 || contentLength > 24_000_000))
                {
                    await WriteAsync(stream, 413, Error("BAD_REQUEST", "Invalid or too large Content-Length.")).ConfigureAwait(false); return;
                }
                byte[] body = contentLength > 0 ? await reader.ReadExactAsync(contentLength).ConfigureAwait(false) : Array.Empty<byte>();

                // Reject browser-originated requests (CSRF/DNS rebinding) and non-loopback Host headers.
                if (headers.ContainsKey("Origin")) { await WriteAsync(stream, 403, Error("FORBIDDEN", "Cross-origin requests are not allowed.")).ConfigureAwait(false); return; }
                if (headers.TryGetValue("Host", out var host))
                {
                    var h = host.Split(':')[0];
                    if (!(h.Equals("127.0.0.1", StringComparison.OrdinalIgnoreCase) || h.Equals("localhost", StringComparison.OrdinalIgnoreCase)))
                    { await WriteAsync(stream, 403, Error("FORBIDDEN", "Invalid Host header.")).ConfigureAwait(false); return; }
                }

                if (method == "GET" && path == "/health")
                {
                    var health = new Dictionary<string, object?> { ["ok"] = true, ["product"] = Product, ["version"] = Engine.Version, ["pid"] = Environment.ProcessId, ["port"] = _port, ["halted"] = _engine.Halted };
                    await WriteAsync(stream, 200, JsonSerializer.Serialize(health, Json.Options)).ConfigureAwait(false); return;
                }

                if (!VerifyToken(headers)) { await WriteAsync(stream, 401, Error("UNAUTHORIZED", "Missing or invalid X-CUA-Token.")).ConfigureAwait(false); return; }

                if (method == "POST" && path == "/stop")
                {
                    _engine.EmergencyStop("rpc:/stop");
                    var r = JsonSerializer.Serialize(new Dictionary<string, object?> { ["ok"] = true, ["halted"] = true, ["text"] = "EMERGENCY STOP active. Automation input was released." }, Json.Options);
                    await WriteAsync(stream, 200, r).ConfigureAwait(false); return;
                }
                if (method == "POST" && path == "/rpc")
                {
                    RpcRequest? req;
                    try { req = JsonSerializer.Deserialize<RpcRequest>(body, Json.Options); }
                    catch (JsonException ex) { await WriteAsync(stream, 200, Error("BAD_JSON", ex.Message)).ConfigureAwait(false); return; }
                    if (req == null || string.IsNullOrWhiteSpace(req.Method)) { await WriteAsync(stream, 200, Error("BAD_REQUEST", "method is required")).ConfigureAwait(false); return; }
                    string response;
                    try
                    {
                        Dictionary<string, object?>? result = null;
                        if (req.Method.Equals("control", StringComparison.OrdinalIgnoreCase))
                        {
                            var cp = Engine.Deserialize<ControlParams>(req.Params);
                            var act = (cp.Action ?? "status").Trim().ToLowerInvariant();
                            if (act is "status" or "stop" or "policy" or "release")
                                result = _engine.HandleControlBypass(req.Params);
                        }
                        if (result == null) result = await _engine.HandleAsync(req).ConfigureAwait(false);
                        response = JsonSerializer.Serialize(result, Json.Options);
                    }
                    catch (CuaException ex)
                    {
                        var err = new Dictionary<string, object?> { ["ok"] = false, ["error"] = BuildError(ex.Code, ex.Message, ex.Extra) };
                        response = JsonSerializer.Serialize(err, Json.Options);
                    }
                    catch (Exception ex)
                    {
                        Paths.Log("rpc handler exception: " + ex);
                        response = Error("INTERNAL", ex.Message);
                    }
                    await WriteAsync(stream, 200, response).ConfigureAwait(false); return;
                }
                await WriteAsync(stream, 404, Error("NOT_FOUND", "Not found.")).ConfigureAwait(false);
            }
        }
        catch (IOException) { }
        catch (SocketException) { }
        catch (Exception ex) { Paths.Log("client handler: " + ex.Message); }
    }

    private bool VerifyToken(Dictionary<string, string> headers)
    {
        if (!headers.TryGetValue("X-CUA-Token", out var got)) return false;
        var a = Encoding.UTF8.GetBytes(got);
        var b = Encoding.UTF8.GetBytes(_token);
        return a.Length == b.Length && CryptographicOperations.FixedTimeEquals(a, b);
    }

    private static Dictionary<string, object?> BuildError(string code, string message, Dictionary<string, object?> extra)
    {
        var e = new Dictionary<string, object?> { ["code"] = code, ["message"] = message };
        foreach (var kv in extra) e[kv.Key] = kv.Value;
        return e;
    }

    private static string Error(string code, string message) => JsonSerializer.Serialize(new Dictionary<string, object?> { ["ok"] = false, ["error"] = new Dictionary<string, object?> { ["code"] = code, ["message"] = message } }, Json.Options);

    private static async Task WriteAsync(Stream stream, int status, string json)
    {
        string reason = status switch { 200 => "OK", 400 => "Bad Request", 401 => "Unauthorized", 403 => "Forbidden", 404 => "Not Found", 413 => "Payload Too Large", 431 => "Request Header Fields Too Large", _ => "Error" };
        var body = Encoding.UTF8.GetBytes(json);
        var head = Encoding.ASCII.GetBytes($"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {body.Length}\r\nConnection: close\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n\r\n");
        await stream.WriteAsync(head).ConfigureAwait(false);
        await stream.WriteAsync(body).ConfigureAwait(false);
        await stream.FlushAsync().ConfigureAwait(false);
    }
}
