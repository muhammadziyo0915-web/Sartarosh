Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")

baseDir = FSO.GetParentFolderName(WScript.ScriptFullName)
pythonw = FSO.BuildPath(baseDir, ".venv\Scripts\pythonw.exe")
launcher = FSO.BuildPath(baseDir, "launch_barber_aura.py")

If Not FSO.FileExists(launcher) Then
    MsgBox "launch_barber_aura.py topilmadi: " & launcher, 16, "Barber Aura CRM"
    WScript.Quit 1
End If

If FSO.FileExists(pythonw) Then
    cmd = """" & pythonw & """ """ & launcher & """"
Else
    cmd = "pyw """ & launcher & """"
End If

WshShell.CurrentDirectory = baseDir
WshShell.Run cmd, 0, False
