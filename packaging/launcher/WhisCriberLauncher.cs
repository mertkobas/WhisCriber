// WhisCriber launcher (Windows). Compiled by scripts/build_installer.ps1 with the C# compiler
// that ships with Windows (.NET Framework 4.x) - no SDK needed.
//
// 1. First start (or after an update): create the private Python environment with uv
//    (light parts only, ~1-2 minutes) and show progress in a small window.
// 2. Start the app (pythonw -m whiscriber app) without a console window.
//
// Everything lives in %LOCALAPPDATA%\WhisCriber (override: WHISCRIBER_HOME).
// The heavy transcription engine is installed later from the app's Setup page.

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Windows.Forms;

static class Launcher
{
    [STAThread]
    static int Main(string[] args)
    {
        string appDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
        string home = Environment.GetEnvironmentVariable("WHISCRIBER_HOME");
        if (string.IsNullOrEmpty(home))
            home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "WhisCriber");
        Directory.CreateDirectory(home);

        string venv = Path.Combine(home, "venv");
        string pythonw = Path.Combine(venv, "Scripts", "pythonw.exe");
        string uv = Path.Combine(appDir, "uv.exe");
        string versionFile = Path.Combine(appDir, "VERSION");
        string version = File.Exists(versionFile) ? File.ReadAllText(versionFile).Trim() : "dev";
        string stamp = Path.Combine(home, "installed-version.txt");

        bool needSync = !File.Exists(pythonw) || !File.Exists(stamp) || File.ReadAllText(stamp).Trim() != version;
        if (needSync)
        {
            if (!File.Exists(uv))
            {
                MessageBox.Show("uv.exe is missing from " + appDir + ". Please reinstall WhisCriber.", "WhisCriber",
                                MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            Application.EnableVisualStyles();
            var form = new SetupForm(uv, appDir, home, venv);
            Application.Run(form);
            if (!form.Succeeded) return 1;
            File.WriteAllText(stamp, version);
        }

        // Started by double-clicking a project file (<name>.whiscriber): open that project.
        string open = args.Length > 0 && File.Exists(args[0]) ? " \"" + args[0] + "\"" : "";
        var psi = new ProcessStartInfo(pythonw, "-m whiscriber app" + open)
        {
            UseShellExecute = false,
            WorkingDirectory = home,
        };
        Env(psi, uv, appDir, home, venv);
        try { Process.Start(psi); }
        catch (Exception e)
        {
            MessageBox.Show("WhisCriber could not start:\n" + e.Message, "WhisCriber", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        return 0;
    }

    // Shared by the setup step and the app (the app's Setup page calls uv again with these).
    public static void Env(ProcessStartInfo psi, string uv, string appDir, string home, string venv)
    {
        psi.EnvironmentVariables["WHISCRIBER_HOME"] = home;
        psi.EnvironmentVariables["WHISCRIBER_APPDIR"] = appDir;
        psi.EnvironmentVariables["WHISCRIBER_UV"] = uv;
        psi.EnvironmentVariables["UV_PROJECT_ENVIRONMENT"] = venv;
        psi.EnvironmentVariables["UV_PYTHON_INSTALL_DIR"] = Path.Combine(home, "python");
        psi.EnvironmentVariables["UV_PYTHON_PREFERENCE"] = "only-managed";  // never borrow a system Python
        if (string.IsNullOrEmpty(Environment.GetEnvironmentVariable("UV_CACHE_DIR")))
            psi.EnvironmentVariables["UV_CACHE_DIR"] = Path.Combine(home, "cache");
        psi.EnvironmentVariables["UV_NO_PROGRESS"] = "1";
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
    }
}

class SetupForm : Form
{
    readonly TextBox log = new TextBox();
    readonly Label label = new Label();
    readonly ProgressBar bar = new ProgressBar();
    readonly string uv, appDir, home, venv;
    public bool Succeeded;

    public SetupForm(string uv, string appDir, string home, string venv)
    {
        this.uv = uv; this.appDir = appDir; this.home = home; this.venv = venv;
        Text = "WhisCriber - first start";
        Width = 640; Height = 380;
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        Font = new Font("Segoe UI", 9.5f);

        label.Text = "Setting up WhisCriber for the first time (about 1-2 minutes).\n" +
                     "It downloads a private copy of Python and the app's components into\n" + home;
        label.SetBounds(16, 12, 600, 58);
        bar.Style = ProgressBarStyle.Marquee;
        bar.SetBounds(16, 74, 592, 18);
        log.Multiline = true; log.ReadOnly = true; log.ScrollBars = ScrollBars.Vertical;
        log.Font = new Font("Consolas", 8.5f);
        log.SetBounds(16, 102, 592, 220);
        Controls.Add(label); Controls.Add(bar); Controls.Add(log);
        Shown += (s, e) => Start();
    }

    void Append(string line)
    {
        if (string.IsNullOrEmpty(line)) return;
        BeginInvoke(new Action(() => { log.AppendText(line + Environment.NewLine); }));
    }

    void Start()
    {
        var psi = new ProcessStartInfo(uv, "sync --frozen --no-dev --inexact --project \"" + appDir + "\"")
        {
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
            WorkingDirectory = home,
        };
        Launcher.Env(psi, uv, appDir, home, venv);
        var p = new Process { StartInfo = psi, EnableRaisingEvents = true };
        p.OutputDataReceived += (s, e) => Append(e.Data);
        p.ErrorDataReceived += (s, e) => Append(e.Data);
        p.Exited += (s, e) => BeginInvoke(new Action(() => Finished(p.ExitCode)));
        try
        {
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
        }
        catch (Exception ex)
        {
            Append("Could not run uv: " + ex.Message);
            Finished(-1);
        }
    }

    void Finished(int code)
    {
        bar.Style = ProgressBarStyle.Continuous;
        bar.Value = 100;
        if (code == 0)
        {
            Succeeded = true;
            File.AppendAllText(Path.Combine(home, "setup.log"), log.Text);
            Close();
            return;
        }
        File.AppendAllText(Path.Combine(home, "setup.log"), log.Text);
        label.Text = "Setup did not finish (code " + code + "). Check the internet connection and start WhisCriber again.\n" +
                     "The log is saved in " + Path.Combine(home, "setup.log");
        label.ForeColor = Color.DarkRed;
    }
}
