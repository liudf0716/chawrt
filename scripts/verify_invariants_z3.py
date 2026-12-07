#!/usr/bin/env python3
"""
Implicit Invariant Mining & Formal SMT Verification (`z3-solver`) for `chawrt`.

Verifies critical implicit invariants in ChaWRT-authored files (all models derived from
and cross-checked against the real files on disk):
  1. `package/chawrt/default-settings/files/70-hotplugd-iface-wan-lan-conflict`
     & `package/chawrt/default-settings/files/71-hotplugd-iface-wwan-lan-conflict`
     (shared helpers lines 44-247; conflict blocks 70:316-346, 71:346-376):
     - INV-CHW-01: 192.168.0.0/16 subnet stepping & `.255 -> .0` wraparound bit-vector closure
       under /17../30 netmasks (never overflows >= 256, never escapes 192.168.0.0/16, mask unchanged).
     - INV-CHW-02: 192.168.0.0/16 stepping non-collision & RFC1918 closure under all /16../30 netmasks.
     - INV-CHW-03: 172.16.0.0/12 subnet stepping, `172.31.255.x -> 172.16.0.x` wraparound,
       and /12 -> 10.0.x.x transition closure & non-collision under /12../30.
     - INV-CHW-04: Global RFC1918 subnet closure, clamped mask validity, monotonicity, and
       non-collision across ALL RFC1918 IPs & ALL `is_valid_netmask` (/1../30) with
       `clamp_rfc1918_netmask` (lines 136-166) -> PROVEN (unsat).
     - INV-CHW-05: Global non-collision of `(next_lan_ipv4, clamp_rfc1918_netmask)` across ALL
       IPv4 (including non-RFC1918) & ALL /1../30 -> COUNTEREXAMPLE (sat), proving the runtime
       collision guard (70:321, 71:350) is required.
     - INV-CHW-06: `prefix_to_netmask` (lines 64-86) <-> `is_valid_netmask` (lines 88-110) <->
       `netmask_to_prefix` (lines 112-134) full bijection & round-trip.
  2. `package/network/config/firewall4/files/etc/uci-defaults/30-lan-syn-exempt` (lines 6-18)
     & `package/network/config/firewall4/files/lan-syn-exempt.nft` (line 1):
     - INV-CHW-07: Disk-parsed `synflood_protect` precedence over legacy `syn_flood`, idempotence,
       `syn_flood` chain attachment, and `return` (never `accept`) verdict.
  3. `rules.mk` (`define sha256sums`, lines 495-507):
     - INV-CHW-08: Disk-parsed step-by-step filesystem state machine proving atomic
       `sha256sums.tmp` publication, zero leftover temp artifacts across arbitrary step failures,
       non-zero error propagation, and `find` self-exclusion.
  4. `package/chawrt/default-settings/files/99-default-settings` (lines 1-193):
     - INV-CHW-09: Disk-parsed `main` / `configure_system` / `configure_network` / `add_wifi_ssid`
       symbolic decision tree proving idempotency, zero WAN port exposure, `192.168.8.1/24`,
       `zh_cn`, custom AP preservation, `11ad*`-before-`11a*` non-shadowing, and 6G `owe`.
  5. `package/chawrt/default-settings/files/80-in500-in500r-5g-settings` (lines 1-52):
     - INV-CHW-10: Disk-parsed board dispatch & 4-zone arbitrary-order multi-run state machine
       proving `in500->eth2`/`in500r->usb0`, strict `name == "wan"` isolation, and idempotence.
"""

from __future__ import annotations

import sys; sys.dont_write_bytecode = True

import fnmatch
import importlib
import importlib.util
import os
import re
import subprocess
from pathlib import Path


def _ensure_z3_path() -> None:
    def _clear_z3_modules() -> None:
        for mod_name in [m for m in sys.modules if m == "z3" or m.startswith("z3.")]:
            sys.modules.pop(mod_name, None)
        importlib.invalidate_caches()

    def _try_import_z3() -> bool:
        try:
            if importlib.util.find_spec("z3") is None:
                return False
            mod = importlib.import_module("z3")
            if getattr(mod, "Solver", None) is not None:
                return True
        except Exception:
            pass
        _clear_z3_modules()
        return False

    if _try_import_z3():
        return

    try:
        home: Path | None = Path.home()
    except (RuntimeError, KeyError):
        home = None

    candidates: list[Path] = []
    for anc in Path(__file__).resolve().parents:
        for vdir in (anc / ".venv", anc / "venv"):
            if vdir.is_dir():
                candidates.extend(sorted(vdir.glob("lib*/python*/site-packages")))
        agents_dir = anc / ".agents"
        if agents_dir.is_dir():
            candidates.extend(sorted(agents_dir.glob("*/venv/lib*/python*/site-packages")))
    if home is not None:
        for lib_sub in ("lib", "lib64"):
            local_lib = home / ".local" / lib_sub
            if local_lib.is_dir():
                candidates.extend(sorted(local_lib.glob("python*/site-packages"), reverse=True))

    uv_env = os.environ.get("UV_CACHE_DIR")
    xdg_env = os.environ.get("XDG_CACHE_HOME")
    uv_cache = (
        Path(uv_env)
        if uv_env
        else (Path(xdg_env) / "uv" if xdg_env else (home / ".cache" / "uv" if home is not None else None))
    )

    def _try_candidates(cands: list[Path], seen: set[str]) -> bool:
        for cand in cands:
            s = str(cand)
            if s in seen or not (cand / "z3" / "__init__.py").is_file():
                continue
            seen.add(s)
            sys.path.insert(0, s)
            if _try_import_z3():
                return True
            sys.path.pop(0)
            importlib.invalidate_caches()
        return False

    seen: set[str] = set()
    if _try_candidates(candidates, seen):
        return

    if uv_cache is not None and uv_cache.is_dir():
        fast_inits: list[Path] = []
        for pat in (
            "archive-*/*/lib*/python*/site-packages/z3/__init__.py",
            "archive-*/*/z3/__init__.py",
            "archive-*/*/*/z3/__init__.py",
            "wheels-*/*/*/*/z3/__init__.py",
            "wheels-*/*/z3/__init__.py",
            "environments-*/*/lib*/python*/site-packages/z3/__init__.py",
        ):
            fast_inits.extend(sorted(uv_cache.glob(pat)))
        uv_cands = [p.parent.parent for p in fast_inits if (p.parent / "lib").is_dir()]
        uv_cands.extend(p.parent.parent for p in fast_inits if (p.parent / "z3core.py").is_file())
        if _try_candidates(uv_cands, seen):
            return
        rglob_inits = sorted(uv_cache.rglob("z3/__init__.py"))
        rglob_cands = [p.parent.parent for p in rglob_inits if (p.parent / "lib").is_dir()]
        rglob_cands.extend(p.parent.parent for p in rglob_inits if (p.parent / "z3core.py").is_file())
        _try_candidates(rglob_cands, seen)


_ensure_z3_path()
try:
    from z3 import (
        And,
        BitVec,
        BitVecVal,
        Bool,
        BoolVal,
        Extract,
        If,
        Int,
        IntVal,
        Not,
        Or,
        Solver,
        UGE,
        UGT,
        ULE,
        ULT,
        ZeroExt,
        sat,
        unsat,
    )
except ImportError as exc:
    print(
        f"ERROR: z3-solver is unavailable for {Path(__file__).name} "
        f"(install z3-solver or set PYTHONPATH): {exc}",
        file=sys.stderr,
    )
    raise SystemExit(2) from exc

