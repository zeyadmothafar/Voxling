// A window made with the UI framework of Windows' own Settings and Calculator, for scripts/screen_step_bench.py, which
// compiles it with the C# compiler that is part of Windows and starts it on a hidden desktop. Every press is a line of output.
//     xaml_standin.exe settings | calculator
using System; using System.Drawing; using System.Runtime.InteropServices; using System.Windows.Forms;
using X = Windows.UI.Xaml; using XC = Windows.UI.Xaml.Controls; using XH = Windows.UI.Xaml.Hosting;
using Auto = Windows.UI.Xaml.Automation.AutomationProperties;

[ComImport, Guid("3cbcf1bf-2f76-4e9c-96ab-e84b37972554"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface INative { void AttachToWindow(IntPtr parent); IntPtr WindowHandle { get; } }

static class Program {
    const int W = 900, H = 560;
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int t, uint flags);
    static void Did(string what) { Console.WriteLine(what); Console.Out.Flush(); }

    [STAThread] static void Main(string[] args) {
        var form = new Form { Text = args[0] == "calculator" ? "Calculator" : "Settings", StartPosition = FormStartPosition.Manual,
                              Left = 0, Top = 0, ClientSize = new Size(W, H) };
        XH.WindowsXamlManager.InitializeForCurrentThread();
        var source = new XH.DesktopWindowXamlSource();
        var native = (INative)(object)source;
        native.AttachToWindow(form.Handle);
        SetWindowPos(native.WindowHandle, IntPtr.Zero, 0, 0, W, H, 0x40);
        source.Content = args[0] == "calculator" ? Calculator() : Settings();
        form.Shown += (s, e) => Did("ready");
        Application.Run(form);
    }

    static X.UIElement Settings() {
        var page = new XC.StackPanel { Margin = new X.Thickness(24) };
        page.Children.Add(new XC.TextBlock { Text = "Display", FontSize = 28 });
        for (int i = 1; i <= 40; i++) {
            string name = i == 34 ? "Advanced display settings" : "Option number " + i;
            if (i % 3 == 0) { page.Children.Add(new XC.ToggleSwitch { Header = name }); continue; }
            var link = new XC.HyperlinkButton { Content = name, Margin = new X.Thickness(0, 10, 0, 10) };
            link.Click += (s, e) => {
                Did(name);
                if (name.StartsWith("Advanced")) {
                    page.Children.Clear();
                    page.Children.Add(new XC.TextBlock { Text = "Advanced display", FontSize = 28 });
                }
            };
            page.Children.Add(link);
        }
        return new XC.ScrollViewer { Content = page };
    }

    static X.UIElement Calculator() {
        string shows = "0", first = "", op = ""; bool fresh = true;
        var page = new XC.StackPanel { Margin = new X.Thickness(12) };
        var display = new XC.TextBlock { Text = "0", FontSize = 40 };
        var sum = new XC.TextBlock { Text = " ", FontSize = 16 };  // the line above the display, as the real one has
        Action show = () => {
            display.Text = shows; Auto.SetName(display, "Display is " + shows);
            sum.Text = first + " " + op; Auto.SetName(sum, "Expression is " + first + " " + op);
        };
        show();
        var others = new XC.StackPanel { Orientation = XC.Orientation.Horizontal };
        for (int i = 1; i <= 12; i++) others.Children.Add(new XC.Button { Content = "f" + (char)('a' + i) });
        page.Children.Add(others); page.Children.Add(sum); page.Children.Add(display);
        string[] keys = { "Seven|7|num7Button", "Eight|8|num8Button", "Nine|9|num9Button", "Divide by|/|divideButton",
            "Four|4|num4Button", "Five|5|num5Button", "Six|6|num6Button", "Multiply by|*|multiplyButton",
            "One|1|num1Button", "Two|2|num2Button", "Three|3|num3Button", "Minus|-|minusButton",
            "Zero|0|num0Button", "Decimal separator|.|decimalSeparatorButton", "Equals|=|equalButton", "Plus|+|plusButton" };
        XC.StackPanel row = null;
        for (int i = 0; i < keys.Length; i++) {
            if (i % 4 == 0) page.Children.Add(row = new XC.StackPanel { Orientation = XC.Orientation.Horizontal });
            var part = keys[i].Split('|');
            var key = new XC.Button { Content = part[1], Width = 90, Height = 56 };
            Auto.SetName(key, part[0]); Auto.SetAutomationId(key, part[2]);
            key.Click += (s, e) => {
                Did(part[0]);
                if (char.IsDigit(part[1][0]) || part[1] == ".") { shows = fresh ? part[1] : shows + part[1]; fresh = false; }
                else if (part[1] == "=") {
                    double a = double.Parse(first), b = double.Parse(shows);
                    shows = (op == "*" ? a * b : op == "/" ? a / b : op == "+" ? a + b : a - b).ToString(); fresh = true;
                } else { first = shows; op = part[1]; fresh = true; }
                show();
            };
            row.Children.Add(key);
        }
        return page;
    }
}
