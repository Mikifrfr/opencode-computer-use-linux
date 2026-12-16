using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.Runtime.InteropServices;

namespace OpenCode.Cua;

public sealed class CaptureResult : IDisposable
{
    public Bitmap Bitmap { get; set; }
    public Rectangle Region { get; set; }
    public string Method { get; set; } = "screen";
    public CaptureResult(Bitmap bmp, Rectangle region, string method) { Bitmap = bmp; Region = region; Method = method; }
    public void Dispose() => Bitmap.Dispose();
}

public static class Vision
{
    [DllImport("user32.dll")] private static extern bool PrintWindow(IntPtr hwnd, IntPtr hdcBlt, uint nFlags);
    private const uint PW_RENDERFULLCONTENT = 2;

    public static CaptureResult CaptureWindow(IntPtr hwnd)
    {
        if (Native.IsIconic(hwnd)) throw new CuaException("WINDOW_MINIMIZED", "Window is minimized; restore it or observe AX only.");
        var virt = Native.VirtualScreen;
        var frame = Native.FrameBounds(hwnd);
        var region = Rectangle.Intersect(frame, virt);
        if (region.Width < 2 || region.Height < 2) throw new CuaException("WINDOW_OFFSCREEN", $"Window frame {frame} is not visible on screen.");
        bool isForeground = Native.GetForegroundWindow() == hwnd;
        if (isForeground)
        {
            using var guard = Overlay.SuspendForScreenCapture();
            var bmp = CaptureScreen(region);
            return new CaptureResult(bmp, region, "screen");
        }
        var pw = CapturePrintWindow(hwnd, region.Width, region.Height);
        if (pw != null && !IsNearlyUniform(pw))
            return new CaptureResult(pw, region, "printwindow");
        pw?.Dispose();
        // Some GPU/Electron windows return blank through PrintWindow. Screen capture may show occluding windows but is better than nothing.
        using var fallbackGuard = Overlay.SuspendForScreenCapture();
        var fb = CaptureScreen(region);
        return new CaptureResult(fb, region, "screen-fallback");
    }

    public static Bitmap CaptureScreen(Rectangle region)
    {
        var bmp = new Bitmap(region.Width, region.Height, PixelFormat.Format32bppArgb);
        using var g = Graphics.FromImage(bmp);
        // The default CopyFromScreen path uses BitBlt with CAPTUREBLT internally; passing a combined enum value is rejected by .NET's enum validation.
        g.CopyFromScreen(region.X, region.Y, 0, 0, region.Size);
        return bmp;
    }

