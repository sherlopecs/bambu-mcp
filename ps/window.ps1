# Bambu Studio GUI helper for the bambu MCP server (Windows, PowerShell 5.1).
# Actions: list | info | screenshot | click | scroll | keys | uia_list [-Ocr] | uia_click (UIA name, OCR text fallback) | close | launch [-File]
# Coordinates are WINDOW-RELATIVE physical pixels (0,0 = top-left of Studio's visible window frame).
# Safety: clicks/keys are refused while the Device tab (printer control) is shown, and on controls whose
# name is a printer/job/filament action (Print, Send, Stop, Pause, Resume, Load, Unload, Delete...).
param(
    [string]$Action = "list",
    [int]$ProcId = 0,
    [string]$Out = "",
    [int]$X = -1,
    [int]$Y = -1,
    [int]$Clicks = 0,
    [string]$Keys = "",
    [string]$Name = "",
    [int]$Index = 0,
    [string]$File = "",
    [double]$Scale = 1.0,
    [string]$Crop = "",
    [int]$WaitMs = 1200,
    [switch]$Double,
    [switch]$Right,
    [switch]$Exact,
    [switch]$Ocr,
    [string]$AllowJob = ""
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms, System.Drawing, UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Text; using System.Collections.Generic; using System.Runtime.InteropServices;
public struct RECT { public int Left, Top, Right, Bottom; }
public class W {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsZoomed(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc f, IntPtr l);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool attach);
  [DllImport("user32.dll")] public static extern void SwitchToThisWindow(IntPtr h, bool alt);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int a, out RECT r, int s);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(int f, int dx, int dy, int d, int e);

  public static string Title(IntPtr h) { var s = new StringBuilder(512); GetWindowText(h, s, 512); return s.ToString(); }
  public static uint Pid(IntPtr h) { uint p; GetWindowThreadProcessId(h, out p); return p; }

  // The real Studio frame of a process: visible, unowned, titled top-level window; prefer '... BambuStudio'
  // titles, then the largest. (Process.MainWindowHandle can point at a tooltip or toast popup instead.)
  public static IntPtr MainOf(uint pid) {
    IntPtr best = IntPtr.Zero; long bestScore = -1;
    EnumWindows(delegate (IntPtr h, IntPtr l) {
      if (Pid(h) != pid || !IsWindowVisible(h) || GetWindow(h, 4) != IntPtr.Zero) return true;
      string t = Title(h); if (t.Length == 0) return true;
      RECT r; GetWindowRect(h, out r);
      long area = (long)(r.Right - r.Left) * (r.Bottom - r.Top);
      if (IsIconic(h)) area = 1;
      long score = area + (t.EndsWith("BambuStudio") ? (1L << 40) : 0);
      if (score > bestScore) { bestScore = score; best = h; }
      return true;
    }, IntPtr.Zero);
    return best;
  }

  // SetForegroundWindow is ignored when another process owns the foreground; attaching to the foreground
  // thread's input queue lifts that lock. Returns true when a window of the target process is in front.
  public static bool Focus(IntPtr h, uint pid) {
    if (IsIconic(h)) { ShowWindow(h, 9); System.Threading.Thread.Sleep(600); }
    for (int i = 0; i < 3; i++) {
      IntPtr fg = GetForegroundWindow();
      if (fg == h || Pid(fg) == pid) return true;
      uint fgPid; uint fgThread = GetWindowThreadProcessId(fg, out fgPid); uint me = GetCurrentThreadId();
      bool att = fgThread != 0 && fgThread != me && AttachThreadInput(me, fgThread, true);
      BringWindowToTop(h); SetForegroundWindow(h);
      if (att) AttachThreadInput(me, fgThread, false);
      System.Threading.Thread.Sleep(250);
      if (Pid(GetForegroundWindow()) == pid) return true;
      SwitchToThisWindow(h, true); System.Threading.Thread.Sleep(350);
    }
    return Pid(GetForegroundWindow()) == pid;
  }
}
"@
[W]::SetProcessDPIAware() | Out-Null

