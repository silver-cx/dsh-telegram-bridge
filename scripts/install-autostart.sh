#!/bin/sh
# 把 bridge.py 注册成 macOS 登录自启项：登录后自动运行，崩溃后自动重启，并阻止闲置睡眠。
# 用法：sh scripts/install-autostart.sh
set -e
LABEL="com.dsh.telegram-bridge"
B="$(cd "$(dirname "$0")/.." && pwd -P)"
P="$HOME/Library/LaunchAgents/$LABEL.plist"

case "$B/" in
  "$HOME/Desktop/"*|"$HOME/Documents/"*|"$HOME/Downloads/"*)
    echo "✗ 当前位置在 桌面/文稿/下载 里：$B"
    echo "  macOS 不允许后台自启的程序读写这三个位置。请把本仓库搬到用户主目录下（例如 ~/telegram-bridge）再运行。"
    exit 1 ;;
esac
[ -f "$B/config.json" ] || { echo "✗ 还没有 config.json：先 cp config.example.json config.json 并填好。"; exit 1; }

mkdir -p "$HOME/Library/LaunchAgents" "$B/logs"
cat > "$P" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/caffeinate</string>
    <string>-i</string>
    <string>/usr/bin/python3</string>
    <string>-u</string>
    <string>$B/bridge.py</string>
  </array>
  <key>WorkingDirectory</key><string>$B</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>LANG</key><string>zh_CN.UTF-8</string>
    <key>PYTHONIOENCODING</key><string>utf-8</string>
  </dict>
  <key>StandardOutPath</key><string>$B/logs/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$B/logs/launchd.err.log</string>
</dict>
</plist>
PLIST
echo "已写入 $P"

# NO_LOAD=1 时只生成配置、不启动（测试用）。
[ -n "$NO_LOAD" ] && exit 0
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$P"
sleep 6
echo "--- 最近的运行日志 ---"
tail -3 "$B/logs/launchd.out.log" 2>/dev/null || true
tail -3 "$B/logs/launchd.err.log" 2>/dev/null || true
echo "看到“已连接 bot @…”即成功。此后不要再手动运行 python3 bridge.py。"
