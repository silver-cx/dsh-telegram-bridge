# 停掉并移除登录自启任务。归档和配置文件不受影响。
# 用法：powershell -ExecutionPolicy Bypass -File scripts\uninstall-autostart.ps1

$TaskName = 'dsh-telegram-bridge'
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host '已停止并移除计划任务。'
}
$Shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) "$TaskName.lnk"
if (Test-Path $Shortcut) {
    Remove-Item $Shortcut -Force
    Write-Host '已移除“启动”文件夹里的快捷方式。如果脚本还在后台运行，注销重新登录即可停止。'
}
if (-not $task -and -not (Test-Path $Shortcut)) {
    Write-Host '自启已取消。'
}