CHAWRT_ROOT = Path(__file__).resolve().parent.parent
HOTPLUG_70 = CHAWRT_ROOT / "package/chawrt/default-settings/files/70-hotplugd-iface-wan-lan-conflict"
HOTPLUG_71 = CHAWRT_ROOT / "package/chawrt/default-settings/files/71-hotplugd-iface-wwan-lan-conflict"
SYN_EXEMPT_SH = CHAWRT_ROOT / "package/network/config/firewall4/files/etc/uci-defaults/30-lan-syn-exempt"
SYN_EXEMPT_NFT = CHAWRT_ROOT / "package/network/config/firewall4/files/lan-syn-exempt.nft"
RULES_MK = CHAWRT_ROOT / "rules.mk"
UCI_99 = CHAWRT_ROOT / "package/chawrt/default-settings/files/99-default-settings"
UCI_80 = CHAWRT_ROOT / "package/chawrt/default-settings/files/80-in500-in500r-5g-settings"


def bv8(val: int) -> BitVecVal:
    return BitVecVal(val, 8)


def bv16(val: int) -> BitVecVal:
    return BitVecVal(val, 16)


def bv32(val: int) -> BitVecVal:
    return BitVecVal(val, 32)


def pack32(a: BitVec, b: BitVec, c: BitVec, d: BitVec) -> BitVec:
    return (
        (ZeroExt(24, a) << 24)
        | (ZeroExt(24, b) << 16)
        | (ZeroExt(24, c) << 8)
        | ZeroExt(24, d)
    )


def z3_is_valid_netmask(m1: BitVec, m2: BitVec, m3: BitVec, m4: BitVec) -> Bool:
    """Faithful Z3 encoding of `is_valid_netmask` (70/71 lines 88-110)."""
    mask32 = pack32(m1, m2, m3, m4)
    inv = ~mask32
    contiguous = (inv & (inv + bv32(1))) == bv32(0)
    not_zero = mask32 != bv32(0)
    not_31 = mask32 != bv32(0xFFFFFFFE)
    not_32 = mask32 != bv32(0xFFFFFFFF)
    return And(contiguous, not_zero, not_31, not_32)


def z3_prefix_to_netmask(p: BitVec) -> tuple[BitVec, BitVec, BitVec, BitVec]:
    """Faithful Z3 encoding of `prefix_to_netmask` (70/71 lines 64-86, 1 <= p <= 30)."""
    shift = bv32(32) - ZeroExt(24, p)
    mask32 = ~((bv32(1) << shift) - bv32(1))
    return (
        Extract(31, 24, mask32),
        Extract(23, 16, mask32),
        Extract(15, 8, mask32),
        Extract(7, 0, mask32),
    )


def z3_octet_prefix_bits(oct_bv: BitVec) -> BitVec:
    """Faithful Z3 encoding of one octet case arm in `netmask_to_prefix` (70/71 lines 120-131)."""
    return If(
        oct_bv == bv8(255), bv8(8),
        If(oct_bv == bv8(254), bv8(7),
        If(oct_bv == bv8(252), bv8(6),
        If(oct_bv == bv8(248), bv8(5),
        If(oct_bv == bv8(240), bv8(4),
        If(oct_bv == bv8(224), bv8(3),
        If(oct_bv == bv8(192), bv8(2),
        If(oct_bv == bv8(128), bv8(1), bv8(0)))))))),
    )


def z3_netmask_to_prefix(m1: BitVec, m2: BitVec, m3: BitVec, m4: BitVec) -> BitVec:
    """Faithful Z3 encoding of `netmask_to_prefix` (70/71 lines 112-134)."""
    return (
        z3_octet_prefix_bits(m1)
        + z3_octet_prefix_bits(m2)
        + z3_octet_prefix_bits(m3)
        + z3_octet_prefix_bits(m4)
    )


def z3_clamp_rfc1918_netmask(
    o1: BitVec, o2: BitVec, o3: BitVec, o4: BitVec,
    m1: BitVec, m2: BitVec, m3: BitVec, m4: BitVec,
) -> tuple[BitVec, BitVec, BitVec, BitVec]:
    """Faithful Z3 encoding of `clamp_rfc1918_netmask` (70/71 lines 136-166)."""
    c_192 = And(o1 == bv8(192), o2 == bv8(168), Or(ULT(m1, bv8(255)), ULT(m2, bv8(255))))
    c_172 = And(o1 == bv8(172), UGE(o2, bv8(16)), ULE(o2, bv8(31)), Or(ULT(m1, bv8(255)), ULT(m2, bv8(240))))
    c_10 = And(o1 == bv8(10), ULT(m1, bv8(255)))

    nm1 = If(c_192, bv8(255), If(c_172, bv8(255), If(c_10, bv8(255), m1)))
    nm2 = If(c_192, bv8(255), If(c_172, bv8(240), If(c_10, bv8(0), m2)))
    nm3 = If(Or(c_192, c_172, c_10), bv8(0), m3)
    nm4 = If(Or(c_192, c_172, c_10), bv8(0), m4)
    return nm1, nm2, nm3, nm4


def z3_next_lan_ipv4(
    o1: BitVec, o2: BitVec, o3: BitVec, o4: BitVec,
    m1: BitVec, m2: BitVec, m3: BitVec, m4: BitVec,
) -> tuple[BitVec, BitVec, BitVec, BitVec]:
    """Exact 16-bit integer-arithmetic faithful Z3 encoding of `next_lan_ipv4` (70/71 lines 182-247)."""
    O1 = ZeroExt(8, o1)
    O2 = ZeroExt(8, o2)
    O3 = ZeroExt(8, o3)
    M1 = ZeroExt(8, m1)
    M2 = ZeroExt(8, m2)
    M3 = ZeroExt(8, m3)

    # Branch 1: 192.168.x.x (lines 194-203)
    b1_cond = And(o1 == bv8(192), o2 == bv8(168))
    b1_o1 = If(UGT(m3, bv8(0)), O1, If(UGE(m2, bv8(240)), bv16(172), bv16(10)))
    b1_o2 = If(UGT(m3, bv8(0)), O2, If(UGE(m2, bv8(240)), bv16(16), bv16(0)))
    b1_o3 = If(UGT(m3, bv8(0)), (O3 + bv16(256) - M3) % bv16(256), O3)

    # Branch 2: 172.16..31.x.x (lines 204-216)
    b2_cond = And(o1 == bv8(172), UGE(o2, bv8(16)), ULE(o2, bv8(31)))
    b2_o3_raw = O3 + bv16(256) - M3
    b2_o3_wrap = UGT(b2_o3_raw, bv16(255))
    b2_o1 = If(Or(UGT(m3, bv8(0)), UGT(m2, bv8(240))), O1, bv16(10))
    b2_o2 = If(
        UGT(m3, bv8(0)),
        If(b2_o3_wrap, bv16(16) + ((O2 - bv16(15)) % bv16(16)), O2),
        If(
            UGT(m2, bv8(240)),
            bv16(16) + ((O2 - bv16(16) + bv16(256) - M2) % bv16(16)),
            bv16(0),
        ),
    )
    b2_o3 = If(UGT(m3, bv8(0)), b2_o3_raw % bv16(256), O3)

    # Branch 3: 10.x.x.x (lines 217-229)
    b3_cond = o1 == bv8(10)
    b3_o3_raw = O3 + bv16(256) - M3
    b3_o3_wrap = UGT(b3_o3_raw, bv16(255))
    b3_o1 = If(Or(UGT(m3, bv8(0)), UGT(m2, bv8(0))), O1, bv16(192))
    b3_o2 = If(
        UGT(m3, bv8(0)),
        If(b3_o3_wrap, (O2 + bv16(1)) % bv16(256), O2),
        If(UGT(m2, bv8(0)), (O2 + bv16(256) - M2) % bv16(256), bv16(168)),
    )
    b3_o3 = If(UGT(m3, bv8(0)), b3_o3_raw % bv16(256), O3)

    # Branch 4: else / non-RFC1918 (lines 230-244)
    b4_o3_raw = O3 + bv16(256) - M3
    b4_o3_wrap = UGT(b4_o3_raw, bv16(255))
    b4_o1_step = (O1 + bv16(256) - M1) % bv16(224)
    b4_o1_fixed = If(
        b4_o1_step == bv16(0),
        bv16(10),
        If(b4_o1_step == bv16(127), bv16(172), b4_o1_step),
    )
    b4_o1 = If(Or(UGT(m3, bv8(0)), UGT(m2, bv8(0))), O1, b4_o1_fixed)
    b4_o2 = If(
        UGT(m3, bv8(0)),
        If(b4_o3_wrap, (O2 + bv16(1)) % bv16(256), O2),
        If(UGT(m2, bv8(0)), (O2 + bv16(256) - M2) % bv16(256), O2),
    )
    b4_o3 = If(UGT(m3, bv8(0)), b4_o3_raw % bv16(256), O3)

    n1 = If(b1_cond, b1_o1, If(b2_cond, b2_o1, If(b3_cond, b3_o1, b4_o1)))
    n2 = If(b1_cond, b1_o2, If(b2_cond, b2_o2, If(b3_cond, b3_o2, b4_o2)))
    n3 = If(b1_cond, b1_o3, If(b2_cond, b2_o3, If(b3_cond, b3_o3, b4_o3)))
    return Extract(7, 0, n1), Extract(7, 0, n2), Extract(7, 0, n3), o4