$BLOCKED = '^(print|print plate|print all|send|send to printer|send all|stop|pause|resume|abort|cancel print|load|unload|delete|remove|log out|logout|sign out|upload|start print)$'
# -AllowJob <group> (set by gui.click only with the user's confirm): lets ONLY that group's buttons through, and
# any -AllowJob also allows the Device tab. 'device' = Device tab only. Log out/sign out/upload stay refused.
$JOB_OK = @{ print = '^(print|print plate|print all|send|start print)$'; send = '^(send|send to printer|send all|send to print)$';
    control = '^(stop|pause|resume|abort|cancel print)$'; filament = '^(load|unload)$'; delete = '^(delete|remove)$'; device = '^$' }
function Is-Allowed($n) { if ($AllowJob -and $JOB_OK.ContainsKey($AllowJob)) { return ((Norm-Text $n) -match $JOB_OK[$AllowJob]) } return $false }
$DEVICE_MARKERS = @('Printing Progress', 'Printer Parts', 'Print Options', 'Assistant (HMS)')

function Out-Json($o) { $o | ConvertTo-Json -Compress -Depth 6 }
function Fail($code, $msg) { Out-Json @{ error = $msg }; exit $code }

# Studio GUI instances as @{ Id; Handle; Title } using the real frame window (never Process.MainWindowHandle,
# which follows tooltips/toasts and made clicks land relative to a 383x25 popup).
function Get-StudioProcs {
    $res = @()
    foreach ($pr in @(Get-Process bambu-studio -ErrorAction SilentlyContinue)) {
        $h = [W]::MainOf([uint32]$pr.Id)
        if ($h -ne [IntPtr]::Zero) { $res += [pscustomobject]@{ Id = $pr.Id; Handle = $h; Title = [W]::Title($h) } }
    }
    return $res
}
function Get-Main {
    $ps = @(Get-StudioProcs)
    if ($ProcId -ne 0) { $ps = @($ps | Where-Object { $_.Id -eq $ProcId }) }
    if ($ps.Count -eq 0) { Fail 2 "Bambu Studio is not running (no window)." }
    return $ps[0]
}
function Get-Rect($h) {
    $r = New-Object RECT
    if ([W]::DwmGetWindowAttribute($h, 9, [ref]$r, 16) -ne 0) { [W]::GetWindowRect($h, [ref]$r) | Out-Null }
    return $r
}
function Focus-Main($p) {
    if (-not [W]::Focus($p.Handle, [uint32]$p.Id)) {
        $fg = [W]::GetForegroundWindow()
        Fail 6 ("Could not bring Bambu Studio to the front (foreground: '" + [W]::Title($fg) + "'). Nothing was captured or clicked; retry, or ask the user to click on Studio once.")
    }
}
function Take-Shot($p, $path) {
    $r = Get-Rect $p.Handle
    $w = $r.Right - $r.Left; $hgt = $r.Bottom - $r.Top
    $bmp = New-Object System.Drawing.Bitmap $w, $hgt
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size $w, $hgt))
    $g.Dispose()
    $cx = 0; $cy = 0
    if ($Crop -ne "") {
        $c = $Crop.Split(",") | ForEach-Object { [int]$_ }
        $cx = [Math]::Max(0, $c[0]); $cy = [Math]::Max(0, $c[1])
        $cw = [Math]::Min($c[2], $w - $cx); $ch = [Math]::Min($c[3], $hgt - $cy)
        $bmp2 = $bmp.Clone((New-Object System.Drawing.Rectangle $cx, $cy, $cw, $ch), $bmp.PixelFormat)
        $bmp.Dispose(); $bmp = $bmp2
    }
    if ($Scale -gt 0 -and $Scale -lt 0.999) {
        $nw = [int]($bmp.Width * $Scale); $nh = [int]($bmp.Height * $Scale)
        $small = New-Object System.Drawing.Bitmap $nw, $nh
        $g2 = [System.Drawing.Graphics]::FromImage($small)
        $g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
        $g2.DrawImage($bmp, 0, 0, $nw, $nh); $g2.Dispose(); $bmp.Dispose(); $bmp = $small
    }
    $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
    return @{ path = $path; window = @{ x = $r.Left; y = $r.Top; w = $w; h = $hgt }; crop_origin = @($cx, $cy); scale = $Scale }
}
function Get-ProcWindows($p) {
    $cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ProcessIdProperty, $p.Id)
    return [System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
}
function Get-Named($p) {
    $res = New-Object System.Collections.ArrayList
    $r = Get-Rect $p.Handle
    foreach ($win in (Get-ProcWindows $p)) {
        $all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        $wname = $win.Current.Name
        foreach ($e in @($win) + @($all)) {
            try {
                $c = $e.Current
                if (-not $c.Name -or $c.Name.Trim().Length -eq 0 -or $c.IsOffscreen) { continue }
                $b = $c.BoundingRectangle
                if ($b.Width -le 0 -or $b.Height -le 0) { continue }
                [void]$res.Add(@{ name = $c.Name; type = $c.ControlType.ProgrammaticName.Replace("ControlType.", "");
                    window = $wname; x = [int]($b.X - $r.Left); y = [int]($b.Y - $r.Top); w = [int]$b.Width; h = [int]$b.Height;
                    cx = [int]($b.X + $b.Width / 2); cy = [int]($b.Y + $b.Height / 2) })
            } catch {}
        }
    }
    return $res
}
function Device-Active($named) {
    foreach ($e in $named) { if ($DEVICE_MARKERS -contains $e.name) { return $true } }
    return $false
}
function Check-Point($sx, $sy) {
    try {
        $el = [System.Windows.Automation.AutomationElement]::FromPoint((New-Object System.Windows.Point $sx, $sy))
        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        for ($i = 0; $i -lt 3 -and $el -ne $null; $i++) {
            $n = $el.Current.Name
            if ($n -and ($n.Trim().ToLower() -match $BLOCKED) -and -not (Is-Allowed $n)) { return $n }
            $el = $walker.GetParent($el)
        }
    } catch {}
    return $null
}
function Do-Click($sx, $sy) {
    [W]::SetCursorPos($sx, $sy) | Out-Null; Start-Sleep -Milliseconds 150
    $down = 2; $up = 4
    if ($Right) { $down = 8; $up = 16 }
    $n = 1; if ($Double) { $n = 2 }
    for ($i = 0; $i -lt $n; $i++) { [W]::mouse_event($down, 0, 0, 0, 0); Start-Sleep -Milliseconds 60; [W]::mouse_event($up, 0, 0, 0, 0); Start-Sleep -Milliseconds 80 }
}

