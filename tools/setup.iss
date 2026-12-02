#define AppVer GetEnv("TM_VERSION")
[Setup]
AppName=ניהול משימות
AppVersion={#AppVer}
DefaultDirName={localappdata}\TaskManager
CreateAppDir=no
Uninstallable=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=TaskManager-Setup
SetupIconFile=..\TaskManager.ico
Compression=lzma2
SolidCompression=yes
DisableWelcomePage=no
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
WizardStyle=modern
UsePreviousTasks=no
ShowLanguageDialog=no
[Languages]
Name: hebrew; MessagesFile: "compiler:Default.isl,Hebrew.isl"
[Tasks]
Name: autostart; Description: "האם להפעיל את מנהל המשימות אוטומטית בכניסה ל-Windows (מומלץ)?"
Name: desktopicon; Description: "האם ליצור קיצור דרך לשולחן העבודה (מומלץ)?"
[Files]
Source: "..\dist\release.zip"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\release.zip.sig"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\release-trust.json"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\*.pyw"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\updates.py"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\*.vbs"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\install.ps1"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\python-3.13.11-amd64.exe"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
Source: "..\dist\python-runtime.sha256"; DestDir: "{tmp}\tmsetup"; Flags: ignoreversion deleteafterinstall
[Code]
var
  InstallFailed: Boolean;

function MessageBoxW(hWnd: HWND; lpText, lpCaption: String; uType: LongWord): Integer;
  external 'MessageBoxW@user32.dll stdcall';

procedure InitializeWizard;
begin
  WizardForm.SelectTasksLabel.Visible := False;
end;

function GetCustomSetupExitCode: Integer;
begin
  if InstallFailed then
    Result := 100
  else
    Result := 0;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var ResultCode: Integer; StartupMode, DesktopMode: String;
begin
  if CurStep = ssPostInstall then begin
    if WizardIsTaskSelected('autostart') then StartupMode := 'Enable' else StartupMode := 'Disable';
    if WizardIsTaskSelected('desktopicon') then DesktopMode := 'Enable' else DesktopMode := 'Disable';
    if not Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\tmsetup\install.ps1') + '" -StartupMode ' + StartupMode + ' -DesktopMode ' + DesktopMode + ' -InstallerHost',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then begin
      InstallFailed := True;
      RaiseException('לא ניתן להפעיל את מנגנון ההתקנה.');
    end;
    if ResultCode <> 0 then begin
      InstallFailed := True;
      RaiseException('ההתקנה נכשלה. לפרטים עיין בקובץ היומן: ' + ExpandConstant('{localappdata}\TaskManager\install.log'));
    end;
    if (GetEnv('TASK_MANAGER_NO_UI') <> '1') and (not WizardSilent) then
      MessageBoxW(WizardForm.Handle, 'גרסה {#AppVer} הותקנה בהצלחה.', 'ניהול משימות', $001D0040);
  end;
  if (CurStep = ssDone) and (not InstallFailed) and (GetEnv('TASK_MANAGER_NO_UI') <> '1') and (not WizardSilent) then begin
    Exec(ExpandConstant('{sys}\wscript.exe'), '"' + ExpandConstant('{localappdata}\TaskManager\Start Task Manager.vbs') + '"', '', SW_HIDE, ewNoWait, ResultCode);
  end;
end;