def z3_is_rfc1918_ip(o1: BitVec, o2: BitVec) -> Bool:
    return Or(
        o1 == bv8(10),
        And(o1 == bv8(172), UGE(o2, bv8(16)), ULE(o2, bv8(31))),
        And(o1 == bv8(192), o2 == bv8(168)),
    )


def z3_subnet_within_rfc1918(
    o1: BitVec, o2: BitVec, o3: BitVec, o4: BitVec,
    m1: BitVec, m2: BitVec, m3: BitVec, m4: BitVec,
) -> Bool:
    """True iff EVERY address `(ip & mask) | (host & ~mask)` in the subnet is RFC1918."""
    n1, n2 = o1 & m1, o2 & m2
    in_10 = And(m1 == bv8(255), n1 == bv8(10))
    in_172 = And(
        m1 == bv8(255),
        (m2 & bv8(0xF0)) == bv8(0xF0),
        n1 == bv8(172),
        UGE(n2, bv8(16)),
        ULE(n2, bv8(31)),
    )
    in_192 = And(m1 == bv8(255), m2 == bv8(255), n1 == bv8(192), n2 == bv8(168))
    return Or(in_10, in_172, in_192)


def run_shell_next_lan(path: Path, ip: str, mask: str) -> tuple[str, str, str, str]:
    """Run real hotplug functions (lines 44-247) via `sh` to cross-check Z3 models & witnesses."""
    code = path.read_text(encoding="utf-8")
    fns = "\n".join(code.splitlines()[43:247])
    script = (
        f"{fns}\n"
        f'nxt=$(next_lan_ipv4 "{ip}" "{mask}")\n'
        f'cmk=$(clamp_rfc1918_netmask "$nxt" "{mask}")\n'
        f'net_orig=$(calculate_network_address "{ip}" "$cmk")\n'
        f'net_next=$(calculate_network_address "$nxt" "$cmk")\n'
        f'printf "%s %s %s %s\\n" "$nxt" "$cmk" "$net_orig" "$net_next"\n'
    )
    res = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)
    parts = res.stdout.strip().split()
    return parts[0], parts[1], parts[2], parts[3]


def verify_hotplug_files_consistent() -> None:
    """Verify 70 & 71 share identical helpers (lines 44-247) and invoke netmask clamping on disk."""
    lines70 = HOTPLUG_70.read_text(encoding="utf-8").splitlines()
    lines71 = HOTPLUG_71.read_text(encoding="utf-8").splitlines()
    assert lines70[43:247] == lines71[43:247], "70 and 71 helper functions (lines 44-247) diverged!"
    for tag, txt in [("70", "\n".join(lines70)), ("71", "\n".join(lines71))]:
        assert "clamp_rfc1918_netmask" in txt, f"{tag} missing clamp_rfc1918_netmask"
        assert "netmask_to_prefix" in txt, f"{tag} missing netmask_to_prefix"
        assert 'uci set network.lan.netmask="$lan_ipv4_mask"' in txt, f"{tag} missing UCI netmask sync"


def build_inv_chw_07_solver() -> Solver:
    """Parse 30-lan-syn-exempt (lines 6-18) & lan-syn-exempt.nft (line 1) from disk and encode in Z3."""
    sh_txt = SYN_EXEMPT_SH.read_text(encoding="utf-8")
    nft_txt = SYN_EXEMPT_NFT.read_text(encoding="utf-8").strip()

    # Parse ordered UCI key queries from 30-lan-syn-exempt
    key_matches = re.findall(r'uci\s+-q\s+get\s+firewall\.@defaults\[0\]\.([a-zA-Z0-9_]+)', sh_txt)
    has_val_guard = bool(re.search(r'\[\s*"\$synflood"\s*=\s*"1"\s*\]\s*\|\|\s*exit\s+0', sh_txt))
    has_idem_guard = bool(re.search(r'uci\s+-q\s+get\s+firewall\.lan_syn_exempt\s*>/dev/null\s*&&\s*exit\s+0', sh_txt))
    chain_m = re.search(r'uci\s+set\s+firewall\.lan_syn_exempt\.chain="([^"]+)"', sh_txt)
    parsed_chain = chain_m.group(1) if chain_m else ""

    # Parse nftables verdict token (strip comment string first)
    nft_no_comment = re.sub(r'comment\s+"[^"]*"', "", nft_txt)
    nft_tokens = nft_no_comment.split()
    nft_has_return = "return" in nft_tokens
    nft_has_accept = "accept" in nft_tokens

    # Symbolic UCI values: 0=unset, 1="0", 2="1", 3=other
    sp = Int("synflood_protect")
    sf = Int("syn_flood")
    exists_before = Bool("exists_before")
    pkt_lan_syn = Bool("pkt_lan_syn")
    downstream_would_drop = Bool("downstream_would_drop")

    s7 = Solver()
    s7.add(sp >= 0, sp <= 3, sf >= 0, sf <= 3)

    key_sym = {"synflood_protect": sp, "syn_flood": sf}
    # Build effective fallback expression in the EXACT order parsed from disk
    effective = IntVal(0)
    for k in reversed(key_matches):
        v = key_sym.get(k, IntVal(3))
        effective = If(v != 0, v, effective)

    passes_val = (effective == 2) if has_val_guard else BoolVal(True)
    passes_idem = Not(exists_before) if has_idem_guard else BoolVal(True)
    should_run = And(passes_val, passes_idem)

    # Encode nft verdict effect on downstream firewall rules for a LAN SYN packet
    # return => exits syn_flood chain only, downstream rules still run (drop preserved)
    # accept => terminates entire hook, bypassing downstream drops!
    chain_ok = BoolVal(parsed_chain == "syn_flood")
    verdict_bypasses_fw = And(pkt_lan_syn, BoolVal(nft_has_accept))
    verdict_exempts_synflood = And(pkt_lan_syn, BoolVal(nft_has_return and not nft_has_accept))
    downstream_drop_preserved = If(verdict_bypasses_fw, BoolVal(False), downstream_would_drop)

    spec_install = And(Or(sp == 2, And(sp == 0, sf == 2)), Not(exists_before))
    s7.add(Or(
        And(sp == 1, should_run),
        And(exists_before, should_run),
        should_run != spec_install,
        Not(chain_ok),
        And(pkt_lan_syn, Not(verdict_exempts_synflood)),
        And(pkt_lan_syn, downstream_would_drop, Not(downstream_drop_preserved)),
    ))
    return s7


