using System;
using System.IO;
using System.Diagnostics;
using System.Security.Cryptography;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows.Forms;

internal static class WindowsLauncher
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool SetDllDirectory(string lpPathName);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr LoadLibrary(string lpFileName);

    [DllImport("kernel32.dll", CharSet = CharSet.Ansi, ExactSpelling = true, SetLastError = true)]
    private static extern IntPtr GetProcAddress(IntPtr hModule, string procName);

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string AppID);

    [DllImport("user32.dll")]
    private static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    [UnmanagedFunctionPointer(CallingConvention.Cdecl, CharSet = CharSet.Unicode)]
    private delegate int PyMainDelegate(int argc, string[] argv);

    [STAThread]
    private static int Main(string[] args)
    {
        // Keep the tray's Windows notification identity on CM1B.exe too.
        bool tray = args.Length == 1 && (args[0] == "--tray-tr" || args[0] == "--tray-en");
        if (args.Length > 1 || (!tray && args.Length == 1 && args[0] != "--sandbox" && args[0] != "--sandbox-smoke" && args[0] != "--login"))
            return Error("Open CM1B.exe without arguments or use --sandbox for a disposable preview.");

        try { SetCurrentProcessExplicitAppUserModelID("com.cm1b.desktop"); } catch { }
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch { } // PER_MONITOR_AWARE_V2

        string package = AppDomain.CurrentDomain.BaseDirectory;
        // The root EXE is a copy of the chosen version's launcher. Existing
        // MCP servers retain their exact Python executable and import paths.
        string versions = Path.Combine(package, "versions");
        if (Directory.Exists(versions))
        {
            try
            {
                var self = System.Reflection.Assembly.GetExecutingAssembly();
                string digest = HashFile(self.Location);
                string leaf = self.GetName().Version.ToString(3) + "-" + digest.Substring(0, 16);
                string home = Path.Combine(versions, leaf);
                string exe = Path.Combine(home, "CM1B.exe");
                if (Directory.Exists(home))
                {
                    foreach (string part in new string[] { versions, home, exe })
                        if ((File.GetAttributes(part) & FileAttributes.ReparsePoint) != 0)
                            return Error("Invalid CM1B installation folder.");
                    if (HashFile(exe) != digest || Directory.Exists(Path.Combine(home, "versions")))
                        return Error("The CM1B launcher does not match the installed package.");
                    // Only the fixed flags validated above can be forwarded.
                    var start = new ProcessStartInfo(exe, String.Join(" ", args));
                    start.WorkingDirectory = home;
                    start.UseShellExecute = false;
                    using (var child = Process.Start(start))
                    {
                        if (child == null) return 1;
                        if (!tray && (args.Length == 0 || args[0] != "--sandbox-smoke")) return 0;
                        child.WaitForExit();
                        return child.ExitCode;
                    }
                }
            }
            catch (Exception error)
            {
                return Error("CM1B could not open the installed version. " + error.Message);
            }
        }
        string runtime = Path.Combine(package, "runtime");
        string python = Path.Combine(runtime, "python.exe");
        string app = Path.Combine(package, "app");
        string script = tray ? Path.Combine(app, "cm1b_install", "desktop", "tray_host.py")
                             : Path.Combine(app, "try_setup.py");
        if (!File.Exists(python) || !File.Exists(script))
            return Error("Extract the entire CM1B folder before opening CM1B.exe.");

        string pythonDll = FindPythonDll(runtime);
        if (pythonDll == null)
            return Error("CM1B could not find its bundled Python runtime library. Extract a fresh copy of the package.");

        try
        {
            Environment.CurrentDirectory = app;
            Environment.SetEnvironmentVariable("CM1B_PYTHON_EXECUTABLE", python);
            SetDllDirectory(runtime);
            IntPtr module = LoadLibrary(pythonDll);
            if (module == IntPtr.Zero)
                return Error("Windows could not load the CM1B runtime library (error " + Marshal.GetLastWin32Error() + ").");
            IntPtr entry = GetProcAddress(module, "Py_Main");
            if (entry == IntPtr.Zero)
                return Error("The bundled Python runtime is missing Py_Main.");

            var pyMain = (PyMainDelegate)Marshal.GetDelegateForFunctionPointer(entry, typeof(PyMainDelegate));
            string[] pyArgs = tray
                ? new string[] { python, "-IB", "-X", "utf8", script, args[0].Substring(7) }
                : args.Length == 1
                ? new string[] { python, "-EsB", "-X", "utf8", script, args[0] }
                : new string[] { python, "-EsB", "-X", "utf8", script };
            int code = pyMain(pyArgs.Length, pyArgs);
            if (tray) return code;
            if (code != 0)
                return Error("CM1B could not start (exit code " + code + "). Extract a fresh copy of the package.");
            return 0;
        }
        catch (Exception error)
        {
            return Error("Windows could not open the CM1B runtime.\n\n" + error.Message);
        }
    }

    private static string HashFile(string path)
    {
        using (var file = File.OpenRead(path))
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
    }

    private static string FindPythonDll(string runtime)
    {
        if (!Directory.Exists(runtime))
            return null;
        foreach (string path in Directory.GetFiles(runtime, "python3*.dll"))
        {
            string name = Path.GetFileName(path);
            if (Regex.IsMatch(name, @"^python3\d+\.dll$", RegexOptions.IgnoreCase))
                return path;
        }
        return null;
    }

    private static int Error(string message)
    {
        MessageBox.Show(message, "CM1B", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }
}
