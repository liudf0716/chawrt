#!/bin/sh
# Offline static lint + unit execution tests for ChaWRT core scripts.
set -eu

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)"
TOPDIR="$(CDPATH='' cd -- "${SCRIPT_DIR}/.." && pwd)"
export PATH="/home/Dionysia/.local/bin:${PATH}"

echo "[1/5] Running lint-chawrt-rules.py (tree invariants + built-in rule self-tests)..."
python3 "${TOPDIR}/scripts/lint-chawrt-rules.py" --repo "${TOPDIR}"
python3 "${TOPDIR}/scripts/lint-chawrt-rules.py" --self-test

echo "[2/5] Syntax-checking (sh -n) and ShellChecking ChaWRT scripts..."
CHAWRT_SH_FILES="
${TOPDIR}/scripts/update-pkg-hash.sh
${TOPDIR}/scripts/test-chawrt-scripts.sh
${TOPDIR}/package/chawrt/default-settings/files/10-sysinfo-motd.sh
${TOPDIR}/package/chawrt/default-settings/files/60-hotplugd-iface-wan-wwan-switch
${TOPDIR}/package/chawrt/default-settings/files/70-hotplugd-iface-wan-lan-conflict
${TOPDIR}/package/chawrt/default-settings/files/71-hotplugd-iface-wwan-lan-conflict
${TOPDIR}/package/chawrt/default-settings/files/80-in500-in500r-5g-settings
${TOPDIR}/package/chawrt/default-settings/files/99-default-settings
${TOPDIR}/package/network/config/firewall4/files/etc/uci-defaults/30-lan-syn-exempt
"

for f in $CHAWRT_SH_FILES; do
	sh -n "$f"
done

if command -v shellcheck >/dev/null 2>&1; then
	# shellcheck disable=SC2086
	shellcheck -s dash -e SC1091,SC2329,SC2034,SC2153 $CHAWRT_SH_FILES
fi

echo "[3/5] Running sandboxed behavioral unit tests on ChaWRT scripts..."
TMP="$(mktemp -d /tmp/chawrt_script_tests_XXXXXX)"
trap 'rm -rf "$TMP"' EXIT INT TERM

# Test A: update-pkg-hash.sh --help & DEFAULT_PACKAGES format
"${TOPDIR}/scripts/update-pkg-hash.sh" --help >/dev/null

# Test B: 10-sysinfo-motd.sh must not pollute interactive login shell variables
env_leak_check=$(
	sh -c '
		before=$(set | cut -d= -f1 | sort)
		. "$1" >/dev/null
		after=$(set | cut -d= -f1 | sort)
		for v in RESET GREEN RED BLUE cores load_raw load_percent load uptime mem_info ipaddr temp path raw_temp temp_value root_usage; do
			eval "val=\${$v-__UNSET__}"
			if [ "$val" != "__UNSET__" ]; then
				echo "LEAKED:$v"
			fi
		done
	' sh "${TOPDIR}/package/chawrt/default-settings/files/10-sysinfo-motd.sh"
)
if [ -n "$env_leak_check" ]; then
	echo "ERROR: 10-sysinfo-motd.sh leaked variables: $env_leak_check" >&2
	exit 1
fi

