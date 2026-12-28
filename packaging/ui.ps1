# Functions for the checks that use the installed app through its window.

Add-Type -AssemblyName System.Windows.Forms, System.Drawing, UIAutomationClient, UIAutomationTypes
Add-Type -Namespace Native -Name User -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
[DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint x, uint y, uint data, UIntPtr extra);
[DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
[DllImport("user32.dll")] public static extern uint GetGuiResources(IntPtr process, uint kind);
'@

function Wait-Exit($Process, [int]$Seconds, [string]$What) {
    if (-not $Process.WaitForExit($Seconds * 1000)) {
        $Process.Kill()
        throw "$What did not finish within $Seconds s"
    }
    return $Process.ExitCode
}

function Save-Screenshot([string]$Path) {
    $area = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bitmap = New-Object System.Drawing.Bitmap $area.Width, $area.Height
    [System.Drawing.Graphics]::FromImage($bitmap).CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
    $bitmap.Save($Path)
}

# Finds a control of the window by its visible name, as a screen reader does.
function Wait-Control($Window, [string]$Pattern, [int]$Seconds) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $all = [System.Windows.Automation.Condition]::TrueCondition
    while ($clock.Elapsed.TotalSeconds -lt $Seconds) {
        foreach ($item in $Window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $all)) {
            if ($item.Current.Name -like $Pattern) { return $item }
        }
        Start-Sleep -Milliseconds 500
    }
    throw "'$Pattern' did not appear in the window within $Seconds s"
}

# The same in every window of the app, menus and messages included.
function Wait-AppControl($Process, [string]$Pattern, [int]$Seconds, [string]$Class = '*', [switch]$Optional) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $all = [System.Windows.Automation.Condition]::TrueCondition
    $own = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $Process.Id)
    do {
        if ($Process.HasExited) { throw "The app ended with exit code $($Process.ExitCode)" }
        $windows = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
            [System.Windows.Automation.TreeScope]::Children, $own)
        try {
            foreach ($window in $windows) {
                foreach ($item in $window.FindAll([System.Windows.Automation.TreeScope]::Subtree, $all)) {
                    $seen = $item.Current
                    if ($seen.Name -like $Pattern -and $seen.ClassName -like $Class -and
                        $seen.IsEnabled -and -not $seen.IsOffscreen) { return $item }
                }
            }
        }
        catch { Write-Host "Looking for '$Pattern' again: $($_.Exception.Message)" }  # the window has just changed
        Start-Sleep -Milliseconds 300
    } while ($clock.Elapsed.TotalSeconds -lt $Seconds)
    if (-not $Optional) { throw "'$Pattern' did not appear in the app within $Seconds s" }
}

function Click-Control($Control) {
    $box = $Control.Current.BoundingRectangle
    [void][Native.User]::SetCursorPos($box.X + $box.Width / 2, $box.Y + $box.Height / 2)
    Start-Sleep -Milliseconds 150
    [Native.User]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
    [Native.User]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 300
}

# Without the mouse, for a control that another window may cover.
function Invoke-Control($Control) {
    $Control.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}

function Install-App([string]$Setup, [string[]]$More = @()) {
    $installer = Start-Process $Setup -PassThru -ArgumentList (
        @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') + $More)
    $code = Wait-Exit $installer 300 'Installer'
    if ($code -ne 0) { throw "Installer ended with exit code $code" }
}

function Start-App([string]$Exe) {
    $process = Start-Process $Exe -PassThru
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($process.MainWindowHandle -eq 0) {
        if ($process.HasExited) { throw "The app ended at once with exit code $($process.ExitCode)" }
        if ($clock.Elapsed.TotalSeconds -gt 60) { $process.Kill(); throw 'No window after 60 s' }
        Start-Sleep -Milliseconds 100
        $process.Refresh()
    }
    Start-Sleep -Seconds 3
    $process.Refresh()
    if ($process.MainWindowTitle -notlike 'SourceFinder*') {
        $process.Kill()
        throw "Unexpected window: $($process.MainWindowTitle)"
    }
    [void][Native.User]::SetForegroundWindow($process.MainWindowHandle)
    return $process
}

# What Windows noted about programs that crashed, with the module at fault.
function Save-WindowsErrors([string]$Path) {
    Start-Sleep -Seconds 5
    Get-WinEvent -FilterHashtable @{ LogName = 'Application'; ProviderName = 'Application Error', 'Windows Error Reporting' } `
        -MaxEvents 6 -ErrorAction SilentlyContinue | ForEach-Object { "$($_.TimeCreated)`n$($_.Message)`n" } |
        Tee-Object -Variable found | Set-Content $Path
    if (-not $found) { 'Windows noted no crash' | Set-Content $Path }
}
