#!/bin/sh

(
# 定义 ANSI 颜色代码
RESET='\033[0m'
GREEN='\033[0;32m'
RED='\033[0;31m'
BLUE='\033[0;34m'

# 获取 CPU 核心数用于负载计算
cores=$(grep -c '^processor' /proc/cpuinfo 2>/dev/null)
[ -z "$cores" ] || [ "$cores" -eq 0 ] && cores=1

# 获取负载并添加分级颜色
load_raw=$(awk '{print $1}' /proc/loadavg)
load_percent=$(awk -v l="$load_raw" -v c="$cores" 'BEGIN {printf "%.0f", (l/c)*100}')

if [ "$load_percent" -lt 60 ]; then
    load_color="$GREEN"
else
    load_color="$RED"
fi
load="${load_percent}%"

# 获取 uptime
uptime=$(uptime | awk -F'up|,' '{gsub(/^[ ]+/, "", $2); print $2}')

# 获取内存信息
mem_info=$(free | awk '/Mem:/ {
    used_mb = $3 / 1024;
    total_mb = $2 / 1024;
    printf "%.0f%% of %.0fM", (used_mb * 100) / total_mb, total_mb
}')

# 获取 IP 地址
ipaddr=$(ip -4 addr show br-lan 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -n 1)
[ -z "$ipaddr" ] && ipaddr=$(ip -4 addr show eth0 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -n 1)
[ -z "$ipaddr" ] && ipaddr="N/A"

# 获取 CPU 温度并添加分级颜色
temp="N/A"
temp_color=""
for path in /sys/class/thermal/thermal_zone*/temp \
            /sys/class/hwmon/hwmon*/temp1_input; do
    if [ -f "$path" ]; then
        read -r raw_temp < "$path" 2>/dev/null
        if [ -n "$raw_temp" ] && [ "$raw_temp" -eq "$raw_temp" ] 2>/dev/null; then
            temp_value=$(( (raw_temp + 500) / 1000 ))
            if [ "$temp_value" -lt 60 ]; then
                temp_color="$GREEN"
            else
                temp_color="$RED"
            fi
            temp="${temp_value}°C"
            break
        fi
    fi
done

# 获取根分区使用情况
root_usage=$(df -h / | awk 'NR==2 {printf "%s of %s", $5, $2}')

# 输出 MOTD 信息（使用 %b/%s 占位符，避免格式串注入）
echo
printf 'System load:   %b%s%b\t\tUp time:\t%b%s%b\n' "$load_color" "$load" "$RESET" "$BLUE" "$uptime" "$RESET"
printf 'Memory usage:  %b%s%b\tIP:\t\t%b%s%b\n' "$GREEN" "$mem_info" "$RESET" "$BLUE" "$ipaddr" "$RESET"
printf 'CPU temp:      %b%s%b\t\tUsage of /:\t%b%s%b\n' "$temp_color" "$temp" "$RESET" "$BLUE" "$root_usage" "$RESET"
echo
)
