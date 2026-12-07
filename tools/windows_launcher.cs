using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class WindowsLauncher
{
    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length > 1 || (args.Length == 1 && args[0] != "--sandbox"))
            return Error("Open CM1B.exe without arguments or use --sandbox for a disposable preview.");

        string package = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(package, "runtime", "python.exe");
        string app = Path.Combine(package, "app");
        string script = Path.Combine(app, "try_setup.py");
        if (!File.Exists(python) || !File.Exists(script))
            return Error("Extract the entire CM1B folder before opening CM1B.exe.");

        var start = new ProcessStartInfo
        {
            FileName = python,
            WorkingDirectory = app,
            Arguments = "-EsB -X utf8 \"" + script + "\"" + (args.Length == 1 ? " --sandbox" : ""),
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardError = true,
        };
        try
        {
            using (Process child = Process.Start(start))
            {
                string details = child.StandardError.ReadToEnd().Trim();
                child.WaitForExit();
                if (child.ExitCode == 0)
                    return 0;
                return Error(details.Length == 0 ? "CM1B could not start. Extract a fresh copy of the package." : details);
            }
        }
        catch (System.ComponentModel.Win32Exception error)
        {
            return Error("Windows could not open the CM1B runtime.\n\n" + error.Message);
        }
    }

    private static int Error(string message)
    {
        MessageBox.Show(message, "CM1B", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }
}
