Option Explicit
Dim shell, fso, base, link, target, linkPath, repoint
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FileExists(fso.BuildPath(base, "runtime-path.txt")) Then
    base = fso.BuildPath(shell.ExpandEnvironmentStrings("%LOCALAPPDATA%"), "TaskManager")
End If
If Not fso.FileExists(fso.BuildPath(base, "runtime-path.txt")) Then
    MsgBox "Run Install Update.vbs first.", 48, "Task Manager"
    WScript.Quit 1
End If
target = fso.BuildPath(base, "Start Task Manager.vbs")
linkPath = fso.BuildPath(shell.SpecialFolders("Startup"), "Task Manager Local.lnk")
repoint = False
If WScript.Arguments.Count > 0 Then
    If WScript.Arguments(0) = "--repoint-only" Then repoint = True
End If
If repoint And Not fso.FileExists(linkPath) Then WScript.Quit 0
Set link = shell.CreateShortcut(linkPath)
link.TargetPath = fso.BuildPath(shell.ExpandEnvironmentStrings("%SystemRoot%"), "System32\wscript.exe")
link.Arguments = Chr(34) & target & Chr(34) & " --background"
link.WorkingDirectory = base
link.WindowStyle = 7
link.Description = "Start Task Manager locally at Windows login"
link.Save
If repoint Then WScript.Quit 0
shell.Run "wscript.exe " & Chr(34) & target & Chr(34) & " --background", 0, False
MsgBox "Automatic startup enabled for this Windows user. Keep the program folder in its current location.", 64, "Task Manager"
