[English](#english-guide) | [中文](#chinese-guide)

![chawrt logo](include/logo.png)

ChaWRT (`25.12`) is an OpenWrt 25.12-based router firmware distribution featuring eBPF traffic steering (`xdns-bpf`), KCP tunnel acceleration (`xkcptun`), reverse proxy (`xfrpc`), captive portal (`apfree-wifidog`), and AI-assisted LuCI management (`luci-app-clawwrt`).

* **Package Manager**: OpenWrt 25.12 uses **`apk`** (`CONFIG_USE_APK=y`) instead of `opkg`.
* **Default LAN Address**: `192.168.8.1` (set a strong `root` password on first login).

## Related Repositories

* [LuCI Web Interface](https://github.com/liudf0716/luci) (`chawrt/25.12` branch)
* [ChaWRT Packages](https://github.com/liudf0716/packages) (`chawrt/25.12` branch)

## License

ChaWRT is licensed under GPL-2.0-only.

---

<a name="english-guide"></a>
## Building ChaWRT 25.12 on Ubuntu 24.04 (English)

### 1. System Requirements

* **OS**: GNU/Linux, BSD, or macOS on a **case-sensitive** filesystem (Cygwin/NTFS is unsupported).
* **CPU / RAM**: Multi-core CPU and at least 8 GB RAM recommended for parallel builds.
* **Disk Space**: Minimum 30 GB free space (50 GB+ recommended).

### 2. Install Prerequisites (Ubuntu 24.04)

Includes the LLVM/Clang eBPF toolchain and Python helpers required by OpenWrt 25.12 and `xdns-bpf`:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y build-essential clang llvm lld libelf-dev flex bison g++ gawk gcc-multilib gettext git libncurses-dev libssl-dev python3-pyelftools python3-yaml rsync unzip zlib1g-dev zstd file wget
```

### 3. Clone ChaWRT Repository

```bash
git clone -b 25.12 https://github.com/liudf0716/chawrt.git chawrt
cd chawrt
```

### 4. Update and Install Feeds

```bash
./scripts/feeds update -a
./scripts/feeds install -a
```

### 5. Configure Your Build

Run `make menuconfig` to select your target system, target profile (e.g. MediaTek ARM -> Filogic 8x0 -> `ClawWiFi M3000-v1`), and packages:

```bash
make menuconfig
```

* **Target System / Profile**: Choose your hardware platform (such as `mediatek` / `filogic` / `clawwifi_m3000-v1`).
* **ChaWRT Packages & LuCI**: Enable `default-settings` and desired `luci-app-*` / `xdns-bpf` / `xkcptun` / `xfrpc` / `apfree-wifidog` / `clawwrt` packages.

### 6. Compile the Firmware

```bash
make -j"$(nproc)"
```

### 7. Firmware Output and First Boot

1. Compiled images are placed in `bin/targets/<target>/<subtarget>/` (for example `bin/targets/mediatek/filogic/`).
2. After flashing, connect to the router LAN and open `http://192.168.8.1` (default Wi-Fi SSIDs: `chawrt-2.4G` / `chawrt-5G` on devices with wireless radios).
3. Set a strong `root` password and configure Wi-Fi encryption immediately after first boot.

---

<a name="chinese-guide"></a>
## 在 Ubuntu 24.04 上编译 ChaWRT 25.12 (中文)

### 1. 系统需求

* **系统与文件系统**：GNU/Linux、BSD 或 macOS，构建目录必须位于**区分大小写**的文件系统上。
* **CPU / 内存**：推荐多核处理器与 8 GB 及以上内存。
* **磁盘空间**：至少保留 30 GB 可用空间（推荐 50 GB 以上）。

### 2. 安装编译依赖（Ubuntu 24.04）

已包含 OpenWrt 25.12 与 `xdns-bpf` eBPF 编译所需的 `clang`、`llvm`、`libelf-dev` 及 Python 依赖：

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y build-essential clang llvm lld libelf-dev flex bison g++ gawk gcc-multilib gettext git libncurses-dev libssl-dev python3-pyelftools python3-yaml rsync unzip zlib1g-dev zstd file wget
```

### 3. 克隆 ChaWRT 仓库

```bash
git clone -b 25.12 https://github.com/liudf0716/chawrt.git chawrt
cd chawrt
```

### 4. 更新并安装 Feeds

```bash
./scripts/feeds update -a
./scripts/feeds install -a
```

### 5. 配置编译选项

使用 `make menuconfig` 选择目标芯片平台、机型（例如 MediaTek ARM -> Filogic 8x0 -> `ClawWiFi M3000-v1`）以及所需软件包：

```bash
make menuconfig
```

* **Target System / Target Profile**：选择您的目标设备型号。
* **ChaWRT 软件包与 LuCI**：按需勾选 `default-settings`、`luci-app-clawwrt`、`xdns-bpf`、`xkcptun`、`xfrpc`、`apfree-wifidog` 等组件。

### 6. 编译固件

```bash
make -j"$(nproc)"
```

### 7. 固件输出与首次登录

1. 编译产物位于 `bin/targets/<target>/<subtarget>/` 目录（例如 `bin/targets/mediatek/filogic/`）。
2. 刷机重启后，通过网线或默认无线信号（存在无线射频的机型为 `chawrt-2.4G` / `chawrt-5G`）访问管理地址 `http://192.168.8.1`。
3. 本版本已切换至 **`apk`** 包管理器（取代旧版 `opkg`），首次登录后请立即设置 `root` 强密码并开启无线加密。
