#define AppVer GetEnv("TM_VERSION")
[Setup]
AppName=Task Manager
AppVersion={#AppVer}
DefaultDirName={localappdata}\TaskManager
CreateAppDir=no
Uninstallable=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=TaskManager-Setup
Compression=lzma2
SolidCompression=yes
DisableWelcomePage=no
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
WizardStyle=modern
[Tasks]
Name: autostart; Description: "Start Task Manager automatically when signing in to Windows"; Flags: checkedonce
[Files]
Source: "..\dist\release.zip"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\release.zip.sig"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\release-trust.json"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\*.pyw"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\updates.py"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\*.vbs"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\*.url"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\install.ps1"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\python-3.13.11-amd64.exe"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
[Code]
var
  InstallFailed: Boolean;

function GetCustomSetupExitCode: Integer;
begin
  if InstallFailed then
    Result := 100
  else
    Result := 0;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var ResultCode: Integer; StartupMode: String;
begin
  if CurStep = ssPostInstall then begin
    if WizardIsTaskSelected('autostart') then StartupMode := 'Enable' else StartupMode := 'Disable';
    if not Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\tmsetup\install.ps1') + '" -StartupMode ' + StartupMode,
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then begin
      InstallFailed := True;
      RaiseException('Could not launch the installer.');
    end;
    if ResultCode <> 0 then begin
      InstallFailed := True;
      RaiseException('Installation failed. See install.log in LocalAppData\TaskManager.');
    end;
  end;
end;