def build_inv_chw_08_solver() -> Solver:
    """Parse `define sha256sums ... endef` from rules.mk (lines 495-507) & verify symbolic FS state machine."""
    rules_txt = RULES_MK.read_text(encoding="utf-8")
    m = re.search(r"define sha256sums\n(.*?)endef", rules_txt, re.S)
    assert m is not None, "rules.mk missing `define sha256sums`"
    # Unwrap backslash-newline continuations into a single logical shell recipe
    body = re.sub(r"\\\n\s*", " ", m.group(1)).strip()

    # Extract subshell `(...)` and fallback `|| { ... }`
    sub_m = re.search(r"\((.*)\)\s*\|\|\s*\{([^}]*)\}", body)
    assert sub_m is not None, "rules.mk sha256sums missing `(pipeline) || { cleanup; }` structure"
    pipeline_str = sub_m.group(1).strip()
    fallback_str = sub_m.group(2).strip()
    steps = [st.strip() for st in pipeline_str.split("&&") if st.strip()]
    assert len(steps) >= 5, f"Expected >=5 sha256sums pipeline steps, parsed {len(steps)}"

    # Parse `find` exclusions from the find step
    find_steps = [st for st in steps if "$(FIND)" in st or st.startswith("find ")]
    assert len(find_steps) == 1, "Expected exactly one find step in sha256sums"
    excluded_names = set(re.findall(r"-not\s+-name\s+'([^']+)'", find_steps[0]))

    tracked = ("sha256sums", "sha256sums.list", "sha256sums.raw", "sha256sums.tmp")
    dir_exists = Bool("dir_exists")
    init_exists = {f: Bool(f"init_exists_{f.replace('.', '_')}") for f in tracked}
    init_sums_valid = Bool("init_sums_valid")
    step_fails = [Bool(f"step_{i}_fails") for i in range(len(steps))]
    file_kind = Int("file_kind")  # 0=pkg.apk, 1=sha256sums, 2=.list, 3=.raw, 4=.tmp

    s8 = Solver()
    s8.add(file_kind >= 0, file_kind <= 4)

    # Symbolic state variables updated by executing each parsed command from disk
    ex = dict(init_exists)
    sums_valid = init_sums_valid
    tmp_valid = BoolVal(False)
    alive = dir_exists
    failed = BoolVal(False)

    for idx, cmd in enumerate(steps):
        swallows_err = bool(re.search(r"\|\|\s*true\b", cmd))
        cmd_fail = BoolVal(False) if swallows_err else step_fails[idx]
        step_runs = alive
        step_ok = And(step_runs, Not(cmd_fail))

        # 1. POSIX shell redirection `> target` truncates/creates target BEFORE command succeeds!
        redir_m = re.search(r">\s*([A-Za-z0-9_.-]+)", cmd)
        if redir_m:
            tgt = redir_m.group(1)
            if tgt in ex:
                ex[tgt] = If(step_runs, BoolVal(True), ex[tgt])
                if tgt == "sha256sums":
                    # Writing directly to sha256sums corrupts it if this step fails!
                    sums_valid = If(step_runs, Not(cmd_fail), sums_valid)
                elif tgt == "sha256sums.tmp":
                    tmp_valid = If(step_runs, Not(cmd_fail), tmp_valid)

        # 2. `rm -f f1 f2 ...` removes listed targets when command runs & succeeds
        rm_m = re.match(r"rm\s+-f\s+(.+)", cmd)
        if rm_m:
            for tok in rm_m.group(1).split():
                tok_clean = tok.strip("\"'")
                if tok_clean in ex:
                    ex[tok_clean] = If(step_ok, BoolVal(False), ex[tok_clean])
                    if tok_clean == "sha256sums.tmp":
                        tmp_valid = If(step_ok, BoolVal(False), tmp_valid)

        # 3. `mv -f src dst` atomically moves src -> dst only on success
        mv_m = re.match(r"mv\s+-f\s+([A-Za-z0-9_.-]+)\s+([A-Za-z0-9_.-]+)", cmd)
        if mv_m:
            src, dst = mv_m.group(1), mv_m.group(2)
            if src in ex and dst in ex:
                ex[dst] = If(step_ok, ex[src], ex[dst])
                if src == "sha256sums.tmp" and dst == "sha256sums":
                    sums_valid = If(step_ok, tmp_valid, sums_valid)
                ex[src] = If(step_ok, BoolVal(False), ex[src])

        failed = Or(failed, And(step_runs, cmd_fail))
        alive = step_ok

    # Execute parsed `|| { ... }` fallback block when `failed` holds
    fallback_rm_targets: set[str] = set()
    for rm_blk in re.findall(r"rm\s+-f\s+([^;]+)", fallback_str):
        for tok in rm_blk.split():
            base = tok.strip("\"'").rsplit("/", 1)[-1]
            if base in ex:
                fallback_rm_targets.add(base)
    for tgt in fallback_rm_targets:
        ex[tgt] = If(failed, BoolVal(False), ex[tgt])

    exit_m = re.search(r"\bexit\s+(\d+)", fallback_str)
    fallback_exit = int(exit_m.group(1)) if exit_m else 0
    exit_code = If(failed, IntVal(fallback_exit), IntVal(0))

    any_step_failed = Or(*step_fails)
    all_steps_ok = And(*[Not(f) for f in step_fails])

    # Self-exclusion constraint derived from parsed `-not -name` set
    kind_excluded = If(
        file_kind == 1, BoolVal("sha256sums" in excluded_names),
        If(file_kind == 2, BoolVal("sha256sums.list" in excluded_names),
        If(file_kind == 3, BoolVal("sha256sums.raw" in excluded_names),
        If(file_kind == 4, BoolVal("sha256sums.tmp" in excluded_names), BoolVal(False)))),
    )

    # Negate invariants:
    # (1) Atomicity on failure: preexisting sha256sums existence & validity unchanged
    atomicity_viol = And(
        dir_exists,
        any_step_failed,
        Or(ex["sha256sums"] != init_exists["sha256sums"], sums_valid != init_sums_valid),
    )
    # (2) Zero leftover temp files whenever dir_exists (both success & failure paths)
    leftover_tmp_viol = And(
        dir_exists,
        Or(ex["sha256sums.list"], ex["sha256sums.raw"], ex["sha256sums.tmp"]),
    )
    # (3) Error propagation on failure & valid publication on full success
    exit_viol = Or(
        And(dir_exists, any_step_failed, exit_code == 0),
        And(dir_exists, all_steps_ok, Or(exit_code != 0, Not(ex["sha256sums"]), Not(sums_valid))),
    )
    # (4) Self-exclusion: kinds 1..4 MUST be excluded, kind 0 (pkg.apk) MUST NOT be excluded
    self_excl_viol = Or(
        And(file_kind >= 1, file_kind <= 4, Not(kind_excluded)),
        And(file_kind == 0, kind_excluded),
    )

    s8.add(Or(atomicity_viol, leftover_tmp_viol, exit_viol, self_excl_viol))
    return s8


