using System.Globalization;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace CuaFixtureApp;

public partial class MainWindow : Window
{
    private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromMilliseconds(40) };
    private int _progress;

    public MainWindow()
    {
        InitializeComponent();
        AutomationProperties.SetAutomationId(ApplyButton, "ApplyButton");
        AutomationProperties.SetAutomationId(DialogButton, "DialogButton");
        AutomationProperties.SetAutomationId(ResetButton, "ResetButton");
        AutomationProperties.SetAutomationId(NameBox, "NameBox");
        AutomationProperties.SetAutomationId(StatusText, "StatusText");
        AutomationProperties.SetAutomationId(EnableToggle, "EnableToggle");
        AutomationProperties.SetAutomationId(ChoiceBox, "ChoiceBox");
        AutomationProperties.SetAutomationId(ItemsList, "ItemsList");
        AutomationProperties.SetAutomationId(SecretBox, "SecretBox");
        _timer.Tick += (_, _) =>
        {
            _progress = Math.Min(100, _progress + 10);
            Progress.Value = _progress;
            if (_progress >= 100) _timer.Stop();
        };
        OcrImage.Source = RenderOcrBitmap("Fixture OCR 8642");
    }

    private static BitmapSource RenderOcrBitmap(string text)
    {
        var visual = new DrawingVisual();
        using (var dc = visual.RenderOpen())
        {
            dc.DrawRectangle(Brushes.White, null, new Rect(0, 0, 400, 64));
            var ft = new FormattedText(text, CultureInfo.InvariantCulture, FlowDirection.LeftToRight,
                new Typeface(new FontFamily("Segoe UI"), FontStyles.Normal, FontWeights.SemiBold, FontStretches.Normal),
                30, Brushes.Black, 1.0);
            dc.DrawText(ft, new Point(12, 10));
        }
        var bmp = new RenderTargetBitmap(400, 64, 96, 96, PixelFormats.Pbgra32);
        bmp.Render(visual);
        bmp.Freeze();
        return bmp;
    }

    private void OcrImage_Click(object sender, System.Windows.Input.MouseButtonEventArgs e)
    {
        StatusText.Text = "OCR image clicked";
    }

    private async void ApplyButton_Click(object sender, RoutedEventArgs e)
    {
        StatusText.Text = "Applying...";
        _progress = 0;
        Progress.Value = 0;
        _timer.Start();
        await Task.Delay(450);
        StatusText.Text = $"Applied: {NameBox.Text}";
    }

    private void ResetButton_Click(object sender, RoutedEventArgs e)
    {
        NameBox.Text = "";
        StatusText.Text = "Idle";
        EnableToggle.IsChecked = false;
        ChoiceBox.SelectedIndex = 0;
        ItemsList.SelectedIndex = -1;
        SecretBox.Password = "";
        Progress.Value = 0;
        _progress = 0;
        _timer.Stop();
    }

    private void DialogButton_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new Window
        {
            Title = "Fixture Dialog",
            Width = 360,
            Height = 190,
            Owner = this,
            WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Background = System.Windows.Media.Brushes.White,
        };
        var panel = new StackPanel { Margin = new Thickness(20) };
        panel.Children.Add(new TextBlock { Text = "Confirm fixture action?", FontSize = 16, Margin = new Thickness(0, 0, 0, 16) });
        var ok = new Button { Content = "Dialog OK", Width = 120, Height = 34, HorizontalAlignment = HorizontalAlignment.Left };
        AutomationProperties.SetAutomationId(ok, "DialogOkButton");
        ok.Click += (_, _) => { StatusText.Text = "Dialog accepted"; dialog.DialogResult = true; };
        panel.Children.Add(ok);
        dialog.Content = panel;
        dialog.ShowDialog();
    }
}
