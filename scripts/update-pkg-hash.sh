#!/bin/bash

set -e
set -o pipefail

# pwd -P matches realpath below. A logical pwd keeps /home/liudf/Windows
# while realpath resolves it to /media/windows, so feed Makefiles look outside TOPDIR.
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd -P)
TOPDIR=$(cd "$SCRIPT_DIR/.." && pwd -P)

DEFAULT_PACKAGES=(
  "package/feeds/packages/xfrpc/Makefile"
  "package/feeds/packages/apfree-wifidog/Makefile"
  "package/feeds/packages/kcptun/Makefile"
)

extract_var() {
  local var_name="$1"
  local makefile_path="$2"
  grep -E "^${var_name}[[:space:]]*(:)?=" "$makefile_path" |
    head -n1 |
    sed -E "s/^${var_name}[[:space:]]*(:)?=[[:space:]]*//"
}

resolve_make_vars() {
  local value="$1"
  local makefile_path="$2"
  local pkg_name pkg_version pkg_source_version pkg_source_date
  pkg_name=$(extract_var "PKG_NAME" "$makefile_path")
  pkg_version=$(extract_var "PKG_VERSION" "$makefile_path")
  pkg_source_version=$(extract_var "PKG_SOURCE_VERSION" "$makefile_path")
  pkg_source_date=$(extract_var "PKG_SOURCE_DATE" "$makefile_path")

  echo "$value" |
    sed "s|\\\$(PKG_NAME)|$pkg_name|g" |
    sed "s|\\\$(PKG_VERSION)|$pkg_version|g" |
    sed "s|\\\$(PKG_SOURCE_VERSION)|$pkg_source_version|g" |
    sed "s|\\\$(PKG_SOURCE_DATE)|$pkg_source_date|g" |
    sed "s|\${PKG_NAME}|$pkg_name|g" |
    sed "s|\${PKG_VERSION}|$pkg_version|g" |
    sed "s|\${PKG_SOURCE_VERSION}|$pkg_source_version|g" |
    sed "s|\${PKG_SOURCE_DATE}|$pkg_source_date|g"
}

snapshot_dl() {
  local dl_dir="$1"
  [ -d "$dl_dir" ] || return 0
  find "$dl_dir" -maxdepth 1 -type f -printf '%f\n' |
    sort |
    while IFS= read -r file; do
      sha256sum "$dl_dir/$file" | awk '{print $1 "  " $2}'
    done
}

usage() {
  echo "Usage: $0 [/path/to/Makefile]"
  echo "  - If no Makefile is specified, update default packages"
  echo "  - If a Makefile is specified, update only that package"
  exit 1
}

