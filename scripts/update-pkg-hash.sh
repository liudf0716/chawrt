#!/bin/sh

set -e
unset CDPATH

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TOPDIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

ACTIVE_BACKUP=""
ACTIVE_TARGET=""

cleanup_backup() {
    if [ -n "$ACTIVE_BACKUP" ] && [ -f "$ACTIVE_BACKUP" ] && [ -n "$ACTIVE_TARGET" ]; then
        mv -f "$ACTIVE_BACKUP" "$ACTIVE_TARGET" 2>/dev/null || true
    fi
    ACTIVE_BACKUP=""
    ACTIVE_TARGET=""
}

trap cleanup_backup INT TERM HUP EXIT

# Extract a variable value from a Makefile
extract_var() {
    var_name="$1"
    makefile_path="$2"
    grep -E "^[[:space:]]*${var_name}([[:space:]]*[:?]?=)[[:space:]]*" "$makefile_path" 2>/dev/null \
        | head -n1 \
        | sed -E "s/^[[:space:]]*${var_name}([[:space:]]*[:?]?=)[[:space:]]*//; s/[[:space:]]+$//" || true
}

# Default ChaWRT packages to update when no arguments are provided
DEFAULT_PACKAGES="
package/feeds/packages/xfrpc/Makefile
package/feeds/packages/apfree-wifidog/Makefile
package/feeds/packages/xkcptun/Makefile
package/feeds/packages/xdns-bpf/Makefile
"

usage() {
    code="${1:-1}"
    echo "Usage: $0 [/path/to/Makefile]"
    echo "  - If no Makefile is specified, updates hashes for default ChaWRT packages"
    echo "  - Supports both tarball (PKG_HASH) and git (PKG_MIRROR_HASH) packages via OpenWrt FIXUP=1"
    exit "$code"
}

resolve_real_file() {
    target_file="$1"
    if command -v readlink >/dev/null 2>&1; then
        resolved=$(readlink -f "$target_file" 2>/dev/null || true)
        if [ -n "$resolved" ]; then
            printf '%s\n' "$resolved"
            return 0
        fi
    fi
    phys_dir="$(cd -P "$(dirname "$target_file")" && pwd)"
    printf '%s/%s\n' "$phys_dir" "$(basename "$target_file")"
}

update_pkg_hash() {
    makefile_path="$1"
    echo "=============================================="
    echo "Processing Makefile: $makefile_path"

    if [ -z "$makefile_path" ]; then
        echo "Error: Makefile path is empty."
        return 1
    fi

    if [ ! -f "$makefile_path" ]; then
        if [ -f "${TOPDIR}/${makefile_path}" ]; then
            makefile_path="${TOPDIR}/${makefile_path}"
        else
            echo "Error: Makefile not found at '$makefile_path'. Skipping."
            return 1
        fi
    fi

    abs_dir="$(cd "$(dirname "$makefile_path")" && pwd)"
    makefile_path="${abs_dir}/$(basename "$makefile_path")"
    real_makefile="$(resolve_real_file "$makefile_path")"

    pkg_name=$(extract_var "PKG_NAME" "$real_makefile")
    pkg_dir_name="$(basename "$abs_dir")"
    pkg_rel="${makefile_path#"$TOPDIR"/}"
    pkg_rel="${pkg_rel#./}"
    pkg_rel="${pkg_rel%/Makefile}"

    pkg_target=""
    case "$pkg_rel" in
        package/*)
            pkg_target="$pkg_rel"
            ;;
        *)
            if [ -z "$pkg_name" ]; then
                echo "Error: Failed to extract PKG_NAME from '$makefile_path'."
                return 1
            fi
            for feed_cand in \
                "${TOPDIR}"/package/feeds/*/"${pkg_dir_name}" \
                "${TOPDIR}"/package/*/"${pkg_dir_name}" \
                "${TOPDIR}"/package/*/*/"${pkg_dir_name}"; do
                if [ -f "${feed_cand}/Makefile" ]; then
                    pkg_target="${feed_cand#"$TOPDIR"/}"
                    break
                fi
            done
            if [ -z "$pkg_target" ]; then
                if [ -n "$pkg_dir_name" ] && [ "$pkg_dir_name" != "." ]; then
                    pkg_target="package/${pkg_dir_name}"
                else
                    pkg_target="package/${pkg_name}"
                fi
            fi
            ;;
    esac

    has_hash_var=0
    if grep -Eq '^[[:space:]]*(PKG_HASH|PKG_MIRROR_HASH)[[:space:]]*[:?]?=[^$]*$' "$real_makefile"; then
        has_hash_var=1
        ACTIVE_TARGET="$real_makefile"
        ACTIVE_BACKUP="${real_makefile}.hashbak.$$"
        cp -p "$real_makefile" "$ACTIVE_BACKUP"
        awk '
            /^[[:space:]]*(PKG_HASH|PKG_MIRROR_HASH)[[:space:]]*[:?]?=/ && $0 !~ /\$/ {
                sub(/[[:space:]]*[:?]?=.*/, ":=skip")
            }
            { print }
        ' "$ACTIVE_BACKUP" > "${real_makefile}.hashtmp.$$"
        mv -f "${real_makefile}.hashtmp.$$" "$real_makefile"
    fi

    echo "Package: ${pkg_name:-$pkg_target} (target: $pkg_target)"
    if ! make -C "$TOPDIR" "${pkg_target}/download" "${pkg_target}/check" FIXUP=1; then
        echo "Error: Failed to download/fixup hash for '$pkg_target'."
        cleanup_backup
        return 1
    fi

    if [ "$has_hash_var" -eq 1 ]; then
        if grep -Eq '^[[:space:]]*(PKG_HASH|PKG_MIRROR_HASH)[[:space:]]*:?=[[:space:]]*skip([[:space:]]|$)' "$real_makefile" || \
           ! grep -Eq '^[[:space:]]*(PKG_HASH|PKG_MIRROR_HASH)[[:space:]]*:?=[[:space:]]*[0-9a-fA-F]{64}([[:space:]]|$)' "$real_makefile"; then
            echo "Error: FIXUP=1 did not populate a valid SHA256 hash in '$makefile_path'."
            cleanup_backup
            return 1
        fi
        rm -f "$ACTIVE_BACKUP"
        ACTIVE_BACKUP=""
        ACTIVE_TARGET=""
    fi

    echo "Makefile hash check/fixup completed."
    return 0
}

if [ "$#" -eq 0 ]; then
    echo "No Makefile specified, updating default ChaWRT packages..."
    failed_updates=""

    for makefile in $DEFAULT_PACKAGES; do
        if ! update_pkg_hash "$makefile"; then
            failed_updates="${failed_updates}  - ${makefile}
"
        fi
    done

    if [ -n "$failed_updates" ]; then
        echo "=============================================="
        echo "WARNING: The following packages failed to update:"
        printf '%s' "$failed_updates"
        exit 1
    fi

    echo "=============================================="
    echo "All package hash updates completed successfully."
elif [ "$#" -eq 1 ]; then
    if [ "$1" = "-h" ] || [ "$1" = "--help" ]; then
        usage 0
    fi

    update_pkg_hash "$1" || exit 1
else
    echo "Error: Too many arguments provided."
    usage 1
fi
