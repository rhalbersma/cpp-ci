#!/usr/bin/env bash
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

# The compiler-cache action's steps: "setup" installs ccache and names the cache, "start" marks where this run's use of
# it begins and reports what was restored, "finish" drops what this run did not use and says whether to save.

set -euo pipefail

# The one Windows release, checked against its SHA-256; bumped by hand. Linux and macOS take their package manager's.
WINDOWS_VERSION=4.14.4
WINDOWS_SHA256=e3084bd3660319dd27d561edb95e33a926b11ca1617985ea50ed8a2ec24fe80e

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

is_windows() { [ "${RUNNER_OS:-Linux}" = Windows ]; }

# Three attempts, since every route here is a download.
retry() {
        local i
        for i in 1 2 3; do
                if "$@"; then return 0; fi
                if [ "$i" -lt 3 ]; then sleep $((i * 10)); fi
        done
        echo "::error::failed three times: $*"
        return 1
}

install_windows() {
        local name="ccache-$WINDOWS_VERSION-windows-x86_64" dir
        dir="$(cygpath -u "$RUNNER_TEMP")/ccache-bin"
        mkdir -p "$dir"
        retry curl -fsSL --retry 3 -o "$dir/ccache.zip" \
                "https://github.com/ccache/ccache/releases/download/v$WINDOWS_VERSION/$name.zip"
        echo "$WINDOWS_SHA256 *$dir/ccache.zip" | sha256sum -c -
        # CMake's own extractor, as an image's bash may have no unzip.
        (cd "$dir" && cmake -E tar xf ccache.zip)
        mv -f "$dir/$name/ccache.exe" "$dir/ccache.exe"
        # MSBuild takes no compiler launcher, only another program of the compiler's name, which ccache then stands for.
        mkdir -p "$dir/msbuild"
        cp -f "$dir/ccache.exe" "$dir/msbuild/cl.exe"
        cp -f "$dir/ccache.exe" "$dir/msbuild/clang-cl.exe"
        cygpath -w "$dir" >> "$GITHUB_PATH"
        PATH="$dir:$PATH"
}

install_linux() { sudo apt-get update && sudo apt-get install -y --no-install-recommends ccache; }

install() {
        # Always the pinned one on Windows, whose images may carry an old one inside another package.
        if ! is_windows && command -v ccache > /dev/null; then return 0; fi
        case "${RUNNER_OS:-Linux}" in
                Windows) install_windows ;;
                macOS) retry env HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_CLEANUP=1 brew install --quiet ccache ;;
                *) retry install_linux ;;
        esac
}

# A leg's name as a cache key part: letters, digits, dots, underscores and hyphens.
slug() { printf '%s' "$1" | tr -c 'A-Za-z0-9._-' '-'; }

digest() { printf '%s' "$1" | git hash-object --stdin | cut -c1-12; }

# The forward-slash form of a path, which ccache, CMake and the cache action all read on Windows.
native() { if is_windows; then cygpath -m "$1"; else printf '%s' "$1"; fi; }

setup() {
        if [ -z "${LEG:-}" ]; then
                echo "::error::the compiler-cache action's restore phase needs a leg"
                exit 1
        fi
        install
        command -v ccache
        ccache --version | head -1

        local dir key fresh=false
        dir="$(native "${RUNNER_TEMP:-/tmp}")/ccache"
        mkdir -p "$dir"
        key="ccache-$(slug "$LEG")-$(digest "${FLAGS:-}")-"
        if [ "${READ:-auto}" = auto ] && [ "${GITHUB_REF:-}" = "refs/heads/${DEFAULT_BRANCH:-main}" ]; then fresh=true; fi
        {
                echo "dir=$dir"
                echo "key=$key"
                echo "fresh=$fresh"
        } >> "$GITHUB_OUTPUT"
        {
                echo "COMPILER_CACHE_DIR=$dir"
                echo "COMPILER_CACHE_KEY=$key"
                echo "CCACHE_DIR=$dir"
                # The cache action compresses the whole directory as one archive, which finds the template code that
                # one test's object shares with the next. Compressed one by one, the entries take nearly twice the room.
                echo "CCACHE_NOCOMPRESS=1"
                echo "CCACHE_MAXSIZE=0"
                # What tells one compiler from another. Its version line, as a driver's own bytes and date miss the
                # shared library that Debian's Clang keeps the compiler in; cl.exe has no such option, but its bytes do.
                if is_windows; then
                        echo "CCACHE_COMPILERCHECK=content"
                else
                        echo "CCACHE_COMPILERCHECK=%compiler% --version"
                fi
                echo "CMAKE_C_COMPILER_LAUNCHER=ccache"
                echo "CMAKE_CXX_COMPILER_LAUNCHER=ccache"
                if is_windows; then
                        # Read by the Visual Studio generator's projects alone.
                        echo "ForceImportBeforeCppTargets=$(cygpath -w "$here/ccache.targets")"
                        echo "CcacheMsbuildDir=$(cygpath -w "$RUNNER_TEMP/ccache-bin/msbuild")"
                fi
        } >> "$GITHUB_ENV"
}

start() {
        ccache --zero-stats > /dev/null
        echo "::group::Restored compiler cache"
        ccache --show-stats
        echo "::endgroup::"
        echo "COMPILER_CACHE_START=$(date +%s)" >> "$GITHUB_ENV"
}

# One counter of ccache's machine-readable statistics.
counter() { ccache --print-stats | awk -v name="$1" '$1 == name { print $2 }'; }

finish() {
        local hits misses changed=false
        hits=$(($(counter direct_cache_hit) + $(counter preprocessed_cache_hit)))
        misses=$(counter cache_miss)
        ccache --show-stats --verbose
        echo "::notice title=Compiler cache::$hits of $((hits + misses)) compiles came from the cache"
        if [ "$misses" -gt 0 ]; then changed=true; fi
        if [ "$changed" = true ] && [ "${BUILT:-}" = success ]; then
                # What no compile of a whole build touched belongs to an older version of the code.
                ccache --evict-older-than "$(($(date +%s) - COMPILER_CACHE_START + 60))s"
        fi
        {
                echo "changed=$changed"
                echo "hits=$hits"
                echo "misses=$misses"
        } >> "$GITHUB_OUTPUT"
}

case "${1:-}" in
        setup | start | finish) "$1" ;;
        *)
                echo "usage: compiler-cache.sh setup|start|finish" >&2
                exit 2
                ;;
esac