update_pkg_hash() {
  local makefile_input="$1"
  local makefile_path pkg_name pkg_source pkg_source_proto
  local pkg_hash_var pkg_hash new_hash source_candidate package_target
  local dl_dir="$TOPDIR/dl"
  local before_file after_file

  if [[ "$makefile_input" == /* ]]; then
    makefile_path=$(realpath -m "$makefile_input")
  else
    makefile_path=$(realpath -m "$TOPDIR/$makefile_input")
  fi

  echo "=============================================="
  echo "Processing Makefile: $makefile_path"

  if [ ! -f "$makefile_path" ]; then
    echo "Error: Makefile not found at '$makefile_path'. Skipping."
    return 1
  fi

  pkg_name=$(extract_var "PKG_NAME" "$makefile_path")
  pkg_source_proto=$(extract_var "PKG_SOURCE_PROTO" "$makefile_path")
  pkg_source=$(extract_var "PKG_SOURCE" "$makefile_path")

  if grep -qE '^PKG_MIRROR_HASH[[:space:]]*(:)?=' "$makefile_path"; then
    pkg_hash_var="PKG_MIRROR_HASH"
  elif grep -qE '^PKG_HASH[[:space:]]*(:)?=' "$makefile_path"; then
    pkg_hash_var="PKG_HASH"
  else
    echo "Error: Neither PKG_MIRROR_HASH nor PKG_HASH exists."
    return 1
  fi

  pkg_hash=$(extract_var "$pkg_hash_var" "$makefile_path")
  if [ -z "$pkg_name" ] || [ -z "$pkg_hash" ]; then
    echo "Error: Failed to extract PKG_NAME or $pkg_hash_var."
    return 1
  fi

  echo "Package: $pkg_name"
  echo "Hash variable: $pkg_hash_var"
  echo "Source protocol: ${pkg_source_proto:-default}"

  mkdir -p "$dl_dir"
  before_file=$(mktemp)
  after_file=$(mktemp)
  snapshot_dl "$dl_dir" >"$before_file"

  case "$makefile_path" in
    "$TOPDIR"/*)
      package_dir=${makefile_path%/Makefile}
      package_dir=${package_dir#"$TOPDIR/"}
      if [[ "$package_dir" == feeds/* ]]; then
        package_target="package/feeds/packages/$pkg_name/download"
      elif [[ "$package_dir" == package/* ]]; then
        package_target="$package_dir/download"
      else
        package_target="package/$package_dir/download"
      fi
      ;;
    *)
      ;;
  esac

  if [ -z "${package_target:-}" ]; then
    echo "Error: Makefile is outside the OpenWrt source tree."
    rm -f "$before_file" "$after_file"
    rm -f "$make_output"
    return 1
  fi

  echo "Running native OpenWrt download: make $package_target V=s"
  make_status=0
  make_output=$(mktemp)
  make_output_text=$(make -C "$TOPDIR" "$package_target" V=s 2>&1) || make_status=$?
  printf '%s\n' "$make_output_text" | tee "$make_output" >/dev/null

  snapshot_dl "$dl_dir" >"$after_file"

  hash_override=""
  if [ "$make_status" -ne 0 ]; then
    hash_override=$(
      grep -oE 'got [0-9a-f]{64}' "$make_output" |
      sed -E 's/^got //' |
      tail -n1
    )
  fi

  source_candidate=""
  if [ -n "$pkg_source" ]; then
    pkg_source=$(resolve_make_vars "$pkg_source" "$makefile_path")
    if [ -f "$dl_dir/$pkg_source" ]; then
      source_candidate="$dl_dir/$pkg_source"
    fi
  fi

  if [ -z "$source_candidate" ]; then
    source_candidate=$(
      comm -13 <(sort "$before_file") <(sort "$after_file") |
        awk 'NF {print $NF}' |
        head -n1
    )
  fi

  if [ -z "$source_candidate" ]; then
    pkg_source_version=$(extract_var "PKG_SOURCE_VERSION" "$makefile_path")
    pkg_source_date=$(extract_var "PKG_SOURCE_DATE" "$makefile_path")
    # OpenWrt names git snapshots <name>-<date>~<8 hex>.tar.zst. The full
    # PKG_SOURCE_VERSION is not in the filename. Sorting every *name*.tar.zst
    # picks the oldest archive (for xkcptun, 2026.10.25~e5ec5ed7).
    if [ "$pkg_source_proto" = "git" ] && [ -n "$pkg_source_version" ]; then
      short_version=$(printf '%s' "$pkg_source_version" | cut -c1-8)
      name_glob="$pkg_name-*"
      if [ -n "$pkg_source_date" ]; then
        name_glob="$pkg_name-${pkg_source_date}~${short_version}.tar.zst"
      else
        name_glob="$pkg_name-*~${short_version}.tar.zst"
      fi
      source_candidate=$(
        find "$dl_dir" -maxdepth 1 -type f -name "$name_glob" |
          sort |
          tail -n1
      )
    elif [ -n "$pkg_source_version" ]; then
      source_candidate=$(
        find "$dl_dir" -maxdepth 1 -type f -name "*${pkg_source_version}*" |
          sort |
          tail -n1
      )
    fi
  fi

  if [ -z "$source_candidate" ] && [ "$make_status" -eq 0 ]; then
    source_candidate=$(
      find "$dl_dir" -maxdepth 1 -type f \
        -printf '%T@ %p\n' |
        sort -nr |
        head -n1 |
        cut -d' ' -f2-
    )
  fi

  rm -f "$before_file" "$after_file"

  if [ -n "$hash_override" ]; then
    new_hash=$hash_override
    echo "Source hash from OpenWrt mismatch report"
  else
    if [ -z "$source_candidate" ] || [ ! -f "$source_candidate" ]; then
      echo "Error: Could not locate the downloaded source archive."
      return 1
    fi
    new_hash=$(sha256sum "$source_candidate" | awk '{print $1}')
    echo "Source archive: $source_candidate"
  fi
  echo "Current Hash: $pkg_hash"
  echo "Computed Hash: $new_hash"

  if [ "$new_hash" != "$pkg_hash" ]; then
    if sed -i -E "s|^${pkg_hash_var}[[:space:]]*(:)?=[[:space:]]*[^[:space:]#]*|${pkg_hash_var}:=${new_hash}|" "$makefile_path"; then
      echo "$pkg_hash_var has been updated to: $new_hash"
    else
      echo "Error: Failed to update $pkg_hash_var."
      return 1
    fi
  else
    echo "$pkg_hash_var is already correct. No update needed."
  fi

  return 0
}

if [ "$#" -eq 0 ]; then
  echo "No Makefile specified, updating default packages..."
  failed=()
  for makefile in "${DEFAULT_PACKAGES[@]}"; do
    update_pkg_hash "$makefile" || failed+=("$makefile")
  done
  if [ ${#failed[@]} -gt 0 ]; then
    echo "=============================================="
    echo "WARNING: The following packages failed to update:"
    printf '  - %s\n' "${failed[@]}"
    exit 1
  fi
elif [ "$#" -eq 1 ]; then
  if [ "$1" == "-h" ] || [ "$1" == "--help" ]; then
    usage
  fi
  update_pkg_hash "$1" || exit 1
else
  echo "Error: Too many arguments."
  usage
fi
