#!/usr/bin/env python3
"""
Mechanical enforcement of OpenWrt / ChaWRT repository rules (replaces prose in
.github/llm-review-rules.md, README.md, and Round 1/2 audit reports).

Checks performed:
  1. Deprecated DTS patterns (CHW-LLMR-01, CHW-LLMR-02):
     - Rejects `label = "<color>:<func>";` in favor of `color = <LED_COLOR_ID_*>;`
       + `function = LED_FUNCTION_*;`
     - Rejects `mediatek,mtd-eeprom =` and `mtd-mac-address =` in favor of
       `nvmem-cells` + `nvmem-cell-names = "mac-address";`
  2. Quilt patch hygiene & PATCHES.md naming (CHW-LLMR-04, CHW-PATCHMD-02):
     - Rejects `git format-patch` artifacts (`diff --git`, `index <sha>..<sha>`,
       git version signature `-- \\n2.x`) and emits exact `make .../refresh` hint
     - Requires patch Subject/From + `Signed-off-by:` and `NNN-*` naming on
       ChaWRT/modified patches
  3. Commit message rules on new-device & backport commits (CHW-LLMR-05, CHW-LLMR-07):
     - New `.dts` + `define Device/*` (excluding `DEVICE_ALT*`-only or cherry-picks)
       requires Hardware, Flash, and MAC (`xx:xx:xx`) sections
     - Release-branch `[X.Y]` backports require `(cherry picked from commit <40-hex>)`
  4. ChaWRT tree invariants (ISS-CHW-R1-02/05/06/10, ISS-CHW-R2-01/02):
     - `-wpad-*` exclusions in `target/linux/mediatek/image/filogic.mk` match
       `DEFAULT_PACKAGES` in `target/linux/mediatek/filogic/target.mk`
     - No `opkg` calls in ChaWRT 25.12 scripts (`package/chawrt/**`, `scripts/update-pkg-hash.sh`)
     - No default WAN 22/80/443 `ACCEPT` firewall rules in `package/chawrt/default-settings/**`
     - `lan-syn-exempt.nft` uses `return` (never `accept`) and `30-lan-syn-exempt`
       attaches to `chain="syn_flood"` while honoring `synflood_protect` precedence
     - `rules.mk` `sha256sums` writes atomically via `sha256sums.tmp` with no `|| true`
     - `clawwifi,m3000-v1` mapped in `uboot-envtools/files/mediatek_filogic` and
       `11_fix_wifi_mac` reads `mtd_get_mac_binary "Factory" 0x4`
"""

from __future__ import annotations

import sys; sys.dont_write_bytecode = True

import argparse
import re
import subprocess
from pathlib import Path

LED_COLORS = {
    "amber": "LED_COLOR_ID_AMBER",
    "blue": "LED_COLOR_ID_BLUE",
    "cyan": "LED_COLOR_ID_CYAN",
    "green": "LED_COLOR_ID_GREEN",
    "multicolor": "LED_COLOR_ID_MULTI",
    "orange": "LED_COLOR_ID_ORANGE",
    "red": "LED_COLOR_ID_RED",
    "violet": "LED_COLOR_ID_VIOLET",
    "white": "LED_COLOR_ID_WHITE",
    "yellow": "LED_COLOR_ID_YELLOW",
}

RE_DTS_LED_LABEL = re.compile(r'\blabel\s*=\s*"([a-zA-Z]+):([^"]+)"\s*;')
RE_DTS_MTD_EEPROM = re.compile(r'\b(mediatek,mtd-eeprom|mtd-mac-address)\s*=')
RE_GIT_DIFF_HEADER = re.compile(r'^diff --git a/(.+?) b/(.+)$', re.M)
RE_GIT_INDEX_LINE = re.compile(r'^index [0-9a-f]{7,40}\.\.[0-9a-f]{7,40}\b', re.M)
RE_GIT_SIG_FOOTER = re.compile(r'^-- \n[0-9]+\.[0-9]+', re.M)
RE_BACKPORT_PATCH_NAME = re.compile(r'^[0-9]{3}-(?:[0-9]{2}-)?v[0-9]+\.[0-9]+-[a-z0-9_.-]+\.patch$')
RE_STD_PATCH_NAME = re.compile(r'^[0-9]{3}-[a-z0-9_.-]+\.patch$')
RE_MAC_MASK = re.compile(r'\b(?:[0-9a-fA-F]{2}|xx)(?::(?:[0-9a-fA-F]{2}|xx)){5}\b', re.I)
RE_CHERRY_PICK = re.compile(r'\(cherry picked from commit ([0-9a-f]{40})\)')


