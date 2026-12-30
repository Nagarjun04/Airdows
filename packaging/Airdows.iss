; Use a stable, per-user app ID so updates share one uninstall entry.
[Setup]
AppId=Airdows.Windows
AppMutex=Local\Airdows.Windows.Receiver
AppName=Airdows
AppVersion={#AppVersion}
AppVerName=Airdows {#AppVersion}
AppPublisher=Airdows contributors
AppPublisherURL=https://nagarjun04.github.io/Airdows/
AppSupportURL=https://github.com/Nagarjun04/Airdows/issues
AppUpdatesURL=https://github.com/Nagarjun04/Airdows/releases
VersionInfoVersion={#AppVersion}.0
VersionInfoDescription=Airdows Setup
PrivilegesRequired=lowest
#ifdef Arm64Build
ArchitecturesAllowed=arm64
ArchitecturesInstallIn64BitMode=arm64
MinVersion=10.0.22000
OutputBaseFilename=AirdowsSetup-arm64
#else
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=AirdowsSetup
#endif
DefaultDirName={localappdata}\Programs\Airdows
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableDirPage=no
WizardStyle=modern
SetupIconFile=..\build\Airdows.ico
OutputDir=..\dist
Compression=lzma2/fast
SolidCompression=yes
Uninstallable=yes
UninstallDisplayName=Airdows
UninstallDisplayIcon={app}\Airdows.exe
CloseApplications=yes
RestartApplications=no
#ifdef SignedBuild
SignTool=airdows
SignedUninstaller=yes
#endif

[Messages]
SetupAppRunningError=Choose Quit from the Airdows tray menu before installing.%n%nClick OK to continue or Cancel to exit.
UninstallAppRunningError=Choose Quit from the Airdows tray menu before uninstalling.%n%nClick OK to continue or Cancel to exit.

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\Airdows.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\Airdows"; Filename: "{app}\Airdows.exe"; AppUserModelID: "Airdows.Windows"
Name: "{userdesktop}\Airdows"; Filename: "{app}\Airdows.exe"; Tasks: desktopicon; AppUserModelID: "Airdows.Windows"

[Registry]
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\Airdows.Windows"; ValueType: string; ValueName: "DisplayName"; ValueData: "Airdows"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\AppUserModelId\Airdows.Windows"; ValueType: string; ValueName: "IconUri"; ValueData: "{app}\Airdows.exe"

[Run]
Filename: "{app}\Airdows.exe"; Description: "Launch Airdows"; Flags: postinstall nowait skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RunKey, Value: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    RunKey := 'Software\Microsoft\Windows\CurrentVersion\Run';
    if RegQueryStringValue(HKCU, RunKey, 'Airdows', Value) then
      if CompareText(Value, ExpandConstant('"{app}\Airdows.exe" --background')) = 0 then
        RegDeleteValue(HKCU, RunKey, 'Airdows');
  end;
end;
