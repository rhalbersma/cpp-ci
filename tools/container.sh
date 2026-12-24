#!/usr/bin/env bash
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

# Prints the name of a local Docker image holding what the shared workflows install in their debian:testing container,
# building it first where this machine has none. ci_local.py runs those workflows' legs in it.
#
#   container.sh [--name] [--apt PACKAGE,...]
#
# --name prints the name without building. --apt names Debian packages a caller's manifest asks for, which go in an
# image of their own on top of the shared one. The name carries a digest of the scripts and the table the image is built
# from and the week it was built in: a repin that changes them builds another, and so does the first run of a week,
# since the jobs install Debian testing and LLVM's snapshots as they are that day. An image unused by any container
# and older than two weeks is removed after a build. Everything but the name goes to standard error.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
readonly ROOT
cd "${ROOT}"

# The image gcc.yml's own job names, so the workflows stay the one place that chooses it.
base="$(sed -n 's/^    container: \(debian:[a-z0-9.-]*\)$/\1/p' .github/workflows/gcc.yml)"
: "${base:?no container in .github/workflows/gcc.yml}"
# A proxy that ends TLS itself signs with its own authority, which the machine names here.
ca="${SSL_CERT_FILE:-}"
inputs=(.github/actions/{debian-setup,install-cmake,install-gcc,install-clang}/*.sh .github/actions/install-gcovr/requirements.txt
        .github/actions/toolchain/toolchains.json tools/container-setup.sh)
digest() { sha256sum | cut -c1-12; }
shared="cpp-ci-legs:$(date -u +%G-W%V)-$({ echo "${base}"; cat "${inputs[@]}" ${ca:+"${ca}"}; } | digest)"
name=false
packages=()
while [ $# -gt 0 ]; do
        case "$1" in
                --name) name=true; shift ;;
                --apt) IFS=, read -ra packages <<< "${2:?--apt needs packages}"; shift 2 ;;
                *) echo "usage: $0 [--name] [--apt PACKAGE,...]" >&2; exit 2 ;;
        esac
done
image="${shared}"
[ ${#packages[@]} -eq 0 ] || image="${shared}-$(echo "${packages[*]}" | digest)"
if "${name}"; then
        echo "${image}"
        exit 0
fi

# A cloud session's container has Docker but no init system to start it.
if ! docker info > /dev/null 2>&1 && [ "$(id -u)" -eq 0 ] && [ ! -d /run/systemd/system ] && command -v dockerd > /dev/null; then
        echo "starting dockerd, which logs to /var/log/dockerd.log" >&2
        setsid dockerd > /var/log/dockerd.log 2>&1 < /dev/null &
        for _ in {1..30}; do
                ! docker info > /dev/null 2>&1 || break
                sleep 1
        done
fi
if ! docker info > /dev/null 2>&1; then
        echo "error: no Docker daemon answers, and CI's GCC and libstdc++ legs run in a ${base} container." >&2
        echo "Install Docker and start it, with 'sudo systemctl start docker' or, without systemd, 'sudo dockerd &'," >&2
        echo "or run ci-local.sh --toolchain host for this machine's own compilers, which are not CI's." >&2
        exit 1
fi

have() { docker image inspect "$1" > /dev/null 2>&1; }

# Commits to image $2 what the command in the remaining arguments leaves in a container of image $1. The command runs
# through exec, so that the proxy's address is in no layer or configuration of the image.
extend() {
        local from="$1" to="$2"
        shift 2
        local mounts=(-v "${ROOT}:/cpp-ci:ro")
        [ -z "${ca}" ] || mounts+=(-v "$(realpath "${ca}"):/run/host-ca.crt:ro")
        container="$(docker run -d --network host "${mounts[@]}" "${from}" sleep infinity)"
        docker exec -e HTTPS_PROXY -e https_proxy -e NO_PROXY -e no_proxy ${ca:+-e HOST_CA=/run/host-ca.crt} "${container}" "$@"
        docker commit --change 'CMD ["bash"]' --change 'ENV LANG=C.UTF-8' --change 'LABEL cpp-ci-legs=1' "${container}" "${to}"
        docker rm -f "${container}"
        container=
}

container=
trap '[ -z "${container}" ] || docker rm -f "${container}" > /dev/null 2>&1' EXIT
if ! have "${shared}"; then
        echo "building ${shared} from ${base}, once a week and after a repin; this takes some minutes" >&2
        {
                docker pull --quiet "${base}"
                extend "${base}" "${shared}" bash /cpp-ci/tools/container-setup.sh
                docker image prune --all --force --filter label=cpp-ci-legs --filter until=336h
        } >&2
fi
if ! have "${image}"; then
        echo "adding ${packages[*]} to it as ${image}" >&2
        extend "${shared}" "${image}" bash -c 'apt-get update && apt-get install -y "$@" && apt-get clean' _ "${packages[@]}" >&2
fi
echo "${image}"