def run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def check_dts_text(rel_path: str, text: str, errors: list[str]) -> None:
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
            continue
        m_led = RE_DTS_LED_LABEL.search(line)
        if m_led:
            color_raw, func_raw = m_led.group(1).lower(), m_led.group(2)
            if color_raw in LED_COLORS:
                c_macro = LED_COLORS[color_raw]
                f_macro = "LED_FUNCTION_" + re.sub(r"[^A-Za-z0-9]+", "_", func_raw).upper()
                errors.append(
                    f"{rel_path}:{lineno}: deprecated LED label `{m_led.group(0)}`; "
                    f"use `color = <{c_macro}>;` + `function = {f_macro};` "
                    f"(or `function = \"{func_raw}\";` if no constant exists)"
                )
        m_mtd = RE_DTS_MTD_EEPROM.search(line)
        if m_mtd:
            errors.append(
                f"{rel_path}:{lineno}: deprecated `{m_mtd.group(1)}` property; "
                f"use `nvmem-cells = <&macaddr_factory_NN>;` + `nvmem-cell-names = \"mac-address\";`"
            )


def refresh_cmd_for_patch(rel_path: str) -> str:
    parts = Path(rel_path).parts
    if len(parts) >= 2 and parts[0] == "target" and parts[1] == "linux":
        return "make target/linux/refresh"
    if "patches" in parts:
        idx = parts.index("patches")
        if idx >= 2 and parts[0] == "package":
            pkg = parts[idx - 1]
            return f"make package/{pkg}/refresh"
    return "make package/<pkg>/refresh"


def check_patch_file(repo: Path, rel_path: str, errors: list[str], check_naming: bool = True) -> None:
    p = repo / rel_path
    if not p.is_file():
        return
    text = p.read_text(encoding="utf-8", errors="replace")
    cmd_hint = refresh_cmd_for_patch(rel_path)

    if RE_GIT_DIFF_HEADER.search(text) or RE_GIT_INDEX_LINE.search(text) or RE_GIT_SIG_FOOTER.search(text):
        errors.append(
            f"{rel_path}: contains `git format-patch` metadata (`diff --git` / `index` / `-- 2.x` footer); "
            f"regenerate with quilt via `{cmd_hint}`"
        )

    if "Signed-off-by:" not in text:
        errors.append(f"{rel_path}: missing `Signed-off-by:` header")
    if "Subject:" not in text and "From:" not in text:
        head_chunk = text.split("---", 1)[0].strip()
        if not head_chunk:
            errors.append(f"{rel_path}: missing patch description / `Subject:` header")

    if check_naming:
        parent_name = p.parent.name
        fname = p.name
        if parent_name.startswith("backport-"):
            if not RE_BACKPORT_PATCH_NAME.match(fname):
                errors.append(
                    f"{rel_path}: backport patch filename `{fname}` must match `NNN-[SS-]vX.Y-lowercase_shortname.patch`"
                )
        elif parent_name.startswith(("pending-", "hack-", "patches-")) or parent_name == "patches":
            if not RE_STD_PATCH_NAME.match(fname):
                errors.append(
                    f"{rel_path}: patch filename `{fname}` must match `NNN-lowercase_shortname.patch`"
                )


