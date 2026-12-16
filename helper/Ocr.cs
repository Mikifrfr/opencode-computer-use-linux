using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Text.RegularExpressions;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;
using Windows.Storage.Streams;

namespace OpenCode.Cua;

public sealed class OcrService
{
    private readonly SemaphoreSlim _gate = new(1, 1);
    private OcrEngine? _engine;
    private string _language = "";

    public string EngineLanguage => _language;
    public bool Available => _engine != null || OcrEngine.AvailableRecognizerLanguages.Count > 0;

    private OcrEngine? GetEngine()
    {
        if (_engine != null) return _engine;
        try
        {
            _engine = OcrEngine.TryCreateFromUserProfileLanguages();
            if (_engine == null && OcrEngine.AvailableRecognizerLanguages.Count > 0)
                _engine = OcrEngine.TryCreateFromLanguage(OcrEngine.AvailableRecognizerLanguages[0]);
            _language = _engine?.RecognizerLanguage.LanguageTag ?? "";
        }
        catch (Exception ex) { Paths.Log("OCR engine init failed: " + ex.Message); }
        return _engine;
    }

    public async Task<(List<OcrLine> Lines, string Language, long Ms)> RecognizeAsync(Bitmap bitmap, Rectangle screenOrigin, int offsetX, int offsetY)
    {
        var sw = System.Diagnostics.Stopwatch.StartNew();
        var engine = GetEngine();
        if (engine == null) return (new List<OcrLine>(), "", sw.ElapsedMilliseconds);
        await _gate.WaitAsync();
        try
        {
            using var ms = new MemoryStream();
            bitmap.Save(ms, ImageFormat.Bmp);
            ms.Position = 0;
            using var ras = new InMemoryRandomAccessStream();
            using (var writer = new DataWriter(ras.GetOutputStreamAt(0)))
            {
                writer.WriteBytes(ms.ToArray());
                await writer.StoreAsync();
                await writer.FlushAsync();
                writer.DetachStream();
            }
            ras.Seek(0);
            var decoder = await BitmapDecoder.CreateAsync(ras);
            using var sb = await decoder.GetSoftwareBitmapAsync(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Premultiplied);
            var res = await engine.RecognizeAsync(sb);
            var lines = new List<OcrLine>();
            foreach (var line in res.Lines)
            {
                var words = new List<OcrWord>();
                int minX = int.MaxValue, minY = int.MaxValue, maxX = int.MinValue, maxY = int.MinValue;
                foreach (var w in line.Words)
                {
                    if (string.IsNullOrWhiteSpace(w.Text)) continue;
                    var r = w.BoundingRect;
                    int x = (int)Math.Round(r.X) + screenOrigin.X + offsetX;
                    int y = (int)Math.Round(r.Y) + screenOrigin.Y + offsetY;
                    int ww = Math.Max(1, (int)Math.Round(r.Width));
                    int hh = Math.Max(1, (int)Math.Round(r.Height));
                    var ow = new OcrWord { Text = w.Text, Rect = new[] { x, y, ww, hh } };
                    words.Add(ow);
                    minX = Math.Min(minX, x); minY = Math.Min(minY, y); maxX = Math.Max(maxX, x + ww); maxY = Math.Max(maxY, y + hh);
                }
                if (words.Count == 0) continue;
                lines.Add(new OcrLine
                {
                    Text = string.Join(" ", words.Select(w => w.Text)),
                    Rect = new[] { minX, minY, Math.Max(1, maxX - minX), Math.Max(1, maxY - minY) },
                    Words = words,
                });
            }
            return (lines, _language, sw.ElapsedMilliseconds);
        }
        catch (Exception ex)
        {
            Paths.Log("OCR failed: " + ex.Message);
            return (new List<OcrLine>(), _language, sw.ElapsedMilliseconds);
        }
        finally { _gate.Release(); }
    }
}
