; Installer for SourceFinder. Built by build.ps1, which passes AppVersion.
; Installs for the current user only, so Windows does not ask for administrator rights.

#ifndef AppVersion
  #error Pass /DAppVersion=x.y.z
#endif

[Setup]
; Never change AppId: Windows uses it to recognise an update.
AppId={{7E1B0E5B-5B0C-4C56-9C7B-3A2F6E0D9A41}
AppName=SourceFinder
AppVersion={#AppVersion}
AppVerName=SourceFinder {#AppVersion}
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\SourceFinder
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
SetupIconFile=..\src\sourcefinder\ui\app.ico
UninstallDisplayIcon={app}\SourceFinder.exe
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
CloseApplications=yes
OutputDir=..\dist
OutputBaseFilename=SourceFinder-Setup-{#AppVersion}

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"

[InstallDelete]
; Files of an older version must not stay behind next to the new ones.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\SourceFinder\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\SourceFinder"; Filename: "{app}\SourceFinder.exe"
Name: "{autodesktop}\SourceFinder"; Filename: "{app}\SourceFinder.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\SourceFinder.exe"; Description: "Start SourceFinder"; Flags: nowait postinstall skipifsilent

; Scans and settings are in %LOCALAPPDATA%\SourceFinder and stay there after uninstalling.
