; Inno Setup script for WhisCriber (built by scripts/build_installer.ps1).
; Per-user install (no administrator rights). The installer is small: the app's
; code, uv and the launcher. Python and the transcription engine are downloaded
; on first start into %LOCALAPPDATA%\WhisCriber.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{E78F83B2-62C8-4035-A230-AF2BFE73F881}
AppName=WhisCriber
AppVersion={#AppVersion}
AppVerName=WhisCriber {#AppVersion}
AppPublisher=WhisCriber
DefaultDirName={localappdata}\Programs\WhisCriber
DefaultGroupName=WhisCriber
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; Setup's RedirectionGuard is inherited by "Start WhisCriber" at the end, and then uv cannot
; follow its own Python junction ("untrusted mount point", os error 448). It guards elevated
; installers against junction attacks; this one runs per user without elevation.
RedirectionGuard=no
; .whiscriber project files open with WhisCriber
ChangesAssociations=yes
OutputDir=..\dist
OutputBaseFilename=WhisCriber-Setup-{#AppVersion}
SetupIconFile=..\build\whiscriber.ico
UninstallDisplayIcon={app}\WhisCriber.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\build\app\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{autoprograms}\WhisCriber"; Filename: "{app}\WhisCriber.exe"
Name: "{autoprograms}\WhisCriber user guide"; Filename: "{app}\docs\guide.html"
Name: "{autodesktop}\WhisCriber"; Filename: "{app}\WhisCriber.exe"; Tasks: desktopicon

[Registry]
; Per-user file association: double-clicking <name>.whiscriber opens that project.
Root: HKA; Subkey: "Software\Classes\.whiscriber"; ValueType: string; ValueName: ""; ValueData: "WhisCriber.Project"; Flags: uninsdeletevalue
Root: HKA; Subkey: "Software\Classes\WhisCriber.Project"; ValueType: string; ValueName: ""; ValueData: "WhisCriber project"; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\WhisCriber.Project\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\WhisCriber.exe,0"
Root: HKA; Subkey: "Software\Classes\WhisCriber.Project\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\WhisCriber.exe"" ""%1"""

[Run]
Filename: "{app}\WhisCriber.exe"; Description: "Start WhisCriber"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; The private Python environment and download cache (re-created on next install).
; Research projects live elsewhere and are NOT touched.
Type: filesandordirs; Name: "{localappdata}\WhisCriber"

[Messages]
FinishedLabel=WhisCriber is installed.%n%nOn first start it sets itself up (a few minutes, internet needed). Afterwards it works offline. Your research projects are never stored in the program folder.

