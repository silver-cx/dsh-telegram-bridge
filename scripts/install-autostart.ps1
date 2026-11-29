# 把 bridge.py 注册成 Windows 登录自启任务：登录后自动运行，意外退出后自动重启。
# 用法（在 PowerShell 里）：
#   powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
# 不需要管理员权限。运行期间脚本自己会阻止系统闲置睡眠（屏幕仍可熄灭）。

$ErrorActionPreference = 'Stop'
$TaskName = 'dsh-telegram-bridge'
$Bridge = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path (Join-Path $Bridge 'config.json'))) {
    Write-Host '✗ 还没有 config.json：先把 config.example.json 复制为 config.json 并填好。'
    exit 1
}

# 优先用 pythonw（没有黑色命令行窗口），找不到再退回 python。
$Python = $null
foreach ($name in @('pythonw.exe', 'pyw.exe', 'python.exe')) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd) { $Python = $cmd.Source; break }
}
if (-not $Python) {
    Write-Host '✗ 没找到 Python。请先安装 Python 3.9 或更新版本（安装时勾选 Add python.exe to PATH）。'
    exit 1
}

New-Item -ItemType Directory -Force -Path (Join-Path $Bridge 'logs') | Out-Null

$Action = New-ScheduledTaskAction -Execute $Python -Argument '-u bridge.py' -WorkingDirectory $Bridge
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew

$Shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) "$TaskName.lnk"
try {
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    if (Test-Path $Shortcut) { Remove-Item $Shortcut -Force }
    Write-Host "已注册并启动计划任务：$TaskName（意外退出后会自动重启）"
} catch {
    # 有些电脑不允许普通用户创建“登录时”触发的计划任务。退回到“启动”文件夹里的快捷方式：
    # 登录后同样会自动运行，只是意外退出后不会自动重启。
    Write-Host "计划任务注册失败（$($_.Exception.Message)），改用“启动”文件夹。"
    $Shell = New-Object -ComObject WScript.Shell
    $Link = $Shell.CreateShortcut($Shortcut)
    $Link.TargetPath = $Python
    $Link.Arguments = '-u bridge.py'
    $Link.WorkingDirectory = $Bridge
    $Link.Save()
    Start-Process -FilePath $Python -ArgumentList '-u', 'bridge.py' -WorkingDirectory $Bridge -WindowStyle Hidden
    Write-Host "已在“启动”文件夹创建快捷方式并启动：$Shortcut"
}
Write-Host "使用的 Python：$Python"

Start-Sleep -Seconds 8
$Log = Join-Path $Bridge 'logs\bridge.log'
if (Test-Path $Log) {
    Write-Host '--- 最近的运行日志 ---'
    Get-Content $Log -Tail 3 -Encoding UTF8
}
Write-Host '看到“已连接 bot @…”即成功。此后不要再手动运行 python bridge.py。'
