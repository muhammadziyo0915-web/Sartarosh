Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")

Function MakeShortcut(linkPath, targetPath, argsText, workingDir, description, iconPath)
    Set shortcut = WshShell.CreateShortcut(linkPath)
    shortcut.TargetPath = targetPath
    shortcut.WorkingDirectory = workingDir
    shortcut.Arguments = argsText
    shortcut.Description = description
    shortcut.WindowStyle = 7
    If Len(iconPath) > 0 Then
        shortcut.IconLocation = iconPath
    End If
    shortcut.Save
End Function

baseDir = FSO.GetParentFolderName(WScript.ScriptFullName)
silentVbs = FSO.BuildPath(baseDir, "START_BARBER_AURA_SILENT.vbs")
If Not FSO.FileExists(silentVbs) Then
    WScript.Echo "START_BARBER_AURA_SILENT.vbs topilmadi: " & silentVbs
    WScript.Quit 1
End If

wscriptExe = WshShell.ExpandEnvironmentStrings("%SystemRoot%\System32\wscript.exe")
icoPath = FSO.BuildPath(baseDir, "core\static\core\pwa\barber_aura.ico")
If Not FSO.FileExists(icoPath) Then
    icoPath = "C:\Windows\System32\imageres.dll,13"
End If
argsText = """" & silentVbs & """"

desktopPath = WshShell.SpecialFolders("Desktop")
appShortcutPath = FSO.BuildPath(desktopPath, "Barber Aura.lnk")
MakeShortcut appShortcutPath, wscriptExe, argsText, baseDir, "Barber Aura CRM — Bitta bosishda ishga tushirish", icoPath

startMenuPath = WshShell.SpecialFolders("Programs")
startMenuShortcutPath = FSO.BuildPath(startMenuPath, "Barber Aura.lnk")
MakeShortcut startMenuShortcutPath, wscriptExe, argsText, baseDir, "Barber Aura CRM — Bitta bosishda ishga tushirish", icoPath

WScript.Echo "Desktop va Start menyuga Barber Aura yorligi yaratildi: " & appShortcutPath
