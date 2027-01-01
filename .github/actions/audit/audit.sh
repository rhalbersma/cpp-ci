#!/usr/bin/env bash
#          Copyright Rein Halbersma 2026.
# Distributed under the Boost Software License, Version 1.0.
#    (See accompanying file LICENSE_1_0.txt or copy at
#          http://www.boost.org/LICENSE_1_0.txt)

# The audit, in the caller's checkout as the working directory: the caller's own check where RUN gives one, then the
# stubs against .github/cpp-ci.toml, the include comments, the qualified ranges::, and the layering against LAYERING,
# by default tools/layering.toml, or none for a repository without headers to layer. Every check runs, and the script
# fails if any did. The Audit action and ci_local.py both run it, so a local audit is the one CI runs.
#
#   RUN='python3 -I tools/audit.py' LAYERING=tools/layering.toml audit.sh

set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
status=0
check() {
        local title="$1"
        shift
        if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::group::${title}"; else echo "== ${title}"; fi
        "$@" || status=1
        if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::endgroup::"; fi
}
if [ -n "${RUN:-}" ]; then
        check "The caller's own check: ${RUN}" bash -c "${RUN}"
fi
check "The stubs render from .github/cpp-ci.toml" python3 -I "${here}/stubs.py"
check "Every name an include comment lists is used" python3 -I "${here}/include_comments.py"
check "Every ranges:: says whose ranges it means" python3 -I "${here}/qualified_ranges.py"
if [ "${LAYERING:-}" != none ]; then
        check "The headers are layered" python3 -I "${here}/../layering/layering.py" "${LAYERING:-tools/layering.toml}"
fi
exit "${status}"