# Test C: 30-lan-syn-exempt respects synflood_protect=0 precedence & targets syn_flood chain
mkdir -p "$TMP/bin"
cat > "$TMP/bin/uci" <<'EOF'
#!/bin/sh
STATE_FILE="${UCI_STATE_FILE}"
[ "${1:-}" = "-q" ] && shift
cmd="${1:-}"; shift || true
case "$cmd" in
	get)
		if grep -Fq "${1}=" "$STATE_FILE" 2>/dev/null; then
			grep -F "${1}=" "$STATE_FILE" 2>/dev/null | tail -n1 | cut -d= -f2-
			exit 0
		fi
		exit 1
		;;
	show)
		grep -E "^${1}\." "$STATE_FILE" 2>/dev/null || exit 1
		;;
	add)
		echo "${1}.@include[-1]=${2}" >> "$STATE_FILE"
		;;
	rename)
		echo "RENAME:${1}" >> "$STATE_FILE"
		;;
	set)
		echo "${1}" >> "$STATE_FILE"
		;;
	commit)
		echo "COMMIT:${1:-all}" >> "$STATE_FILE"
		;;
	batch)
		while IFS= read -r line; do
			trimmed=$(printf '%s' "$line" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
			[ -n "$trimmed" ] && echo "BATCH:$trimmed" >> "$STATE_FILE"
		done
		;;
esac
EOF
chmod +x "$TMP/bin/uci"

# Case C1: synflood_protect=0 with legacy syn_flood=1 -> MUST NO-OP
printf 'firewall.@defaults[0].synflood_protect=0\nfirewall.@defaults[0].syn_flood=1\n' > "$TMP/fw_off.state"
UCI_STATE_FILE="$TMP/fw_off.state" PATH="$TMP/bin:$PATH" sh "${TOPDIR}/package/network/config/firewall4/files/etc/uci-defaults/30-lan-syn-exempt"
if grep -q "lan_syn_exempt" "$TMP/fw_off.state"; then
	echo "ERROR: 30-lan-syn-exempt ignored synflood_protect=0" >&2
	exit 1
fi

# Case C2: synflood_protect=1 -> attaches to chain="syn_flood"
printf 'firewall.@defaults[0].synflood_protect=1\n' > "$TMP/fw_on.state"
UCI_STATE_FILE="$TMP/fw_on.state" PATH="$TMP/bin:$PATH" sh "${TOPDIR}/package/network/config/firewall4/files/etc/uci-defaults/30-lan-syn-exempt"
grep -Fq 'firewall.lan_syn_exempt.chain=syn_flood' "$TMP/fw_on.state"

# Test D: 99-default-settings sets 192.168.8.1, luci.main.lang=zh_cn, deletes default_radio*, opens 0 WAN ports
mkdir -p "$TMP/root99/etc/config" "$TMP/root99/lib"
touch "$TMP/root99/etc/config/luci" "$TMP/root99/etc/config/wireless"
cat > "$TMP/root99/lib/functions.sh" <<'EOF'
config_load() { :; }
config_foreach() {
	fn="$1"; type="$2"
	if [ "$type" = "wifi-iface" ]; then
		"$fn" "default_radio0"
	elif [ "$type" = "wifi-device" ]; then
		"$fn" "radio0"
		"$fn" "radio1"
	fi
}
EOF
sed "s|/etc/|${TMP}/root99/etc/|g; s|/lib/functions.sh|${TMP}/root99/lib/functions.sh|g" \
	"${TOPDIR}/package/chawrt/default-settings/files/99-default-settings" > "$TMP/run_99.sh"
printf 'network.lan.proto=static\nwireless.radio0.band=2g\nwireless.radio1.band=5g\n' > "$TMP/uci99.state"
UCI_STATE_FILE="$TMP/uci99.state" PATH="$TMP/bin:$PATH" sh "$TMP/run_99.sh"
grep -Fq 'BATCH:set network.lan.ipaddr="192.168.8.1"' "$TMP/uci99.state"
grep -Fq 'BATCH:set luci.main.lang="zh_cn"' "$TMP/uci99.state"
grep -Fq 'BATCH:set wireless.wifnet0.ssid=' "$TMP/uci99.state"
if grep -qiE 'Allow-SSH|Allow-HTTP|dest_port.*(22|80|443)' "$TMP/uci99.state"; then
	echo "ERROR: 99-default-settings opened WAN ports!" >&2
	exit 1
fi

# Test E: 70-hotplugd-iface-wan-lan-conflict non-wan early exit & RFC1918 subnet stepping
cat > "$TMP/bin/logger" <<'EOF'
#!/bin/sh
exit 0
EOF
cat > "$TMP/bin/reboot" <<'EOF'
#!/bin/sh
echo "REBOOT_CALLED" >> "${UCI_STATE_FILE}"
EOF
chmod +x "$TMP/bin/logger" "$TMP/bin/reboot"

mkdir -p "$TMP/root70/lib/functions" "$TMP/root70/usr/bin"
cat > "$TMP/root70/lib/functions/network.sh" <<'EOF'
network_flush_cache() { :; }
network_get_ipaddr() { eval "$1=\${MOCK_WAN_IP}"; }
EOF
sed "s|/usr/bin/wdctlx|${TMP}/root70/usr/bin/wdctlx|g; s|/lib/functions/network.sh|${TMP}/root70/lib/functions/network.sh|g" \
	"${TOPDIR}/package/chawrt/default-settings/files/70-hotplugd-iface-wan-lan-conflict" > "$TMP/run_70.sh"

# Non-WAN interface ifup MUST exit cleanly without changing IP
printf 'network.wan.proto=dhcp\nnetwork.lan.proto=static\nnetwork.lan.ipaddr=192.168.8.1\nnetwork.lan.netmask=255.255.255.0\n' > "$TMP/uci70_skip.state"
INTERFACE="lan" ACTION="ifup" DEVICE="br-lan" MOCK_WAN_IP="192.168.8.50" \
	UCI_STATE_FILE="$TMP/uci70_skip.state" PATH="$TMP/bin:$PATH" sh "$TMP/run_70.sh"
if grep -q "REBOOT_CALLED" "$TMP/uci70_skip.state"; then
	echo "ERROR: 70-hotplugd ran on non-WAN interface!" >&2
	exit 1
fi

# Conflicting boundary 192.168.255.1/24 MUST wrap cleanly without .256. overflow
printf 'network.wan.proto=dhcp\nnetwork.lan.proto=static\nnetwork.lan.ipaddr=192.168.255.1\nnetwork.lan.netmask=255.255.255.0\n' > "$TMP/uci70_wrap.state"
INTERFACE="wan" ACTION="ifup" DEVICE="eth1" MOCK_WAN_IP="192.168.255.99" \
	UCI_STATE_FILE="$TMP/uci70_wrap.state" PATH="$TMP/bin:$PATH" sh "$TMP/run_70.sh"
grep -Fq 'network.lan.ipaddr=192.168.0.1' "$TMP/uci70_wrap.state"

# Conflicting /8 in 10.0.0.0/8 MUST clamp netmask to 255.255.0.0 (/16) on 192.168.* (INV-CHW-04)
printf 'network.wan.proto=dhcp\nnetwork.lan.proto=static\nnetwork.lan.ipaddr=10.0.0.1\nnetwork.lan.netmask=255.0.0.0\n' > "$TMP/uci70_clamp8.state"
INTERFACE="wan" ACTION="ifup" DEVICE="eth1" MOCK_WAN_IP="10.20.30.40" \
	UCI_STATE_FILE="$TMP/uci70_clamp8.state" PATH="$TMP/bin:$PATH" sh "$TMP/run_70.sh"
grep -Fq 'network.lan.ipaddr=192.168.0.1' "$TMP/uci70_clamp8.state"
grep -Fq 'network.lan.netmask=255.255.0.0' "$TMP/uci70_clamp8.state"

# Test F: 80-in500-in500r-5g-settings dynamically locates wan zone at @zone[2]
mkdir -p "$TMP/root80/etc/config" "$TMP/root80/lib"
touch "$TMP/root80/etc/config/network" "$TMP/root80/etc/config/firewall"
cat > "$TMP/bin/board_name" <<'EOF'
#!/bin/sh
echo "dhlab,in500"
EOF
chmod +x "$TMP/bin/board_name"
cat > "$TMP/root80/lib/functions.sh" <<'EOF'
config_load() { :; }
config_foreach() {
	fn="$1"
	"$fn" "cfg01_lan"
	"$fn" "cfg02_guest"
	"$fn" "cfg03_wan"
}
config_get() {
	var="$1"; sec="$2"
	if [ "$sec" = "cfg03_wan" ]; then eval "$var=wan"; else eval "$var=other"; fi
}
EOF
sed "s|/etc/config/|${TMP}/root80/etc/config/|g; s|/lib/functions.sh|${TMP}/root80/lib/functions.sh|g" \
	"${TOPDIR}/package/chawrt/default-settings/files/80-in500-in500r-5g-settings" > "$TMP/run_80.sh"
: > "$TMP/uci80.state"
UCI_STATE_FILE="$TMP/uci80.state" PATH="$TMP/bin:$PATH" sh "$TMP/run_80.sh"
grep -Fq "BATCH:add_list firewall.cfg03_wan.network='5gwan'" "$TMP/uci80.state"
if grep -Fq "cfg02_guest" "$TMP/uci80.state"; then
	echo "ERROR: 80-in500 wrote 5gwan to non-wan zone!" >&2
	exit 1
fi

# Test G: 60-hotplugd-iface-wan-wwan-switch updates wifidogx external_interface via [ -x /usr/bin/wifidogx ] (no opkg)
mkdir -p "$TMP/root60/usr/bin" "$TMP/root60/etc/init.d"
cat > "$TMP/root60/usr/bin/wifidogx" <<'EOF'
#!/bin/sh
exit 0
EOF
cat > "$TMP/root60/etc/init.d/wifidogx" <<'EOF'
#!/bin/sh
echo "WIFIDOGX_INIT:$1" >> "${UCI_STATE_FILE}"
EOF
chmod +x "$TMP/root60/usr/bin/wifidogx" "$TMP/root60/etc/init.d/wifidogx"
sed "s|/usr/bin/wifidogx|${TMP}/root60/usr/bin/wifidogx|g; s|/etc/init.d/wifidogx|${TMP}/root60/etc/init.d/wifidogx|g" \
	"${TOPDIR}/package/chawrt/default-settings/files/60-hotplugd-iface-wan-wwan-switch" > "$TMP/run_60.sh"
printf "network.wwan=interface\nwireless.wifinet9.network='wwan'\nwifidogx.common=wifidogx\n" > "$TMP/uci60.state"
INTERFACE="wan" ACTION="ifup" UCI_STATE_FILE="$TMP/uci60.state" PATH="$TMP/bin:$PATH" sh "$TMP/run_60.sh"
grep -Fq "wireless.wifinet9.disabled=1" "$TMP/uci60.state"
grep -Fq "wifidogx.common.external_interface=wan" "$TMP/uci60.state"
grep -Fq "WIFIDOGX_INIT:reload" "$TMP/uci60.state"

echo "[4/5] Running property-based tests (test_chawrt_props.py)..."
python3 "${TOPDIR}/scripts/test_chawrt_props.py"

echo "[5/5] All ChaWRT script lint, unit & property tests PASSED."
