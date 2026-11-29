#!/bin/sh
# Runs inside the Linux wheel container, including on emulated architectures.
set -eu

# Rustup does not ship these 32-bit musl host toolchains. Alpine does.
if [ -f /etc/alpine-release ]; then
    case "$(apk --print-arch)" in
        x86|armv7)
            apk add --no-cache cargo
            exit
            ;;
    esac
fi

installer=$(mktemp)
trap 'rm -f "$installer"' EXIT
curl -fsSL https://sh.rustup.rs -o "$installer"
sh "$installer" -y --profile minimal --default-toolchain "${RUST_VERSION:?}" --no-modify-path