# ---- Windows OCR (WinRT) for custom-drawn controls without UI Automation names (toast/popup buttons) ----
$script:AsTask = $null
function Init-Ocr {
    if ($script:AsTask) { return }
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
    $script:AsTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
}
function Await-Op($op, [Type]$t) {
    $task = $script:AsTask.MakeGenericMethod($t).Invoke($null, @($op)); [void]$task.Wait(-1); return $task.Result
}
function Norm-Text($s) { return ((($s.ToLower() -replace '[^\p{L}\p{N} ]', ' ') -replace '\s+', ' ').Trim()) }
# For matching only: also fold typical OCR confusions (0/o, 1/i/l) the same way on both sides ("0K" = "OK").
function Fold-Text($s) { return ((Norm-Text $s) -replace '0', 'o' -replace '[1i]', 'l') }
# OCR of the Studio window as shown on screen (so popups on top are included). Lines with words in WINDOW px.
function Get-OcrLines($p) {
    Init-Ocr
    $r = Get-Rect $p.Handle; $w = $r.Right - $r.Left; $hgt = $r.Bottom - $r.Top
    $k = [Math]::Min(2.0, ([Windows.Media.Ocr.OcrEngine]::MaxImageDimension - 1) / [Math]::Max($w, $hgt))
    $bmp = New-Object System.Drawing.Bitmap $w, $hgt
    $g = [System.Drawing.Graphics]::FromImage($bmp); $g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size $w, $hgt)); $g.Dispose()
    $big = New-Object System.Drawing.Bitmap ([int]($w * $k)), ([int]($hgt * $k))
    $g2 = [System.Drawing.Graphics]::FromImage($big)
    $g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $g2.DrawImage($bmp, 0, 0, $big.Width, $big.Height); $g2.Dispose(); $bmp.Dispose()
    $tmp = Join-Path $env:TEMP ("bambu_mcp_ocr_" + [guid]::NewGuid().ToString("N") + ".png")
    $big.Save($tmp, [System.Drawing.Imaging.ImageFormat]::Png); $big.Dispose()
    try {
        $file = Await-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($tmp)) ([Windows.Storage.StorageFile])
        $stream = Await-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $dec = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $sb = Await-Op ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $eng = $null
        foreach ($tag in @('en-GB', 'en-US')) {
            $lang = New-Object Windows.Globalization.Language $tag
            if (-not $eng -and [Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) { $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang) }
        }
        if (-not $eng) { $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
        if (-not $eng) { Fail 7 "Windows OCR is not available (no OCR language installed)." }
        $res = Await-Op ($eng.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult])
        $sb.Dispose(); $stream.Dispose()
    } finally { Remove-Item $tmp -ErrorAction SilentlyContinue }
    $lines = New-Object System.Collections.ArrayList
    foreach ($ln in $res.Lines) {
        $words = @(foreach ($wd in $ln.Words) { $b = $wd.BoundingRect
            [pscustomobject]@{ t = $wd.Text; x = [int]($b.X / $k); y = [int]($b.Y / $k); w = [int]($b.Width / $k); h = [int]($b.Height / $k) } })
        if ($words.Count -gt 0) { [void]$lines.Add([pscustomobject]@{ text = $ln.Text; words = $words }) }
    }
    return ,$lines
}
function Union-Box($words) {
    $x1 = ($words | Measure-Object x -Minimum).Minimum; $y1 = ($words | Measure-Object y -Minimum).Minimum
    $x2 = ($words | ForEach-Object { $_.x + $_.w } | Measure-Object -Maximum).Maximum
    $y2 = ($words | ForEach-Object { $_.y + $_.h } | Measure-Object -Maximum).Maximum
    return @{ x = [int]$x1; y = [int]$y1; w = [int]($x2 - $x1); h = [int]($y2 - $y1) }
}
# Word runs whose text equals the needle (or contains it, unless -Exact), top-to-bottom. Boxes in window px.
function Find-OcrText($lines, $needle) {
    $n = Fold-Text $needle; $nw = @($n.Split(' ')).Count
    $exact = New-Object System.Collections.ArrayList; $part = New-Object System.Collections.ArrayList
    foreach ($ln in $lines) {
        $ws = @($ln.words)
        for ($i = 0; $i -lt $ws.Count; $i++) {
            for ($len = 1; $len -le [Math]::Min($nw + 1, $ws.Count - $i); $len++) {
                $run = @($ws[$i..($i + $len - 1)])
                $raw = ($run | ForEach-Object { $_.t }) -join ' '
                $t = Fold-Text $raw
                if ($t -eq $n) { [void]$exact.Add(@{ text = $raw; box = (Union-Box $run) }) }
                elseif ($t.Contains($n)) { [void]$part.Add(@{ text = $raw; box = (Union-Box $run) }) }
            }
        }
    }
    if ($exact.Count -gt 0 -or $Exact) { $m = $exact } else { $m = $part }
    return ,@($m | Sort-Object { $_.box.y }, { $_.box.x })
}

