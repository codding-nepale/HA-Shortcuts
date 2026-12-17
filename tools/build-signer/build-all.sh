#!/usr/bin/env bash
# Builds the signer for every architecture Home Assistant runs on, and
# drops the binaries where the integration looks for them.
#
# There is no CI behind this on purpose: the binaries live in the
# repository, built here, so that installing the integration needs
# nothing but the files it ships with.
#
# Run from the repository root:
#   ./tools/build-signer/build-all.sh            # every architecture
#   ./tools/build-signer/build-all.sh armv7 i386 # only those named
#
# Cross-building uses QEMU through binfmt. If a target fails with
# "exec format error", register the emulators once:
#   docker run --privileged --rm tonistiigi/binfmt --install all
set -euo pipefail

cd "$(dirname "$0")/../.."
destination="custom_components/ios_shortcuts/bin"
mkdir -p "$destination"

# Home Assistant's architecture names on the left, Docker's on the
# right. The names differ, and the integration looks the binary up by
# the Home Assistant one.
targets=(
    "amd64:linux/amd64"
    "aarch64:linux/arm64"
    "armv7:linux/arm/v7"
    "armhf:linux/arm/v6"
    "i386:linux/386"
)

# Naming architectures on the command line builds only those. Handy
# when one of them failed and the others are already in place.
if [ $# -gt 0 ]; then
    wanted=()
    for name in "$@"; do
        match=""
        for target in "${targets[@]}"; do
            [ "${target%%:*}" = "$name" ] && match="$target"
        done
        if [ -z "$match" ]; then
            echo "unknown architecture: $name" >&2
            echo "known: ${targets[*]%%:*}" >&2
            exit 2
        fi
        wanted+=("$match")
    done
    targets=("${wanted[@]}")
fi

built=()
failed=()

for target in "${targets[@]}"; do
    arch="${target%%:*}"
    platform="${target#*:}"
    image="shortcut-signer-$arch"

    echo "=== $arch ($platform) ==="
    if ! docker build --platform "$platform" -t "$image" \
            tools/build-signer > "/tmp/shortcut-signer-$arch.log" 2>&1; then
        echo "   build failed, see /tmp/shortcut-signer-$arch.log"
        failed+=("$arch")
        continue
    fi

    # The image prints the binary on stdout; capture it to a file
    # rather than copying it out of a running container.
    if ! docker run --rm --platform "$platform" "$image" \
            > "$destination/shortcut-sign-$arch" 2>/dev/null; then
        echo "   could not read the binary out of the image"
        rm -f "$destination/shortcut-sign-$arch"
        failed+=("$arch")
        continue
    fi

    chmod +x "$destination/shortcut-sign-$arch"
    size=$(stat -c %s "$destination/shortcut-sign-$arch")
    if [ "$size" -lt 100000 ]; then
        echo "   binary looks truncated ($size bytes)"
        failed+=("$arch")
        continue
    fi
    echo "   $size bytes"
    built+=("$arch")
done

echo
echo "built:  ${built[*]:-none}"
echo "failed: ${failed[*]:-none}"
[ ${#failed[@]} -eq 0 ]
