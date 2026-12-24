#!/usr/bin/env bash
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

# What a job needs of a bare debian:testing image before anything else runs. It runs as root, sudo being one of the
# things it installs.

set -euo pipefail

if [ "$(. /etc/os-release && echo "$ID")" != debian ]; then
        echo "not a Debian container; nothing to prepare"
        exit 0
fi

export DEBIAN_FRONTEND=noninteractive
echo 'Acquire::Retries "5";' > /etc/apt/apt.conf.d/99-retries
packages=(
        ca-certificates curl gnupg wget                  # the install actions' downloads
        git sudo                                         # the checkout action's clone, and every apt call after this one
        file jq make ninja-build patch perl pkg-config   # the builds, vcpkg's ports among them
        python3 python3-pip python3-venv                 # the actions' own scripts
        tar unzip xz-utils zip zstd                      # vcpkg's archives and the cache action's
)
for i in 1 2 3; do
        if timeout --kill-after=30s 10m apt-get update \
                && timeout --kill-after=30s 20m apt-get install -y --no-install-recommends "${packages[@]}"; then
                break
        fi
        if [ "$i" -eq 3 ]; then
                echo "::error::could not install the container's tools"
                exit 1
        fi
        sleep $((i * 10))
done

# The runner images' locale. An image sets none, and a program printing non-ASCII then sees plain C.
echo "LANG=C.UTF-8" >> "${GITHUB_ENV:-/dev/null}"
# The runner mounts the checkout under another user's ownership, which git refuses to read otherwise.
if [ -n "${GITHUB_WORKSPACE:-}" ]; then git config --system --add safe.directory "$GITHUB_WORKSPACE"; fi
