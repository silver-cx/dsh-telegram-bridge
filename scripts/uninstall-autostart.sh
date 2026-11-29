#!/bin/sh
# 停掉并移除登录自启项。归档和配置文件不受影响。
LABEL="com.dsh.telegram-bridge"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "已停止" || echo "当前没有在运行"
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist" && echo "已移除自启配置"