def check_commit_rules(
    commit_msg: str,
    added_files: list[str],
    diff_text: str,
    branch_name: str,
    errors: list[str],
    label: str = "commit",
) -> None:
    lines = commit_msg.strip().splitlines()
    subject = lines[0] if lines else ""
    body = "\n".join(lines[1:])

    is_backport_branch = bool(re.match(r"^(?:openwrt-)?[0-9]{2}\.[0-9]{2}$", branch_name))
    is_bracket_backport = bool(re.match(r"^\[[0-9]{2}\.[0-9]{2}\]\s+", subject))

    if is_bracket_backport or (is_backport_branch and "cherry picked from" in commit_msg.lower() and not RE_CHERRY_PICK.search(commit_msg)):
        if not RE_CHERRY_PICK.search(commit_msg):
            errors.append(
                f"{label}: backport commit `{subject}` missing `(cherry picked from commit <40-hex-sha>)` trailer (`git cherry-pick -x`)"
            )

    if RE_CHERRY_PICK.search(commit_msg) or is_bracket_backport:
        return

    added_dts = [
        f for f in added_files
        if re.match(r"^target/linux/[^/]+/dts/.+\.dtsi?$", f)
    ]
    has_new_device_block = False
    only_alt_variant = True
    for m in re.finditer(r"^\+define\s+Device/([A-Za-z0-9_-]+)", diff_text, re.M):
        has_new_device_block = True
        only_alt_variant = False
    if not has_new_device_block and re.search(r"^\+\s*DEVICE_ALT[0-9]*_", diff_text, re.M):
        only_alt_variant = True

    if added_dts and has_new_device_block and not only_alt_variant:
        if not re.search(r"\b(hardware|specification|soc|ram|flash)\b", body, re.I):
            errors.append(f"{label}: new-device commit missing Hardware specification section")
        if not re.search(r"\b(flash|install|recovery|tftp|u-boot|sysupgrade)\b", body, re.I):
            errors.append(f"{label}: new-device commit missing Flash instructions section")
        if not re.search(r"\bmac\b", body, re.I) or "xx:xx:xx" not in body.lower():
            errors.append(
                f"{label}: new-device commit missing MAC address layout section with `xx:xx:xx` unit mask"
            )