def _parse_case_arms(block: str) -> list[tuple[list[str], str]]:
    """Parse top-level shell `pat1|pat2) body ;;` arms from a `case ... in ... esac` interior."""
    arms: list[tuple[list[str], str]] = []
    depth = 0
    i = 0
    n = len(block)
    while i < n:
        # Skip whitespace
        while i < n and block[i].isspace():
            i += 1
        if i >= n:
            break
        # Read pattern up to ')'
        p_start = i
        while i < n and block[i] != ")":
            i += 1
        if i >= n:
            break
        pats = [p.strip() for p in block[p_start:i].split("|") if p.strip()]
        i += 1  # skip ')'
        # Read body until matching `;;` at depth 0
        b_start = i
        while i < n:
            if re.match(r"\bcase\b", block[i:]):
                depth += 1
                i += 4
            elif re.match(r"\besac\b", block[i:]):
                depth -= 1
                i += 4
            elif depth == 0 and block[i : i + 2] == ";;":
                arms.append((pats, block[b_start:i].strip()))
                i += 2
                break
            else:
                i += 1
    return arms


def build_inv_chw_09_solver() -> Solver:
    """Parse 99-default-settings (lines 1-193) from disk & prove symbolic decision tree invariants."""
    txt = UCI_99.read_text(encoding="utf-8")
    code_lines = [l.split("#", 1)[0] for l in txt.splitlines()]
    code_no_comments = "\n".join(code_lines)

    # 1. Parse main() guards & system_chn idempotence
    has_sys_chn_skip = bool(
        re.search(r'\[\s*"\$\(uci\s+-q\s+get\s+system\.@cha_init\[0\]\.system_chn\)"\s*=\s*"1"\s*\]', code_no_comments)
    )
    sets_sys_chn_1 = bool(re.search(r'set\s+system\.@cha_init\[0\]\.system_chn="1"', code_no_comments))

    # 2. Parse configure_network static guard & IP/netmask values
    has_lan_static_guard = bool(
        re.search(r'\[\s*"\$\(uci\s+-q\s+get\s+network\.lan\.proto\)"\s*=\s*"static"\s*\]', code_no_comments)
    )
    lan_ip_m = re.search(r'set\s+network\.lan\.ipaddr="([^"]+)"', code_no_comments)
    lan_mask_m = re.search(r'set\s+network\.lan\.netmask="([^"]+)"', code_no_comments)
    parsed_lan_ip = lan_ip_m.group(1) if lan_ip_m else ""
    parsed_lan_mask = lan_mask_m.group(1) if lan_mask_m else ""

    # 3. Parse LuCI config guard & lang value
    has_luci_guard = bool(re.search(r'\[\s*-f\s+/etc/config/luci\s*\]', code_no_comments))
    luci_lang_m = re.search(r'set\s+luci\.main\.lang="([^"]+)"', code_no_comments)
    parsed_luci_lang = luci_lang_m.group(1) if luci_lang_m else ""

    # 4. Scan ALL non-comment lines for any WAN firewall rule creation / port exposure
    wan_fw_hits = re.findall(
        r"(?:uci[^\n]*firewall|Allow-SSH|Allow-HTTP|dest_port[^\n]*(?:22|80|443))",
        code_no_comments,
        re.I,
    )
    parsed_wan_rule_count = len(wan_fw_hits)

    # 5. Parse delete_default_wifi_iface glob pattern
    del_m = re.search(r"delete_default_wifi_iface\(\)\s*\{(.*?)\n\t\}", code_no_comments, re.S)
    assert del_m is not None, "99-default-settings missing delete_default_wifi_iface()"
    del_pats = [p for pats, body in _parse_case_arms(re.search(r'case\s+"\$sec"\s+in(.*)esac', del_m.group(1), re.S).group(1)) if "uci -q delete" in body for p in pats]

    # 6. Parse configure_radio_iface default enc, band case arms, hwmode case arms, and idx fallback
    rad_m = re.search(r"configure_radio_iface\(\)\s*\{(.*?)\n\t\}", code_no_comments, re.S)
    assert rad_m is not None, "99-default-settings missing configure_radio_iface()"
    rad_body = rad_m.group(1)
    has_wireless_guard = bool(re.search(r'\[\s*-f\s+/etc/config/wireless\s*\]', code_no_comments))
    def_enc_m = re.search(r'\benc="([^"]+)"', rad_body)
    default_enc = def_enc_m.group(1) if def_enc_m else ""

    band_case_m = re.search(r'case\s+"\$band"\s+in(.*)\n\t\tesac', rad_body, re.S)
    assert band_case_m is not None, "99-default-settings missing case \"$band\""
    band_arms = _parse_case_arms(band_case_m.group(1))

    # Extract nested hwmode case inside the `*` arm of band case
    hwmode_arms: list[tuple[list[str], str]] = []
    for pats, arm_body in band_arms:
        if "*" in pats:
            hw_m = re.search(r'case\s+"\$hwmode"\s+in(.*)esac', arm_body, re.S)
            if hw_m:
                hwmode_arms = _parse_case_arms(hw_m.group(1))

    SSID_ENUM = {"": 0, "chawrt-2.4G": 1, "chawrt-5G": 2, "chawrt-6G": 3, "chawrt-60G": 4}
    ENC_ENUM = {"": 0, "none": 1, "owe": 2}
    BAND_STRS = {0: "", 1: "2g", 2: "5g", 3: "6g", 4: "60g", 5: "unknown"}
    HWMODE_STRS = {0: "", 1: "11a", 2: "11b", 3: "11g", 4: "11ad", 5: "unknown"}

    def eval_arm_body(arm_body: str, idx_sym: Int) -> tuple[Int, Int]:
        """Convert parsed shell arm body into (ssid_code, enc_code) Z3 expressions."""
        # Handle idx fallback `if [ "$idx" = "0" ]; then ssid=... else ssid=... fi`
        if_m = re.search(
            r'if\s+\[\s*"\$idx"\s*=\s*"0"\s*\];\s*then\s+ssid="([^"]+)".*?else\s+ssid="([^"]+)"',
            arm_body,
            re.S,
        )
        if if_m:
            ssid_expr = If(
                idx_sym == 0,
                IntVal(SSID_ENUM.get(if_m.group(1), 0)),
                IntVal(SSID_ENUM.get(if_m.group(2), 0)),
            )
        else:
            sm = re.search(r'ssid="([^"]+)"', arm_body)
            ssid_expr = IntVal(SSID_ENUM.get(sm.group(1), 0) if sm else 0)
        em = re.search(r'enc="([^"]+)"', arm_body)
        enc_expr = IntVal(ENC_ENUM.get(em.group(1), 0) if em else ENC_ENUM.get(default_enc, 0))
        return ssid_expr, enc_expr

    def eval_hwmode_case(hw_sym: Int, idx_sym: Int) -> tuple[Int, Int]:
        """Faithful shell first-match evaluation of parsed `case "$hwmode"` arms!"""
        # For each concrete hwmode string in HWMODE_STRS, find the FIRST matching arm
        # (so reversing `11a*` before `11ad*` genuinely matches `11a*` for `"11ad"`!)
        ssid_expr: Int = IntVal(0)
        enc_expr: Int = IntVal(ENC_ENUM.get(default_enc, 0))
        for code in sorted(HWMODE_STRS.keys(), reverse=True):
            hw_val = HWMODE_STRS[code]
            matched_body = ""
            for pats, arm_body in hwmode_arms:
                if any(fnmatch.fnmatchcase(hw_val, p) for p in pats):
                    matched_body = arm_body
                    break
            s_e, e_e = eval_arm_body(matched_body, idx_sym)
            ssid_expr = If(hw_sym == code, s_e, ssid_expr)
            enc_expr = If(hw_sym == code, e_e, enc_expr)
        return ssid_expr, enc_expr

    def eval_band_case(band_sym: Int, hw_sym: Int, idx_sym: Int) -> tuple[Int, Int]:
        """Faithful shell first-match evaluation of parsed `case "$band"` arms!"""
        ssid_expr: Int = IntVal(0)
        enc_expr: Int = IntVal(ENC_ENUM.get(default_enc, 0))
        for code in sorted(BAND_STRS.keys(), reverse=True):
            b_val = BAND_STRS[code]
            matched_body = ""
            for pats, arm_body in band_arms:
                if any(fnmatch.fnmatchcase(b_val, p) for p in pats):
                    matched_body = arm_body
                    break
            if 'case "$hwmode"' in matched_body:
                s_e, e_e = eval_hwmode_case(hw_sym, idx_sym)
            else:
                s_e, e_e = eval_arm_body(matched_body, idx_sym)
            ssid_expr = If(band_sym == code, s_e, ssid_expr)
            enc_expr = If(band_sym == code, e_e, enc_expr)
        return ssid_expr, enc_expr

    # Symbolic environment inputs
    sys_chn = Bool("sys_chn_before")
    lan_static = Bool("lan_proto_is_static")
    has_luci = Bool("has_etc_config_luci")
    has_wireless = Bool("has_etc_config_wireless")
    radio_valid = Bool("radio_name_valid")
    idx = Int("radio_idx")
    band = Int("band")
    hwmode = Int("hwmode")
    iface_kind = Int("iface_kind")  # 0="default_radio0", 1="default_radio1", 2="custom_ap", 3="guest_wifi"

    s9 = Solver()
    s9.add(idx >= 0, idx <= 7)
    s9.add(band >= 0, band <= 5)
    s9.add(hwmode >= 0, hwmode <= 5)
    s9.add(iface_kind >= 0, iface_kind <= 3)

    runs_main = Not(sys_chn) if has_sys_chn_skip else BoolVal(True)
    sys_chn_after = If(runs_main, BoolVal(sets_sys_chn_1), sys_chn)
    runs_second_time = If(BoolVal(has_sys_chn_skip), Not(sys_chn_after), BoolVal(True))

    lan_written = And(runs_main, lan_static if has_lan_static_guard else BoolVal(True))
    lan_ip_ok = BoolVal(parsed_lan_ip == "192.168.8.1")
    lan_mask_ok = BoolVal(parsed_lan_mask == "255.255.255.0")

    luci_written = And(runs_main, has_luci if has_luci_guard else BoolVal(True))
    luci_lang_ok = BoolVal(parsed_luci_lang == "zh_cn")

    wan_rules_added = If(runs_main, IntVal(parsed_wan_rule_count), IntVal(0))

    wifi_runs = And(runs_main, has_wireless if has_wireless_guard else BoolVal(True))
    ssid_out, enc_out = eval_band_case(band, hwmode, idx)

    # Check delete_default_wifi_iface against parsed glob patterns
    IFACE_STRS = {0: "default_radio0", 1: "default_radio1", 2: "custom_ap", 3: "guest_wifi"}
    iface_deleted = BoolVal(False)
    for k, name in IFACE_STRS.items():
        matched = any(fnmatch.fnmatchcase(name, p) for p in del_pats)
        iface_deleted = If(And(wifi_runs, iface_kind == k), BoolVal(matched), iface_deleted)

    # Negate invariants:
    # (1) Idempotence: sys_chn==True -> zero writes; after 1st run -> 2nd run skips
    idem_viol = Or(
        And(sys_chn, Or(lan_written, luci_written, wifi_runs)),
        runs_second_time,
    )
    # (2) Zero WAN port exposure on every path
    wan_viol = wan_rules_added != 0
    # (3) LAN IP/mask & static guard
    lan_viol = Or(
        And(Not(sys_chn), lan_static, Or(Not(lan_written), Not(lan_ip_ok), Not(lan_mask_ok))),
        And(Not(lan_static), lan_written),
    )
    # (4) LuCI zh_cn & file existence guard
    luci_viol = Or(
        And(Not(sys_chn), has_luci, Or(Not(luci_written), Not(luci_lang_ok))),
        And(Not(has_luci), luci_written),
    )
    # (5) Wi-Fi radio decision tree: totality, band priority, 6G OWE, 11ad* before 11a*, idx fallback
    wifi_active = And(wifi_runs, radio_valid)
    band_unknown = Or(band == 0, band == 5)
    hw_unknown = Or(hwmode == 0, hwmode == 5)
    wifi_viol = And(
        wifi_active,
        Or(
            ssid_out == 0,  # must never produce empty/invalid SSID
            And(band == 1, Or(ssid_out != 1, enc_out != 1)),          # 2g -> chawrt-2.4G / none
            And(band == 2, Or(ssid_out != 2, enc_out != 1)),          # 5g -> chawrt-5G / none
            And(band == 3, Or(ssid_out != 3, enc_out != 2)),          # 6g -> chawrt-6G / owe
            And(band == 4, Or(ssid_out != 4, enc_out != 1)),          # 60g -> chawrt-60G / none
            And(band_unknown, hwmode == 4, ssid_out != 4),            # 11ad* NOT shadowed by 11a*!
            And(band_unknown, hwmode == 1, ssid_out != 2),            # 11a -> chawrt-5G
            And(band_unknown, Or(hwmode == 2, hwmode == 3), ssid_out != 1),  # 11b/11g -> chawrt-2.4G
            And(band_unknown, hw_unknown, idx == 0, ssid_out != 1),   # fallback radio0 -> 2.4G
            And(band_unknown, hw_unknown, idx >= 1, ssid_out != 2),   # fallback radio1+ -> 5G
        ),
    )
    # (6) Custom wifi-iface preservation (never delete non-default_radio*)
    custom_ap_viol = Or(
        And(wifi_runs, iface_kind <= 1, Not(iface_deleted)),
        And(iface_kind >= 2, iface_deleted),
    )

    s9.add(Or(idem_viol, wan_viol, lan_viol, luci_viol, wifi_viol, custom_ap_viol))
    return s9


