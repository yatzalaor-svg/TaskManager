param([ValidateSet('Enable','Disable','Keep')][string]$StartupMode = 'Keep',
      [ValidateSet('Enable','Disable')][string]$DesktopMode = 'Enable',
      [switch]$InstallerHost)
$ErrorActionPreference = 'Stop'
# The EXE launches Windows PowerShell 5.1, even when its parent is PowerShell 7.
# Never inherit PS7 or user module search paths into this installer process.
# Set this before the first command that could auto-load a module.
$env:PSModulePath = "$PSHOME\Modules"
$root = Join-Path $env:LOCALAPPDATA 'TaskManager'
$source = $PSScriptRoot
$log = Join-Path $root 'install.log'
Add-Type -AssemblyName System.Windows.Forms
function Message($text) {
  Write-Host $text
  if ($InstallerHost -or $env:TASK_MANAGER_NO_UI -eq '1') { return }
  $owner = New-Object Windows.Forms.Form
  try {
    $owner.TopMost = $true
    $owner.ShowInTaskbar = $false
    $owner.Opacity = 0
    $owner.Show()
    [void][Windows.Forms.MessageBox]::Show($owner,$text,'ניהול משימות')
  } finally { $owner.Dispose() }
}
function Quote($s) { '"' + $s + '"' }
New-Item -ItemType Directory -Force -Path $root | Out-Null
try {
  Start-Transcript -Path $log -Append | Out-Null
  Write-Host ("PowerShell " + $PSVersionTable.PSVersion + "; module path: " + $env:PSModulePath)
  if (-not [Environment]::Is64BitOperatingSystem -or ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64')) {
    throw 'המתקין מיועד ל-Windows בגרסת 64 סיביות במעבדי Intel או AMD.'
  }
  $runtime = Join-Path $root 'runtime'
  $python = Join-Path $runtime 'python.exe'
  $pythonw = Join-Path $runtime 'pythonw.exe'
  if (-not (Test-Path $pythonw) -or -not (Test-Path $python)) {
    # Bundled runtime installer, no download needed for the EXE.
    $version='3.13.11'
    $installer=Join-Path $root "python-$version-amd64.exe"
    $bundled = Join-Path $source "python-$version-amd64.exe"
    if (Test-Path $bundled) { Copy-Item -LiteralPath $bundled -Destination $installer -Force }
    if (-not (Test-Path $installer)) {
      $partial=$installer+'.part'
      try {
        [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/$version/python-$version-amd64.exe" -OutFile $partial
        Move-Item -Force $partial $installer
      } finally { if (Test-Path $partial) { Remove-Item -Force $partial } }
    }
    # Import the inbox module from the current PowerShell edition explicitly.
    $securityModule = Join-Path $PSHOME 'Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1'
    Import-Module -Name $securityModule -ErrorAction Stop
    $sig=Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $installer
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
      Remove-Item -Force $installer
      throw 'אימות חתימת מתקין Python נכשל. הקובץ לא הופעל.'
    }
    $argsList=@('/quiet','InstallAllUsers=0',('TargetDir='+ (Quote $runtime)), 'Include_launcher=0','Include_tcltk=1','Include_pip=0','Include_test=0','Include_doc=0','Include_dev=0','Include_tools=0','Include_symbols=0','Shortcuts=0','AssociateFiles=0','PrependPath=0','AppendPath=0')
    $proc=Start-Process -FilePath $installer -ArgumentList $argsList -Wait -PassThru
    if ($proc.ExitCode -notin @(0,3010) -or -not (Test-Path $pythonw)) {
      throw "Python runtime installation failed (exit $($proc.ExitCode)). See install.log."
    }
  }
  & $python -c "import sys,sqlite3,tkinter,ssl; assert sys.version_info >= (3,10); t=tkinter.Tcl(); print(sys.version)"
  if ($LASTEXITCODE -ne 0) { throw 'בדיקת סביבת ההרצה של Python נכשלה.' }
  Set-Content -LiteralPath (Join-Path $root 'runtime-path.txt') -Value $pythonw -Encoding Unicode
  if (-not (Test-Path (Join-Path $source 'release-trust.json'))) {
    throw 'חסר קובץ אימות הגרסה. יש להשתמש במתקין הרשמי מסוג EXE.'
  }
  # Verify the package with the provisioned public key before replacing any controller.
  & $python -c "import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); import updates; p=Path(sys.argv[1]); raw=(p/'release.zip').read_bytes(); updates.verify_signature(raw,(p/'release.zip.sig').read_bytes(),updates.trust(p)); updates.inspect_release(raw)" $source
  if ($LASTEXITCODE -ne 0) { throw 'אימות חתימת הגרסה או חבילת ההתקנה נכשל.' }
  $oldTrust = Join-Path $root 'release-trust.json'
  if (Test-Path $oldTrust) {
    $old = Get-Content -LiteralPath $oldTrust -Raw | ConvertFrom-Json
    $new = Get-Content -LiteralPath (Join-Path $source 'release-trust.json') -Raw | ConvertFrom-Json
    if ($old.repository -ne $new.repository -or $old.n -ne $new.n -or $old.e -ne $new.e) {
      throw 'מקור הגרסה או מפתח החתימה השתנו. החלפת המפתח נדחתה.'
    }
  }
  Copy-Item -LiteralPath (Join-Path $source 'release-trust.json') -Destination $root -Force
  # Stable controller protocol 1. Only this explicitly run installer may replace it.
  foreach ($file in @('controller.pyw','updates.py','Start Task Manager.vbs','Stop Task Manager.vbs','Enable Start at Login.vbs','Disable Start at Login.vbs','Task Manager.url')) {
    Copy-Item -LiteralPath (Join-Path $source $file) -Destination (Join-Path $root $file) -Force
  }
  $env:TASK_MANAGER_INSTALLER_HOST = '1'
  $proc=Start-Process -FilePath $pythonw -ArgumentList @((Quote (Join-Path $root 'controller.pyw')),'--install',(Quote (Join-Path $source 'release.zip'))) -PassThru
  $proc.WaitForExit()
  if ($proc.ExitCode -ne 0) { throw "Task Manager installation failed (exit $($proc.ExitCode)). See controller.log." }
  $shell=New-Object -ComObject WScript.Shell
  if ($DesktopMode -eq 'Enable') {
    $desktop=$shell.SpecialFolders.Item('Desktop')
    $link=$shell.CreateShortcut((Join-Path $desktop 'Task Manager.lnk'))
    $link.TargetPath=Join-Path $env:SystemRoot 'System32\wscript.exe'
    $link.Arguments=Quote (Join-Path $root 'Start Task Manager.vbs')
    $link.WorkingDirectory=$root
    $link.Description='ניהול משימות'
    $link.Save()
  }
  $startup=$shell.SpecialFolders.Item('Startup')
  $startupLink=Join-Path $startup 'Task Manager Local.lnk'
  if ($StartupMode -eq 'Disable') {
    if (Test-Path $startupLink) { Remove-Item -LiteralPath $startupLink -Force }
  } elseif ($StartupMode -eq 'Enable' -or (Test-Path $startupLink)) {
    $link=$shell.CreateShortcut($startupLink)
    $link.TargetPath=Join-Path $env:SystemRoot 'System32\wscript.exe'
    $link.Arguments=(Quote (Join-Path $root 'Start Task Manager.vbs'))+' --background'
    $link.WorkingDirectory=$root
    $link.WindowStyle=7
    $link.Save()
  }
  Message 'ההתקנה הסתיימה בהצלחה.'
  if (-not $InstallerHost -and $env:TASK_MANAGER_NO_UI -ne '1') {
    Start-Process 'http://127.0.0.1:8765/'
  }
} catch {
  Write-Host $_
  Message ("ההתקנה נכשלה. לפרטים עיין ביומן ההתקנה:"+"`n"+$log)
  exit 1
} finally { try { Stop-Transcript | Out-Null } catch {} }
