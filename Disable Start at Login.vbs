Option Explicit
Dim shell, fso, link
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
link = fso.BuildPath(shell.SpecialFolders("Startup"), "Task Manager Local.lnk")
If fso.FileExists(link) Then fso.DeleteFile link, True
MsgBox "Automatic startup disabled. A currently running server is not stopped.", 64, "Task Manager"
