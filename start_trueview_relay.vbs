Option Explicit

Dim fso, shell, repoDir, wmi, procs, proc, alreadyRunning
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

repoDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = repoDir

alreadyRunning = False
Set wmi = GetObject("winmgmts:\\.\root\cimv2")
Set procs = wmi.ExecQuery("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name = 'python.exe' OR Name = 'pythonw.exe'")
For Each proc In procs
    If Not IsNull(proc.CommandLine) Then
        If InStr(1, proc.CommandLine, "trueview_cloud_relay.py", vbTextCompare) > 0 Then
            alreadyRunning = True
            Exit For
        End If
    End If
Next

If Not alreadyRunning Then
    shell.Run "pythonw.exe """ & repoDir & "\trueview_cloud_relay.py""", 0, False
End If
