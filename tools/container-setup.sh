#!/usr/bin/env bash
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

# Inside a bare debian:testing container, as root: runs the scripts of the actions the containerized jobs run, for
# every rung at once, where a job runs them for its own. container.sh calls it with this checkout mounted.
#
#   HOST_CA   a certificate bundle to trust besides Debian's, for a machine behind a proxy with its own (optional)

set -euo pipefail

actions="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.github/actions" && pwd)"
table="${actions}/toolchain/toolchains.json"
# One field of one rung; jq is among what debian-setup.sh installs.
rung() {
        jq -r --arg tier "$2" ".$1[\$tier].$3" "${table}"
}

bash "${actions}/debian-setup/debian-setup.sh"
if [ -n "${HOST_CA:-}" ]; then
        cp "${HOST_CA}" /usr/local/share/ca-certificates/cpp-ci-host.crt
        update-ca-certificates
fi
GITHUB_PATH=/dev/null bash "${actions}/install-cmake/install-cmake.sh"
# In an environment of its own: pip cannot replace the packages Debian's own Python tools bring.
python3 -m venv /opt/gcovr
/opt/gcovr/bin/pip install --quiet --require-hashes -r "${actions}/install-gcovr/requirements.txt"
ln -s /opt/gcovr/bin/gcovr /usr/local/bin/gcovr

# The stable GCC first, since the first install becomes the container's cc and c++. It alone brings the multilib, for
# the -m32 legs.
for tier in stable qualification development; do
        multilib=false
        if [ "${tier}" = stable ] && [ "$(uname -m)" = x86_64 ]; then multilib=true; fi
        VERSION="$(rung gcc "${tier}" version)" TRUNK="$(rung gcc "${tier}" trunk)" MULTILIB="${multilib}" \
                bash "${actions}/install-gcc/install-gcc.sh"
done
for tier in stable qualification development; do
        VERSION="$(rung clang "${tier}" version)" LLVM_SUFFIX="$(rung clang "${tier}" llvm_suffix)" TIDY=true \
                bash "${actions}/install-clang/install-clang.sh"
done
apt-get clean
rm -rf /var/lib/apt/lists/*