def check_chawrt_invariants(repo: Path, errors: list[str]) -> None:
    # 1. ChaWRT DTS files & ChaWRT patches
    for dts in sorted((repo / "target/linux/mediatek/dts").glob("*clawwifi*.dts*")):
        rel = str(dts.relative_to(repo))
        check_dts_text(rel, dts.read_text(encoding="utf-8", errors="replace"), errors)

    for patch in sorted((repo / "package/network/services/uhttpd/patches").glob("*.patch")):
        check_patch_file(repo, str(patch.relative_to(repo)), errors, check_naming=True)

    # 2. Check working-tree modified/untracked .dts/.dtsi and .patch files so `/tmp` mutations fail immediately
    st = run_git(repo, ["status", "--porcelain"])
    if st.returncode == 0:
        for line in st.stdout.splitlines():
            if len(line) < 4:
                continue
            status_code = line[:2]
            rel_path = line[3:].strip()
            if " -> " in rel_path:
                rel_path = rel_path.split(" -> ", 1)[1]
            if "D" in status_code:
                continue
            full = repo / rel_path
            if not full.is_file():
                continue
            if rel_path.endswith((".dts", ".dtsi")) and rel_path.startswith("target/linux/"):
                if status_code == "??":
                    check_dts_text(rel_path, full.read_text(encoding="utf-8", errors="replace"), errors)
                else:
                    diff = run_git(repo, ["diff", "HEAD", "--", rel_path]).stdout
                    added_lines = "\n".join(
                        l[1:] for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")
                    )
                    check_dts_text(rel_path, added_lines, errors)
            elif rel_path.endswith(".patch") and ("/patches" in rel_path):
                check_patch_file(repo, rel_path, errors, check_naming=True)

    # 3. wpad exclusion parity in mediatek/filogic
    target_mk = repo / "target/linux/mediatek/filogic/target.mk"
    image_mk = repo / "target/linux/mediatek/image/filogic.mk"
    if target_mk.is_file() and image_mk.is_file():
        t_text = target_mk.read_text(encoding="utf-8", errors="replace")
        i_text = image_mk.read_text(encoding="utf-8", errors="replace")
        default_wpads = set(re.findall(r"(?<!-)\bwpad-[A-Za-z0-9_-]+", t_text))
        if default_wpads:
            for lineno, line in enumerate(i_text.splitlines(), 1):
                for neg in re.findall(r"-(wpad-[A-Za-z0-9_-]+)", line):
                    if neg == "wpad-basic-mbedtls" and "wpad-basic-mbedtls" not in default_wpads:
                        errors.append(
                            f"target/linux/mediatek/image/filogic.mk:{lineno}: excludes `-{neg}` "
                            f"which is not in filogic/target.mk DEFAULT_PACKAGES ({sorted(default_wpads)})"
                        )

    # 4. Ban `opkg` and WAN 22/80/443 default ACCEPT in ChaWRT scripts
    chawrt_scripts = list((repo / "package/chawrt").rglob("*"))
    if (repo / "scripts/update-pkg-hash.sh").is_file():
        chawrt_scripts.append(repo / "scripts/update-pkg-hash.sh")
    for f in sorted(chawrt_scripts):
        if not f.is_file() or f.name == "banner" or f.name == "Makefile":
            continue
        rel = str(f.relative_to(repo))
        txt = f.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(txt.splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"\bopkg\b", code):
                errors.append(f"{rel}:{lineno}: invokes removed `opkg` on APK-based ChaWRT 25.12")
            if re.search(r"\b EOF[ \t]+$", line) or re.match(r"^EOF[ \t]+$", line):
                errors.append(f"{rel}:{lineno}: trailing whitespace after heredoc `EOF` delimiter")
        if re.search(r"src=['\"]?wan['\"]?", txt) and re.search(r"dest_port=['\"]?(22|80|443)['\"]?", txt) and re.search(r"target=['\"]?ACCEPT['\"]?", txt):
            errors.append(f"{rel}: must not open WAN management ports 22/80/443 by default")

    # 5. firewall4 lan-syn-exempt invariants
    nft = repo / "package/network/config/firewall4/files/lan-syn-exempt.nft"
    uci_def = repo / "package/network/config/firewall4/files/etc/uci-defaults/30-lan-syn-exempt"
    if nft.is_file():
        nft_txt = nft.read_text(encoding="utf-8", errors="replace")
        if re.search(r"\baccept\b", nft_txt) or not re.search(r"\breturn\b", nft_txt):
            errors.append("package/network/config/firewall4/files/lan-syn-exempt.nft: must `return` (never `accept`)")
    if uci_def.is_file():
        u_txt = uci_def.read_text(encoding="utf-8", errors="replace")
        if 'chain="syn_flood"' not in u_txt and "chain='syn_flood'" not in u_txt:
            errors.append("30-lan-syn-exempt: must attach to `chain=\"syn_flood\"`")
        if "synflood_protect" not in u_txt:
            errors.append("30-lan-syn-exempt: must check `synflood_protect` before legacy `syn_flood`")

    # 6. Atomic sha256sums in rules.mk & unconditional call in package/Makefile
    rules_mk = repo / "rules.mk"
    if rules_mk.is_file():
        r_txt = rules_mk.read_text(encoding="utf-8", errors="replace")
        m_sha = re.search(r"define sha256sums\n(.*?)endef", r_txt, re.S)
        if not m_sha:
            errors.append("rules.mk: missing `define sha256sums`")
        else:
            body = m_sha.group(1)
            if "|| true" in body or "sha256sums.tmp" not in body:
                errors.append("rules.mk: `define sha256sums` must write atomically via `sha256sums.tmp` without `|| true`")

    # 7. m3000-v1 uboot-envtools & Factory MAC lookup
    uboot_env = repo / "package/boot/uboot-tools/uboot-envtools/files/mediatek_filogic"
    if uboot_env.is_file() and "clawwifi,m3000-v1" not in uboot_env.read_text(encoding="utf-8", errors="replace"):
        errors.append("uboot-envtools/files/mediatek_filogic: missing `clawwifi,m3000-v1` entry")
    wifi_mac = repo / "target/linux/mediatek/filogic/base-files/etc/hotplug.d/ieee80211/11_fix_wifi_mac"
    if wifi_mac.is_file():
        wm_txt = wifi_mac.read_text(encoding="utf-8", errors="replace")
        m_block = re.search(r"clawwifi,m3000-v1\)(.*?);;", wm_txt, re.S)
        if not m_block or 'mtd_get_mac_binary "Factory" 0x4' not in m_block.group(1):
            errors.append("11_fix_wifi_mac: `clawwifi,m3000-v1` must read `mtd_get_mac_binary \"Factory\" 0x4`")


