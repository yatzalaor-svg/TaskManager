Option Explicit
Dim shell, fso, base, pathFile, stream, runtime, args, cmd
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
pathFile = fso.BuildPath(base, "runtime-path.txt")
If Not fso.FileExists(pathFile) Then
    MsgBox "Run Install Update.vbs first, then use the desktop shortcut.", 48, "Task Manager"
    WScript.Quit 1
End If
Set stream = fso.OpenTextFile(pathFile, 1, False, -1)
runtime = Trim(stream.ReadLine)
stream.Close
If Not fso.FileExists(runtime) Then
    MsgBox "Python runtime missing. Run Install Update.vbs again.", 48, "Task Manager"
    WScript.Quit 1
End If
args = " --stop"
If WScript.Arguments.Count > 0 Then
    If WScript.Arguments(0) = "--background" Then args = " --background"
End If
cmd = Chr(34) & runtime & Chr(34) & " " & Chr(34) & fso.BuildPath(base, "controller.pyw") & Chr(34) & args
shell.Run cmd, 0, False
