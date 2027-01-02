# Read-only Win32 queries for the Windows real-window check (prepended to each vm_shell script).
Add-Type -ReferencedAssemblies System.Drawing -TypeDefinition @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class GV {
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern IntPtr FindWindow(string c, string t);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern IntPtr GetWindowLongPtr(IntPtr h, int i);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowDisplayAffinity(IntPtr h, out uint a);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  public static string Title(IntPtr h) { var s = new StringBuilder(256); GetWindowText(h, s, 256); return s.ToString(); }
  public static string Info(string title) {
    var h = FindWindow(null, title);
    if (h == IntPtr.Zero) return "{\"found\":false}";
    long ex = GetWindowLongPtr(h, -20).ToInt64();
    uint aff; GetWindowDisplayAffinity(h, out aff);
    RECT r; GetWindowRect(h, out r);
    return "{\"found\":true,\"exstyle\":" + ex + ",\"noactivate\":" + ((ex & 0x08000000) != 0 ? "true" : "false") +
      ",\"toolwindow\":" + ((ex & 0x80) != 0 ? "true" : "false") + ",\"topmost\":" + ((ex & 0x8) != 0 ? "true" : "false") +
      ",\"appwindow\":" + ((ex & 0x40000) != 0 ? "true" : "false") + ",\"visible\":" + (IsWindowVisible(h) ? "true" : "false") +
      ",\"affinity\":" + aff + ",\"rect\":[" + r.L + "," + r.T + "," + r.R + "," + r.B + "]}";
  }
}
"@
[void][GV]::SetProcessDPIAware()
function Foreground { [GV]::Title([GV]::GetForegroundWindow()) }
function Shot([string]$path) {
  Add-Type -AssemblyName System.Windows.Forms, System.Drawing
  $b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
  $bmp = New-Object System.Drawing.Bitmap $b.Width, $b.Height
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($b.Location, [System.Drawing.Point]::Empty, $b.Size)
  $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
  $g.Dispose(); $bmp.Dispose()
  "$($b.Width)x$($b.Height)"
}
