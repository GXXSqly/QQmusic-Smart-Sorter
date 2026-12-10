' Zero-flash Windows no-console launcher for QQ 音乐智能理歌台 (QQmusic-Smart-Sorter)
Option Explicit

Dim fso, shell, rootDir, pywPath, scriptPath, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

rootDir = fso.GetParentFolderName(WScript.ScriptFullName)
pywPath = fso.BuildPath(rootDir, ".venv\Scripts\pythonw.exe")
scriptPath = fso.BuildPath(rootDir, "scripts\launch_studio.py")

If Not fso.FileExists(pywPath) Then
    MsgBox "未找到本地虚拟环境 .venv\Scripts\pythonw.exe。" & vbCrLf & _
           "请先在项目根目录安装依赖（uv sync 或 pip install -e .）。", _
           vbCritical, "QQ 音乐智能理歌台"
    WScript.Quit 1
End If

shell.CurrentDirectory = rootDir
cmd = """" & pywPath & """ """ & scriptPath & """"
shell.Run cmd, 0, False
