#!/usr/bin/env bash
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

# Put a CMake at or above a floor on PATH: the one already there when it is new enough, else the distribution's own,
# else Kitware's apt archive on Ubuntu, else one Kitware release, pinned by version and SHA-256. That last route is
# Windows' only one, and Linux' when apt.kitware.com is down. The action beside this script runs it with its inputs as
# the environment below; anything else can run it the same way.
#
#   MINIMUM  the lowest acceptable version (default 4.2)
#   SOURCE   auto, or release to go straight to the pinned release, which a self-check exercises (default auto)

set -euo pipefail

MINIMUM="${MINIMUM:-4.2}"
SOURCE="${SOURCE:-auto}"
RUNNER_TEMP="${RUNNER_TEMP:-$(mktemp -d)}"
GITHUB_PATH="${GITHUB_PATH:-/dev/null}"
export DEBIAN_FRONTEND=noninteractive

# Kitware's release and the SHA-256 it publishes for each archive, bumped together by hand.
readonly RELEASE=4.5.2
# A case rather than an associative array, which the bash 3.2 of macOS has not.
sha256_of() {
        case "$1" in
                linux-x86_64.tar.gz) echo 0a00a79ae6bf9f829d9b88a9b1a770db7a5d6fc188cc18cdec698916ec9c257a ;;
                linux-aarch64.tar.gz) echo 293b43e1be5c99147cdbe5eac3b217991df9da70657f45f04bf017d809faf553 ;;
                windows-x86_64.zip) echo 146cb18047db605762c0ac1297fc52236d6d03ac0b866a40bbd680534d96d01d ;;
                windows-arm64.zip) echo 696fd67ef8458fa2884e2f04062045d042be4cd6eff7340bb1103dda5cdeca81 ;;
                *) echo "::error::no pinned CMake for $1" >&2; return 1 ;;
        esac
}

SUDO=""
if command -v sudo > /dev/null; then SUDO="sudo"; fi

# Whether the first dotted version is at least the second, by sort -V, which Windows' Git Bash has too.
at_least() {
        [ "$(printf '%s\n' "$2" "$1" | sort -V | head -1)" = "$2" ]
}

version_of() {
        "$1" --version 2> /dev/null | sed -n 's/^cmake version \([0-9.]*\).*/\1/p' || true
}

# apt's candidate, without the epoch and the packaging suffix; nothing where apt has none.
candidate() {
        apt-cache policy cmake | awk '$1 == "Candidate:" && !printed { print $2; printed = 1 }' | sed 's/^[0-9]*://; s/[^0-9.].*//'
}

apt_install() {
        # Under a time limit: a mirror that stops answering mid-transfer holds apt past its own timeouts.
        $SUDO timeout --kill-after=30s 20m apt-get install -y cmake
}

# A runner image keeps its own CMake in /usr/local/bin, ahead of apt's in /usr/bin, so apt's three programs go in a
# directory of their own at the front of PATH, which leaves the order of everything else alone.
use_apt_cmake() {
        local bin="${RUNNER_TEMP}/cmake-bin"
        mkdir -p "$bin"
        for program in cmake ctest cpack; do ln -sf "/usr/bin/${program}" "${bin}/${program}"; done
        chosen="$bin"
}

from_apt() {
        command -v apt-get > /dev/null || return 1
        # shellcheck source=/dev/null
        . /etc/os-release
        $SUDO timeout --kill-after=30s 10m apt-get update || true
        if ! at_least "$(candidate)" "$MINIMUM"; then
                [ "$ID" = ubuntu ] || [ -n "${UBUNTU_CODENAME:-}" ] || return 1
                local key="${RUNNER_TEMP}/kitware.asc"
                curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 https://apt.kitware.com/keys/kitware-archive-latest.asc -o "$key" || return 1
                # apt reads an armored key where its name ends in .asc.
                $SUDO install -D -m 644 "$key" /usr/share/keyrings/kitware.asc
                echo "deb [signed-by=/usr/share/keyrings/kitware.asc] https://apt.kitware.com/ubuntu/ ${UBUNTU_CODENAME:-$VERSION_CODENAME} main" \
                        | $SUDO tee /etc/apt/sources.list.d/kitware.list > /dev/null
                $SUDO timeout --kill-after=30s 10m apt-get update || true
        fi
        if at_least "$(candidate)" "$MINIMUM" && apt_install; then
                use_apt_cmake
                return 0
        fi
        # A source apt cannot read would fail the next step's update.
        $SUDO rm -f /etc/apt/sources.list.d/kitware.list
        return 1
}

from_release() {
        local system extension machine asset sha256 archive root
        case "$(uname -s)" in
                Linux) system=linux; extension=tar.gz ;;
                MINGW* | MSYS*) system=windows; extension=zip ;;
                *) echo "::error::no pinned CMake for $(uname -s)"; exit 1 ;;
        esac
        machine="$(uname -m)"
        if [ "$system" = windows ]; then
                case "${PROCESSOR_ARCHITEW6432:-${PROCESSOR_ARCHITECTURE:-AMD64}}" in ARM64) machine=arm64 ;; *) machine=x86_64 ;; esac
        fi
        asset="${system}-${machine}.${extension}"
        sha256="$(sha256_of "$asset")"
        root="${RUNNER_TEMP}/cmake-${RELEASE}"
        mkdir -p "$root"
        archive="${root}/cmake.${extension}"
        curl -fsSL --retry 8 --retry-all-errors --retry-delay 5 \
                "https://github.com/Kitware/CMake/releases/download/v${RELEASE}/cmake-${RELEASE}-${asset}" -o "$archive"
        echo "${sha256} *${archive}" | sha256sum --check --quiet -
        # Git Bash has no unzip, and its own tar reads no zip; Windows' tar.exe does. By relative names, which need no
        # conversion between the two path styles.
        if [ "$system" = windows ]; then
                (cd "$root" && "$(cygpath -u "$SYSTEMROOT")/System32/tar.exe" -xf "cmake.${extension}")
        else
                tar -xzf "$archive" -C "$root"
        fi
        rm "$archive"
        chosen="${root}/cmake-${RELEASE}-${system}-${machine}/bin"
}

present="$(version_of cmake)"
chosen=""
if [ "$SOURCE" = auto ] && [ -n "$present" ] && at_least "$present" "$MINIMUM"; then
        echo "cmake ${present} is on PATH already, at or above ${MINIMUM}"
        exit 0
fi
echo "cmake ${present:-none} on PATH; installing one at or above ${MINIMUM}"
if [ "$SOURCE" = release ] || ! from_apt; then
        [ "$SOURCE" = release ] || ! command -v apt-get > /dev/null || echo "::warning::no cmake ${MINIMUM} from apt; taking Kitware's ${RELEASE} release"
        from_release
fi

installed="$(version_of "${chosen}/cmake")"
if [ -z "$installed" ] || ! at_least "$installed" "$MINIMUM"; then
        echo "::error::installed cmake ${installed:-none}, below ${MINIMUM}"
        exit 1
fi
# The runner reads GITHUB_PATH as native paths.
if command -v cygpath > /dev/null; then chosen="$(cygpath -w "$chosen")"; fi
echo "$chosen" >> "$GITHUB_PATH"
echo "cmake ${installed} in ${chosen}"