def build_inv_chw_10_solver() -> Solver:
    """Parse 80-in500-in500r-5g-settings (lines 1-52) from disk & prove board/WAN-zone isolation."""
    txt = UCI_80.read_text(encoding="utf-8")
    code = "\n".join(l.split("#", 1)[0] for l in txt.splitlines())

    # Parse file guards, board -> device map, and hardcoded @zone index absence
    has_net_guard = bool(re.search(r'\[\s*-f\s+/etc/config/network\s*\]\s*\|\|\s*exit\s+0', code))
    has_fw_guard = bool(re.search(r'\[\s*-f\s+/etc/config/firewall\s*\]\s*\|\|\s*exit\s+0', code))
    has_hardcoded_zone = bool(re.search(r"@zone\[\d+\]", code))

    board_dev: dict[str, str] = {}
    for m in re.finditer(r'\[\s*"\$board"\s*=\s*"([^"]+)"\s*\];\s*then\s+device="([^"]+)"', code):
        board_dev[m.group(1)] = m.group(2)

    # Parse add_5gwan_to_wan_zone() filter and ordered del_list / add_list ops
    fn_m = re.search(r"add_5gwan_to_wan_zone\(\)\s*\{(.*?)\n\}", code, re.S)
    assert fn_m is not None, "80-in500-in500r-5g-settings missing add_5gwan_to_wan_zone()"
    fn_body = fn_m.group(1)
    filter_m = re.search(r'\[\s*"\$zone_name"\s*=\s*"([^"]+)"\s*\]\s*\|\|\s*return\s+0', fn_body)
    parsed_zone_filter = filter_m.group(1) if filter_m else ""
    list_ops = re.findall(r"\b(del_list|add_list)\s+firewall\.\$\{section\}\.network='5gwan'", fn_body)

    # Symbolic state: board in {0=in500, 1=in500r, 2=other}; 4 zones with arbitrary names & initial counts
    board = Int("board")
    has_net_cfg = Bool("has_net_cfg")
    has_fw_cfg = Bool("has_fw_cfg")
    z_names = [Int(f"z{i}_name") for i in range(4)]  # 0=lan, 1=guest, 2=wan, 3=other
    init_cnts = [Int(f"z{i}_init_5gwan_cnt") for i in range(4)]

    s10 = Solver()
    s10.add(board >= 0, board <= 2)
    for zn, ic in zip(z_names, init_cnts):
        s10.add(zn >= 0, zn <= 3, ic >= 0, ic <= 2)

    DEV_ENUM = {"": 0, "eth2": 1, "usb0": 2}
    ZONE_ENUM = {"lan": 0, "guest": 1, "wan": 2, "other": 3}
    target_zone_code = ZONE_ENUM.get(parsed_zone_filter, -1)

    board_supported = Or(
        And(board == 0, BoolVal("dhlab,in500" in board_dev)),
        And(board == 1, BoolVal("dhlab,in500r" in board_dev)),
    )
    runs_net = And(has_net_cfg if has_net_guard else BoolVal(True), board_supported)
    runs_fw = And(runs_net, has_fw_cfg if has_fw_guard else BoolVal(True))

    dev_out = If(
        Not(runs_net), IntVal(0),
        If(board == 0, IntVal(DEV_ENUM.get(board_dev.get("dhlab,in500", ""), 0)),
        If(board == 1, IntVal(DEV_ENUM.get(board_dev.get("dhlab,in500r", ""), 0)), IntVal(0))),
    )

    def step_zone(zn: Int, cnt: Int) -> Int:
        matches = And(runs_fw, BoolVal(not has_hardcoded_zone), zn == target_zone_code)
        cur = cnt
        for op in list_ops:
            if op == "del_list":
                cur = If(matches, IntVal(0), cur)
            elif op == "add_list":
                cur = If(matches, cur + IntVal(1), cur)
        return cur

    # Simulate 1st run and 2nd run (proves multi-run idempotence!)
    cnt_run1 = [step_zone(zn, ic) for zn, ic in zip(z_names, init_cnts)]
    cnt_run2 = [step_zone(zn, c1) for zn, c1 in zip(z_names, cnt_run1)]

    net_viol = Or(
        And(Or(board == 2, Not(has_net_cfg)), dev_out != 0),
        And(board == 0, has_net_cfg, dev_out != 1),
        And(board == 1, has_net_cfg, dev_out != 2),
    )
    fw_viol = Or([
        Or(
            # When active: wan zones MUST have exact count 1 after run 1 & run 2
            And(runs_fw, zn == 2, Or(c1 != 1, c2 != 1)),
            # Non-wan zones MUST remain completely untouched
            And(zn != 2, Or(c1 != ic, c2 != ic)),
            # Unsupported board or missing config MUST leave every zone untouched
            And(Not(runs_fw), Or(c1 != ic, c2 != ic)),
        )
        for zn, ic, c1, c2 in zip(z_names, init_cnts, cnt_run1, cnt_run2)
    ])

    s10.add(Or(net_viol, fw_viol, BoolVal(has_hardcoded_zone)))
    return s10


