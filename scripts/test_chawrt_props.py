#!/usr/bin/env python3
"""
Bug-derived universally quantified property tests for ChaWRT `chawrt` repository.

Scope note:
  `chawrt` is a shallow downstream fork of OpenWrt 25.12 containing 67,941 local
  commits (17,927+ matching `fix`), of which 11 top-layer commits are ChaWRT-authored.
  Upstream OpenWrt hardware/kernel/feed fixes rely on unbundled source tarballs
  and target cross-toolchains absent from this host and are out of scope.
  Every ChaWRT-authored fix commit is mapped here to randomized property tests
  (>= 200 trials per property, deterministic seeded PRNG, bare stdlib python3).

Commit-to-property mapping:
  - `a2bf171fb3bd` & `1bf47455922d`:
      * `70-hotplugd-iface-wan-lan-conflict` & `71-hotplugd-iface-wwan-lan-conflict`
        RFC1918 subnet stepping, `.255 -> .0` wraparound, IPv4/netmask/CIDR validation,
        `calculate_network_address`, `json_escape` round-trip, and hotplug state guards.
      * `60-hotplugd-iface-wan-wwan-switch` `get_wwan_interface_names` quoting/dedup
        and `[ -x /usr/bin/wifidogx ]` (no `opkg`).
      * `10-sysinfo-motd.sh` subshell variable isolation & formatting safety.
  - `19e2dccb514b` & `1bf47455922d`:
      * `30-lan-syn-exempt` `synflood_protect=0` vs `1` vs legacy `syn_flood` full
        precedence truth table and `lan-syn-exempt.nft` `return` (never `accept`).
  - `18a65381ae47` & `1bf47455922d`:
      * `rules.mk` `define sha256sums` atomic `sha256sums.tmp`, NUL-safe filename
        handling, deterministic sort, recursive vs depth-1, and failure cleanup.
      * `scripts/update-pkg-hash.sh` atomic backup/restore on make/FIXUP failure.
  - `d82b53304eab`:
      * `80-in500-in500r-5g-settings` board dispatch & dynamic `wan` zone lookup.
  - `cfbf057513af` & `2dde547c869e`:
      * `99-default-settings` radio band/hwmode/index probing & zero default WAN ports.
  - `a5a302cfe242` & `104bc099baed`:
      * `scripts/lint-chawrt-rules.py` DTS/patch/commit rule invariants & 256 KiB patch.
"""

from __future__ import annotations

import sys; sys.dont_write_bytecode = True

import hashlib
import importlib.util
import ipaddress
import json
import os
import random
import re
import string
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import hypothesis as _hypothesis  # noqa: F401
except ImportError:
    _hypothesis = None

CHAWRT_ROOT = Path(__file__).resolve().parent.parent
SEED = int(os.environ.get("CHAWRT_PROP_SEED", "20261206"))
TRIALS = max(200, int(os.environ.get("CHAWRT_PROP_TRIALS", "250")))

HOTPLUG_70 = CHAWRT_ROOT / "package/chawrt/default-settings/files/70-hotplugd-iface-wan-lan-conflict"
HOTPLUG_71 = CHAWRT_ROOT / "package/chawrt/default-settings/files/71-hotplugd-iface-wwan-lan-conflict"
HOTPLUG_60 = CHAWRT_ROOT / "package/chawrt/default-settings/files/60-hotplugd-iface-wan-wwan-switch"
UCI_30 = CHAWRT_ROOT / "package/network/config/firewall4/files/etc/uci-defaults/30-lan-syn-exempt"
NFT_EXEMPT = CHAWRT_ROOT / "package/network/config/firewall4/files/lan-syn-exempt.nft"
UCI_80 = CHAWRT_ROOT / "package/chawrt/default-settings/files/80-in500-in500r-5g-settings"
UCI_99 = CHAWRT_ROOT / "package/chawrt/default-settings/files/99-default-settings"
MOTD_10 = CHAWRT_ROOT / "package/chawrt/default-settings/files/10-sysinfo-motd.sh"
RULES_MK = CHAWRT_ROOT / "rules.mk"
UPDATE_HASH_SH = CHAWRT_ROOT / "scripts/update-pkg-hash.sh"
LINT_RULES_PY = CHAWRT_ROOT / "scripts/lint-chawrt-rules.py"


def _extract_functions_from_hotplug(path: Path) -> str:
    txt = path.read_text(encoding="utf-8")
    for marker in (
        "# Ensure necessary environment variables are set",
        'if [ "$INTERFACE" != "$WAN_INTERFACE" ]',
    ):
        if marker in txt:
            return txt.split(marker, 1)[0]
    return txt


