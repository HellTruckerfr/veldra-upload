using System;
using System.IO;
using System.Collections.Concurrent;
using System.Threading;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class UploadHost
{
    static volatile bool inputEnded;
    const string Home = "https://veldra-upload.local/index.html";

    static void Trace(string stage)
    {
        if (Environment.GetEnvironmentVariable("VELDRA_UPLOAD_WEBVIEW2_SMOKE") == "1")
            Console.Error.WriteLine(stage);
    }

    static string Decode(string value) { return Encoding.UTF8.GetString(Convert.FromBase64String(value)); }

    static string PickPath(Form owner, string kind, string title, string start, string filters)
    {
        if (kind == "folder") {
            using (var dialog = new FolderBrowserDialog { Description = title, SelectedPath = start, ShowNewFolderButton = true })
                return dialog.ShowDialog(owner) == DialogResult.OK ? dialog.SelectedPath : "";
        }
        if (kind != "open" && kind != "save") return "";
        using (FileDialog dialog = kind == "save" ? (FileDialog)new SaveFileDialog() : new OpenFileDialog()) {
            dialog.Title = title;
            dialog.Filter = filters;
            if (Directory.Exists(start)) dialog.InitialDirectory = start;
            else if (!String.IsNullOrEmpty(start)) {
                dialog.InitialDirectory = Path.GetDirectoryName(start);
                dialog.FileName = Path.GetFileName(start);
            }
            return dialog.ShowDialog(owner) == DialogResult.OK ? dialog.FileName : "";
        }
    }

    [STAThread]
    static void Main(string[] args)
    {
        if (args.Length != 1 || !Directory.Exists(args[0])) return;
        bool integrated = Environment.GetEnvironmentVariable("VELDRA_UPLOAD_WEBVIEW2_SITE") == "1";
        Console.InputEncoding = new UTF8Encoding(false);
        Console.OutputEncoding = new UTF8Encoding(false);
        Application.EnableVisualStyles();
        using (var input = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false)))
        using (var form = new Form { Text = "Veldra Upload — WebView2", Width = 1280, Height = 880, MinimumSize = new System.Drawing.Size(800, 540) })
        using (var view = new WebView2 { Dock = DockStyle.Fill })
        using (var split = new SplitContainer {
            Dock = DockStyle.Fill, Panel2Collapsed = true,
            FixedPanel = FixedPanel.None, SplitterWidth = 6
        })
        using (var site = new WebView2 { Dock = DockStyle.Fill })
        using (var tools = new ToolStrip { Dock = DockStyle.Top, GripStyle = ToolStripGripStyle.Hidden })
        {
            using (var icon = System.Drawing.Icon.ExtractAssociatedIcon(Application.ExecutablePath))
            {
                form.Icon = icon == null ? null : (System.Drawing.Icon)icon.Clone();
            }
            bool closing = false;
            var incoming = new ConcurrentQueue<string>();
            var bootstrap = new TaskCompletionSource<string>();
            inputEnded = false;
            var reader = new Thread(() => {
                try {
                    bootstrap.SetResult(input.ReadLine());
                    string line;
                    Trace("Lecteur prêt");
                    while ((line = input.ReadLine()) != null) {
                        Trace("Ligne moteur lue");
                        incoming.Enqueue(line);
                    }
                } catch (IOException error) {
                    bootstrap.TrySetException(error);
                } finally {
                    inputEnded = true;
                }
            }) { IsBackground = true };
            reader.Start();
            form.Controls.Add(split);
            split.Panel1.Controls.Add(view);
            split.Panel2.Controls.Add(site);
            split.Panel2.Controls.Add(tools);
            var back = new ToolStripButton("Précédent") { Enabled = false };
            var forward = new ToolStripButton("Suivant") { Enabled = false };
            var reload = new ToolStripButton("Actualiser") { Enabled = false };
            var closeSite = new ToolStripButton("Fermer le site") { Alignment = ToolStripItemAlignment.Right };
            var status = new ToolStripLabel("Chargement de Veldra…");
            tools.Items.AddRange(new ToolStripItem[] { back, forward, reload, status, closeSite });
            closeSite.Click += (sender, e) => { split.Panel2Collapsed = true; };

            bool opening = false;
            Func<Task> toggleSite = async () => {
                if (!split.Panel2Collapsed) { split.Panel2Collapsed = true; return; }
                split.Panel2Collapsed = false;
                split.SplitterDistance = split.ClientSize.Width / 2;
                if (site.CoreWebView2 != null || opening) return;
                opening = true;
                try {
                    bool smoke = Environment.GetEnvironmentVariable("VELDRA_UPLOAD_WEBVIEW2_SMOKE") == "1";
                    var profile = smoke ? Path.Combine(Path.GetTempPath(), "VeldraIntegratedSiteSmoke")
                        : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VeldraWebView2Comparison");
                    var environment = await CoreWebView2Environment.CreateAsync(null, profile);
                    if (form.IsDisposed) return;
                    await site.EnsureCoreWebView2Async(environment);
                    if (form.IsDisposed) return;
                    var browser = site.CoreWebView2;
                    browser.Settings.IsWebMessageEnabled = false;
                    browser.Settings.AreHostObjectsAllowed = false;
                    browser.Settings.AreDevToolsEnabled = false;
                    browser.NewWindowRequested += (sender, e) => e.Handled = true;
                    back.Click += (sender, e) => { if (browser.CanGoBack) browser.GoBack(); };
                    forward.Click += (sender, e) => { if (browser.CanGoForward) browser.GoForward(); };
                    reload.Click += (sender, e) => browser.Reload();
                    reload.Enabled = true;
                    browser.HistoryChanged += (sender, e) => {
                        back.Enabled = browser.CanGoBack;
                        forward.Enabled = browser.CanGoForward;
                    };
                    browser.NavigationCompleted += (sender, e) => {
                        status.Text = e.IsSuccess ? "veldra.cc" : "Chargement impossible. Clique sur Actualiser.";
                        Trace("Navigateur intégré : " + (e.IsSuccess ? "OK" : "échec"));
                    };
                    if (smoke) {
                        browser.NavigateToString("<html><body>Test du navigateur intégré</body></html>");
                    } else {
                        browser.NavigationStarting += (sender, e) => {
                            Uri url;
                            e.Cancel = !Uri.TryCreate(e.Uri, UriKind.Absolute, out url)
                                || url.Scheme != "https" || url.Host != "veldra.cc" || !url.IsDefaultPort;
                        };
                        browser.Navigate("https://veldra.cc/");
                    }
                } catch (Exception error) {
                    if (!form.IsDisposed) status.Text = "Le navigateur WebView2 n’a pas démarré.";
                    Console.Error.WriteLine(error);
                } finally {
                    opening = false;
                }
            };
            form.FormClosing += (sender, e) => {
                if (closing) return;
                e.Cancel = true;
                Console.WriteLine("close");
            };
            form.Shown += async delegate {
                try {
                    string script = await bootstrap.Task;
                    Trace("Bootstrap reçu");
                    if (script == null) throw new IOException("Le moteur Veldra ne répond pas.");
                    string profile = Path.Combine(Path.GetTempPath(), "VeldraUploadWebView2Local");
                    await view.EnsureCoreWebView2Async(await CoreWebView2Environment.CreateAsync(null, profile));
                    Trace("WebView2 initialisé");
                    var core = view.CoreWebView2;
                    core.Settings.AreDevToolsEnabled = false;
                    core.Settings.AreHostObjectsAllowed = false;
                    core.Settings.AreDefaultContextMenusEnabled = false;
                    core.Settings.IsStatusBarEnabled = false;
                    core.SetVirtualHostNameToFolderMapping("veldra-upload.local", args[0], CoreWebView2HostResourceAccessKind.Deny);
                    core.NavigationStarting += (sender, e) => e.Cancel = e.Uri != Home;
                    core.FrameNavigationStarting += (sender, e) => e.Cancel = true;
                    core.NewWindowRequested += (sender, e) => e.Handled = true;
                    core.DownloadStarting += (sender, e) => e.Cancel = true;
                    core.WebMessageReceived += async (sender, e) => {
                        if (e.Source != Home) return;
                        if (integrated && e.WebMessageAsJson == "\"toggle-site\"") { await toggleSite(); return; }
                        Trace("Message interface reçu");
                        Console.WriteLine(e.WebMessageAsJson);
                    };
                    string bridge = Encoding.UTF8.GetString(Convert.FromBase64String(script));
                    if (integrated) bridge += @"
                        document.addEventListener('click', event => {
                            if (!event.target.closest?.('#task-site')) return;
                            event.stopImmediatePropagation();
                            chrome.webview.postMessage('toggle-site');
                        }, true);
                    ";
                    await core.AddScriptToExecuteOnDocumentCreatedAsync(bridge);
                    var pump = new System.Windows.Forms.Timer { Interval = 15 };
                    form.FormClosed += (sender, e) => pump.Dispose();
                    pump.Tick += (sender, e) => {
                        string message;
                        while (incoming.TryDequeue(out message)) {
                            if (message.StartsWith("dialog:")) {
                                string result = "";
                                try {
                                    var parts = message.Split(':');
                                    if (parts.Length == 6)
                                        result = PickPath(form, parts[2], Decode(parts[3]), Decode(parts[4]), Decode(parts[5]));
                                } catch (Exception) { result = ""; }
                                Console.WriteLine("dialog-result:" + message.Split(':')[1] + ":" + Convert.ToBase64String(Encoding.UTF8.GetBytes(result)));
                            } else core.PostWebMessageAsJson(message);
                        }
                        if (inputEnded) {
                            closing = true;
                            form.Close();
                        }
                    };
                    core.NavigationCompleted += async (sender, e) => {
                        Trace("Navigation : " + e.IsSuccess + " " + e.WebErrorStatus);
                        if (e.IsSuccess) pump.Start();
                        if (e.IsSuccess && integrated && Environment.GetEnvironmentVariable("VELDRA_UPLOAD_WEBVIEW2_SMOKE") == "1")
                            await toggleSite();
                    };
                    core.Navigate(Home);
                } catch (Exception error) {
                    if (form.IsDisposed) return;
                    closing = true;
                    Console.Error.WriteLine(error);
                    form.Close();
                }
            };
            Application.Run(form);
        }
    }
}