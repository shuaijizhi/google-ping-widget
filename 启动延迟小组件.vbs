Option Explicit

' Silent launcher for GooglePingWidget.pyw (no black console window).

Dim shell, fso, base, target, launcher, candidates, i

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

base = fso.GetParentFolderName(WScript.ScriptFullName)
target = base & "\GooglePingWidget.pyw"
shell.CurrentDirectory = base

If Not fso.FileExists(target) Then
    MsgBox "Cannot find GooglePingWidget.pyw." & vbCrLf & vbCrLf & _
           "Keep it in the same folder as this file.", 16, "Google Ping Widget"
    WScript.Quit 1
End If

candidates = Array("pyw", "pythonw", "py", "python")
launcher = ""

For i = 0 To UBound(candidates)
    If HasCommand(shell, candidates(i)) Then
        launcher = candidates(i)
        Exit For
    End If
Next

If launcher = "" Then
    MsgBox "Python was not found." & vbCrLf & vbCrLf & _
           "Install Python 3.9 or newer from https://www.python.org/downloads/" & vbCrLf & _
           "and tick 'Add python.exe to PATH' during setup.", 16, "Google Ping Widget"
    WScript.Quit 1
End If

shell.Run """" & launcher & """ """ & target & """", 0, False

Function HasCommand(sh, name)
    Dim exec
    On Error Resume Next
    Set exec = sh.Exec("cmd /c where " & name)
    If Err.Number <> 0 Then
        HasCommand = False
        Exit Function
    End If
    Do While exec.Status = 0
        WScript.Sleep 20
    Loop
    HasCommand = (exec.ExitCode = 0)
    On Error GoTo 0
End Function