    private static Bitmap? CapturePrintWindow(IntPtr hwnd, int w, int h)
    {
        try
        {
            var bmp = new Bitmap(w, h, PixelFormat.Format32bppArgb);
            using var g = Graphics.FromImage(bmp);
            IntPtr hdc = g.GetHdc();
            bool ok;
            try { ok = PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT); }
            finally { g.ReleaseHdc(hdc); }
            if (!ok) { bmp.Dispose(); return null; }
            return bmp;
        }
        catch { return null; }
    }

    public static bool IsNearlyUniform(Bitmap bmp)
    {
        try
        {
            int min = 255, max = 0, nonBlack = 0, samples = 0;
            int stepX = Math.Max(1, bmp.Width / 32), stepY = Math.Max(1, bmp.Height / 32);
            for (int y = stepY / 2; y < bmp.Height; y += stepY)
            for (int x = stepX / 2; x < bmp.Width; x += stepX)
            {
                var c = bmp.GetPixel(x, y);
                int lum = (c.R * 3 + c.G * 6 + c.B) / 10;
                min = Math.Min(min, lum); max = Math.Max(max, lum);
                if (lum > 12) nonBlack++;
                samples++;
            }
            return samples == 0 || (max - min < 6) || nonBlack == 0;
        }
        catch { return false; }
    }

    public static byte[] GetPixels(Bitmap bmp)
    {
        var rect = new Rectangle(0, 0, bmp.Width, bmp.Height);
        var data = bmp.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        try
        {
            int stride = Math.Abs(data.Stride);
            var bytes = new byte[stride * bmp.Height];
            if (data.Stride == stride) Marshal.Copy(data.Scan0, bytes, 0, bytes.Length);
            else
            {
                for (int y = 0; y < bmp.Height; y++)
                    Marshal.Copy(IntPtr.Add(data.Scan0, y * data.Stride), bytes, y * stride, stride);
            }
            return bytes;
        }
        finally { bmp.UnlockBits(data); }
    }

    public sealed class DiffResult
    {
        public int ChangedCells { get; set; }
        public int TotalCells { get; set; }
        public List<Point> Cells { get; set; } = new();
        public List<Rectangle> Clusters { get; set; } = new();
        public Rectangle CellBBox { get; set; }
        public double Fraction => TotalCells == 0 ? 1 : (double)ChangedCells / TotalCells;
    }

    public static DiffResult Diff(byte[] prev, int prevW, int prevH, byte[] cur, int curW, int curH, int cell = 48, int threshold = 24, int sampleStep = 4)
    {
        var res = new DiffResult { TotalCells = 0 };
        if (prevW != curW || prevH != curH) { res.ChangedCells = 1; res.TotalCells = 1; res.CellBBox = new Rectangle(0, 0, curW, curH); return res; }
        int cols = (curW + cell - 1) / cell, rows = (curH + cell - 1) / cell;
        res.TotalCells = cols * rows;
        int minCx = int.MaxValue, minCy = int.MaxValue, maxCx = -1, maxCy = -1;
        for (int cy = 0; cy < rows; cy++)
        for (int cx = 0; cx < cols; cx++)
        {
            bool changed = false;
            int x0 = cx * cell, x1 = Math.Min(curW, x0 + cell);
            int y0 = cy * cell, y1 = Math.Min(curH, y0 + cell);
            for (int y = y0; y < y1 && !changed; y += sampleStep)
            {
                int row = y * curW * 4;
                for (int x = x0; x < x1; x += sampleStep)
                {
                    int i = row + x * 4;
                    int db = Math.Abs(cur[i] - prev[i]), dg = Math.Abs(cur[i + 1] - prev[i + 1]), dr = Math.Abs(cur[i + 2] - prev[i + 2]);
                    if ((db * 2 + dg * 5 + dr * 3) / 10 > threshold) { changed = true; break; }
                }
            }
            if (changed)
            {
                res.Cells.Add(new Point(cx, cy));
                minCx = Math.Min(minCx, cx); minCy = Math.Min(minCy, cy); maxCx = Math.Max(maxCx, cx); maxCy = Math.Max(maxCy, cy);
            }
        }
        res.ChangedCells = res.Cells.Count;
        if (res.Cells.Count > 0)
        {
            int x = minCx * cell, y = minCy * cell;
            int r = Math.Min(curW, (maxCx + 1) * cell), b = Math.Min(curH, (maxCy + 1) * cell);
            res.CellBBox = new Rectangle(x, y, r - x, b - y);
            // Connected components of changed cells (8-neighborhood) let the renderer crop to the main visual change
            // instead of falling back to a full-window screenshot when changes are scattered.
            var cellSet = new HashSet<Point>(res.Cells);
            var visited = new HashSet<Point>();
            var clusters = new List<(int Count, Rectangle Rect)>();
            var queue = new Queue<Point>();
            foreach (var start in res.Cells)
            {
                if (!visited.Add(start)) continue;
                queue.Enqueue(start);
                int count = 0, cminX = int.MaxValue, cminY = int.MaxValue, cmaxX = -1, cmaxY = -1;
                while (queue.Count > 0)
                {
                    var p = queue.Dequeue();
                    count++;
                    cminX = Math.Min(cminX, p.X); cminY = Math.Min(cminY, p.Y);
                    cmaxX = Math.Max(cmaxX, p.X); cmaxY = Math.Max(cmaxY, p.Y);
                    for (int dy = -1; dy <= 1; dy++)
                    for (int dx = -1; dx <= 1; dx++)
                    {
                        if (dx == 0 && dy == 0) continue;
                        var n = new Point(p.X + dx, p.Y + dy);
                        if (cellSet.Contains(n) && visited.Add(n)) queue.Enqueue(n);
                    }
                }
                int px = cminX * cell, py = cminY * cell;
                int pr = Math.Min(curW, (cmaxX + 1) * cell), pb = Math.Min(curH, (cmaxY + 1) * cell);
                clusters.Add((count, new Rectangle(px, py, pr - px, pb - py)));
            }
            res.Clusters = clusters.OrderByDescending(c => c.Count).ThenByDescending(c => (long)c.Rect.Width * c.Rect.Height).Select(c => c.Rect).ToList();
        }
        return res;
    }

    public sealed class RenderResult
    {
        public ImagePayload Payload { get; set; } = new();
        public List<UiElementInfo> Annotated { get; set; } = new();
        public int LabeledCount { get; set; }
        public int RedactedCount { get; set; }
    }

    private static readonly HashSet<string> ContainerRoles = new()
    {
        "window", "pane", "titlebar", "menubar", "toolbar", "group", "list", "progressbar", "image", "separator", "header", "scrollbar", "text", "menu",
    };

    private static bool ShouldAnnotate(UiElementInfo el)
    {
        bool patternAction = el.Actions.Any(a => a is "invoke" or "toggle" or "select" or "expand" or "set_value" or "scroll" or "scroll_into_view");
        if (ContainerRoles.Contains(el.Role)) return el.Role == "text" && patternAction;
        if (el.Role == "custom" && !patternAction && el.Name.Length == 0) return false;
        return true;
    }

    public static RenderResult Render(
        Bitmap raw, Rectangle rawScreenRegion, Rectangle cropScreenRegion, bool annotate,
        List<UiElementInfo>? elements, List<Rectangle> redactRects, int maxWidth, int maxHeight,
        bool fullImage, DiffResult? diff, Rectangle diffRegion)
    {
        cropScreenRegion = Rectangle.Intersect(cropScreenRegion, rawScreenRegion);
        if (cropScreenRegion.Width < 1 || cropScreenRegion.Height < 1) throw new CuaException("BAD_REGION", "Requested image region is empty.");
        var rel = new Rectangle(cropScreenRegion.X - rawScreenRegion.X, cropScreenRegion.Y - rawScreenRegion.Y, cropScreenRegion.Width, cropScreenRegion.Height);
        using var crop = raw.Clone(rel, PixelFormat.Format32bppArgb);
        double scale = Math.Min(1.0, Math.Min((double)maxWidth / crop.Width, (double)maxHeight / crop.Height));
        int outW = Math.Max(1, (int)Math.Round(crop.Width * scale)), outH = Math.Max(1, (int)Math.Round(crop.Height * scale));
        using var output = new Bitmap(outW, outH, PixelFormat.Format32bppArgb);
        using (var g = Graphics.FromImage(output))
        {
            g.InterpolationMode = scale < 0.999 ? InterpolationMode.HighQualityBicubic : InterpolationMode.NearestNeighbor;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            g.DrawImage(crop, new Rectangle(0, 0, outW, outH), new Rectangle(0, 0, crop.Width, crop.Height), GraphicsUnit.Pixel);
            float sx = (float)outW / crop.Width, sy = (float)outH / crop.Height;
            RectangleF Map(Rectangle r) => new((r.X - cropScreenRegion.X) * sx, (r.Y - cropScreenRegion.Y) * sy, r.Width * sx, r.Height * sy);

            var result = new RenderResult { Payload = new ImagePayload { Region = ScreenRect.ToArray(cropScreenRegion), Width = outW, Height = outH, FullImage = fullImage } };

            // Element annotations
            int labeled = 0;
            if (annotate && elements != null)
            {
                using var outline = new Pen(Color.FromArgb(210, 255, 178, 44), Math.Max(1.5f, 2f));
                using var labelBg = new SolidBrush(Color.FromArgb(238, 255, 178, 44));
                using var labelFg = new SolidBrush(Color.FromArgb(255, 22, 22, 26));
                using var labelFont = new Font("Segoe UI", outW > 900 ? 9.5f : 8.5f, FontStyle.Bold, GraphicsUnit.Point);
                foreach (var el in elements)
                {
                    if (!ShouldAnnotate(el)) continue;
                    var r = ScreenRect.FromArray(el.Rect);
                    if (r.Width < 3 || r.Height < 3) continue;
                    if (!r.IntersectsWith(cropScreenRegion)) continue;
                    var mr = Map(r);
                    // Clamp border drawing into the image bounds.
                    var clamped = RectangleF.Intersect(mr, new RectangleF(0, 0, outW, outH));
                    if (clamped.Width < 4 || clamped.Height < 4) continue;
                    g.DrawRectangle(outline, clamped.X, clamped.Y, clamped.Width, clamped.Height);
                    if (labeled < 110)
                    {
                        string label = "#" + el.Id;
                        var size = g.MeasureString(label, labelFont);
                        float lw = Math.Max(20, size.Width + 4), lh = size.Height + 1;
                        float lx = Math.Clamp(clamped.X, 0, Math.Max(0, outW - lw));
                        float ly = Math.Clamp(clamped.Y, 0, Math.Max(0, outH - lh));
                        g.FillRectangle(labelBg, lx, ly, lw, lh);
                        g.DrawString(label, labelFont, labelFg, lx + 1.5f, ly - 1f);
                        labeled++;
                        result.Annotated.Add(el);
                    }
                }
            }
            result.LabeledCount = labeled;

            // Sensitive regions: black boxes rendered after annotations so content is never shown.
            int redacted = 0;
            if (redactRects.Count > 0)
            {
                using var black = new SolidBrush(Color.FromArgb(255, 12, 12, 15));
                using var rp = new Pen(Color.FromArgb(255, 110, 110, 125), 1.5f);
                using var rf = new Font("Segoe UI", 8f, FontStyle.Bold, GraphicsUnit.Point);
                using var rb = new SolidBrush(Color.FromArgb(210, 210, 215, 225));
                foreach (var rr in redactRects)
                {
                    if (rr.Width < 2 || rr.Height < 2) continue;
                    if (!rr.IntersectsWith(cropScreenRegion)) continue;
                    var mr = Map(rr);
                    var clamped = RectangleF.Intersect(mr, new RectangleF(0, 0, outW, outH));
                    if (clamped.Width < 1 || clamped.Height < 1) continue;
                    g.FillRectangle(black, clamped);
                    g.DrawRectangle(rp, clamped.X, clamped.Y, clamped.Width, clamped.Height);
                    if (clamped.Width > 65 && clamped.Height > 18) g.DrawString("redacted", rf, rb, clamped.X + 4, clamped.Y + 2);
                    redacted++;
                }
            }
            result.RedactedCount = redacted;

            using var ms = new MemoryStream();
            var codec = ImageCodecInfo.GetImageEncoders().First(c => c.MimeType == "image/jpeg");
            using var ep = new EncoderParameters(1);
            ep.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, outW < 500 ? 82L : 76L);
            output.Save(ms, codec, ep);
            result.Payload.Data = Convert.ToBase64String(ms.ToArray());
            result.Payload.Mime = "image/jpeg";
            result.Payload.RawBytes = (int)ms.Length;
            foreach (var el in result.Annotated) result.Payload.FullImage = fullImage;
            if (diff != null)
            {
                result.Payload.ChangedCells = diff.ChangedCells;
                result.Payload.TotalCells = diff.TotalCells;
                result.Payload.ChangeFraction = Math.Round(diff.Fraction, 4);
                result.Payload.DiffRegion = ScreenRect.ToArray(diffRegion);
                result.Payload.FullImage = fullImage;
            }
            return result;
        }
    }

    public static string EncodeTinyPng(Bitmap bmp)
    {
        using var ms = new MemoryStream();
        bmp.Save(ms, ImageFormat.Png);
        return Convert.ToBase64String(ms.ToArray());
    }
}
