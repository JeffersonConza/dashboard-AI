Option Explicit

Dim fso, shell, scriptsDir, psScript, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptsDir = fso.GetParentFolderName(WScript.ScriptFullName)
psScript = fso.BuildPath(scriptsDir, "launch.ps1")
cmd = "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & psScript & """ -Action start-bg"

shell.Run cmd, 0, False
