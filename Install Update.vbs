Option Explicit
Dim shell, fso, base, script, result
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
script = fso.BuildPath(base, "install.ps1")
If Not fso.FileExists(script) Or Not fso.FileExists(fso.BuildPath(base,"release.zip")) Then
    MsgBox "Extract the whole ZIP archive before installing.", 48, "Task Manager"
    WScript.Quit 1
End If
result = shell.Run("powershell.exe -NoProfile -ExecutionPolicy Bypass -File " & Chr(34) & script & Chr(34), 0, True)
WScript.Quit result
