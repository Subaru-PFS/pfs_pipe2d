#!/usr/bin/env bash

#
# Run the weekly test: the integration test driver (bin/pfs_integration_test.sh)
# on the weekly's larger set of real data (weekly/manifest.yaml: Run 30,
# spectrographs 1 and 3, arms b, r, m, n). The data aren't in git: they're in
# a directory made by weekly/collectWeeklyData.sh. See doc/testing.md.
#

set -eo pipefail

HERE=$(unset CDPATH && cd "$(dirname "$0")" && pwd)
# shellcheck source=../etc/stepState.sh
source "$HERE/../etc/stepState.sh"  # For resumeCommandLine
# The driver prints this, to resume after a failure
export PFS_PIPE2D_RESUME_COMMAND
PFS_PIPE2D_RESUME_COMMAND=$(resumeCommandLine "$0" "$@")
DATADIR=${PFS_WEEKLY_DATA_DIR:-}  # Directory with the data
RERUN="weekly"  # Rerun name
CORES=16  # Cores for the foreground steps
BG_CORES=4  # Cores for each background step
MAX_BG=2  # Maximum number of background steps at once
VERIFY=false  # Verify the checksums of the data?
DRIVER_ARGS=()  # Further arguments for the driver

usage() {
    cat >&2 <<EOF
Run the PFS 2D pipeline weekly test

Usage: $0 [-d DATADIR] [-r RERUN] [-j CORES] [-J CORES] [-K NUM] [-W SECONDS]
          [-s STEPS] [-R] [-V] [-S] [-F] [-T] [-P] WORKDIR

    -d DATADIR  : directory with the weekly data
                  (default: \$PFS_WEEKLY_DATA_DIR${DATADIR:+: $DATADIR})
    -r RERUN    : rerun name (default: $RERUN)
    -j CORES    : cores for the foreground steps (default: $CORES)
    -J CORES    : cores for each background step (default: $BG_CORES)
    -K NUM      : maximum number of background steps at once (default: $MAX_BG)
    -W SECONDS  : wall time above which the checks WARN
                  (default: the manifest's checks.maxWallTime)
    -s STEPS    : comma-separated list of steps to run (default: all;
                  see pfs_integration_test.sh -h)
    -R          : resume: run only the steps that aren't current (as for
                  pfs_integration_test.sh; a failed run prints the command)
    -V          : verify the checksums of the data (DATADIR/SHA256SUMS) first
    -S, -F, -T, -P : as for pfs_integration_test.sh (serial, no forkserver,
                  no checks, profile)
    WORKDIR     : directory in which to work

The foreground uses up to CORES processes, and the background up to
CORES x NUM more (plus the bootstrap, which runs NUM cameras at once with
CORES each).
EOF
    exit 1
}

die() {
    echo "ERROR: $*" >&2
    exit 1
}

while getopts ":d:FhJ:j:K:PRr:Ss:TVW:" opt; do
    case "${opt}" in
        d) DATADIR=${OPTARG} ;;
        r) RERUN=${OPTARG} ;;
        j) CORES=${OPTARG} ;;
        J) BG_CORES=${OPTARG} ;;
        K) MAX_BG=${OPTARG} ;;
        W) DRIVER_ARGS+=(-W "${OPTARG}") ;;
        s) DRIVER_ARGS+=(-s "${OPTARG}") ;;
        V) VERIFY=true ;;
        R | S | F | T | P) DRIVER_ARGS+=("-${opt}") ;;
        h | *) usage ;;
    esac
done
shift $((OPTIND-1))
WORKDIR=$1
if [[ -z "$WORKDIR" || $# -ne 1 ]]; then
    usage
fi

[[ -n "$DATADIR" ]] || die "No data directory: use -d or set PFS_WEEKLY_DATA_DIR"
[[ -d "$DATADIR" ]] || die "Data directory $DATADIR does not exist"
DATADIR=$(cd "$DATADIR" && pwd)

if $VERIFY; then
    [[ -f "$DATADIR/SHA256SUMS" ]] || die "No checksums in $DATADIR/SHA256SUMS"
    echo "Verifying the checksums of the data in $DATADIR ..."
    if command -v sha256sum >/dev/null; then
        (cd "$DATADIR" && sha256sum --check --quiet SHA256SUMS) || die "Data in $DATADIR are corrupt"
    else
        (cd "$DATADIR" && shasum -a 256 --check --quiet SHA256SUMS) || die "Data in $DATADIR are corrupt"
    fi
fi

# The manifest refers to the data through this variable
export PFS_WEEKLY_DATA_DIR="$DATADIR"

exec "$HERE/../bin/pfs_integration_test.sh" -m "$HERE/manifest.yaml" -d WEEKLY -r "$RERUN" \
    -j "$CORES" -J "$BG_CORES" -K "$MAX_BG" "${DRIVER_ARGS[@]}" "$WORKDIR"
