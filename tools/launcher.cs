using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class Launcher
{
    private static void PrepareDirectory(string path)
    {
        if (Directory.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("运行目录需要保存在程序文件夹内。");
        Directory.CreateDirectory(path);
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string script = Path.Combine(root, "tools", "portable_start.ps1");
        bool prepareOnly = Array.IndexOf(args, "--prepare-only") >= 0;
        bool prepared = File.Exists(Path.Combine(root, "runtime", "deps_ok.json"));
        try
        {
            string runtime = Path.Combine(root, "runtime");
            string temp = Path.Combine(runtime, "tmp");
            PrepareDirectory(runtime);
            PrepareDirectory(temp);
            string powershell = Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe");
            var start = new ProcessStartInfo(powershell)
            {
                Arguments = "-NoProfile -ExecutionPolicy Bypass -File \"" + script + "\"" +
                            (prepareOnly ? " -PrepareOnly" : ""),
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = prepared || prepareOnly
            };
            start.EnvironmentVariables["TEMP"] = temp;
            start.EnvironmentVariables["TMP"] = temp;
            start.EnvironmentVariables["TMPDIR"] = temp;
            using (Process process = Process.Start(start))
            {
                process.WaitForExit();
                if (process.ExitCode != 0 && !prepareOnly)
                    MessageBox.Show("运行环境准备失败。请查看程序目录中的 runtime\\setup.log 后重试。",
                                    "新龙娘pcr", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return process.ExitCode;
            }
        }
        catch (Exception exception)
        {
            if (!prepareOnly)
                MessageBox.Show(exception.Message, "新龙娘pcr", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
