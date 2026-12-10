// cgent.exe 是 Windows GUI 启动器。它相对于自身寻找项目，不依赖启动目录或 cmd。
using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Windows.Forms;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            var root = AppDomain.CurrentDomain.BaseDirectory;
            var script = Path.Combine(root, "assistant.py");
            if (!File.Exists(script)) throw new FileNotFoundException("请将 cgent.exe 和 assistant.py 放在同一目录。");
            var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            var python = new[] {
                Environment.GetEnvironmentVariable("CGENT_PYTHONW"),
                Path.Combine(root, ".venv", "Scripts", "pythonw.exe"),
                Path.Combine(home, "anaconda3", "envs", "llama", "pythonw.exe"),
                Path.Combine(home, "miniconda3", "envs", "llama", "pythonw.exe")
            }.FirstOrDefault(s => !String.IsNullOrWhiteSpace(s) && Path.IsPathRooted(s) && File.Exists(s));
            if (python == null) throw new FileNotFoundException("找不到项目 Python 环境。请设置 CGENT_PYTHONW 为安装了项目依赖的 pythonw.exe 路径。");
            if (args.Any(s => s != "--demo" && s != "--no-qq"))
                throw new ArgumentException("支持的启动参数为 --demo 和 --no-qq。");
            var p = new ProcessStartInfo(python, "-B -X utf8 \"" + script + "\" " + String.Join(" ", args));
            p.WorkingDirectory = root;
            p.UseShellExecute = false;
            p.CreateNoWindow = true;
            using (var child = Process.Start(p)) { child.WaitForExit(); return child.ExitCode; }
        }
        catch (Exception e)
        {
            MessageBox.Show(e.Message, "Cgent 桌面助手", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
