#!/usr/bin/env bash

#
# Collect the raw data for the weekly test into a data directory.
#
# The raw files needed are those of weekly/manifest.yaml (each camera has its
# own visits). They are found in the telescope data directory
# (RAWROOT/YYYY-MM-DD/{sps,ramps,pfsConfig}), using the visit dates in
# weekly/run31-visits.txt (and the days either side), and copied with their
# original names. Files already present are not copied again, so an
# interrupted run can be resumed. The NIR darks are collected separately,
# with weekly/fetchNirDarks.py. Finally, write SHA256SUMS for the data.
#
# Requires pfs_pipe2d to be set up (for pfsManifest.py).
#

set -eo pipefail

HERE=$(unset CDPATH && cd "$(dirname "$0")" && pwd)
RAWROOT=/data/raw
MANIFEST="$HERE/manifest.yaml"
VISITS="$HERE/run31-visits.txt"
SUMS_ONLY=false

usage() {
    cat >&2 <<EOF
Collect the raw data for the weekly test

Usage: $0 [-r RAWROOT] [-m MANIFEST] [-v VISITS] [-c] DATADIR

    -r RAWROOT  : telescope data directory (default: $RAWROOT)
    -m MANIFEST : weekly manifest (default: $MANIFEST)
    -v VISITS   : file with lines of "VISIT YYYY-MM-DD" (default: $VISITS)
    -c          : only write the checksums (DATADIR/SHA256SUMS)
    DATADIR     : directory for the data
EOF
    exit 1
}

while getopts ":chm:r:v:" opt; do
    case "${opt}" in
        c) SUMS_ONLY=true ;;
        m) MANIFEST=${OPTARG} ;;
        r) RAWROOT=${OPTARG} ;;
        v) VISITS=${OPTARG} ;;
        h | *) usage ;;
    esac
done
shift $((OPTIND-1))
DATADIR=$1
if [[ -z "$DATADIR" || $# -ne 1 ]]; then
    usage
fi

mkdir -p "$DATADIR"
DATADIR=$(cd "$DATADIR" && pwd)
export PFS_WEEKLY_DATA_DIR="$DATADIR"

# Print date $1 shifted by $2 days (GNU or BSD date)
shiftDate() {
    date -d "$1 $2 day" +%Y-%m-%d 2>/dev/null || date -j -v"${2}d" -f %Y-%m-%d "$1" +%Y-%m-%d
}

# Print the date of a visit's exposure sequence
visitDate() {
    awk -v visit="$1" '$1 == visit { print $2; exit }' "$VISITS"
}

# Copy a file (named by its destination) from the telescope data directory
# Usage: collect DEST SUBDIR VISIT
collect() {
    local dest=$1 subdir=$2 visit=$3 name day dd
    name=$(basename "$dest")
    [[ -e "$dest" ]] && return 0
    day=$(visitDate "$visit")
    [[ -n "$day" ]] || { echo "No date for visit $visit in $VISITS" >&2; return 1; }
    for dd in "$day" "$(shiftDate "$day" -1)" "$(shiftDate "$day" +1)"; do
        if [[ -e "$RAWROOT/$dd/$subdir/$name" ]]; then
            mkdir -p "$(dirname "$dest")"
            cp -p "$RAWROOT/$dd/$subdir/$name" "$dest"
            return 0
        fi
    done
    echo "Missing: $name (visit $visit, near $day)" >&2
    return 1
}

if ! $SUMS_ONLY; then
    missing=0
    files=$(pfsManifest.py "$MANIFEST" rawFiles)
    while read -r path; do
        name=$(basename "$path")
        visit=$((10#${name:4:6}))
        case $name in
            PFSB*) subdir=ramps ;;
            *) subdir=sps ;;
        esac
        collect "$path" "$subdir" "$visit" || missing=$((missing + 1))
    done <<< "$files"

    pfsConfigDir=$(pfsManifest.py "$MANIFEST" path raw.pfsConfig)
    mkdir -p "$pfsConfigDir"
    shopt -s nullglob
    for visit in $(awk '!/^#/ && NF { print $1 }' "$VISITS"); do
        found=
        configs=("$pfsConfigDir"/pfsConfig-0x*-"$(printf %06d "$visit")".fits)
        [[ ${#configs[@]} -gt 0 ]] && continue
        day=$(visitDate "$visit")
        for dd in "$day" "$(shiftDate "$day" -1)" "$(shiftDate "$day" +1)"; do
            configs=("$RAWROOT/$dd/pfsConfig/pfsConfig-0x"*"-$(printf %06d "$visit").fits")
            if [[ ${#configs[@]} -gt 0 ]]; then
                cp -p "${configs[@]}" "$pfsConfigDir/"
                found=yes
                break
            fi
        done
        if [[ -z "$found" ]]; then
            echo "Missing: pfsConfig for visit $visit (near $day)" >&2
            missing=$((missing + 1))
        fi
    done
    [[ $missing -eq 0 ]] || { echo "ERROR: $missing file(s) missing" >&2; exit 1; }
fi

# Checksums of everything (but the checksums)
(
    cd "$DATADIR"
    if command -v sha256sum >/dev/null; then
        find . -type f ! -name SHA256SUMS | sort | xargs sha256sum > SHA256SUMS
    else
        find . -type f ! -name SHA256SUMS | sort | xargs shasum -a 256 > SHA256SUMS
    fi
)
echo "Wrote $DATADIR/SHA256SUMS"
du -sh "$DATADIR"/raw/* "$DATADIR"/calibs 2>/dev/null || true
pfsManifest.py "$MANIFEST" validate || true
