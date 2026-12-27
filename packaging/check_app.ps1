<#
Checks a built installer the way a user meets it: install, start, scan, close, uninstall.

    powershell -ExecutionPolicy Bypass -File packaging\check_app.ps1

Uses its own folders for the app and its data. Writes a report and screenshots to -Output.
Do not run it on a computer where SourceFinder is installed: the uninstaller entry is shared.
#>
param([string]$Output = 'dist\check')

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)

function Wait-Exit($Process, [int]$Seconds, [string]$What) {
    if (-not $Process.WaitForExit($Seconds * 1000)) {
        $Process.Kill()
        throw "$What did not finish within $Seconds s"
    }
    return $Process.ExitCode
}

function Save-Screenshot([string]$Path) {
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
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

$setup = Get-Item dist\SourceFinder-Setup-*.exe | Sort-Object LastWriteTime | Select-Object -Last 1
$Output = (New-Item -ItemType Directory -Force $Output).FullName
# Spaces and umlauts occur in Windows user names, and with them in every path of the app.
$root = Join-Path ([IO.Path]::GetTempPath()) "SourceFinder Pr$([char]0xFC)fung"
Remove-Item $root -Recurse -Force -ErrorAction SilentlyContinue
$app = Join-Path $root 'App'
$exe = Join-Path $app 'SourceFinder.exe'
$env:SOURCEFINDER_DATA_DIR = (New-Item -ItemType Directory -Force (Join-Path $root 'Data')).FullName

# Show what was on the screen when a check failed.
trap { Save-Screenshot (Join-Path $Output 'failure.png'); break }

Write-Host "== Install $($setup.Name)"
$installer = Start-Process $setup.FullName -PassThru -ArgumentList `
    '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=`"$app`"", "/LOG=`"$Output\install.log`""
$code = Wait-Exit $installer 300 'Installer'
if ($code -ne 0) { throw "Installer ended with exit code $code" }

Write-Host '== Check that the package is complete'
$report = Join-Path $Output 'bundle.json'
$check = Start-Process $exe -PassThru -ArgumentList '--check-bundle', "`"$report`""
$code = Wait-Exit $check 180 'Package check'
Get-Content $report -Raw -Encoding UTF8 | Write-Host
if ($code -ne 0) { throw 'The package is incomplete, see the report above' }

Write-Host '== Start the app'
$clock = [Diagnostics.Stopwatch]::StartNew()
$window = Start-Process $exe -PassThru
while ($window.MainWindowHandle -eq 0) {
    if ($window.HasExited) { throw "The app ended at once with exit code $($window.ExitCode)" }
    if ($clock.Elapsed.TotalSeconds -gt 60) { $window.Kill(); throw 'No window after 60 s' }
    Start-Sleep -Milliseconds 100
    $window.Refresh()
}
Write-Host ('Window "{0}" after {1:N1} s' -f $window.MainWindowTitle, $clock.Elapsed.TotalSeconds)
Start-Sleep -Seconds 5
$window.Refresh()
Save-Screenshot (Join-Path $Output 'window.png')
# A crash at startup shows a window too, titled "Unhandled exception in script".
if ($window.MainWindowTitle -notlike 'SourceFinder*') {
    $window.Kill()
    throw "Unexpected window: $($window.MainWindowTitle)"
}

Write-Host '== Run a demo scan in the window'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$view = [System.Windows.Automation.AutomationElement]::FromHandle($window.MainWindowHandle)
$button = Wait-Control $view 'Run Demo Scan' 10
$button.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
Write-Host (Wait-Control $view 'Scan complete*' 90).Current.Name
Start-Sleep -Seconds 1
Save-Screenshot (Join-Path $Output 'demo-scan.png')

[void]$window.CloseMainWindow()
$code = Wait-Exit $window 20 'Closing the app'
if ($code -ne 0) { throw "The app ended with exit code $code" }
$log = Join-Path $env:SOURCEFINDER_DATA_DIR 'logs\sourcefinder.log'
Copy-Item $log $Output
if ($errors = Select-String $log -Pattern ' (ERROR|CRITICAL) ') { throw "The app logged errors:`n$($errors -join "`n")" }

Write-Host '== Uninstall'
$uninstaller = Start-Process (Join-Path $app 'unins000.exe') -PassThru -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES'
[void](Wait-Exit $uninstaller 120 'Uninstaller')
# The uninstaller continues in a copy of itself, which removes the last files.
for ($i = 0; (Test-Path $exe) -and $i -lt 30; $i++) { Start-Sleep -Seconds 1 }
if (Test-Path $exe) { throw 'The uninstaller left SourceFinder.exe behind' }
Remove-Item $root -Recurse -Force -ErrorAction SilentlyContinue
Write-Host 'All checks passed'
