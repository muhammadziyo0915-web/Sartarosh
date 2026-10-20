Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")

Function MakeShortcut(linkPath, targetPath, workingDir, title, description, iconPath)
    Set shortcut = WshShell.CreateShortcut(linkPath)
    shortcut.TargetPath = targetPath
    shortcut.WorkingDirectory = workingDir
    shortcut.Arguments = ""
    shortcut.Description = description
    shortcut.WindowStyle = 4
    If Len(iconPath) > 0 Then
        shortcut.IconLocation = iconPath
    End If
    shortcut.Save
End Function

baseDir = FSO.GetParentFolderName(WScript.ScriptFullName)
startBat = FSO.BuildPath(baseDir, "START_BARBER_AURA.bat")
If Not FSO.FileExists(startBat) Then
    WScript.Echo "START_BARBER_AURA.bat topilmadi: " & startBat
    WScript.Quit 1
End If

iconPath = "C:\Windows\System32\imageres.dll,13"

desktopPath = WshShell.SpecialFolders("Desktop")
appShortcutPath = FSO.BuildPath(desktopPath, "Barber Aura.lnk")
MakeShortcut appShortcutPath, startBat, baseDir, "Barber Aura", "Barber Aura CRM Desktop launcher", iconPath

startMenuPath = WshShell.SpecialFolders("Programs")
startMenuShortcutPath = FSO.BuildPath(startMenuPath, "Barber Aura.lnk")
MakeShortcut startMenuShortcutPath, startBat, baseDir, "Barber Aura", "Barber Aura CRM Desktop launcher", iconPath

On Error Resume Next
appDataPath = WshShell.ExpandEnvironmentStrings("%APPDATA%")
taskbarFolder = FSO.BuildPath(appDataPath, "Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar")
If Not FSO.FolderExists(taskbarFolder) Then
    taskbarFolder = FSO.BuildPath(WshShell.SpecialFolders("AppData"), "Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar")
End If
If FSO.FolderExists(taskbarFolder) Then
    taskbarShortcutPath = FSO.BuildPath(taskbarFolder, "Barber Aura.lnk")
    If Not FSO.FileExists(taskbarShortcutPath) Then
        MakeShortcut taskbarShortcutPath, startBat, baseDir, "Barber Aura", "Barber Aura CRM Desktop launcher", iconPath
    End If

    Set ShellApp = CreateObject("Shell.Application")
    Set TaskbarFolderObj = ShellApp.Namespace(taskbarFolder)
    Set TaskbarItem = TaskbarFolderObj.ParseName("Barber Aura")
    If Not TaskbarItem Is Nothing Then
        TaskbarItem.InvokeVerb("taskbarpin")
    End If
End If
On Error GoTo 0

WScript.Echo "Desktopga va Start menuga shortcut yaratildi."
WScript.Echo "Agar taskbar pin mavjud bo'lsa, u ham qo'shiladi."
WScript.Echo "Loyiha ishga tushirish uchun: " & startBat
