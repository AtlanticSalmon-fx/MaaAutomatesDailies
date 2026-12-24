#define Product "MaaAutomatesDailies"
#define DisplayName "MAD方舟日常托管"

[Setup]
AppId={{36F9E40B-13D5-4DAC-A7DE-11A34A7311B7}
AppName={#Product}
AppVersion={#AppVersion}
AppPublisher={#Product}
AppPublisherURL=https://github.com/JohnSmith-dink/MaaAutomatesDailies
VersionInfoVersion={#AppVersion}.0
DefaultDirName={localappdata}\Programs\{#Product}
UsePreviousAppDir=no
DefaultGroupName={#Product}
PrivilegesRequired=lowest
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableStartupPrompt=yes
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
CloseApplications=no
RestartApplications=no
UninstallDisplayIcon={app}\{#Product}.exe
SetupIconFile=mad.ico
OutputBaseFilename={#Product}-windows-x64
Compression=lzma2
SolidCompression=yes

[Languages]
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Files]
Source: "installed.marker"; DestDir: "{app}"; DestName: ".installed"; Flags: onlyifdoesntexist
Source: "{#Payload}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Payload}\runtime\*"; DestDir: "{app}\runtime"; Flags: ignoreversion recursesubdirs
Source: "{#Payload}\app\*"; Excludes: "config.local.json,daily_tasks.json"; DestDir: "{app}\app"; Flags: ignoreversion recursesubdirs
Source: "{#Payload}\app\daily_tasks.json"; DestDir: "{app}\app"; Flags: onlyifdoesntexist uninsneveruninstall
; runtime\*, app\* and the exe always go together, also when an older version is installed on purpose.
Source: "{#Payload}\{#Product}.exe"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
Type: files; Name: "{userprograms}\{#Product}.lnk"

[Icons]
Name: "{userprograms}\{#DisplayName}"; Filename: "{app}\{#Product}.exe"; WorkingDir: "{app}"; AppUserModelID: "MaaAutomatesDailies.Launcher"; AppUserModelToastActivatorCLSID: "E45F7000-A0DA-4C54-B13D-FC7E342BA801"
Name: "{userdesktop}\{#DisplayName}"; Filename: "{app}\{#Product}.exe"; WorkingDir: "{app}"

[Registry]
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\MaaAutomatesDailies.Launcher"; ValueType: string; ValueName: "DisplayName"; ValueData: "{#DisplayName}"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\MaaAutomatesDailies.Launcher"; ValueType: string; ValueName: "CustomActivator"; ValueData: "{{E45F7000-A0DA-4C54-B13D-FC7E342BA801}"
Root: HKCU; Subkey: "Software\Classes\maaautomatesdailies"; ValueType: string; ValueData: "URL:MaaAutomatesDailies"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\maaautomatesdailies"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\maaautomatesdailies\shell\open\command"; ValueType: string; ValueData: """{app}\{#Product}.exe"" --from-notification"
Root: HKCU; Subkey: "Software\Classes\maaautomatesdailies-login"; ValueType: string; ValueData: "URL:MaaAutomatesDailies login"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\maaautomatesdailies-login"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\maaautomatesdailies-login\shell\open\command"; ValueType: string; ValueData: """{app}\{#Product}.exe"" --resume-notification ""%1"""

[Run]
Filename: "{app}\{#Product}.exe"; WorkingDir: "{app}"; Flags: nowait skipifsilent

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\app\register-task.ps1"" -UnregisterThisInstallation"; Flags: runhidden waituntilterminated; RunOnceId: "UnregisterThisInstallation"

[Code]
procedure CurPageChanged(CurPageID: Integer);
begin
  { Inno keeps the Ready page when no earlier page was shown. Queue the
    normal install button click after the page finishes initializing. }
  if (CurPageID = wpReady) and not WizardSilent then
    PostMessage(WizardForm.NextButton.Handle, $00F5, 0, 0);
end;
