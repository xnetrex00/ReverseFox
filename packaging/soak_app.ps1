<#
Lets the installed app work through large demo scans for hours and watches its memory.

    powershell -ExecutionPolicy Bypass -File packaging\soak_app.ps1 -Setup setup.exe -Hours 5

The data folder must have been filled by prepare_soak.py or make_old_scan.py. Only for a computer that is
thrown away.
#>
param([Parameter(Mandatory)][string]$Setup, [double]$Hours = 5, [string]$Output = 'dist\soak')

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
. (Join-Path $PSScriptRoot 'ui.ps1')
$Output = (New-Item -ItemType Directory -Force $Output).FullName
$data = Join-Path $env:LOCALAPPDATA 'SourceFinder'
$database = Join-Path $data 'sourcefinder.db'
$exe = Join-Path $env:LOCALAPPDATA 'Programs\SourceFinder\SourceFinder.exe'
$crash = Join-Path $data 'logs\crash.txt'
trap {
    Save-Screenshot (Join-Path $Output 'failure.png')
    Copy-Item $crash, (Join-Path $data 'logs\sourcefinder.log') $Output -ErrorAction SilentlyContinue
    Save-WindowsErrors (Join-Path $Output 'windows-errors.txt')
    break
}

Install-App $Setup
$app = Start-App $exe
Click-Control (Wait-AppControl $app 'Resume Scan' 20)
Start-Sleep -Seconds 20
Save-Screenshot (Join-Path $Output 'start.png')

$table = Join-Path $Output 'memory.csv'
'minutes,private_mb,working_set_mb,handles,threads,gdi,user,cpu_s,responding,database_mb' | Set-Content $table
$clock = [Diagnostics.Stopwatch]::StartNew()
$frozen = 0
$next = 0
while ($clock.Elapsed.TotalHours -lt $Hours) {
    Start-Sleep -Seconds 5
    $app.Refresh()
    if ($app.HasExited) { throw "The app ended by itself with exit code $($app.ExitCode) after $($clock.Elapsed)" }
    if (-not $app.Responding) { $frozen++ }
    if ($clock.Elapsed.TotalMinutes -lt $next) { continue }
    $size = (Get-ChildItem "$database*" | Measure-Object Length -Sum).Sum / 1MB
    '{0:F0},{1:F0},{2:F0},{3},{4},{5},{6},{7:F0},{8},{9:F0}' -f $clock.Elapsed.TotalMinutes,
        ($app.PrivateMemorySize64 / 1MB), ($app.WorkingSet64 / 1MB), $app.HandleCount, $app.Threads.Count,
        [Native.User]::GetGuiResources($app.Handle, 0), [Native.User]::GetGuiResources($app.Handle, 1),
        $app.TotalProcessorTime.TotalSeconds, $app.Responding, $size | Add-Content $table
    if ($next % 30 -eq 0) {
        Get-Content $table -Tail 1 | Write-Host
        Save-Screenshot (Join-Path $Output ('at-{0:D3}.png' -f [int]$next))
        # The next scan, as soon as one is done.
        if ($button = Wait-AppControl $app 'Resume Scan' 1 -Optional) { Click-Control $button }
    }
    $next += 5
}
Save-Screenshot (Join-Path $Output 'end.png')
if ((Test-Path $crash) -and ($text = Get-Content $crash -Raw)) { Write-Host "crash.txt while the app runs:`n$text" }
Write-Host "Not responding in $frozen of $([int]($clock.Elapsed.TotalSeconds / 5)) looks"

[void]$app.CloseMainWindow()
# The title bar has a "Close" as well, so ask for the button of the question.
if ($button = Wait-AppControl $app 'Close' 10 -Class 'QPushButton' -Optional) { Invoke-Control $button }
$code = Wait-Exit $app 60 'Closing the app'
Copy-Item (Join-Path $data 'logs\sourcefinder.log*') $Output
python packaging\scan_state.py $database (Join-Path $Output 'state.json')
Get-Content (Join-Path $Output 'state.json') -TotalCount 12 | Write-Host
if ($code -ne 0) { throw "The app ended with exit code $code" }
if ($errors = Select-String (Join-Path $Output 'sourcefinder.log') -Pattern ' (ERROR|CRITICAL) ') {
    throw "The app logged errors:`n$($errors | Select-Object -First 20 | Out-String)"
}
Write-Host 'The app ran to the end'
