# ChaWRT 25.12

![chawrt logo](include/logo.png)

ChaWRT (`25.12`) is an OpenWrt 25.12 router firmware distribution integrating `xdns-bpf` (eBPF DNS/traffic steering), `xkcptun` (KCP tunnel acceleration), `xfrpc` (reverse proxy), `apfree-wifidog` (captive portal), and `luci-app-clawwrt` (AI-assisted LuCI management).

## Build Quickstart (Ubuntu 24.04)

```bash
sudo apt update && sudo apt install -y build-essential clang llvm lld libelf-dev flex bison g++ gawk gcc-multilib gettext git libncurses-dev libssl-dev python3-pyelftools python3-yaml rsync unzip zlib1g-dev zstd file wget
./scripts/feeds update -a && ./scripts/feeds install -a
make menuconfig
make -j"$(nproc)"
```

Run `./scripts/test-chawrt-scripts.sh` to execute repository rule lints and core script unit tests offline.
