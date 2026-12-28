<#
Checks an update the way a user meets it: an older version is stopped by force in the middle of a
scan, the new one is installed over it, opens its data and finishes the scan. Then the log is saved,
and the review list is opened as on a screen with larger text.

    powershell -ExecutionPolicy Bypass -File packaging\check_update.ps1 -Old old.exe -New new.exe

Uses the normal folders of the user. Only for a computer that is thrown away afterwards.
#>
param([Parameter(Mandatory)][string]$Old, [Parameter(Mandatory)][string]$New, [string]$Output = 'dist\update')

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)
. (Join-Path $PSScriptRoot 'ui.ps1')
$Output = (New-Item -ItemType Directory -Force $Output).FullName
$data = Join-Path $env:LOCALAPPDATA 'SourceFinder'
$exe = Join-Path $env:LOCALAPPDATA 'Programs\SourceFinder\SourceFinder.exe'
$database = Join-Path $data 'sourcefinder.db'
if (Test-Path $data) { throw "$data exists already" }
trap { Save-Screenshot (Join-Path $Output 'failure.png'); break }

function Get-State([string]$Name) {
    $file = Join-Path $Output "$Name.json"
    python packaging\scan_state.py $database $file
    if ($LASTEXITCODE -ne 0) { throw 'The database could not be read' }
    return Get-Content $file -Raw | ConvertFrom-Json
}

Write-Host "== Install $(Split-Path $Old -Leaf) and stop it by force in the middle of a scan"
Install-App $Old
$env:SOURCEFINDER_DEMO_DELAY = '1.5'
$app = Start-App $exe
Click-Control (Wait-AppControl $app 'Run Demo Scan' 10)
for ($i = 0; $i -lt 90; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $database) { $before = Get-State 'before'; if ($before.results -ge 40) { break } }
}
Save-Screenshot (Join-Path $Output '1-old.png')
$app.Kill()
$app.WaitForExit()
$before = Get-State 'before'
Write-Host "Stopped with $($before.results) of $($before.listings) products done, database version $($before.version)"
if ($before.results -lt 40 -or $before.results -ge 240) { throw 'The scan was not in its middle' }

# Up to version 0.5 the file held every value. Chosen are the confidence, Chrome and the pause on eBay.
$settings = Join-Path $data 'settings.json'
Copy-Item packaging\settings-0.5.1.json $settings

Write-Host "== Install $(Split-Path $New -Leaf) over it"
Install-App $New
Remove-Item Env:SOURCEFINDER_DEMO_DELAY
$app = Start-App $exe
Save-Screenshot (Join-Path $Output '2-new.png')
Click-Control (Wait-AppControl $app 'Resume Scan' 15)
Write-Host (Wait-AppControl $app 'Scan complete*' 120).Current.Name
Start-Sleep -Seconds 2
Save-Screenshot (Join-Path $Output '3-finished.png')
$after = Get-State 'after'
Write-Host "Database version $($after.version): $($after.results) results for $($after.listings) products"
if ($after.scans -ne 1) { throw "There are $($after.scans) scans now" }
if ($after.listings -ne 240 -or $after.results -ne 240 -or $after.twice -ne 0) { throw 'Products are missing or double' }
$lost = $before.links | Where-Object { $_ -notin $after.links }
if ($lost) { throw "Links from before the update are gone: $lost" }

Write-Host '== Save Log File'
Click-Control (Wait-AppControl $app 'More' 10)
Start-Sleep -Seconds 1
Save-Screenshot (Join-Path $Output '4-menu.png')
Click-Control (Wait-AppControl $app 'Save Log File' 10)
[void](Wait-AppControl $app 'The log file is saved.' 30)
Start-Sleep -Seconds 2
Save-Screenshot (Join-Path $Output '5-log.png')
$folder = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'SourceFinder'
$zip = Get-Item (Join-Path $folder 'SourceFinder log *.zip')
Copy-Item $zip (Join-Path $Output 'log.zip')
Expand-Archive (Join-Path $Output 'log.zip') (Join-Path $Output 'log')
Get-ChildItem (Join-Path $Output 'log') | ForEach-Object { Write-Host "$($_.Name) $($_.Length) bytes" }
Get-Content (Join-Path $Output 'log\summary.txt') | Write-Host
$used = Select-String -Path (Join-Path $Output 'log\summary.txt') -Pattern '^Settings: (.*)$'
$used = $used.Matches[0].Groups[1].Value | ConvertFrom-Json
$seen = "$($used.matching.exact_threshold) $($used.browser.program) $($used.browser.ebay_pause) $($used.browser.amazon_pause)"
if ($seen -ne '85 chrome 6 1.5') { throw "The settings after the update are: $seen" }
$title = Select-String -Path (Join-Path $Output 'log\*') -Pattern 'BDEMO|Thermobecher' -List
if ($title) { throw "The log names products: $title" }
# The folder that the app has opened may lie over the message.
Invoke-Control (Wait-AppControl $app 'OK' 10)
Start-Sleep -Seconds 1

[void]$app.CloseMainWindow()
$code = Wait-Exit $app 20 'Closing the app'
if ($code -ne 0) { throw "The app ended with exit code $code" }
if ($errors = Select-String (Join-Path $data 'logs\sourcefinder.log') -Pattern ' (ERROR|CRITICAL) ') {
    throw "The app logged errors:`n$($errors -join "`n")"
}

try { Set-DisplayResolution -Width 1920 -Height 1080 -Force | Out-Null } catch { Write-Host "Screen: $_" }
foreach ($percent in 125, 150) {
    Write-Host "== Review at $percent %"
    $env:QT_SCALE_FACTOR = ($percent / 100).ToString([cultureinfo]::InvariantCulture)
    $app = Start-App $exe
    Click-Control (Wait-AppControl $app 'Review, *' 15)
    $parts = foreach ($name in 'Approve Match (A)', 'Reject (R)') { (Wait-AppControl $app $name 15).Current }
    $view = [System.Windows.Automation.AutomationElement]::FromHandle($app.MainWindowHandle).Current.BoundingRectangle
    Write-Host "Window $view"
    foreach ($part in $parts) {
        Write-Host "$($part.Name) $($part.BoundingRectangle)"
        if (-not $view.Contains($part.BoundingRectangle)) { throw "$($part.Name) is outside the window" }
    }
    Start-Sleep -Seconds 1
    Save-Screenshot (Join-Path $Output "6-review-$percent.png")
    [void]$app.CloseMainWindow()
    [void](Wait-Exit $app 20 'Closing the app')
}
Remove-Item Env:QT_SCALE_FACTOR

$uninstaller = Start-Process (Join-Path (Split-Path $exe) 'unins000.exe') -PassThru -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES'
[void](Wait-Exit $uninstaller 120 'Uninstaller')
if (-not (Test-Path $database)) { throw 'Uninstalling has deleted the scans' }
Write-Host 'All checks passed'