def check_and_report(name: str, solver: Solver, expect_sat: bool, witness_fn=None) -> bool:
    res = solver.check()
    if res == unsat:
        verdict = "PROVEN (unsat)"
        ok = not expect_sat
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {verdict}")
        return ok
    elif res == sat:
        verdict = "COUNTEREXAMPLE (sat)"
        ok = expect_sat
        m = solver.model()
        details = witness_fn(m) if witness_fn else str(m)
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {verdict} -> {details}")
        return ok
    else:
        print(f"[FAIL] {name}: solver returned {res}")
        return False


def main() -> int:
    all_ok = True
    verify_hotplug_files_consistent()

    o1, o2, o3, o4 = (BitVec(f"o{i}", 8) for i in range(1, 5))
    m1, m2, m3, m4 = (BitVec(f"m{i}", 8) for i in range(1, 5))
    n1, n2, n3, n4 = z3_next_lan_ipv4(o1, o2, o3, o4, m1, m2, m3, m4)
    nm1, nm2, nm3, nm4 = z3_clamp_rfc1918_netmask(n1, n2, n3, n4, m1, m2, m3, m4)

    # INV-CHW-01: 192.168.0.0/16 under /17../30 stays inside 192.168.0.0/16, wraps .255 -> .0 cleanly, mask unchanged
    s1 = Solver()
    s1.add(z3_is_valid_netmask(m1, m2, m3, m4))
    s1.add(o1 == bv8(192), o2 == bv8(168), UGT(m3, bv8(0)))
    s1.add(Not(And(
        n1 == bv8(192),
        n2 == bv8(168),
        nm1 == m1, nm2 == m2, nm3 == m3, nm4 == m4,
        If(And(o3 == bv8(255), m3 == bv8(255)), n3 == bv8(0), BoolVal(True)),
    )))
    all_ok &= check_and_report("INV-CHW-01 (192.168.0.0/16 stepping & .255->.0 wraparound closure)", s1, expect_sat=False)

    # INV-CHW-02: 192.168.0.0/16 stepping non-collision & RFC1918 closure under all /16../30 netmasks
    s2 = Solver()
    s2.add(z3_is_valid_netmask(m1, m2, m3, m4))
    s2.add(o1 == bv8(192), o2 == bv8(168), m1 == bv8(255), m2 == bv8(255))
    s2.add(Or(
        And((n1 & nm1) == (o1 & nm1), (n2 & nm2) == (o2 & nm2), (n3 & nm3) == (o3 & nm3), (n4 & nm4) == (o4 & nm4)),
        Not(z3_subnet_within_rfc1918(n1, n2, n3, n4, nm1, nm2, nm3, nm4)),
    ))
    all_ok &= check_and_report("INV-CHW-02 (192.168.0.0/16 stepping non-collision under /16../30)", s2, expect_sat=False)

    # INV-CHW-03: 172.16.0.0/12 stepping, 172.31.255.x -> 172.16.0.x wraparound, /12 -> 10.0.x.x closure & non-collision
    s3 = Solver()
    s3.add(z3_is_valid_netmask(m1, m2, m3, m4))
    s3.add(o1 == bv8(172), UGE(o2, bv8(16)), ULE(o2, bv8(31)))
    s3.add(m1 == bv8(255), (m2 & bv8(0xF0)) == bv8(0xF0))  # /12../30
    same_net3 = And((n1 & nm1) == (o1 & nm1), (n2 & nm2) == (o2 & nm2), (n3 & nm3) == (o3 & nm3), (n4 & nm4) == (o4 & nm4))
    bad_wrap = And(o2 == bv8(31), o3 == bv8(255), m3 == bv8(255), Or(n1 != bv8(172), n2 != bv8(16), n3 != bv8(0)))
    s3.add(Or(Not(z3_subnet_within_rfc1918(n1, n2, n3, n4, nm1, nm2, nm3, nm4)), same_net3, bad_wrap))
    all_ok &= check_and_report("INV-CHW-03 (172.16.0.0/12 stepping, wraparound & RFC1918 closure under /12../30)", s3, expect_sat=False)

    # INV-CHW-04: Global RFC1918 subnet closure, mask validity, monotonicity & non-collision across ALL /1../30
    # with clamp_rfc1918_netmask (70/71 lines 136-166) -> PROVEN (unsat)!
    s4 = Solver()
    s4.add(z3_is_valid_netmask(m1, m2, m3, m4))
    s4.add(z3_is_rfc1918_ip(o1, o2))
    m32 = pack32(m1, m2, m3, m4)
    nm32 = pack32(nm1, nm2, nm3, nm4)
    same_net4_clamped = And((n1 & nm1) == (o1 & nm1), (n2 & nm2) == (o2 & nm2), (n3 & nm3) == (o3 & nm3), (n4 & nm4) == (o4 & nm4))
    same_net4_orig = And((n1 & m1) == (o1 & m1), (n2 & m2) == (o2 & m2), (n3 & m3) == (o3 & m3), (n4 & m4) == (o4 & m4))
    s4.add(Or(
        Not(z3_is_valid_netmask(nm1, nm2, nm3, nm4)),
        Not(z3_subnet_within_rfc1918(n1, n2, n3, n4, nm1, nm2, nm3, nm4)),
        ULT(nm32, m32),  # clamping must never widen the netmask
        same_net4_clamped,
        same_net4_orig,
    ))
    # Cross-check critical wide-mask boundary transitions on BOTH real shell scripts (70 & 71)
    for test_ip, test_mk, exp_ip, exp_mk in [
        ("10.0.1.1", "255.0.0.0", "192.168.1.1", "255.255.0.0"),
        ("10.255.255.1", "255.0.0.0", "192.168.255.1", "255.255.0.0"),
        ("10.0.1.1", "254.0.0.0", "192.168.1.1", "255.255.0.0"),
        ("192.168.0.1", "255.255.0.0", "172.16.0.1", "255.255.0.0"),
        ("192.168.1.1", "255.0.0.0", "10.0.1.1", "255.0.0.0"),
        ("192.168.1.1", "254.0.0.0", "10.0.1.1", "255.0.0.0"),
        ("172.16.0.1", "255.240.0.0", "10.0.0.1", "255.240.0.0"),
        ("172.16.1.1", "254.0.0.0", "10.0.1.1", "255.0.0.0"),
        ("126.20.1.1", "255.0.0.0", "172.20.1.1", "255.240.0.0"),
    ]:
        for hp in (HOTPLUG_70, HOTPLUG_71):
            got_ip, got_mk, net_o, net_n = run_shell_next_lan(hp, test_ip, test_mk)
            assert (got_ip, got_mk) == (exp_ip, exp_mk), f"{hp.name}: ({test_ip}, {test_mk}) -> ({got_ip}, {got_mk}) != ({exp_ip}, {exp_mk})"
            assert net_o != net_n, f"{hp.name}: collision on ({test_ip}, {test_mk}) -> ({got_ip}, {got_mk})"
    all_ok &= check_and_report("INV-CHW-04 (RFC1918 subnet closure & clamping across ALL /1../30 masks)", s4, expect_sat=False)

    # INV-CHW-05: Global non-collision across ALL IPv4 & ALL /1../30 masks -> COUNTEREXAMPLE expected!
    s5 = Solver()
    s5.add(z3_is_valid_netmask(m1, m2, m3, m4))
    s5.add(
        (n1 & nm1) == (o1 & nm1),
        (n2 & nm2) == (o2 & nm2),
        (n3 & nm3) == (o3 & nm3),
        (n4 & nm4) == (o4 & nm4),
    )

    def w5(m):
        ev = lambda x: m.eval(x, model_completion=True).as_long()
        ip = f"{ev(o1)}.{ev(o2)}.{ev(o3)}.{ev(o4)}"
        mk = f"{ev(m1)}.{ev(m2)}.{ev(m3)}.{ev(m4)}"
        nxt70, cmk70, net_o70, net_n70 = run_shell_next_lan(HOTPLUG_70, ip, mk)
        nxt71, cmk71, net_o71, net_n71 = run_shell_next_lan(HOTPLUG_71, ip, mk)
        assert (nxt70, cmk70, net_o70, net_n70) == (nxt71, cmk71, net_o71, net_n71)
        assert net_o70 == net_n70, f"Witness mismatch: {net_o70} != {net_n70}"
        return f"ip={ip}, mask={mk} -> real sh next={nxt70}/{cmk70}, BOTH share net={net_o70} (caught at runtime by 70:321 & 71:350)"

    all_ok &= check_and_report("INV-CHW-05 (Global non-collision across all IPv4 & /1../30)", s5, expect_sat=True, witness_fn=w5)

    # INV-CHW-06: prefix_to_netmask(1..30) <-> is_valid_netmask <-> netmask_to_prefix full bijection
    p = BitVec("p", 8)
    p2 = BitVec("p2", 8)
    pm1, pm2, pm3, pm4 = z3_prefix_to_netmask(p)
    pm2_1, pm2_2, pm2_3, pm2_4 = z3_prefix_to_netmask(p2)
    s6 = Solver()
    forward_bad = And(
        UGE(p, bv8(1)), ULE(p, bv8(30)),
        Or(
            Not(z3_is_valid_netmask(pm1, pm2, pm3, pm4)),
            z3_netmask_to_prefix(pm1, pm2, pm3, pm4) != p,
        ),
    )
    collide_bad = And(
        UGE(p, bv8(1)), ULE(p, bv8(30)),
        UGE(p2, bv8(1)), ULE(p2, bv8(30)),
        p != p2,
        pm1 == pm2_1, pm2 == pm2_2, pm3 == pm2_3, pm4 == pm2_4,
    )
    inv_p = z3_netmask_to_prefix(m1, m2, m3, m4)
    qm1, qm2, qm3, qm4 = z3_prefix_to_netmask(inv_p)
    surj_bad = And(
        z3_is_valid_netmask(m1, m2, m3, m4),
        Or(ULT(inv_p, bv8(1)), UGT(inv_p, bv8(30)), qm1 != m1, qm2 != m2, qm3 != m3, qm4 != m4),
    )
    s6.add(Or(forward_bad, collide_bad, surj_bad))
    all_ok &= check_and_report("INV-CHW-06 (prefix_to_netmask <-> is_valid_netmask <-> netmask_to_prefix bijection)", s6, expect_sat=False)

    # INV-CHW-07: Disk-parsed 30-lan-syn-exempt (lines 6-18) & lan-syn-exempt.nft (line 1)
    all_ok &= check_and_report("INV-CHW-07 (30-lan-syn-exempt precedence, idempotence & nft return verdict)", build_inv_chw_07_solver(), expect_sat=False)

    # INV-CHW-08: Disk-parsed rules.mk `define sha256sums` (lines 495-507) symbolic FS state machine
    all_ok &= check_and_report("INV-CHW-08 (rules.mk atomic sha256sums.tmp publication, cleanup & self-exclusion)", build_inv_chw_08_solver(), expect_sat=False)

    # INV-CHW-09: Disk-parsed 99-default-settings (lines 1-193) symbolic decision tree
    all_ok &= check_and_report("INV-CHW-09 (99-default-settings idempotence, zero WAN ports, 192.168.8.1, 6G OWE)", build_inv_chw_09_solver(), expect_sat=False)

    # INV-CHW-10: Disk-parsed 80-in500-in500r-5g-settings (lines 1-52) multi-run WAN zone isolation
    all_ok &= check_and_report("INV-CHW-10 (80-in500-in500r-5g-settings board dispatch & idempotent WAN zone isolation)", build_inv_chw_10_solver(), expect_sat=False)

    print("\nSummary:", "ALL CHECKS MATCHED Z3 VERDICTS" if all_ok else "FAILURE DETECTED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