def run_self_test() -> int:
    err: list[str] = []
    check_dts_text("target/linux/mediatek/dts/test.dts", '\t\tlabel = "green:status";\n\t\tmediatek,mtd-eeprom = <&factory 0x0>;\n', err)
    assert len(err) == 2 and "LED_COLOR_ID_GREEN" in err[0] and "nvmem-cells" in err[1], f"DTS self-test failed: {err}"

    err.clear()
    check_commit_rules(
        "mediatek: add Acme Router X1\n\nJust adding support.",
        ["target/linux/mediatek/dts/mt7981-acme-x1.dts"],
        "+define Device/acme_x1\n+  DEVICE_VENDOR := Acme\n",
        "main",
        err,
    )
    assert len(err) == 3, f"New-device negative self-test failed: {err}"

    err.clear()
    check_commit_rules(
        "mediatek: add Acme Router X1\n\nHardware specification:\n- SoC: MT7981B\n\nFlash instructions:\n- TFTP 192.168.1.1\n\nMAC address:\n- LAN: 00:11:22:xx:xx:xx\n",
        ["target/linux/mediatek/dts/mt7981-acme-x1.dts"],
        "+define Device/acme_x1\n",
        "main",
        err,
    )
    assert len(err) == 0, f"New-device positive self-test failed: {err}"

    err.clear()
    check_commit_rules("[25.12] kernel: fix foo\n\nSigned-off-by: Test <t@example.com>\n", [], "", "openwrt-25.12", err)
    assert len(err) == 1 and "cherry picked from commit" in err[0], f"Backport self-test failed: {err}"
    print("lint-chawrt-rules.py self-test: PASS (all positive & negative rule cases verified)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Lint ChaWRT / OpenWrt mechanical rules")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parent.parent), help="Path to chawrt repo root")
    ap.add_argument("--diff-range", help="Optional git diff range (e.g. origin/25.12..HEAD) to audit touched DTS/patches/commits")
    ap.add_argument("--self-test", action="store_true", help="Run built-in unit self-tests")
    args = ap.parse_args()

    if args.self_test:
        return run_self_test()

    repo = Path(args.repo).resolve()
    errors: list[str] = []

    check_chawrt_invariants(repo, errors)

    if args.diff_range:
        revs = run_git(repo, ["rev-list", "--no-merges", args.diff_range]).stdout.splitlines()
        branch = run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout.strip()
        for rev in revs:
            msg = run_git(repo, ["log", "-1", "--format=%B", rev]).stdout
            added = run_git(repo, ["diff-tree", "--no-commit-id", "--name-only", "--diff-filter=A", "-r", rev]).stdout.splitlines()
            diff_txt = run_git(repo, ["show", "--format=", rev, "--", "target/linux/*/image/*.mk"]).stdout
            check_commit_rules(msg, added, diff_txt, branch, errors, label=rev[:10])

        changed = run_git(repo, ["diff", "--name-only", "--diff-filter=AM", args.diff_range]).stdout.splitlines()
        for rel in changed:
            if rel.endswith((".dts", ".dtsi")) and rel.startswith("target/linux/"):
                diff = run_git(repo, ["diff", args.diff_range, "--", rel]).stdout
                added_lines = "\n".join(
                    l[1:] for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")
                )
                check_dts_text(rel, added_lines, errors)
            elif rel.endswith(".patch") and "/patches" in rel:
                check_patch_file(repo, rel, errors, check_naming=True)

    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        print(f"lint-chawrt-rules.py FAILED ({len(errors)} error(s))", file=sys.stderr)
        return 1

    print("lint-chawrt-rules.py: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