switch ($Action) {
    "list" {
        $arr = @(Get-StudioProcs | ForEach-Object { @{ pid = $_.Id; title = $_.Title } })
        if ($arr.Count -eq 0) { "[]" } else { ConvertTo-Json -InputObject $arr -Compress }
    }
    "info" {
        $p = Get-Main; $h = $p.Handle; $r = Get-Rect $h
        Out-Json @{ pid = $p.Id; title = $p.Title; minimized = [W]::IsIconic($h); maximized = [W]::IsZoomed($h);
            foreground = ([W]::Pid([W]::GetForegroundWindow()) -eq [uint32]$p.Id); rect = @{ x = $r.Left; y = $r.Top; w = $r.Right - $r.Left; h = $r.Bottom - $r.Top } }
    }
    "screenshot" {
        $p = Get-Main; Focus-Main $p
        Out-Json (Take-Shot $p $Out)
    }
    "uia_list" {
        $p = Get-Main
        $named = Get-Named $p
        $dev = Device-Active $named
        if ($Name -ne "") { $named = @($named | Where-Object { $_.name -like "*$Name*" }) }
        $res = @{ device_tab_active = $dev; elements = @($named | Select-Object -First 300) }
        if ($Ocr) {
            Focus-Main $p
            $lines = Get-OcrLines $p
            if ($Name -ne "") { $found = Find-OcrText $lines $Name; $res.ocr_text = @($found | ForEach-Object { $_.box + @{ text = $_.text } }) }
            else { $res.ocr_text = @($lines | ForEach-Object { (Union-Box $_.words) + @{ text = $_.text } }) }
        }
        Out-Json $res
    }
    { $_ -in "click", "scroll", "keys", "uia_click" } {
        $p = Get-Main; Focus-Main $p
        $named = Get-Named $p
        if ((Device-Active $named) -and -not $AllowJob) { Fail 3 "Refused: the Device tab (printer control) is active. GUI automation is disabled there; switch tab manually or ask the user." }
        $r = Get-Rect $p.Handle
        $res = @{ done = $Action }
        if ($Action -eq "uia_click") {
            $m = @($named | Where-Object { $_.name -eq $Name })
            if ($m.Count -eq 0 -and -not $Exact) { $m = @($named | Where-Object { $_.name -like "*$Name*" }) }
            if ($m.Count -gt $Index) {
                $t = $m[$Index]; $sx = $t.cx; $sy = $t.cy; $res.matched_by = "uia"; $res.matched = $t.name
            } else {
                # Fallback: custom-drawn buttons (toasts, popups) have no UIA name -> find the visible text by OCR.
                $o = Find-OcrText (Get-OcrLines $p) $Name
                if ($o.Count -le $Index) { Fail 4 ("No visible control or text '" + $Name + "' (UIA " + $m.Count + ", OCR " + $o.Count + " matches). Use studio_controls with ocr=true to see names and text.") }
                $t = $o[$Index]
                if (((Norm-Text $t.text) -match $BLOCKED) -and -not (Is-Allowed $t.text)) { Fail 5 ("Refused: '" + $t.text + "' is a printer/job/filament action. Do it manually.") }
                $sx = $r.Left + $t.box.x + [int]($t.box.w / 2); $sy = $r.Top + $t.box.y + [int]($t.box.h / 2)
                $res.matched_by = "ocr"; $res.matched = $t.text; $res.ocr_matches = $o.Count
            }
        } else { $sx = $r.Left + $X; $sy = $r.Top + $Y }
        if ($Action -ne "keys") {
            $blk = Check-Point $sx $sy
            if ($blk) { Fail 5 ("Refused: the control under the pointer is '" + $blk + "' (printer/job/filament action). Do it manually.") }
        }
        if ($Action -eq "click" -or $Action -eq "uia_click") { Do-Click $sx $sy }
        elseif ($Action -eq "scroll") {
            [W]::SetCursorPos($sx, $sy) | Out-Null; Start-Sleep -Milliseconds 150
            $n = [Math]::Abs($Clicks); $dir = [Math]::Sign($Clicks)
            for ($i = 0; $i -lt $n; $i++) { [W]::mouse_event(0x0800, 0, 0, $dir * 120, 0); Start-Sleep -Milliseconds 60 }
        } else {
            if ($Keys.ToLower() -match '\^p|\^\+p|\^\+g') { Fail 5 "Refused: that shortcut can start or send a print." }
            [System.Windows.Forms.SendKeys]::SendWait($Keys)
        }
        Start-Sleep -Milliseconds $WaitMs
        $res.screen_point = @($sx, $sy); $res.window_point = @(($sx - $r.Left), ($sy - $r.Top))
        if ($Out -ne "") { $res.shot = Take-Shot (Get-Main) $Out }
        Out-Json $res
    }
    "close" {
        $ps = @(Get-StudioProcs)
        if ($ProcId -ne 0) { $ps = @($ps | Where-Object { $_.Id -eq $ProcId }) }
        foreach ($p in $ps) { [W]::PostMessage($p.Handle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null }
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-Date) -lt $deadline -and @(Get-StudioProcs).Count -gt 0) { Start-Sleep -Milliseconds 500 }
        $left = @(Get-StudioProcs | ForEach-Object { @{ pid = $_.Id; title = $_.Title } })
        Out-Json @{ closed = ($left.Count -eq 0); remaining = $left }
    }
    "launch" {
        $exe = $env:BAMBU_STUDIO_EXE; if (-not $exe) { $exe = "C:\Program Files\Bambu Studio\bambu-studio.exe" }
        if ($File -eq "") { $proc = Start-Process -FilePath $exe -PassThru }
        else {
            if (-not (Test-Path $File)) { Fail 2 ("File not found: " + $File) }
            $proc = Start-Process -FilePath $exe -ArgumentList ('"' + $File + '"') -PassThru
        }
        Out-Json @{ pid = $proc.Id }
    }
    default { Fail 1 ("unknown action " + $Action) }
}