def _load_lint_module():
    spec = importlib.util.spec_from_file_location("lint_chawrt_rules", LINT_RULES_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rand_valid_ipv4(rng: random.Random) -> str:
    return ".".join(str(rng.randint(0, 255)) for _ in range(4))


def _rand_rfc1918_ip(rng: random.Random, block: str | None = None) -> str:
    if block is None:
        block = rng.choice(["192.168", "172.16", "10", "other"])
    if block == "192.168":
        o3 = rng.choice([0, 1, 8, 254, 255, rng.randint(0, 255)])
        return f"192.168.{o3}.{rng.randint(1, 254)}"
    if block == "172.16":
        o2 = rng.choice([16, 17, 31, rng.randint(16, 31)])
        o3 = rng.choice([0, 255, rng.randint(0, 255)])
        return f"172.{o2}.{o3}.{rng.randint(1, 254)}"
    if block == "10":
        o2 = rng.choice([0, 255, rng.randint(0, 255)])
        o3 = rng.choice([0, 255, rng.randint(0, 255)])
        return f"10.{o2}.{o3}.{rng.randint(1, 254)}"
    o1 = rng.choice([1, 11, 100, 126, 128, 171, 173, 191, 193, 203, 223])
    return f"{o1}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"


def _is_strict_ipv4_py(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p.isdigit():
            return False
        if len(p) > 1 and p.startswith("0"):
            return False
        if int(p) > 255:
            return False
    return True


def _strict_netmask_py(mask: str) -> bool:
    if not _is_strict_ipv4_py(mask):
        return False
    if mask in ("0.0.0.0", "255.255.255.254", "255.255.255.255"):
        return False
    val = int(ipaddress.IPv4Address(mask))
    inv = (~val) & 0xFFFFFFFF
    return (inv & (inv + 1)) == 0


RFC1918_BLOCKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)


def _is_rfc1918_ip_py(ip: str) -> bool:
    addr = ipaddress.IPv4Address(ip)
    return any(addr in blk for blk in RFC1918_BLOCKS)


def _subnet_within_rfc1918_py(ip: str, mask: str) -> bool:
    net = ipaddress.IPv4Interface(f"{ip}/{mask}").network
    return any(net.subnet_of(blk) for blk in RFC1918_BLOCKS)


def _expected_clamped_mask_py(ip: str, mask: str) -> str:
    o1, o2, _, _ = (int(x) for x in ip.split("."))
    m1, m2, _, _ = (int(x) for x in mask.split("."))
    if o1 == 192 and o2 == 168:
        if m1 < 255 or m2 < 255:
            return "255.255.0.0"
    elif o1 == 172 and 16 <= o2 <= 31:
        if m1 < 255 or m2 < 240:
            return "255.240.0.0"
    elif o1 == 10:
        if m1 < 255:
            return "255.0.0.0"
    return mask


class ChawrtPropertyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        print(f"\n[test_chawrt_props] seed={SEED} trials={TRIALS}", file=sys.stderr)

    def test_prop_01_rfc1918_subnet_stepping_and_wraparound(self) -> None:
        """Commits a2bf171fb3bd & 1bf47455922d + INV-CHW-04: next_lan_ipv4 & clamp_rfc1918_netmask across >=250 IPs/masks."""
        rng = random.Random(SEED + 1)
        fn70 = _extract_functions_from_hotplug(HOTPLUG_70)
        fn71 = _extract_functions_from_hotplug(HOTPLUG_71)

        cases: list[tuple[str, str]] = []
        # Include adversarial wraparound & wide-mask RFC1918 clamping boundaries
        boundaries = [
            ("192.168.255.1", "255.255.255.0"),
            ("192.168.255.254", "255.255.255.128"),
            ("192.168.254.1", "255.255.252.0"),
            ("192.168.0.1", "255.255.0.0"),
            ("192.168.1.1", "255.240.0.0"),
            ("192.168.1.1", "255.224.0.0"),
            ("192.168.1.1", "255.0.0.0"),
            ("192.168.1.1", "254.0.0.0"),
            ("172.31.255.1", "255.255.255.0"),
            ("172.31.0.1", "255.255.0.0"),
            ("172.16.0.1", "255.240.0.0"),
            ("172.16.1.1", "255.0.0.0"),
            ("172.16.1.1", "254.0.0.0"),
            ("10.255.255.1", "255.255.255.0"),
            ("10.255.0.1", "255.255.0.0"),
            ("10.0.0.1", "255.0.0.0"),
            ("10.255.255.1", "255.0.0.0"),
            ("10.0.1.1", "254.0.0.0"),
            ("10.0.1.1", "128.0.0.0"),
            ("126.20.1.1", "255.0.0.0"),
            ("191.168.1.1", "255.0.0.0"),
            ("127.0.0.1", "255.0.0.0"),
            ("223.255.255.1", "255.255.255.0"),
        ]
        cases.extend(boundaries)
        while len(cases) < TRIALS:
            ip = _rand_rfc1918_ip(rng)
            if _is_rfc1918_ip_py(ip):
                # Heavily exercise /8 and wide masks alongside normal /12../30 masks
                prefix = rng.choice([1, 7, 8, 8, 9, 11, 12, 15, 16, rng.randint(8, 30)])
            else:
                prefix = rng.randint(8, 30)
            mask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)
            cases.append((ip, mask))

        with tempfile.TemporaryDirectory(prefix="prop_step_") as td:
            td_p = Path(td)
            inp = td_p / "cases.txt"
            inp.write_text("\n".join(f"{ip} {mask}" for ip, mask in cases) + "\n", encoding="utf-8")

            tag_outputs: dict[str, list[str]] = {}
            for tag, fn_code in [("70", fn70), ("71", fn71)]:
                runner = td_p / f"run_{tag}.sh"
                runner.write_text(
                    f"{fn_code}\n"
                    f'while IFS=" " read -r ip mask; do\n'
                    f'  nxt=$(next_lan_ipv4 "$ip" "$mask")\n'
                    f'  cmask=$(clamp_rfc1918_netmask "$nxt" "$mask")\n'
                    f'  net_old=$(calculate_network_address "$ip" "$mask")\n'
                    f'  net_new=$(calculate_network_address "$nxt" "$mask")\n'
                    f'  net_old_c=$(calculate_network_address "$ip" "$cmask")\n'
                    f'  net_new_c=$(calculate_network_address "$nxt" "$cmask")\n'
                    f'  is_valid_ipv4 "$nxt" && ok_ip=1 || ok_ip=0\n'
                    f'  is_valid_netmask "$cmask" && ok_mk=1 || ok_mk=0\n'
                    f'  printf "%s|%s|%s|%s|%s|%s|%s|%s\\n" "$nxt" "$cmask" "$net_old" "$net_new" "$net_old_c" "$net_new_c" "$ok_ip" "$ok_mk"\n'
                    f"done\n",
                    encoding="utf-8",
                )
                with inp.open("r", encoding="utf-8") as fh:
                    proc = subprocess.run(["sh", str(runner)], stdin=fh, capture_output=True, text=True, check=True)
                lines = proc.stdout.strip().splitlines()
                self.assertEqual(len(lines), len(cases), f"seed={SEED} tag={tag}")
                tag_outputs[tag] = lines

                for (ip, mask), line in zip(cases, lines):
                    nxt, cmask, net_old, net_new, net_old_c, net_new_c, ok_ip, ok_mk = line.split("|")
                    self.assertEqual(ok_ip, "1", f"seed={SEED} tag={tag} invalid next_lan_ipv4({ip}, {mask}) -> {nxt}")
                    self.assertEqual(ok_mk, "1", f"seed={SEED} tag={tag} invalid clamped mask({nxt}, {mask}) -> {cmask}")
                    self.assertTrue(_is_strict_ipv4_py(nxt), f"seed={SEED} non-canonical IP {nxt}")
                    self.assertEqual(cmask, _expected_clamped_mask_py(nxt, mask), f"seed={SEED} tag={tag} clamp({nxt}, {mask}) -> {cmask}")
                    # Host 4th octet preserved
                    self.assertEqual(nxt.split(".")[3], ip.split(".")[3], f"seed={SEED} {ip} -> {nxt}")
                    # Oracle network calculation
                    expected_old = str(ipaddress.IPv4Interface(f"{ip}/{mask}").network.network_address)
                    expected_new = str(ipaddress.IPv4Interface(f"{nxt}/{mask}").network.network_address)
                    expected_old_c = str(ipaddress.IPv4Interface(f"{ip}/{cmask}").network.network_address)
                    expected_new_c = str(ipaddress.IPv4Interface(f"{nxt}/{cmask}").network.network_address)
                    self.assertEqual(net_old, expected_old, f"seed={SEED} calc_net({ip},{mask})")
                    self.assertEqual(net_new, expected_new, f"seed={SEED} calc_net({nxt},{mask})")
                    self.assertEqual(net_old_c, expected_old_c, f"seed={SEED} calc_net({ip},{cmask})")
                    self.assertEqual(net_new_c, expected_new_c, f"seed={SEED} calc_net({nxt},{cmask})")
                    # Must step to a non-conflicting subnet under both original and clamped masks
                    self.assertNotEqual(
                        net_old, net_new,
                        f"seed={SEED} tag={tag}: next_lan_ipv4({ip}, {mask}) -> {nxt} stayed in same subnet {net_old}",
                    )
                    self.assertNotEqual(
                        net_old_c, net_new_c,
                        f"seed={SEED} tag={tag}: clamped ({nxt}, {cmask}) collided with ({ip}, {cmask}) on {net_old_c}",
                    )
                    # INV-CHW-04: RFC1918 input (or RFC1918 target) MUST stay strictly inside RFC1918
                    if _is_rfc1918_ip_py(ip) or _is_rfc1918_ip_py(nxt):
                        self.assertTrue(
                            _subnet_within_rfc1918_py(nxt, cmask),
                            f"seed={SEED} tag={tag}: ({ip}, {mask}) -> ({nxt}, {cmask}) escaped RFC1918!",
                        )
            self.assertEqual(tag_outputs["70"], tag_outputs["71"], "70 and 71 helper behavior diverged!")

    def test_prop_02_ipv4_netmask_cidr_and_json_escape(self) -> None:
        """Commits a2bf171fb3bd: is_valid_ipv4, is_valid_netmask, prefix_to_netmask, json_escape."""
        rng = random.Random(SEED + 2)
        fn70 = _extract_functions_from_hotplug(HOTPLUG_70)

        ip_cases: list[str] = [
            "0.0.0.0", "255.255.255.255", "192.168.08.1", "192.168.1.256",
            "192.168.1", "192.168.1.1.1", "192.168.-1.1", "abc.def.1.1", "",
        ]
        while len(ip_cases) < TRIALS:
            if rng.random() < 0.5:
                ip_cases.append(_rand_valid_ipv4(rng))
            else:
                kind = rng.randint(0, 4)
                if kind == 0:
                    ip_cases.append(f"{rng.randint(256, 999)}.1.1.1")
                elif kind == 1:
                    ip_cases.append(f"192.0{rng.randint(0, 9)}.1.1")
                elif kind == 2:
                    ip_cases.append(".".join(str(rng.randint(0, 255)) for _ in range(rng.choice([2, 3, 5]))))
                elif kind == 3:
                    ip_cases.append("1.2.3." + rng.choice(["a", "", " 1", "-5"]))
                else:
                    ip_cases.append("01.02.03.04")

        mask_cases: list[str] = [
            "0.0.0.0", "255.255.255.254", "255.255.255.255", "255.0.255.0", "255.255.129.0"
        ]
        while len(mask_cases) < TRIALS:
            if rng.random() < 0.6:
                p = rng.randint(1, 30)
                mask_cases.append(str(ipaddress.IPv4Network(f"0.0.0.0/{p}").netmask))
            else:
                mask_cases.append(_rand_valid_ipv4(rng))

        prefix_cases: list[str] = [str(i) for i in range(-2, 35)] + ["01", "08", "", "abc", "24/1"]
        while len(prefix_cases) < TRIALS:
            prefix_cases.append(str(rng.randint(-10, 40)))

        # json_escape cases (avoid NUL bytes since shell strings are NUL-terminated)
        alphabet = string.ascii_letters + string.digits + r'\"' + "\n\r\t\b\f'$;`|&<> " + "".join(chr(c) for c in range(1, 32))
        json_cases: list[str] = ['a"b\\c', "line1\nline2\t\r", "".join(chr(c) for c in range(1, 32))]
        while len(json_cases) < TRIALS:
            n = rng.randint(0, 40)
            json_cases.append("".join(rng.choice(alphabet) for _ in range(n)))

        with tempfile.TemporaryDirectory(prefix="prop_val_") as td:
            td_p = Path(td)
            # 1. IPv4 + netmask + prefix check via single sh process
            check_sh = td_p / "check.sh"
            check_sh.write_text(
                f"{fn70}\n"
                'mode="$1"\n'
                'while IFS= read -r item; do\n'
                '  case "$mode" in\n'
                '    ip) is_valid_ipv4 "$item" && echo 1 || echo 0 ;;\n'
                '    mask) is_valid_netmask "$item" && echo 1 || echo 0 ;;\n'
                '    prefix) out=$(prefix_to_netmask "$item") && echo "1:$out" || echo "0:" ;;\n'
                '    m2p) out=$(netmask_to_prefix "$item") && echo "1:$out" || echo "0:" ;;\n'
                '  esac\n'
                'done\n',
                encoding="utf-8",
            )
            p_ip = subprocess.run(["sh", str(check_sh), "ip"], input="\n".join(ip_cases) + "\n", capture_output=True, text=True, check=True)
            for s, got in zip(ip_cases, p_ip.stdout.splitlines()):
                self.assertEqual(got == "1", _is_strict_ipv4_py(s), f"seed={SEED} is_valid_ipv4({s!r}) -> {got}")

            p_mk = subprocess.run(["sh", str(check_sh), "mask"], input="\n".join(mask_cases) + "\n", capture_output=True, text=True, check=True)
            for s, got in zip(mask_cases, p_mk.stdout.splitlines()):
                self.assertEqual(got == "1", _strict_netmask_py(s), f"seed={SEED} is_valid_netmask({s!r}) -> {got}")

            p_m2p = subprocess.run(["sh", str(check_sh), "m2p"], input="\n".join(mask_cases) + "\n", capture_output=True, text=True, check=True)
            for s, got in zip(mask_cases, p_m2p.stdout.splitlines()):
                if _strict_netmask_py(s):
                    exp_p = ipaddress.IPv4Network(f"0.0.0.0/{s}").prefixlen
                    self.assertEqual(got, f"1:{exp_p}", f"seed={SEED} netmask_to_prefix({s!r}) -> {got}")
                else:
                    self.assertEqual(got, "0:", f"seed={SEED} netmask_to_prefix({s!r}) -> {got}")

            p_pf = subprocess.run(["sh", str(check_sh), "prefix"], input="\n".join(prefix_cases) + "\n", capture_output=True, text=True, check=True)
            for s, got in zip(prefix_cases, p_pf.stdout.splitlines()):
                ok = s.isdigit() and not (len(s) > 1 and s.startswith("0")) and 1 <= int(s) <= 30
                if ok:
                    expected = str(ipaddress.IPv4Network(f"0.0.0.0/{int(s)}").netmask)
                    self.assertEqual(got, f"1:{expected}", f"seed={SEED} prefix({s!r}) -> {got}")
                else:
                    self.assertEqual(got, "0:", f"seed={SEED} prefix({s!r}) -> {got}")

            # 2. json_escape via hex-encoded lines with sentinel 'X' so trailing newlines are preserved
            j_sh = td_p / "jesc.sh"
            j_sh.write_text(
                f"{fn70}\n"
                'rawX=$(printf "%bX" "$1")\n'
                'raw="${rawX%X}"\n'
                'esc=$(json_escape "$raw")\n'
                'printf "%s" "$esc"\n',
                encoding="utf-8",
            )
            for raw in json_cases:
                oct0 = "".join(f"\\0{ord(c):03o}" if c != "\\" else "\\\\" for c in raw)
                proc = subprocess.run(["sh", str(j_sh), oct0], capture_output=True, text=True, check=True)
                decoded = json.loads('"' + proc.stdout + '"')
                self.assertEqual(decoded, raw, f"seed={SEED} json_escape round-trip failed for {raw!r} -> {proc.stdout!r}")

    def test_prop_03_hotplug70_end_to_end_conflict_decision(self) -> None:
        """Commits a2bf171fb3bd & 1bf47455922d: end-to-end 70-hotplugd-iface-wan-lan-conflict."""
        rng = random.Random(SEED + 3)
        with tempfile.TemporaryDirectory(prefix="prop_hp70_") as td:
            td_p = Path(td)
            bin_dir = td_p / "bin"
            bin_dir.mkdir()
            (td_p / "lib/functions").mkdir(parents=True)
            (td_p / "usr/bin").mkdir(parents=True)

            (bin_dir / "uci").write_text(
                "#!/bin/sh\n"
                'STATE="$UCI_STATE_FILE"\n'
                '[ "${1:-}" = "-q" ] && shift\n'
                'cmd="$1"; shift || true\n'
                'case "$cmd" in\n'
                '  get) grep -F "${1}=" "$STATE" 2>/dev/null | tail -n1 | cut -d= -f2- || exit 1 ;;\n'
                '  set) echo "$1" >> "$STATE" ;;\n'
                '  commit) echo "COMMIT:$1" >> "$STATE" ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            (bin_dir / "logger").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (bin_dir / "reboot").write_text('#!/bin/sh\necho "REBOOT" >> "$UCI_STATE_FILE"\n', encoding="utf-8")
            for b in ("uci", "logger", "reboot"):
                (bin_dir / b).chmod(0o755)

            (td_p / "lib/functions/network.sh").write_text(
                'network_flush_cache() { :; }\nnetwork_get_ipaddr() { eval "$1=\\${MOCK_WAN_IP}"; }\n',
                encoding="utf-8",
            )
            patched = (
                HOTPLUG_70.read_text(encoding="utf-8")
                .replace("/usr/bin/wdctlx", str(td_p / "usr/bin/wdctlx"))
                .replace("/lib/functions/network.sh", str(td_p / "lib/functions/network.sh"))
            )
            script = td_p / "run70.sh"
            script.write_text(patched, encoding="utf-8")

            # Deterministic wide-mask & RFC1918 block-transition edge cases first
            e2e_cases: list[tuple[str, str, str, str, int, str, str, bool, bool]] = [
                ("wan", "ifup", "dhcp", "static", 8, "10.0.0.1", "10.5.6.7", False, True),
                ("wan", "ifup", "dhcp", "static", 8, "10.0.0.1", "10.5.6.7", True, False),
                ("wan", "ifup", "dhcp", "static", 8, "10.0.0.1", "10.5.6.7", True, True),
                ("wan", "ifup", "dhcp", "static", 7, "10.2.3.1", "10.9.9.9", False, True),
                ("wan", "ifup", "dhcp", "static", 7, "10.2.3.1", "10.9.9.9", True, True),
                ("wan", "ifup", "dhcp", "static", 16, "192.168.0.1", "192.168.5.5", False, True),
                ("wan", "ifup", "dhcp", "static", 16, "192.168.0.1", "192.168.5.5", True, False),
                ("wan", "ifup", "dhcp", "static", 11, "192.168.1.1", "192.160.1.5", False, True),
                ("wan", "ifup", "dhcp", "static", 7, "192.168.1.1", "192.160.1.5", True, True),
                ("wan", "ifup", "dhcp", "static", 12, "172.16.0.1", "172.31.1.5", False, True),
                ("wan", "ifup", "dhcp", "static", 7, "172.16.1.1", "172.16.1.5", True, False),
                ("wan", "ifup", "dhcp", "static", 8, "126.20.1.1", "126.1.1.5", False, True),
                ("wan", "ifup", "dhcp", "static", 8, "126.20.1.1", "126.1.1.5", True, True),
            ]
            while len(e2e_cases) < TRIALS:
                iface = rng.choice(["wan", "wan", "wan", "lan", "wwan"])
                action = rng.choice(["ifup", "ifup", "ifup", "ifdown"])
                wan_proto = rng.choice(["dhcp", "dhcp", "static"])
                lan_proto = rng.choice(["static", "static", "dhcp"])
                lan_ip = _rand_rfc1918_ip(rng)
                if _is_rfc1918_ip_py(lan_ip):
                    prefix = rng.choice([7, 8, 8, 9, 11, 12, 15, 16, rng.randint(16, 28)])
                else:
                    prefix = rng.randint(8, 28)
                mask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)
                use_cidr = rng.choice([True, False])
                has_netmask = (not use_cidr) or (rng.random() < 0.5)
                if rng.random() < 0.5:
                    # Force conflict in same subnet (avoid iterating /8 hosts!)
                    net = ipaddress.IPv4Interface(f"{lan_ip}/{mask}").network
                    wan_ip = str(net.network_address + rng.randint(1, min(254, net.num_addresses - 2)))
                else:
                    wan_ip = _rand_rfc1918_ip(rng)
                e2e_cases.append((iface, action, wan_proto, lan_proto, prefix, lan_ip, wan_ip, use_cidr, has_netmask))

            for i, (iface, action, wan_proto, lan_proto, prefix, lan_ip, wan_ip, use_cidr, has_netmask) in enumerate(e2e_cases):
                mask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)
                state_file = td_p / f"state_{i}.txt"
                state_lines = [
                    f"network.wan.proto={wan_proto}",
                    f"network.lan.proto={lan_proto}",
                    f"network.lan.ipaddr={f'{lan_ip}/{prefix}' if use_cidr else lan_ip}",
                ]
                if has_netmask:
                    state_lines.append(f"network.lan.netmask={mask}")
                state_file.write_text("\n".join(state_lines) + "\n", encoding="utf-8")

                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                env["UCI_STATE_FILE"] = str(state_file)
                env["INTERFACE"] = iface
                env["ACTION"] = action
                env["DEVICE"] = "eth1"
                env["MOCK_WAN_IP"] = wan_ip

                proc = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, f"seed={SEED} trial={i} stderr={proc.stderr}")
                out_state = state_file.read_text(encoding="utf-8")

                same_net = (
                    ipaddress.IPv4Interface(f"{wan_ip}/{mask}").network
                    == ipaddress.IPv4Interface(f"{lan_ip}/{mask}").network
                )
                should_trigger = (iface == "wan" and action == "ifup" and wan_proto == "dhcp" and lan_proto == "static" and same_net)
                if should_trigger:
                    self.assertIn("REBOOT", out_state, f"seed={SEED} trial={i}: expected reboot on conflict {wan_ip} vs {lan_ip}/{mask}")
                    self.assertIn("COMMIT:network", out_state, f"seed={SEED} trial={i}")
                    # Verify updated IP & netmask/CIDR consistency and RFC1918 closure
                    new_ip_raw = [l.split("=", 1)[1] for l in out_state.splitlines() if l.startswith("network.lan.ipaddr=")][-1]
                    netmask_entries = [l.split("=", 1)[1] for l in out_state.splitlines() if l.startswith("network.lan.netmask=")]
                    if use_cidr:
                        self.assertIn("/", new_ip_raw, f"seed={SEED} trial={i}: lost CIDR suffix: {new_ip_raw}")
                        new_ip, new_pfx_str = new_ip_raw.split("/", 1)
                    else:
                        new_ip = new_ip_raw
                        new_pfx_str = None
                    exp_mask = _expected_clamped_mask_py(new_ip, mask)
                    exp_pfx = ipaddress.IPv4Network(f"0.0.0.0/{exp_mask}").prefixlen
                    if use_cidr:
                        self.assertEqual(new_pfx_str, str(exp_pfx), f"seed={SEED} trial={i}: CIDR prefix mismatch {new_ip_raw} vs /{exp_pfx}")
                    if has_netmask:
                        self.assertEqual(netmask_entries[-1], exp_mask, f"seed={SEED} trial={i}: UCI netmask mismatch {netmask_entries[-1]} vs {exp_mask}")
                    else:
                        self.assertEqual(netmask_entries, [], f"seed={SEED} trial={i}: unexpected netmask write for CIDR-only config")
                    if _is_rfc1918_ip_py(lan_ip) or _is_rfc1918_ip_py(new_ip):
                        self.assertTrue(
                            _subnet_within_rfc1918_py(new_ip, exp_mask),
                            f"seed={SEED} trial={i}: 70-hotplugd escaped RFC1918: {lan_ip}/{mask} -> {new_ip}/{exp_mask}",
                        )
                    self.assertNotEqual(
                        ipaddress.IPv4Interface(f"{new_ip}/{exp_mask}").network,
                        ipaddress.IPv4Interface(f"{wan_ip}/{exp_mask}").network,
                        f"seed={SEED} trial={i}: stepped IP {new_ip}/{exp_mask} still conflicts with {wan_ip}",
                    )
                else:
                    self.assertNotIn("REBOOT", out_state, f"seed={SEED} trial={i}: unexpected reboot")
                    self.assertNotIn("COMMIT:network", out_state, f"seed={SEED} trial={i}: unexpected commit")

    def test_prop_03b_hotplug71_end_to_end_wwan_conflict_and_clamp(self) -> None:
        """Commits a2bf171fb3bd & 1bf47455922d + INV-CHW-04: end-to-end 71-hotplugd-iface-wwan-lan-conflict."""
        rng = random.Random(SEED + 31)
        with tempfile.TemporaryDirectory(prefix="prop_hp71_") as td:
            td_p = Path(td)
            bin_dir = td_p / "bin"
            bin_dir.mkdir()
            (td_p / "lib/functions").mkdir(parents=True)
            (td_p / "usr/bin").mkdir(parents=True)

            (bin_dir / "uci").write_text(
                "#!/bin/sh\n"
                'STATE="$UCI_STATE_FILE"\n'
                '[ "${1:-}" = "-q" ] && shift\n'
                'cmd="$1"; shift || true\n'
                'case "$cmd" in\n'
                '  get) grep -F "${1}=" "$STATE" 2>/dev/null | tail -n1 | cut -d= -f2- || exit 1 ;;\n'
                '  set) echo "$1" >> "$STATE" ;;\n'
                '  commit) echo "COMMIT:$1" >> "$STATE" ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            (bin_dir / "logger").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (bin_dir / "ip").write_text('#!/bin/sh\necho "IP_CMD:$*" >> "$UCI_STATE_FILE"\n', encoding="utf-8")
            (bin_dir / "service").write_text('#!/bin/sh\necho "SERVICE:$*" >> "$UCI_STATE_FILE"\n', encoding="utf-8")
            for b in ("uci", "logger", "ip", "service"):
                (bin_dir / b).chmod(0o755)

            (td_p / "lib/functions/network.sh").write_text(
                'network_flush_cache() { :; }\n'
                'network_get_device() { eval "$1=br-lan"; }\n'
                'network_get_ipaddr() { eval "$1=\\${MOCK_WWAN_IP}"; }\n',
                encoding="utf-8",
            )
            patched = (
                HOTPLUG_71.read_text(encoding="utf-8")
                .replace("/usr/bin/wdctlx", str(td_p / "usr/bin/wdctlx"))
                .replace("/lib/functions/network.sh", str(td_p / "lib/functions/network.sh"))
            )
            script = td_p / "run71.sh"
            script.write_text(patched, encoding="utf-8")

            e2e_cases: list[tuple[str, str, str, str, int, str, str, bool, bool]] = [
                ("wwan", "ifup", "dhcp", "static", 8, "10.0.0.1", "10.5.6.7", False, True),
                ("wwan", "ifup", "dhcp", "static", 8, "10.0.0.1", "10.5.6.7", True, False),
                ("wwan", "ifup", "dhcp", "static", 8, "10.0.0.1", "10.5.6.7", True, True),
                ("wwan", "ifup", "dhcp", "static", 7, "10.2.3.1", "10.9.9.9", False, True),
                ("wwan", "ifup", "dhcp", "static", 7, "10.2.3.1", "10.9.9.9", True, True),
                ("wwan", "ifup", "dhcp", "static", 16, "192.168.0.1", "192.168.5.5", False, True),
                ("wwan", "ifup", "dhcp", "static", 16, "192.168.0.1", "192.168.5.5", True, False),
                ("wwan", "ifup", "dhcp", "static", 11, "192.168.1.1", "192.160.1.5", False, True),
                ("wwan", "ifup", "dhcp", "static", 7, "192.168.1.1", "192.160.1.5", True, True),
                ("wwan", "ifup", "dhcp", "static", 12, "172.16.0.1", "172.31.1.5", False, True),
                ("wwan", "ifup", "dhcp", "static", 7, "172.16.1.1", "172.16.1.5", True, False),
                ("wwan", "ifup", "dhcp", "static", 8, "126.20.1.1", "126.1.1.5", False, True),
                ("wwan", "ifup", "dhcp", "static", 8, "126.20.1.1", "126.1.1.5", True, True),
            ]
            while len(e2e_cases) < TRIALS:
                iface = rng.choice(["wwan", "wwan", "wwan", "wan", "lan"])
                action = rng.choice(["ifup", "ifup", "ifup", "ifdown"])
                wwan_proto = rng.choice(["dhcp", "dhcp", "static"])
                lan_proto = rng.choice(["static", "static", "dhcp"])
                lan_ip = _rand_rfc1918_ip(rng)
                if _is_rfc1918_ip_py(lan_ip):
                    prefix = rng.choice([7, 8, 8, 9, 11, 12, 15, 16, rng.randint(16, 28)])
                else:
                    prefix = rng.randint(8, 28)
                mask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)
                use_cidr = rng.choice([True, False])
                has_netmask = (not use_cidr) or (rng.random() < 0.5)
                if rng.random() < 0.5:
                    net = ipaddress.IPv4Interface(f"{lan_ip}/{mask}").network
                    wwan_ip = str(net.network_address + rng.randint(1, min(254, net.num_addresses - 2)))
                else:
                    wwan_ip = _rand_rfc1918_ip(rng)
                e2e_cases.append((iface, action, wwan_proto, lan_proto, prefix, lan_ip, wwan_ip, use_cidr, has_netmask))

            for i, (iface, action, wwan_proto, lan_proto, prefix, lan_ip, wwan_ip, use_cidr, has_netmask) in enumerate(e2e_cases):
                mask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)
                state_file = td_p / f"state71_{i}.txt"
                state_lines = [
                    f"network.wwan.proto={wwan_proto}",
                    f"network.lan.proto={lan_proto}",
                    f"network.lan.ipaddr={f'{lan_ip}/{prefix}' if use_cidr else lan_ip}",
                ]
                if has_netmask:
                    state_lines.append(f"network.lan.netmask={mask}")
                state_file.write_text("\n".join(state_lines) + "\n", encoding="utf-8")

                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                env["UCI_STATE_FILE"] = str(state_file)
                env["INTERFACE"] = iface
                env["ACTION"] = action
                env["DEVICE"] = "wlan0-sta"
                env["MOCK_WWAN_IP"] = wwan_ip

                proc = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, f"seed={SEED} trial={i} stderr={proc.stderr}")
                out_state = state_file.read_text(encoding="utf-8")

                same_net = (
                    ipaddress.IPv4Interface(f"{wwan_ip}/{mask}").network
                    == ipaddress.IPv4Interface(f"{lan_ip}/{mask}").network
                )
                should_trigger = (iface == "wwan" and action == "ifup" and wwan_proto == "dhcp" and lan_proto == "static" and same_net)
                if should_trigger:
                    self.assertIn("IP_CMD:link set dev wlan0-sta down", out_state, f"seed={SEED} trial={i}")
                    self.assertIn("COMMIT:network", out_state, f"seed={SEED} trial={i}")
                    self.assertIn("SERVICE:network restart", out_state, f"seed={SEED} trial={i}")
                    new_ip_raw = [l.split("=", 1)[1] for l in out_state.splitlines() if l.startswith("network.lan.ipaddr=")][-1]
                    netmask_entries = [l.split("=", 1)[1] for l in out_state.splitlines() if l.startswith("network.lan.netmask=")]
                    if use_cidr:
                        self.assertIn("/", new_ip_raw, f"seed={SEED} trial={i}: lost CIDR suffix: {new_ip_raw}")
                        new_ip, new_pfx_str = new_ip_raw.split("/", 1)
                    else:
                        new_ip = new_ip_raw
                        new_pfx_str = None
                    exp_mask = _expected_clamped_mask_py(new_ip, mask)
                    exp_pfx = ipaddress.IPv4Network(f"0.0.0.0/{exp_mask}").prefixlen
                    if use_cidr:
                        self.assertEqual(new_pfx_str, str(exp_pfx), f"seed={SEED} trial={i}: 71 CIDR mismatch {new_ip_raw} vs /{exp_pfx}")
                    if has_netmask:
                        self.assertEqual(netmask_entries[-1], exp_mask, f"seed={SEED} trial={i}: 71 UCI netmask mismatch {netmask_entries[-1]} vs {exp_mask}")
                    else:
                        self.assertEqual(netmask_entries, [], f"seed={SEED} trial={i}: 71 unexpected netmask write for CIDR-only config")
                    if _is_rfc1918_ip_py(lan_ip) or _is_rfc1918_ip_py(new_ip):
                        self.assertTrue(
                            _subnet_within_rfc1918_py(new_ip, exp_mask),
                            f"seed={SEED} trial={i}: 71-hotplugd escaped RFC1918: {lan_ip}/{mask} -> {new_ip}/{exp_mask}",
                        )
                    self.assertNotEqual(
                        ipaddress.IPv4Interface(f"{new_ip}/{exp_mask}").network,
                        ipaddress.IPv4Interface(f"{wwan_ip}/{exp_mask}").network,
                        f"seed={SEED} trial={i}: 71 stepped IP {new_ip}/{exp_mask} still conflicts with {wwan_ip}",
                    )
                else:
                    self.assertNotIn("SERVICE:network restart", out_state, f"seed={SEED} trial={i}: unexpected network restart")
                    self.assertNotIn("COMMIT:network", out_state, f"seed={SEED} trial={i}: unexpected commit")

    def test_prop_04_syn_exempt_precedence_truth_table(self) -> None:
        """Commits 19e2dccb514b & 1bf47455922d: full synflood_protect vs syn_flood truth table."""
        rng = random.Random(SEED + 4)
        nft_txt = NFT_EXEMPT.read_text(encoding="utf-8")
        self.assertRegex(nft_txt, r"\breturn\b")
        self.assertNotRegex(nft_txt, r"\baccept\b")

        vals = [None, "", "0", "1", "2", "true", "false", "yes", "no"]
        with tempfile.TemporaryDirectory(prefix="prop_syn_") as td:
            td_p = Path(td)
            bin_dir = td_p / "bin"
            bin_dir.mkdir()
            (bin_dir / "uci").write_text(
                "#!/bin/sh\n"
                'STATE="$UCI_STATE_FILE"\n'
                '[ "${1:-}" = "-q" ] && shift\n'
                'cmd="$1"; shift || true\n'
                'case "$cmd" in\n'
                '  get)\n'
                '    if grep -Fq "${1}=" "$STATE" 2>/dev/null; then\n'
                '      grep -F "${1}=" "$STATE" 2>/dev/null | tail -n1 | cut -d= -f2-\n'
                '      exit 0\n'
                '    fi\n'
                '    exit 1 ;;\n'
                '  add) echo "${1}.@include[-1]=${2}" >> "$STATE" ;;\n'
                '  rename) echo "RENAME:${1}" >> "$STATE" ;;\n'
                '  set) echo "$1" >> "$STATE" ;;\n'
                '  commit) echo "COMMIT:$1" >> "$STATE" ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            (bin_dir / "uci").chmod(0o755)

            for i in range(TRIALS):
                sp = rng.choice(vals)
                sf = rng.choice(vals)
                exists = rng.choice([False, True])
                st = td_p / f"fw_{i}.state"
                lines = []
                if sp is not None:
                    lines.append(f"firewall.@defaults[0].synflood_protect={sp}")
                if sf is not None:
                    lines.append(f"firewall.@defaults[0].syn_flood={sf}")
                if exists:
                    lines.append("firewall.lan_syn_exempt=include")
                st.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                env["UCI_STATE_FILE"] = str(st)
                proc = subprocess.run(["sh", str(UCI_30)], env=env, capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, f"seed={SEED} trial={i}: {proc.stderr}")
                out = st.read_text(encoding="utf-8")

                effective = sp if (sp is not None and sp != "") else (sf or "")
                should_create = (effective == "1") and (not exists)
                if should_create:
                    self.assertIn("firewall.lan_syn_exempt.chain=syn_flood", out, f"seed={SEED} sp={sp!r} sf={sf!r}")
                    self.assertIn("firewall.lan_syn_exempt.type=nftables", out)
                    self.assertIn("firewall.lan_syn_exempt.position=chain-pre", out)
                    self.assertIn("firewall.lan_syn_exempt.path=/usr/share/firewall4/lan-syn-exempt.nft", out)
                    self.assertIn("firewall.lan_syn_exempt.enabled=1", out)
                    self.assertIn("COMMIT:firewall", out)
                else:
                    self.assertNotIn("firewall.lan_syn_exempt.chain=", out, f"seed={SEED} sp={sp!r} sf={sf!r} exists={exists}")
                    self.assertNotIn("COMMIT:firewall", out)

    def test_prop_05_atomic_sha256sums_and_update_pkg_hash(self) -> None:
        """Commit 18a65381ae47: rules.mk atomic sha256sums & update-pkg-hash.sh rollback."""
        rng = random.Random(SEED + 5)
        r_txt = RULES_MK.read_text(encoding="utf-8")
        m = re.search(r"define sha256sums\n(.*?)endef", r_txt, re.S)
        self.assertIsNotNone(m, "rules.mk missing define sha256sums")
        raw_define = m.group(1)
        self.assertNotIn("|| true", raw_define)
        self.assertIn("sha256sums.tmp", raw_define)

        with tempfile.TemporaryDirectory(prefix="prop_sha_") as td:
            td_p = Path(td)
            bin_dir = td_p / "bin"
            bin_dir.mkdir()
            mkhash_ok = bin_dir / "mkhash"
            mkhash_ok.write_text(
                "#!/usr/bin/env python3\n"
                "import hashlib, sys\n"
                "args = sys.argv[1:]\n"
                "if args[:2] == ['-n', 'sha256']: args = args[2:]\n"
                "for p in args:\n"
                "    with open(p, 'rb') as f: d = hashlib.sha256(f.read()).hexdigest()\n"
                "    print(f'{d} {p}')\n",
                encoding="utf-8",
            )
            mkhash_fail = bin_dir / "mkhash_fail"
            mkhash_fail.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
            mkhash_ok.chmod(0o755)
            mkhash_fail.chmod(0o755)

            # 1. Test sha256sums macro across >=200 randomized directory trees
            for i in range(TRIALS):
                pkg_dir = td_p / f"dir_{i}"
                pkg_dir.mkdir()
                recursive = rng.choice([True, False])
                fail_mode = (i % 7 == 0)
                sentinel = "PREEXISTING_SENTINEL_HASH\n"
                if rng.random() < 0.5:
                    (pkg_dir / "sha256sums").write_text(sentinel, encoding="utf-8")
                # Pre-existing stale temp artifacts must be ignored/cleaned
                if rng.random() < 0.3:
                    (pkg_dir / "sha256sums.tmp").write_text("stale", encoding="utf-8")

                expected_files: dict[str, str] = {}
                n_files = rng.randint(0, 8)
                for j in range(n_files):
                    sub = rng.choice(["", "sub/", "a b/"]) if recursive or rng.random() < 0.3 else ""
                    fname = rng.choice([f"pkg_{j}.apk", f"my pkg {j}.ipk", f"a-b_{j}.bin"])
                    rel = f"{sub}{fname}"
                    fp = pkg_dir / rel
                    fp.parent.mkdir(parents=True, exist_ok=True)
                    payload = bytes(rng.getrandbits(8) for _ in range(rng.randint(0, 128)))
                    fp.write_bytes(payload)
                    if recursive or "/" not in rel:
                        expected_files[rel] = hashlib.sha256(payload).hexdigest()

                # Render Makefile-like template
                sh_body = (
                    raw_define.replace("$$", "$")
                    .replace("$(1)", str(pkg_dir))
                    .replace("$(if $(2),,-maxdepth 1)", "" if recursive else "-maxdepth 1")
                    .replace("$(FIND)", "find")
                    .replace("$(XARGS)", "xargs")
                    .replace("$(MKHASH)", str(mkhash_fail if fail_mode else mkhash_ok))
                )
                proc = subprocess.run(["sh", "-c", sh_body], capture_output=True, text=True, check=False)
                for tmp_name in ("sha256sums.list", "sha256sums.raw", "sha256sums.tmp"):
                    self.assertFalse((pkg_dir / tmp_name).exists(), f"seed={SEED} leftover {tmp_name}")

                if fail_mode:
                    self.assertNotEqual(proc.returncode, 0, f"seed={SEED} trial={i}: failing mkhash must fail sha256sums")
                    if (pkg_dir / "sha256sums").exists():
                        self.assertEqual((pkg_dir / "sha256sums").read_text(encoding="utf-8"), sentinel)
                else:
                    self.assertEqual(proc.returncode, 0, f"seed={SEED} trial={i}: {proc.stderr}")
                    out_lines = (pkg_dir / "sha256sums").read_text(encoding="utf-8").splitlines()
                    parsed = {}
                    for line in out_lines:
                        m_line = re.fullmatch(r"([0-9a-f]{64}) \*(.+)", line)
                        self.assertIsNotNone(m_line, f"seed={SEED} malformed sha256sums line: {line!r}")
                        parsed[m_line.group(2)] = m_line.group(1)
                    self.assertEqual(parsed, expected_files, f"seed={SEED} trial={i}")
                    # Deterministic LC_ALL=C sort on filename
                    names = [l.split(" *", 1)[1] for l in out_lines]
                    self.assertEqual(names, sorted(names, key=lambda s: s.encode("utf-8")))

            # 2. Test update-pkg-hash.sh backup/restore across >=200 trials
            fake_top = td_p / "top"
            (fake_top / "scripts").mkdir(parents=True)
            (fake_top / "package/feeds/packages").mkdir(parents=True)
            upd_copy = fake_top / "scripts/update-pkg-hash.sh"
            upd_copy.write_text(UPDATE_HASH_SH.read_text(encoding="utf-8"), encoding="utf-8")
            upd_copy.chmod(0o755)

            mock_make = bin_dir / "make"
            mock_make.write_text(
                "#!/usr/bin/env python3\n"
                "import os, pathlib, re, sys\n"
                "mode = os.environ['MOCK_MAKE_MODE']\n"
                "mk = pathlib.Path(os.environ['MOCK_TARGET_MK'])\n"
                "if mode == 'fail_cmd': sys.exit(1)\n"
                "txt = mk.read_text(encoding='utf-8')\n"
                "if mode == 'good':\n"
                "    new_h = os.environ['MOCK_NEW_HASH']\n"
                "    txt = re.sub(r'(PKG_(?:MIRROR_)?HASH\\s*:?=\\s*)skip', r'\\g<1>' + new_h, txt)\n"
                "    mk.write_text(txt, encoding='utf-8')\n"
                "elif mode == 'bad_hash':\n"
                "    txt = re.sub(r'(PKG_(?:MIRROR_)?HASH\\s*:?=\\s*)skip', r'\\g<1>not_a_sha', txt)\n"
                "    mk.write_text(txt, encoding='utf-8')\n"
                "sys.exit(0)\n",
                encoding="utf-8",
            )
            mock_make.chmod(0o755)

            for i in range(TRIALS):
                pkg_dir = fake_top / "package/feeds/packages" / f"p{i}"
                pkg_dir.mkdir(parents=True)
                mk = pkg_dir / "Makefile"
                hvar = rng.choice(["PKG_HASH", "PKG_MIRROR_HASH"])
                op = rng.choice([":=", "=", "?="])
                orig_hash = "".join(rng.choice("0123456789abcdef") for _ in range(64))
                new_hash = "".join(rng.choice("0123456789abcdef") for _ in range(64))
                orig_txt = (
                    f"include $(TOPDIR)/rules.mk\n"
                    f"PKG_NAME:=p{i}\n"
                    f"PKG_VERSION:=1.0\n"
                    f"{hvar}{op}{orig_hash}\n"
                )
                mk.write_text(orig_txt, encoding="utf-8")
                mode = rng.choice(["good", "fail_cmd", "left_skip", "bad_hash"])

                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                env["MOCK_MAKE_MODE"] = mode
                env["MOCK_TARGET_MK"] = str(mk)
                env["MOCK_NEW_HASH"] = new_hash

                proc = subprocess.run(["sh", str(upd_copy), str(mk)], env=env, capture_output=True, text=True, check=False)
                # No leftover backup/tmp files
                leftovers = [p.name for p in pkg_dir.iterdir() if ".hashbak." in p.name or ".hashtmp." in p.name]
                self.assertEqual(leftovers, [], f"seed={SEED} trial={i}: leftover files {leftovers}")
                if mode == "good":
                    self.assertEqual(proc.returncode, 0, f"seed={SEED} trial={i}: {proc.stdout}\n{proc.stderr}")
                    self.assertIn(new_hash, mk.read_text(encoding="utf-8"))
                else:
                    self.assertNotEqual(proc.returncode, 0, f"seed={SEED} trial={i}: mode={mode} should fail")
                    self.assertEqual(mk.read_text(encoding="utf-8"), orig_txt, f"seed={SEED} trial={i}: backup not restored")

    def test_prop_06_in500_board_and_99_defaults_and_60_wwan_and_10_motd(self) -> None:
        """Commits d82b53304eab, cfbf057513af, 2dde547c869e, a2bf171fb3bd, 1bf47455922d."""
        rng = random.Random(SEED + 6)
        with tempfile.TemporaryDirectory(prefix="prop_misc_") as td:
            td_p = Path(td)
            bin_dir = td_p / "bin"
            bin_dir.mkdir()

            (bin_dir / "uci").write_text(
                "#!/bin/sh\n"
                'STATE="$UCI_STATE_FILE"\n'
                '[ "${1:-}" = "-q" ] && shift\n'
                'cmd="$1"; shift || true\n'
                'case "$cmd" in\n'
                '  get) grep -F "${1}=" "$STATE" 2>/dev/null | tail -n1 | cut -d= -f2- || exit 1 ;;\n'
                '  set|add_list) echo "$1" >> "$STATE" ;;\n'
                '  add) echo "${1}.@section[-1]=${2}" >> "$STATE" ;;\n'
                '  delete) echo "DEL:$1" >> "$STATE" ;;\n'
                '  commit) echo "COMMIT:$1" >> "$STATE" ;;\n'
                '  batch)\n'
                '    while IFS= read -r l; do\n'
                '      t=$(printf "%s" "$l" | sed "s/^[[:space:]]*//;s/[[:space:]]*$//")\n'
                '      [ -n "$t" ] && echo "BATCH:$t" >> "$STATE"\n'
                '    done ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            (bin_dir / "uci").chmod(0o755)

            # A. 80-in500-in500r-5g-settings across >=200 randomized boards/zones
            (td_p / "root80/etc/config").mkdir(parents=True)
            (td_p / "root80/lib").mkdir(parents=True)
            (td_p / "root80/etc/config/network").touch()
            (td_p / "root80/etc/config/firewall").touch()
            (td_p / "root80/lib/functions.sh").write_text(
                'config_load() { :; }\n'
                'config_foreach() {\n'
                '  fn="$1"\n'
                '  for item in $MOCK_ZONES; do "$fn" "${item%%:*}"; done\n'
                '}\n'
                'config_get() {\n'
                '  var="$1"; sec="$2"\n'
                '  for item in $MOCK_ZONES; do\n'
                '    if [ "${item%%:*}" = "$sec" ]; then eval "$var=${item#*:}"; return 0; fi\n'
                '  done\n'
                '  eval "$var="\n'
                '}\n',
                encoding="utf-8",
            )
            (bin_dir / "board_name").write_text('#!/bin/sh\necho "$MOCK_BOARD"\n', encoding="utf-8")
            (bin_dir / "board_name").chmod(0o755)
            s80 = td_p / "run80.sh"
            s80.write_text(
                UCI_80.read_text(encoding="utf-8")
                .replace("/etc/config/", str(td_p / "root80/etc/config") + "/")
                .replace("/lib/functions.sh", str(td_p / "root80/lib/functions.sh")),
                encoding="utf-8",
            )
            for i in range(TRIALS):
                board = rng.choice(["dhlab,in500", "dhlab,in500r", "clawwifi,m3000-v1", "glinet,gl-mt2500"])
                n_zones = rng.randint(1, 5)
                zones = [f"z{z}:{rng.choice(['lan', 'guest', 'iot', 'dmz'])}" for z in range(n_zones)]
                wan_idx = rng.randint(0, n_zones - 1) if rng.random() < 0.8 else -1
                if wan_idx >= 0:
                    zones[wan_idx] = f"z{wan_idx}:wan"
                st = td_p / f"st80_{i}"
                st.write_text("", encoding="utf-8")
                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                env["UCI_STATE_FILE"] = str(st)
                env["MOCK_BOARD"] = board
                env["MOCK_ZONES"] = " ".join(zones)
                subprocess.run(["sh", str(s80)], env=env, check=True)
                txt = st.read_text(encoding="utf-8")
                if board in ("dhlab,in500", "dhlab,in500r"):
                    exp_dev = "eth2" if board == "dhlab,in500" else "usb0"
                    self.assertIn(f"BATCH:set network.5gwan.device='{exp_dev}'", txt)
                    for z in zones:
                        zsec, zname = z.split(":")
                        if zname == "wan":
                            self.assertIn(f"BATCH:del_list firewall.{zsec}.network='5gwan'", txt)
                            self.assertIn(f"BATCH:add_list firewall.{zsec}.network='5gwan'", txt)
                        else:
                            self.assertNotIn(f"firewall.{zsec}.", txt)
                else:
                    self.assertEqual(txt, "", f"seed={SEED} board={board} should no-op")

            # B. 99-default-settings radio band/hwmode probing & zero WAN ports
            (td_p / "root99/etc/config").mkdir(parents=True)
            (td_p / "root99/lib").mkdir(parents=True)
            (td_p / "root99/etc/config/luci").touch()
            (td_p / "root99/etc/config/wireless").touch()
            (td_p / "root99/lib/functions.sh").write_text(
                'config_load() { :; }\n'
                'config_foreach() {\n'
                '  fn="$1"; tp="$2"\n'
                '  if [ "$tp" = "wifi-iface" ]; then\n'
                '    for s in $MOCK_IFACES; do "$fn" "$s"; done\n'
                '  elif [ "$tp" = "wifi-device" ]; then\n'
                '    for s in $MOCK_RADIOS; do "$fn" "$s"; done\n'
                '  fi\n'
                '}\n',
                encoding="utf-8",
            )
            s99 = td_p / "run99.sh"
            s99.write_text(
                UCI_99.read_text(encoding="utf-8")
                .replace("/etc/", str(td_p / "root99/etc") + "/")
                .replace("/lib/functions.sh", str(td_p / "root99/lib/functions.sh")),
                encoding="utf-8",
            )
            for i in range(TRIALS):
                n_rad = rng.randint(1, 3)
                radios = [f"radio{r}" for r in range(n_rad)]
                ifaces = [f"default_radio{r}" for r in range(n_rad)] + ["custom_ap"]
                st = td_p / f"st99_{i}"
                lines = ["network.lan.proto=static"]
                expected_ssids = {}
                for r in range(n_rad):
                    band = rng.choice(["2g", "5g", "6g", "60g", ""])
                    hwmode = rng.choice(["11a", "11b", "11g", "11ad", ""])
                    if band:
                        lines.append(f"wireless.radio{r}.band={band}")
                    if hwmode:
                        lines.append(f"wireless.radio{r}.hwmode={hwmode}")
                    if band == "5g":
                        expected_ssids[r] = ("chawrt-5G", "none")
                    elif band == "6g":
                        expected_ssids[r] = ("chawrt-6G", "owe")
                    elif band == "60g":
                        expected_ssids[r] = ("chawrt-60G", "none")
                    elif band == "2g":
                        expected_ssids[r] = ("chawrt-2.4G", "none")
                    elif hwmode.startswith("11ad"):
                        expected_ssids[r] = ("chawrt-60G", "none")
                    elif hwmode.startswith("11a"):
                        expected_ssids[r] = ("chawrt-5G", "none")
                    elif hwmode.startswith(("11b", "11g")):
                        expected_ssids[r] = ("chawrt-2.4G", "none")
                    else:
                        expected_ssids[r] = ("chawrt-2.4G" if r == 0 else "chawrt-5G", "none")

                st.write_text("\n".join(lines) + "\n", encoding="utf-8")
                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                env["UCI_STATE_FILE"] = str(st)
                env["MOCK_RADIOS"] = " ".join(radios)
                env["MOCK_IFACES"] = " ".join(ifaces)
                subprocess.run(["sh", str(s99)], env=env, capture_output=True, text=True, check=True)
                out = st.read_text(encoding="utf-8")
                self.assertIn('BATCH:set network.lan.ipaddr="192.168.8.1"', out)
                self.assertIn('BATCH:set luci.main.lang="zh_cn"', out)
                self.assertNotRegex(out, r"(?i)Allow-SSH|Allow-HTTP|dest_port.*(22|80|443)")
                self.assertNotIn("DEL:wireless.custom_ap", out)
                for r, (exp_ssid, exp_enc) in expected_ssids.items():
                    self.assertIn(f"DEL:wireless.default_radio{r}", out)
                    self.assertIn(f"BATCH:set wireless.wifnet{r}.ssid='{exp_ssid}'", out)
                    self.assertIn(f"BATCH:set wireless.wifnet{r}.encryption='{exp_enc}'", out)

            # C. 60-hotplugd get_wwan_interface_names quoting & distractor check
            hp60_txt = HOTPLUG_60.read_text(encoding="utf-8")
            self.assertNotIn("opkg", "\n".join(l.split("#", 1)[0] for l in hp60_txt.splitlines()))
            fn60 = hp60_txt.split("log_message \"apcli event:", 1)[0]
            s60_fn = td_p / "run60_fn.sh"
            s60_fn.write_text(f"{fn60}\nget_wwan_interface_names \"$1\"\n", encoding="utf-8")
            for i in range(TRIALS):
                quotes = rng.choice(["'", '"', ""])
                n_sec = rng.randint(1, 5)
                show_lines = []
                expected_names = []
                for s in range(n_sec):
                    sec = f"wifinet{s}"
                    nets = rng.choice(["wwan", "wan wwan", "wwan lan", "lan", "wwan2", "mywwan"])
                    show_lines.append(f"wireless.{sec}=wifi-iface")
                    show_lines.append(f"wireless.{sec}.network={quotes}{nets}{quotes}")
                    if "wwan" in nets.split():
                        expected_names.append(sec)
                p = subprocess.run(["sh", str(s60_fn), "\n".join(show_lines)], capture_output=True, text=True, check=True)
                got_names = [x for x in p.stdout.splitlines() if x]
                self.assertEqual(got_names, expected_names, f"seed={SEED} trial={i}: lines={show_lines}")

            # D. 10-sysinfo-motd.sh variable isolation across >=200 runs
            motd_check = td_p / "motd_check.sh"
            motd_check.write_text(
                '. "$1" >/dev/null\n'
                'for v in RESET GREEN RED BLUE cores load_raw load_percent load uptime mem_info ipaddr temp path raw_temp temp_value root_usage; do\n'
                '  eval "val=\\${$v-__UNSET__}"\n'
                '  [ "$val" = "__UNSET__" ] || echo "LEAK:$v"\n'
                'done\n',
                encoding="utf-8",
            )
            for _ in range(TRIALS):
                p = subprocess.run(["sh", str(motd_check), str(MOTD_10)], capture_output=True, text=True, check=True)
                self.assertEqual(p.stdout.strip(), "", f"seed={SEED} 10-sysinfo-motd.sh leaked variables: {p.stdout}")

    def test_prop_07_lint_chawrt_rules_invariants(self) -> None:
        """Commit a5a302cfe242 & 104bc099baed: lint-chawrt-rules.py properties."""
        rng = random.Random(SEED + 7)
        mod = _load_lint_module()

        # Verify 256 KiB uhttpd patch invariants
        uhttpd_patch = CHAWRT_ROOT / "package/network/services/uhttpd/patches/001-ubus-max-post-256k.patch"
        self.assertTrue(uhttpd_patch.is_file())
        errs_real: list[str] = []
        mod.check_patch_file(CHAWRT_ROOT, str(uhttpd_patch.relative_to(CHAWRT_ROOT)), errs_real, check_naming=True)
        self.assertEqual(errs_real, [], f"uhttpd patch failed hygiene: {errs_real}")
        self.assertIn("262144", uhttpd_patch.read_text(encoding="utf-8"))

        colors = list(mod.LED_COLORS.keys())
        with tempfile.TemporaryDirectory(prefix="prop_lint_") as td:
            td_p = Path(td)
            (td_p / "package/foo/patches").mkdir(parents=True)

            for i in range(TRIALS):
                # 1. DTS check: comments ignored; deprecated LED labels & mtd-eeprom rejected
                errs: list[str] = []
                is_comment = rng.choice([True, False])
                color = rng.choice(colors)
                func = rng.choice(["status", "wps", "wlan2g", "lan_1"])
                if is_comment:
                    dts = f'// label = "{color}:{func}";\n/* mediatek,mtd-eeprom = <&factory 0x0>; */\n'
                    mod.check_dts_text("target/linux/mediatek/dts/x.dts", dts, errs)
                    self.assertEqual(errs, [], f"seed={SEED} comment triggered DTS lint: {dts}")
                else:
                    dts = f'\tcolor = <{mod.LED_COLORS[color]}>;\n'
                    exp = 0
                    if rng.random() < 0.5:
                        dts += f'\tlabel = "{color}:{func}";\n'
                        exp += 1
                    if rng.random() < 0.5:
                        prop = rng.choice(["mediatek,mtd-eeprom", "mtd-mac-address"])
                        dts += f'\t{prop} = <&factory 0x4>;\n'
                        exp += 1
                    mod.check_dts_text("target/linux/mediatek/dts/x.dts", dts, errs)
                    self.assertEqual(len(errs), exp, f"seed={SEED} dts={dts!r} errs={errs}")

                # 2. Patch hygiene check
                has_git_hdr = rng.random() < 0.4
                has_sob = rng.random() < 0.6
                bad_name = rng.random() < 0.4
                pname = "bad_patch_name.patch" if bad_name else f"{rng.randint(100, 999):03d}-fix_case_{i}.patch"
                patch_body = "From: Dev <dev@example.com>\nSubject: [PATCH] test\n\n"
                if has_sob:
                    patch_body += "Signed-off-by: Dev <dev@example.com>\n"
                patch_body += "---\n"
                if has_git_hdr:
                    patch_body += rng.choice(["diff --git a/x b/x\n", "index 1234567..89abcdef 100644\n", "-- \n2.45.0\n"])
                patch_path = td_p / "package/foo/patches" / pname
                patch_path.write_text(patch_body, encoding="utf-8")
                perrs: list[str] = []
                mod.check_patch_file(td_p, f"package/foo/patches/{pname}", perrs, check_naming=True)
                patch_path.unlink()
                expected_bad = has_git_hdr or (not has_sob) or bad_name
                self.assertEqual(len(perrs) > 0, expected_bad, f"seed={SEED} pname={pname} git={has_git_hdr} sob={has_sob} errs={perrs}")

                # 3. Commit rule check (new-device vs backport)
                cerrs: list[str] = []
                if rng.random() < 0.5:
                    has_cp = rng.random() < 0.5
                    msg = "[25.12] kernel: test fix\n\nSigned-off-by: A <a@b.c>\n"
                    if has_cp:
                        sha = "".join(rng.choice("0123456789abcdef") for _ in range(40))
                        msg += f"(cherry picked from commit {sha})\n"
                    mod.check_commit_rules(msg, [], "", "openwrt-25.12", cerrs)
                    self.assertEqual(len(cerrs) > 0, not has_cp, f"seed={SEED} backport errs={cerrs}")
                else:
                    has_hw = rng.random() < 0.5
                    has_fl = rng.random() < 0.5
                    has_mac = rng.random() < 0.5
                    parts = ["mediatek: add Test Board"]
                    if has_hw:
                        parts.append("SoC: MT7981B, RAM: 512MB")
                    if has_fl:
                        parts.append("Install: sysupgrade recovery")
                    if has_mac:
                        parts.append("MAC: 00:11:22:xx:xx:xx")
                    mod.check_commit_rules(
                        "\n\n".join(parts),
                        ["target/linux/mediatek/dts/mt7981-test.dts"],
                        "+define Device/test_board\n",
                        "main",
                        cerrs,
                    )
                    self.assertEqual(len(cerrs), int(not has_hw) + int(not has_fl) + int(not has_mac))


if __name__ == "__main__":
    unittest.main(verbosity=2)
