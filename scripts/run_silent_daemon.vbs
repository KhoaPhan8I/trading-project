Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "c:\Users\khoa phan\.zcode\workspace\trading-agents"

' Ensure MT5 Pro GUI is running visibly before attaching the silent Python daemon
Set objWMIService = GetObject("winmgmts:\\.\root\cimv2")
Set colProcesses = objWMIService.ExecQuery("Select * from Win32_Process Where Name = 'terminal64.exe'")
If colProcesses.Count = 0 Then
    CreateObject("Shell.Application").ShellExecute "C:\Program Files\MetaTrader 5 - Pro\terminal64.exe", "", "", "open", 1
    WScript.Sleep 6000
End If

WshShell.Run "C:\Python314\pythonw.exe -X utf8 -u -m gold_trading_system.cli daemon --port 8788 --pid-suffix 184131385", 1, False
