#!/usr/bin/env bash

#
# Exercise the PFS 2D pipeline code on real (Subaru) data.
#
# We run the whole 2D DRP (bias -> ... -> pfsCoadd) on a small subset of real
# data described by a manifest (drp_stella_data/manifest.yaml), run drp_qa on
# the products, and then run pass/fail checks (pfsPipe2dChecks.py). The weekly
# test (weekly/process_weekly.sh) uses this with its own manifest and data.
#
# Everything about the data (visits, cameras, config overrides, certification
# validity window, raw paths) comes from the manifest, via pfsManifest.py.
#
# The work is divided into steps, which can be run individually (-s). Each
# step records its wall time in $PREFIX/timings.tsv and writes its log to
# $PREFIX/logs/<step>.log. Steps off the critical path run in the background
# (see BACKGROUND_GROUPS), unless -S.
#
# Resuming (-R): each step that succeeds records its state in
# $PREFIX/state/<step> (see etc/stepState.sh), and -R runs only the steps that
# aren't current: those that haven't succeeded, those whose manifest sections
# or options have changed, and those downstream of a step that is rerun.
# After a failure, the summary prints the command to resume with.
#
# Rerunning a step: before a step runs, its output collections ($RERUN/<step>
# and their RUN children) are removed from this test's own datastore. Removing
# a RUN collection deletes its datasets, and the registry cascades that
# deletion to their associations in CALIBRATION collections, so the step's
# previously-certified calibs disappear from $CALIB along with the runs. That
# means re-certifying with the same validity window doesn't conflict, and we
# don't need to decertify explicitly (which would risk truncating the validity
# of other calibs, e.g., curated ones). If certification nevertheless finds a
# conflict (e.g., something certified by hand from a collection outside
# $RERUN/), we fail with instructions to decertify. Rerunning a step with -s
# does not rerun the steps that depend on it, but it makes them stale, so a
# subsequent -R reruns them.
#

set -eo pipefail  # Not -u: the eups setup functions reference unset variables

HERE=$(unset CDPATH && cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=../etc/stepState.sh
source "$HERE/../etc/stepState.sh"

# The command to resume with, after a failure (a wrapper, e.g.,
# weekly/process_weekly.sh, gives its own, since that's what the user ran)
RESUME_COMMAND=${PFS_PIPE2D_RESUME_COMMAND:-$(resumeCommandLine "$0" "$@")}
unset PFS_PIPE2D_RESUME_COMMAND

if [[ "$(uname -s)" == Darwin ]]; then
    # System binaries (including /usr/bin/env and /bin/bash) strip DYLD_* on macOS
    if [[ -z "${DYLD_LIBRARY_PATH:-}" ]]; then
        export DYLD_LIBRARY_PATH="${LSST_LIBRARY_PATH:-}"
    fi
fi

# Each drp_qa step (*Qa) follows the step whose products it measures, as soon
# as it can.
ALL_STEPS="repo ingest flat nirCalibs bias dark bootstrap imagePsf detectorMap"
ALL_STEPS+=" fiberProfiles fiberProfilesQa detectorMapQa measureFiberProfiles fiberNorms fiberNormsQa"
ALL_STEPS+=" observing observingQa"
ALL_STEPS+=" science scienceQa export checks"
# Steps whose failure doesn't stop the run (but makes the final status nonzero)
NONFATAL_STEPS="detectorMapQa fiberProfilesQa measureFiberProfiles fiberNormsQa observingQa scienceQa export"
SKIP_STATUS=99  # Exit status a step uses to report that it was skipped

# Steps off the critical path run in the background (unless -S), so they
# overlap the steps that follow them. Each group (comma-separated) runs in
# order in a single background job, started when the driver reaches its first
# step. Nothing downstream reads their products, except as listed by
# 'waitsFor' (below) and the checks, which wait for all of them.
BACKGROUND_GROUPS="flat,nirCalibs fiberProfilesQa detectorMapQa measureFiberProfiles fiberNormsQa"
BACKGROUND_GROUPS+=" observing,observingQa scienceQa"

# Print the background steps that must finish before a step can start
waitsFor() {
    case $1 in
        repo|ingest|flat|nirCalibs|bias|dark) ;;  # bias and dark are CCD-only
        checks) echo "${BACKGROUND_GROUPS//,/ }" ;;
        *) echo flat nirCalibs ;;  # From bootstrap on, ISR applies the fiberFlat (and NIR calibs)
    esac
}

usage() {
    cat >&2 <<EOF
Exercise the PFS 2D pipeline code on real data

Usage: $0 [-b BRANCH] [-r RERUN] [-d DIRNAME] [-j CORES] [-J CORES] [-K NUM]
          [-G] [-m MANIFEST] [-f FRACTION] [-s STEPS] [-R] [-S] [-F] [-T] [-P]
          [-W SECONDS] PREFIX

    -b BRANCH   : branch of drp_stella_data to use (default: master)
    -r RERUN    : rerun name to use (default: 'integration')
    -d DIRNAME  : directory name to give data repo (default: 'INTEGRATION')
    -j CORES    : number of cores to use (default: 1)
    -c CORES    : deprecated alias for -j
    -J CORES    : number of cores for each background step, and for each
                  camera of the bootstrap (default: as -j)
    -K NUM      : maximum number of background steps (and bootstrap cameras)
                  running at once (default: no limit); with -j and -J, this
                  bounds the number of processes (and so the memory)
    -G          : don't clone or update drp_stella_data from git;
                  use the package set up as \$DRP_STELLA_DATA_DIR
    -m MANIFEST : manifest describing the data
                  (default: \$DRP_STELLA_DATA_DIR/manifest.yaml); implies -G
                  unless -b is given
    -f FRACTION : fraction of SCIENCE fibers to process beyond extraction
                  (default: the manifest's fibers.scienceFraction, or 1)
    -s STEPS    : comma-separated list of steps to run (default: all);
                  steps are always run in the standard order:
                  ${ALL_STEPS// /,}
                  (a failure of ${NONFATAL_STEPS// /, } doesn't stop the run,
                  but makes the exit status nonzero)
    -R          : resume: run only the steps (of those selected) that aren't
                  current: those that haven't succeeded, whose manifest
                  sections or options have changed, or that depend on a step
                  that runs (the checks always run); code changes don't count
    -S          : run every step in the foreground, one at a time, rather
                  than running ${BACKGROUND_GROUPS// /, } in the background
                  (less memory, but slower; logs on the terminal)
    -F          : have pipetask spawn each of its processes, rather than
                  forking them from a forkserver (slower start-up)
    -T          : don't run the checks
    -P          : profile the Python processes with a wall-clock sampler
                  (profiles in PREFIX/profile/STEP; summary in
                  PREFIX/profile/report.txt)
    -W SECONDS  : total wall time above which the checks WARN
                  (default: the manifest's checks.maxWallTime)
    PREFIX      : directory under which to operate
EOF
    exit 1
}

die() {
    echo "ERROR: $*" >&2
    exit 1
}

warn() {
    echo "WARNING: $*" >&2
}

# Parse command-line arguments
BRANCH=  # Branch of drp_stella_data to use
RERUN="integration"  # Rerun name to use
TARGET="INTEGRATION"  # Directory name to give data repo
CORES=1  # Number of cores to use
BG_CORES=  # Number of cores for each background step (default: CORES)
MAX_BG=  # Maximum number of background steps running at once (default: no limit)
MAX_WALL=  # Wall time (sec) above which the checks warn (default from the manifest)
USE_GIT=true  # Clone/update drp_stella_data from git?
MANIFEST=  # Manifest file
STEPS=  # Steps to run (comma-separated)
RESUME=false  # Run only the steps that aren't current?
DO_CHECKS=true  # Run the checks?
FIBER_FRACTION=  # Fraction of SCIENCE fibers to keep (default from the manifest)
PROFILE=false  # Profile the Python processes?
SERIAL=false  # Run every step in the foreground?
FORKSERVER=true  # Use a forkserver for pipetask's processes?
while getopts ":b:c:d:Ff:Ghj:J:K:m:PRr:Ss:TW:" opt; do
    case "${opt}" in
        b)
            BRANCH=${OPTARG}
            ;;
        c)
            warn "-c is deprecated; use -j"
            CORES=${OPTARG}
            ;;
        d)
            TARGET=${OPTARG}
            ;;
        f)
            FIBER_FRACTION=${OPTARG}
            ;;
        F)
            FORKSERVER=false
            ;;
        G)
            USE_GIT=false
            ;;
        j)
            CORES=${OPTARG}
            ;;
        J)
            BG_CORES=${OPTARG}
            ;;
        K)
            MAX_BG=${OPTARG}
            ;;
        m)
            MANIFEST=${OPTARG}
            ;;
        P)
            PROFILE=true
            ;;
        r)
            RERUN=${OPTARG}
            ;;
        R)
            RESUME=true
            ;;
        s)
            STEPS=${OPTARG}
            ;;
        S)
            SERIAL=true
            ;;
        T)
            DO_CHECKS=false
            ;;
        W)
            MAX_WALL=${OPTARG}
            ;;
        h | *)
            usage
            ;;
    esac
done
shift $((OPTIND-1))

PREFIX=$1  # Directory to work in
if [[ -z "$PREFIX" || $# -ne 1 ]]; then
    usage
fi

[[ "$CORES" =~ ^[1-9][0-9]*$ ]] || die "Number of cores must be a positive integer: '$CORES'"
BG_CORES=${BG_CORES:-$CORES}
[[ "$BG_CORES" =~ ^[1-9][0-9]*$ ]] || die "Number of background cores must be a positive integer: '$BG_CORES'"
[[ -z "$MAX_BG" || "$MAX_BG" =~ ^[1-9][0-9]*$ ]] ||
    die "Maximum number of background steps must be a positive integer: '$MAX_BG'"
[[ -z "$MAX_WALL" || "$MAX_WALL" =~ ^[1-9][0-9]*$ ]] || die "Wall time must be a positive integer: '$MAX_WALL'"
# A manifest given explicitly need not come from drp_stella_data, unless a branch is requested
if [[ -n "$MANIFEST" && -z "$BRANCH" ]]; then
    USE_GIT=false
fi
[[ -z "$FIBER_FRACTION" || "$FIBER_FRACTION" =~ ^(0?\.[0-9]*[1-9][0-9]*|1(\.0*)?)$ ]] ||
    die "Fiber fraction must be in (0, 1]: '$FIBER_FRACTION'"
[[ -n "$TARGET" && "$TARGET" != */ && "$TARGET" != *..* ]] || die "Bad repo directory name: '$TARGET'"
# RERUN is used in collection names and globs: keep it simple
[[ "$RERUN" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)*$ ]] ||
    die "Bad rerun name: '$RERUN'"

# Select steps
if [[ -z "$STEPS" ]]; then
    SELECTED=" $ALL_STEPS "
else
    SELECTED=" "
    for name in ${STEPS//,/ }; do
        [[ " $ALL_STEPS " == *" $name "* ]] || die "Unknown step '$name'; known steps: ${ALL_STEPS// /,}"
        SELECTED+="$name "
    done
fi
if ! $DO_CHECKS && [[ "$SELECTED" == *" checks "* ]]; then
    echo "Not running checks, as requested by -T"
    SELECTED=${SELECTED/ checks / }
fi
isSelected() {
    [[ "$SELECTED" == *" $1 "* ]]
}

if ! eups list -s fluxmodeldata >/dev/null 2>&1; then
    die "fluxmodeldata package is not setup"
fi
if ! type setup >/dev/null 2>&1 && [[ -n "${EUPS_DIR:-}" ]]; then
    # The eups shell functions aren't always exported
    # shellcheck disable=SC1091
    source "$EUPS_DIR/bin/setups.sh"
fi
# obs_lsst (an optional dependency of cp_pipe) provides 'butler' subcommands,
# so every 'butler' command imports it (2-3 s); we don't need it.
if eups list -s obs_lsst >/dev/null 2>&1; then
    echo "Unsetting up obs_lsst (not needed; slows down every butler command)"
    unsetup -j obs_lsst
fi
# Check for the commands we need up front, rather than hours into the run
requiredCommands() {
    local name
    echo butler pipetask pfsManifest.py
    $PROFILE && echo pfsProfileReport.py
    for name in $ALL_STEPS; do
        isSelected "$name" || continue
        case $name in
            repo) echo makePfsTestRepo.py ;;
            ingest) echo ingestPfsConfig.py ;;
            flat) echo makeFakeFlat.py ;;
            nirCalibs) echo makePfsCalibs.py ;;
            imagePsf) echo certifyImagePsfs.py ;;
            detectorMap) echo certifyDetectorMaps.py ;;
            fiberProfiles) echo defineFiberProfilesInputs.py ;;
            science) echo defineCombination.py ;;
            export) echo exportPfsProducts.py ;;
            checks) echo pfsPipe2dChecks.py ;;
        esac
    done
}
for command in $(requiredCommands); do
    command -v "$command" >/dev/null ||
        die "Can't find $command: are the stack, drp_stella, obs_pfs and pfs_pipe2d set up (and built)?"
done

mkdir -p "$PREFIX"
cd "$PREFIX"
PREFIX=$(pwd)
if [[ "$TARGET" == /* ]]; then
    DATASTORE=$TARGET
else
    DATASTORE="$PREFIX/$TARGET"
fi
EXPORT="${DATASTORE}_export"
LOGDIR="$PREFIX/logs"
PROFILE_DIR="$PREFIX/profile"
TIMINGS="$PREFIX/timings.tsv"

# Get the data
if $USE_GIT; then
    BRANCH_OR_MASTER=${BRANCH:-master}
    # Setting lfs.batch=true enables passwordless downloads with git-lfs.
    if [[ -d drp_stella_data/.git ]]; then
        echo "Updating drp_stella_data to $BRANCH_OR_MASTER ..."
        if git -C drp_stella_data fetch --force --prune --tags origin "$BRANCH_OR_MASTER"; then
            git -C drp_stella_data -c lfs.batch=true checkout -B "$BRANCH_OR_MASTER" FETCH_HEAD
        elif [[ "$BRANCH_OR_MASTER" != master ]]; then
            warn "Can't fetch branch $BRANCH_OR_MASTER of drp_stella_data; using master"
            git -C drp_stella_data fetch --force --prune --tags origin master
            git -C drp_stella_data -c lfs.batch=true checkout -B master FETCH_HEAD
        else
            die "Can't update drp_stella_data"
        fi
    else
        echo "Cloning drp_stella_data ($BRANCH_OR_MASTER) ..."
        URL=https://github.com/Subaru-PFS/drp_stella_data
        if ! git -c lfs.batch=true clone --branch="$BRANCH_OR_MASTER" --single-branch "$URL"; then
            [[ "$BRANCH_OR_MASTER" != master ]] || die "Can't clone drp_stella_data"
            warn "Can't clone branch $BRANCH_OR_MASTER of drp_stella_data; using master"
            rm -rf "$PREFIX/drp_stella_data"
            git -c lfs.batch=true clone --branch=master --single-branch "$URL"
        fi
    fi
    git -C drp_stella_data log -1 --format='drp_stella_data: %H %d %s'
    setup -jr "$PREFIX/drp_stella_data"
else
    if [[ -n "$BRANCH" ]]; then
        warn "Ignoring branch $BRANCH as you chose -G"
    fi
    [[ -n "$MANIFEST" || -n "${DRP_STELLA_DATA_DIR:-}" ]] ||
        die "DRP_STELLA_DATA_DIR is not set (required with -G, unless -m)"
fi
[[ -n "$MANIFEST" || -n "${DRP_STELLA_DATA_DIR:-}" ]] ||
    die "DRP_STELLA_DATA_DIR is not set after setting up drp_stella_data"

export OMP_NUM_THREADS=1

MANIFEST=${MANIFEST:-$DRP_STELLA_DATA_DIR/manifest.yaml}
[[ -f "$MANIFEST" ]] || die "Manifest $MANIFEST does not exist"
MANIFEST=$(cd "$(dirname "$MANIFEST")" && pwd)/$(basename "$MANIFEST")

manifest() {
    pfsManifest.py "$MANIFEST" "$@"
}

# Fail early if the manifest is bad or data are missing
echo "Validating manifest $MANIFEST ..."
if ! PROBLEMS=$(manifest validate); then
    echo "$PROBLEMS" >&2
    die "Manifest $MANIFEST failed validation (missing data?)"
fi

TITLE=$(manifest get title 2>/dev/null) || TITLE="integration test"  # For banners
INSTRUMENT=$(manifest get instrument)  # e.g., lsst.obs.pfs.PrimeFocusSpectrograph
INST=$(manifest get instrumentName)  # e.g., PFS
CAMERAS=$(manifest cameras)
BEGIN=$(manifest get validity.begin)  # Certification validity window
END=$(manifest get validity.end)
RAW="$INST/raw/sps,$INST/raw/pfsConfig"
CALIB="$INST/calib"
PROFILES_RUN=${RERUN//[^A-Za-z0-9_]/_}  # fiberProfiles run name: a dimension value

# The state of the steps (see etc/stepState.sh)
STATE_DIR="$PREFIX/state"
KEPT_STEPS=()
# A run that starts with the repo step (not merely as a candidate for
# resuming) starts afresh: no need to adopt the steps of an old work directory
fresh=false
! $RESUME && isSelected repo && fresh=true
initState "$fresh"
if $RESUME; then
    # shellcheck disable=SC2086
    planResume $SELECTED
    SELECTED=$RUN_STEPS
    reportChangedCode "${KEPT_STEPS[@]}"
    [[ "$SELECTED" != " " ]] || echo "Every step is current: nothing to do"
fi

# A fresh repo means we needn't check for products from a previous run
if isSelected repo; then
    FRESH_REPO=true
else
    FRESH_REPO=false
    [[ -e "$DATASTORE/butler.yaml" ]] || die "Datastore $DATASTORE doesn't exist: run the 'repo' step"
fi

# --no-versions: recording the package versions takes several seconds per run
# (it runs 'git diff' on each locally set-up package); we record the set-up
# packages once instead (logs/versions.txt).
#
# PIPETASK_BASE lacks the -j option: PIPETASK adds it, with CORES for the
# foreground steps; usePipetaskCores changes that (for background steps).
PIPETASK_BASE=(pipetask --long-log --log-level pfs=INFO run --register-dataset-types --fail-fast
               --no-versions -b "$DATASTORE" --instrument "$INSTRUMENT")
# A forkserver imports pipetask's modules once, and starts processes quickly
# (with spawn, each process re-imports everything, and pipetask starts them
# one at a time).
if $FORKSERVER; then
    PIPETASK_BASE+=(--start-method forkserver)
else
    PIPETASK_BASE+=(--start-method spawn)
fi
# Set the number of cores used by pipetask
# Usage: usePipetaskCores CORES
usePipetaskCores() {
    PIPETASK=("${PIPETASK_BASE[@]}" -j "$1")
}
usePipetaskCores "$CORES"

cat <<EOF
PFS $TITLE
    manifest:   $MANIFEST
    datastore:  $DATASTORE
    rerun:      $RERUN
    cameras:    $CAMERAS
    validity:   $BEGIN .. $END
    cores:      $CORES (background: $BG_CORES${MAX_BG:+; at most $MAX_BG at once})
    background: $($SERIAL && echo none || echo "${BACKGROUND_GROUPS// /, }")
    forkserver: $FORKSERVER
    steps:     $SELECTED
EOF
[[ ${#KEPT_STEPS[@]} -eq 0 ]] || echo "    kept:       ${KEPT_STEPS[*]} (current; see $STATE_DIR)"


#
# Helpers
#

# Print a command (in a form that can be copied and pasted) and run it
run() {
    local arg
    printf '\n[%s] +' "$(date '+%Y-%m-%d %H:%M:%S')"
    for arg in "$@"; do
        if [[ "$arg" =~ ^[A-Za-z0-9_./=:,@%+#-]+$ ]]; then
            printf ' %s' "$arg"
        elif [[ "$arg" != *[\"\\\$\`]* ]]; then
            printf ' "%s"' "$arg"  # Most readable for WHERE clauses
        else
            printf ' %q' "$arg"
        fi
    done
    printf '\n'
    "$@"
}

# Skip the current step (steps run in a subshell)
skipStep() {
    echo "Skipping step: $*"
    exit "$SKIP_STATUS"
}

# Print the -c arguments for config overrides from the manifest, one per line
#
# Note: 'set -e' doesn't apply inside command substitution, so functions used
# there must check for errors explicitly, and callers must assign the result
# to a variable (so that the status propagates) before using it.
#
# Usage: configArgs STEP [CAMERA]
configArgs() {
    local step=$1 camera=$2 overrides line
    if [[ -n "$camera" ]]; then
        overrides=$(manifest config "$step" --camera "$camera") || return 1
    else
        overrides=$(manifest config "$step") || return 1
    fi
    while IFS= read -r line; do
        [[ -n "$line" ]] && printf '%s\n%s\n' -c "$line"
    done <<< "$overrides"
    return 0
}

# Set the array named by $1 to the non-empty lines of $2
# (bash 3 has no mapfile)
readLines() {
    local line
    eval "$1=()"
    while IFS= read -r line; do
        [[ -n "$line" ]] && eval "$1+=(\"\$line\")"
    done <<< "$2"
    return 0
}

# Pipeline for a step: the manifest's steps.STEP.pipeline, or the default
# Usage: pipelineFor STEP DEFAULT
pipelineFor() {
    local pipeline
    if pipeline=$(manifest get "steps.$1.pipeline" 2>/dev/null) && [[ -n "$pipeline" ]]; then
        echo "$pipeline"
    else
        echo "$2"
    fi
}

# Does the manifest have a step?
hasStep() {
    manifest get "steps.$1" >/dev/null 2>&1
}

# Comma-separated list of visits
joinVisits() {
    local visits
    visits=$(echo "$@" | tr ' ' '\n' | sed '/^$/d' | sort -nu | tr '\n' ',')
    visits=${visits%,}
    echo "${visits//,/, }"
}

# Do any of the named collections (or their children) exist?
# Prints "NAME TYPE" lines for the collections that exist.
#
# We query only with globs (on the parent of each name), and filter the
# results: an explicit collection name that doesn't exist is an error for
# 'butler query-collections', but a glob without a match is not. The names
# must not contain glob characters (RERUN is validated above).
listCollections() {
    local name glob seen=" " globs=()
    for name in "$@"; do
        if [[ "$name" == */* ]]; then
            glob="${name%/*}/*"
        else
            glob="*"
        fi
        if [[ "$seen" != *" $glob "* ]]; then
            seen+="$glob "
            globs+=("$glob")
        fi
    done
    butler query-collections "$DATASTORE" "${globs[@]}" --chains no-children |
        awk -v names="$*" '
            BEGIN { num = split(names, list, " ") }
            $2 ~ /^(RUN|CHAINED|TAGGED|CALIBRATION)$/ {
                for (ii = 1; ii <= num; ii++) {
                    if ($1 == list[ii] || index($1, list[ii] "/") == 1) {
                        print $1, $2
                        break
                    }
                }
            }'
}

# Remove output collections from a previous run of a step
#
# Only collections under $RERUN/ in this test's own datastore are touched.
# Removing the RUN collections also removes their datasets' certifications
# (see the comment at the top).
cleanCollections() {
    local name coll type listing chains=() runs=()
    for name in "$@"; do
        [[ "$name" == "$RERUN"/* ]] || die "Refusing to remove collection $name outside $RERUN/"
    done
    $FRESH_REPO && return 0
    listing=$(listCollections "$@")
    [[ -z "$listing" ]] && return 0
    while read -r coll type; do
        [[ "$coll" == "$RERUN"/* ]] || die "Refusing to remove collection $coll outside $RERUN/"
        if [[ "$type" == RUN ]]; then
            runs+=("$coll")
        else
            chains+=("$coll")
        fi
    done <<< "$listing"
    echo "Removing outputs of a previous run: ${chains[*]} ${runs[*]}"
    for coll in "${chains[@]}"; do
        run butler remove-collections --no-confirm --remove-from-parents "$DATASTORE" "$coll"
    done
    for coll in "${runs[@]}"; do
        run butler remove-runs --no-confirm --force "$DATASTORE" "$coll"
    done
}

# Do datasets of a type exist in a collection?
# Usage: hasDatasets DATASET_TYPE COLLECTION WHERE
hasDatasets() {
    local datasetType=$1 collection=$2 where=$3
    butler query-datasets "$DATASTORE" "$datasetType" --collections "$collection" --where "$where" \
        --limit 1 2>/dev/null | grep -q "^$datasetType[[:space:]]"
}

# Certify calibs from a collection into $CALIB with the manifest's validity
# Usage: certify COLLECTION DATASET_TYPE
certify() {
    local collection=$1 datasetType=$2
    if ! run butler certify-calibrations "$DATASTORE" "$collection" "$CALIB" "$datasetType" \
        --begin-date "$BEGIN" --end-date "$END"
    then
        echo "Certifying $datasetType from $collection into $CALIB failed." >&2
        echo "If that's because an overlapping $datasetType is already certified, decertify it with:" >&2
        echo "    butlerDecertify.py $DATASTORE $CALIB $datasetType --begin-date $BEGIN --end-date $END" >&2
        return 1
    fi
}


#
# Steps
#
# Each runs in a subshell with 'set -e'.
#

step_repo() {
    [[ -n "$DATASTORE" && "$DATASTORE" != / ]] || die "Bad datastore: '$DATASTORE'"
    run rm -rf "$DATASTORE" "$EXPORT"
    run makePfsTestRepo.py "$DATASTORE" --instrument "$INST"
}

step_ingest() {
    local rawFiles=() files pfsConfigDir pfsConfigs existing
    if ! $FRESH_REPO; then
        existing=$(listCollections "$INST/raw/sps")
        [[ -z "$existing" ]] || die "Raw data have already been ingested; rerun the 'repo' step to start afresh"
    fi
    files=$(manifest rawFiles)
    readLines rawFiles "$files"
    [[ ${#rawFiles[@]} -gt 0 ]] || die "No raw files in manifest"
    echo "Ingesting ${#rawFiles[@]} raw files"
    run butler ingest-raws "$DATASTORE" "${rawFiles[@]}" --ingest-task lsst.obs.pfs.gen3.PfsRawIngestTask \
        --transfer link --fail-fast

    # Write the pfsConfigs, masking the fibers we don't process (those without
    # fiberProfiles, and some of the SCIENCE fibers): see pfs.pipe2d.fibers
    pfsConfigDir="$PREFIX/pfsConfig"
    run rm -rf "$pfsConfigDir"
    run pfsTrimFibers.py "$MANIFEST" "$pfsConfigDir" ${FIBER_FRACTION:+--fraction "$FIBER_FRACTION"}
    # ingestPfsConfig.py needs explicit filenames, not quoted globs
    pfsConfigs=("$pfsConfigDir"/pfsConfig-0x*-*.fits)
    [[ -e "${pfsConfigs[0]}" ]] || die "No pfsConfig files in $pfsConfigDir"
    run ingestPfsConfig.py "$DATASTORE" "$INST" "$INST/raw/pfsConfig" "${pfsConfigs[@]}" --transfer link

    run butler write-curated-calibrations "$DATASTORE" "$INST" --collection "$CALIB"
}

# Fake fiberFlat: real data has no quartz flats in the integration test
step_flat() {
    local flatDir="$PREFIX/fakeFlat" ecsv camera arm spectrograph nirFlag=()
    cleanCollections "$RERUN/fakeFlat"
    run rm -rf "$flatDir"
    run mkdir -p "$flatDir"
    [[ " $CAMERAS " == *" n"[1-4]" "* ]] && nirFlag=(--doNir)
    run makeFakeFlat.py "$flatDir" "${nirFlag[@]}"  # Writes all b,r,m(,n) cameras (~200 MB each)

    # Ingest only the manifest cameras
    ecsv="$flatDir/fiberFlat.ecsv"
    {
        echo "# %ECSV 1.0"
        echo "# ---"
        echo "# datatype:"
        echo "# - {name: filename, datatype: string}"
        echo "# - {name: instrument, datatype: string}"
        echo "# - {name: arm, datatype: string}"
        echo "# - {name: spectrograph, datatype: int64}"
        echo "# - {name: detector, datatype: int64}"
        echo "# schema: astropy-2.0"
        echo "filename instrument arm spectrograph detector"
        for camera in $CAMERAS; do
            arm=${camera:0:1}
            spectrograph=${camera:1}
            [[ -e "$flatDir/pfsFakeFlat-$camera.fits" ]] || die "makeFakeFlat.py didn't write $camera"
            echo "$flatDir/pfsFakeFlat-$camera.fits $INST $arm $spectrograph -1"
        done
    } > "$ecsv"
    # Idempotent: no error if it already exists with the same definition
    run butler register-dataset-type "$DATASTORE" fiberFlat ExposureF instrument arm spectrograph \
        --is-calibration
    run butler ingest-files "$DATASTORE" fiberFlat "$RERUN/fakeFlat" "$ecsv" --transfer copy
    run rm -rf "$flatDir"  # The datastore has its own copies
    certify "$RERUN/fakeFlat" fiberFlat
}

# Calibrations for the n arm that the test doesn't build: NIR darks from files
# (they take hours to build), and the badRefPixels and h4Linearity from
# drp_pfs_data (via makePfsCalibs.py). The n defects are curated calibrations
# (from the ingest step). These are certified into $CALIB.
step_nirCalibs() {
    local files datasetType camera path types=" " type ecsv arm spectrograph products=() product
    local chain nirCameras=() iteration=20000101a
    for camera in $CAMERAS; do
        [[ "$camera" == n* ]] && nirCameras+=("$camera")
    done
    files=$(manifest calibFiles nirDark)
    products=($(manifest get calibs.makePfsCalibs 2>/dev/null || true))
    if [[ ${#nirCameras[@]} -eq 0 || (-z "$files" && ${#products[@]} -eq 0) ]]; then
        cleanCollections "$RERUN/nirCalibs"
        skipStep "no n cameras, or no NIR calibs in the manifest"
    fi
    cleanCollections "$RERUN/nirCalibs"

    # NIR darks: one ECSV file (and RUN collection) per dataset type
    while read -r datasetType camera path; do
        [[ -n "$datasetType" ]] || continue
        ecsv="$PREFIX/nirCalibs-$datasetType.ecsv"
        if [[ "$types" != *" $datasetType "* ]]; then
            types+="$datasetType "
            {
                echo "# %ECSV 1.0"
                echo "# ---"
                echo "# datatype:"
                echo "# - {name: filename, datatype: string}"
                echo "# - {name: instrument, datatype: string}"
                echo "# - {name: arm, datatype: string}"
                echo "# - {name: spectrograph, datatype: int64}"
                echo "# schema: astropy-2.0"
                echo "filename instrument arm spectrograph"
            } > "$ecsv"
        fi
        arm=${camera:0:1}
        spectrograph=${camera:1}
        echo "$path $INST $arm $spectrograph" >> "$ecsv"
    done <<< "$files"
    for type in $types; do
        # The dataset types are registered with the instrument. The files are
        # large, so we link to them: the data directory must outlive the repo.
        run butler ingest-files "$DATASTORE" "$type" "$RERUN/nirCalibs/$type" "$PREFIX/nirCalibs-$type.ecsv" \
            --transfer link
        run rm -f "$PREFIX/nirCalibs-$type.ecsv"
        certify "$RERUN/nirCalibs/$type" "$type"
    done

    # badRefPixels and h4Linearity: makePfsCalibs.py certifies into its own
    # collection, valid for all time; we certify them into $CALIB.
    if [[ ${#products[@]} -gt 0 ]]; then
        run makePfsCalibs.py "$DATASTORE" --instrument "$INST" --products "${products[@]}" \
            --root "$RERUN/nirCalibs" --ticket makePfsCalibs --tag "$INST" --iteration "$iteration" \
            --register-dataset-types
        for product in "${products[@]}"; do
            chain="$RERUN/nirCalibs/makePfsCalibs/$INST/${product}Gen.$iteration"
            # makePfsCalibs.py skips files it can't read (e.g., git-lfs pointers)
            for camera in "${nirCameras[@]}"; do
                hasDatasets "$product" "$chain" \
                    "instrument = '$INST' AND arm = 'n' AND spectrograph = ${camera:1}" ||
                    die "makePfsCalibs.py didn't install $product for $camera: is drp_pfs_data complete (git lfs)?"
            done
            certify "$chain" "$product"
        done
    fi
}

step_bias() {
    local where config=() args pipeline
    where=$(manifest where bias)
    args=$(configArgs bias)
    readLines config "$args"
    pipeline=$(pipelineFor bias "$DRP_STELLA_DIR/pipelines/bias.yaml")
    cleanCollections "$RERUN/bias"
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/bias" -p "$pipeline" -d "$where" "${config[@]}"
    certify "$RERUN/bias" bias
}

step_dark() {
    local where config=() args pipeline
    where=$(manifest where dark)
    args=$(configArgs dark)
    readLines config "$args"
    pipeline=$(pipelineFor dark "$DRP_STELLA_DIR/pipelines/dark.yaml")
    cleanCollections "$RERUN/dark"
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/dark" -p "$pipeline" -d "$where" "${config[@]}"
    certify "$RERUN/dark" dark
}

# Bootstrap detectorMap: run once per camera, since the config (e.g.,
# spectralOffset) is per-camera. The results are certified into $CALIB as
# detectorMap_bootstrap, which is where the detectorMap step finds them.
step_bootstrap() {
    local camera cameras where config=() args pipeline
    cameras=$(manifest cameras --step bootstrap)
    pipeline=$(pipelineFor bootstrap "$DRP_STELLA_DIR/pipelines/bootstrap.yaml")
    cleanCollections "$RERUN/bootstrap"
    # The cameras are independent, so we run them at the same time (unless -S),
    # up to MAX_BG at once, each with BG_CORES, labelling their output.
    # Background jobs ignore SIGINT, so kill them if we're stopped (we're in a
    # subshell, so the trap is ours alone).
    local pids=() pid failed=0
    trap 'for pid in "${pids[@]}"; do isRunning "$pid" && killTree "$pid"; done' EXIT
    $SERIAL || usePipetaskCores "$BG_CORES"
    for camera in $cameras; do
        where=$(manifest where bootstrap --camera "$camera")
        args=$(configArgs bootstrap "$camera")
        readLines config "$args"
        if $SERIAL; then
            bootstrapCamera "$camera" "$pipeline" "$where" "${config[@]}"
            continue
        fi
        if [[ -n "$MAX_BG" && ${#pids[@]} -ge $MAX_BG ]]; then
            # Wait for the oldest
            wait "${pids[0]}" || failed=$((failed + 1))
            pids=("${pids[@]:1}")
        fi
        # A subshell, so $! is the parent of the whole pipeline
        (bootstrapCamera "$camera" "$pipeline" "$where" "${config[@]}" 2>&1 | sed -u "s/^/[$camera] /") &
        pids+=($!)
    done
    for pid in "${pids[@]}"; do
        wait "$pid" || failed=$((failed + 1))
    done
    trap - EXIT
    [[ $failed -eq 0 ]] || die "bootstrap failed for $failed camera(s)"
    # Certify one at a time, rather than having the cameras write to the
    # registry at once
    for camera in $cameras; do
        certify "$RERUN/bootstrap/$camera" detectorMap_bootstrap
    done
}

# Usage: bootstrapCamera CAMERA PIPELINE WHERE [CONFIG...]
bootstrapCamera() {
    local camera=$1 pipeline=$2 where=$3
    shift 3
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/bootstrap/$camera" -p "$pipeline" -d "$where" "$@"
}

# The imagePsf (2D PSF of the camera, from isolated arc lines) is used to
# correct the trace centroids in the detectorMap fit and the reductions. It's
# fit from a sparse ("shaka") Ne arc, plus dense arcs where Ne has few lines
# (b, n). It needs only an approximate detectorMap, adjusted to each exposure
# using the arc lines, so we use the bootstrap detectorMap. There are no
# fiberProfiles yet, so we use boxcar extraction (only used for the
# scattered-light model) and don't apply fiberNorms.
step_imagePsf() {
    local where config=() args pipeline
    if ! hasStep imagePsf; then
        # Don't leave an imagePsf certified by an earlier run to be used
        cleanCollections "$RERUN/imagePsf"
        skipStep "no imagePsf step in the manifest; the traces won't be corrected"
    fi
    where=$(manifest where imagePsf)
    args=$(configArgs imagePsf)
    readLines config "$args"
    pipeline=$(pipelineFor imagePsf "$DRP_STELLA_DIR/pipelines/fitImagePsf.yaml#fit")
    cleanCollections "$RERUN/imagePsf"
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/imagePsf" -p "$pipeline" -d "$where" \
        -c reduceExposure:connections.detectorMap=detectorMap_bootstrap \
        -c calibsForVisit:connections.detectorMap=detectorMap_bootstrap \
        -c reduceExposure:doBoxcarExtraction=True \
        -c reduceExposure:doApplyFiberNorms=False \
        -c reduceExposure:doApplySkyNorms=False \
        "${config[@]}"
    # The pipeline only registers imagePsf_candidate (it deliberately has no
    # imagePsf input). Idempotent: no error if it exists with the same definition.
    run butler register-dataset-type "$DATASTORE" imagePsf Psf instrument arm spectrograph --is-calibration
    # Ingests into run $RERUN/imagePsf/certify, and certifies as imagePsf
    run certifyImagePsfs.py "$DATASTORE" "$RERUN/imagePsf" "$CALIB" --instrument "$INST" \
        --begin-date "$BEGIN" --end-date "$END"
}

step_detectorMap() {
    local where config=() args pipeline
    where=$(manifest where detectorMap)
    args=$(configArgs detectorMap)
    readLines config "$args"
    pipeline=$(pipelineFor detectorMap "$DRP_STELLA_DIR/pipelines/detectorMap.yaml")
    cleanCollections "$RERUN/detectorMap"
    # The bootstrap detectorMaps (and the imagePsf, used to correct the trace
    # centroids) are certified in $CALIB
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/detectorMap" -p "$pipeline" -d "$where" \
        -c measureCentroids:connections.calibDetectorMap=detectorMap_bootstrap \
        -c gatherSlitOffsets:connections.detectorMap=detectorMap_bootstrap \
        "${config[@]}"
    # Ingests into run $RERUN/detectorMap/certify, and certifies as detectorMap_calib
    run certifyDetectorMaps.py "$DATASTORE" "$RERUN/detectorMap" "$CALIB" --instrument "$INST" \
        --begin-date "$BEGIN" --end-date "$END"
}

# The fiberProfiles groups may apply to different cameras (e.g., the m arm has
# its own exposures). Cameras with the same groups form a fiberProfiles run
# (profiles_run), which is processed only for those cameras. With a single run,
# it is named PROFILES_RUN; otherwise PROFILES_RUN_1, PROFILES_RUN_2, etc.
step_fiberProfiles() {
    local runs line cameras defineArgs words=() config=() args pipeline cameraWhere where= name numRuns ii=0
    cleanCollections "$RERUN/fiberProfiles"

    runs=$(manifest profileRuns)
    [[ -n "$runs" ]] || die "No fiberProfiles groups in manifest"
    numRuns=$(echo "$runs" | grep -c .)
    while IFS=$'\t' read -r cameras defineArgs; do
        [[ -n "$cameras" ]] || continue
        ii=$((ii + 1))
        name=$PROFILES_RUN
        [[ $numRuns -eq 1 ]] || name="${PROFILES_RUN}_$ii"
        # Define the inputs. This can't be redone with the same name, so reuse
        # an existing definition.
        if ! $FRESH_REPO && hasDatasets profiles_visits "$INST/fiberProfilesInputs" \
            "instrument = '$INST' AND profiles_run = '$name'"
        then
            echo "Reusing existing fiberProfiles inputs for profiles_run=$name"
            echo "(if the manifest's fiberProfiles groups changed, rerun from the 'repo' step)"
        else
            read -r -a words <<< "$defineArgs"
            run defineFiberProfilesInputs.py "$DATASTORE" "$INST" "$name" "${words[@]}"
        fi
        cameraWhere=$(manifest cameraWhere --cameras "$cameras")
        where+="${where:+ OR }(profiles_run = '$name' AND $cameraWhere)"
    done <<< "$runs"
    [[ $numRuns -eq 1 ]] || where="($where)"

    args=$(configArgs fiberProfiles)
    readLines config "$args"
    pipeline=$(pipelineFor fiberProfiles "$DRP_STELLA_DIR/pipelines/fitFiberProfiles.yaml")
    run "${PIPETASK[@]}" -i "$RAW,$INST/fiberProfilesInputs,$CALIB" -o "$RERUN/fiberProfiles" \
        -p "$pipeline" -d "instrument = '$INST' AND $where" "${config[@]}"
    certify "$RERUN/fiberProfiles" fiberProfiles
}

# Alternate method of getting fiberProfiles: a smoke test that it doesn't
# fail. The output is renamed so it can't be confused with the certified
# fiberProfiles; never certify it or use it as an input. The default is the
# first bright exposure of the first fiberProfiles group (MOD4: only HOME
# fibers are lit); the manifest can override with a measureFiberProfiles step.
# This is a separate step, and its failure doesn't stop the run.
step_measureFiberProfiles() {
    local where config=() args pipeline cameraWhere first visit
    cleanCollections "$RERUN/measureFiberProfiles"
    pipeline=$(pipelineFor measureFiberProfiles "$DRP_STELLA_DIR/pipelines/measureFiberProfiles.yaml")
    if hasStep measureFiberProfiles; then
        where=$(manifest where measureFiberProfiles)
        args=$(configArgs measureFiberProfiles)
        readLines config "$args"
    else
        cameraWhere=$(manifest cameraWhere --step fiberProfiles)
        first=$(manifest profiles)
        first=${first%%$'\n'*}
        first=${first#--bright }
        visit=${first%%[!0-9]*}
        [[ -n "$visit" ]] || die "Can't determine a bright fiberProfiles visit"
        where="instrument = '$INST' AND visit IN ($visit) AND $cameraWhere"
        config=(-c 'measureProfiles:targetType=[HOME]')
    fi
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/measureFiberProfiles" -p "$pipeline" -d "$where" \
        -c combineProfiles:connections.merged=fiberProfiles_measured "${config[@]}"
}

step_fiberNorms() {
    local where config=() args pipeline
    where=$(manifest where fiberNorms)
    args=$(configArgs fiberNorms)
    readLines config "$args"
    pipeline=$(pipelineFor fiberNorms "$DRP_STELLA_DIR/pipelines/fiberNorms.yaml")
    cleanCollections "$RERUN/fiberNorms"
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/fiberNorms" -p "$pipeline" -d "$where" "${config[@]}"
    certify "$RERUN/fiberNorms" fiberNorms_calib
}

# Single-exposure pipeline, as used at the telescope.
#
# Default (no 'observing' step in the manifest): the fiberNorms quartz (which
# exercises the per-exposure fiberNorms) plus the first science visit. There
# is no skyNorms_calib, so we don't apply skyNorms.
observingVisits() {
    local quartz science
    if hasStep observing; then
        manifest visits observing || return 1
    else
        quartz=$(manifest visits fiberNorms) || return 1
        science=$(manifest visits science) || return 1
        echo "$quartz ${science%% *}"
    fi
}

# Data selection for the observing step
observingWhere() {
    local visits cameraWhere
    if hasStep observing; then
        manifest where observing || return 1
    else
        visits=$(observingVisits) || return 1
        cameraWhere=$(manifest cameraWhere) || return 1
        echo "instrument = '$INST' AND visit IN ($(joinVisits "$visits")) AND $cameraWhere"
    fi
}

step_observing() {
    local where config=() args pipeline
    where=$(observingWhere)
    if hasStep observing; then
        args=$(configArgs observing)
        readLines config "$args"
    else
        config=(-c reduceExposure:doApplySkyNorms=False)
    fi
    pipeline=$(pipelineFor observing "$DRP_STELLA_DIR/pipelines/observing.yaml")
    cleanCollections "$RERUN/observing"
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/observing" -p "$pipeline" -d "$where" "${config[@]}"
}

step_science() {
    local visits cameraWhere config=() args pipeline combination
    visits=$(manifest visits science)
    cameraWhere=$(manifest cameraWhere --step science)
    args=$(configArgs science)
    readLines config "$args"
    pipeline=$(pipelineFor science "$DRP_STELLA_DIR/pipelines/science.yaml")
    cleanCollections "$RERUN/science"

    # A combination can't be redefined with the same name, so name it after
    # its visits: an existing one with the name has the same visits, so we
    # reuse it, and a change of visits gets a new one.
    combination="object-$(echo "$visits" | hashOf | cut -c1-8)"
    if ! $FRESH_REPO && hasDatasets objectGroupMap "$INST/objectGroups" \
        "instrument = '$INST' AND combination = '$combination'"
    then
        echo "Reusing existing combination '$combination'"
    else
        # shellcheck disable=SC2086
        # Options before the positionals: older argparse rejects the (nargs='*')
        # visits if they follow an option.
        run defineCombination.py --collections "$INST/raw/pfsConfig" "$DATASTORE" "$INST" "$combination" \
            $visits
    fi

    run "${PIPETASK[@]}" -i "$RAW,$CALIB,$INST/objectGroups" -o "$RERUN/science" -p "$pipeline" \
        -d "instrument = '$INST' AND combination = '$combination' AND $cameraWhere" "${config[@]}"
}

# drp_qa
#
# Each *Qa step measures the products of the step it follows, writing into
# its own collection ($RERUN/<step>Qa): the gated metrics (imageQualityQa,
# dmLineResiduals) and reductionStats for the exposures reduced by the
# fiberNorms, observing and science steps, and for the detectorMap exposures
# reduced with the new detectorMap, and fiberProfilesQa for the certified
# fiberProfiles. extractionQa is heavy and
# produces only plots, and twilightFluxQa needs twilights, so we skip them.
#
# The drp_qa tasks log and write nothing on failure, but the quanta succeed,
# so the checks must test the outputs exist.

# Run the per-exposure drp_qa tasks on the outputs of a step
# Usage: runExposureQa STEP WHERE
runExposureQa() {
    local step=$1 where=$2 pipeline
    [[ -n "${DRP_QA_DIR:-}" ]] || skipStep "drp_qa is not set up"
    cleanCollections "$RERUN/${step}Qa"
    pipeline=$(pipelineFor "${step}Qa" "$DRP_QA_DIR/pipelines/drpQA.yaml#imageQualityQa,dmLineResiduals,reductionStats")
    run "${PIPETASK[@]}" -i "$RAW,$CALIB,$RERUN/$step" -o "$RERUN/${step}Qa" -p "$pipeline" -d "$where"
}

# Validate the new detectorMap, as drp_qa's 'calib detectorMaps measure' does:
# reduce the detectorMap exposures against the certified detectorMap_calib,
# and measure them. imageQualityQa (which drp_qa's gate needs to judge lamp
# frames) requires the fiberProfiles, so this follows the fiberProfiles step;
# there are no fiberNorms yet. As drp_qa (and drpActor) for arcs and traces, a
# failed per-exposure adjustment of the detectorMap isn't fatal: it's recorded
# in the metadata, which the checks read.
step_detectorMapQa() {
    local where pipeline inputs labels
    [[ -n "${DRP_QA_DIR:-}" ]] || skipStep "drp_qa is not set up"
    cleanCollections "$RERUN/detectorMapQa"
    where=$(manifest where detectorMap)
    pipeline="$DRP_STELLA_DIR/pipelines/reduceExposure.yaml"
    # Reuse the detectorMap step's ISR and CR masks (postISRCCD, crMask) if they
    # were made with reduceExposure.yaml's configs. Its CR grouping is ignored:
    # the detectorMap step treats each exposure separately, which is what
    # reduceExposure.yaml's "auto" grouping does for arcs of different lamps
    # (grouping those would flag the lines as CRs).
    if run pfsCompareConfigs.py "$DATASTORE" "$RERUN/detectorMap" "$pipeline" isr cosmicray \
        --instrument "$INSTRUMENT" --ignore cosmicray:grouping
    then
        inputs="$RAW,$CALIB,$RERUN/detectorMap"
        labels=reduceExposure
    else
        warn "The detectorMap step's isr/cosmicray configs differ from $pipeline's; redoing them"
        inputs="$RAW,$CALIB"
        labels=isr,cosmicray,reduceExposure
    fi
    run "${PIPETASK[@]}" -i "$inputs" -o "$RERUN/detectorMapQa" -p "$pipeline#$labels" -d "$where" \
        -c reduceExposure:requireAdjustDetectorMap=False \
        -c reduceExposure:doApplyFiberNorms=False \
        -c reduceExposure:doApplySkyNorms=False
    # Same inputs, so it can extend the output collection
    run "${PIPETASK[@]}" -i "$inputs" -o "$RERUN/detectorMapQa" \
        -p "$DRP_QA_DIR/pipelines/drpQA.yaml#imageQualityQa,dmLineResiduals,reductionStats" -d "$where"
}

# fiberProfilesQa measures the certified calibration; the visit just selects
# the calib and pfsConfig, so one visit suffices. The manifest may specify the
# visits (with a fiberProfilesQa step), e.g., where cameras need different visits.
step_fiberProfilesQa() {
    local first cameraWhere where
    [[ -n "${DRP_QA_DIR:-}" ]] || skipStep "drp_qa is not set up"
    cleanCollections "$RERUN/fiberProfilesQa"
    if hasStep fiberProfilesQa; then
        where=$(manifest where fiberProfilesQa)
    else
        first=$(manifest visits science)
        first=${first%% *}
        [[ -n "$first" ]] || die "No science visit to select the fiberProfiles"
        cameraWhere=$(manifest cameraWhere --step fiberProfiles)
        where="instrument = '$INST' AND visit = $first AND $cameraWhere"
    fi
    run "${PIPETASK[@]}" -i "$RAW,$CALIB" -o "$RERUN/fiberProfilesQa" \
        -p "$DRP_QA_DIR/pipelines/fiberProfilesQa.yaml" -d "$where"
}

step_fiberNormsQa() {
    local where
    where=$(manifest where fiberNorms)
    runExposureQa fiberNorms "$where"
}

step_observingQa() {
    local where
    where=$(observingWhere)
    runExposureQa observing "$where"
}

step_scienceQa() {
    local visits cameraWhere
    visits=$(manifest visits science)
    cameraWhere=$(manifest cameraWhere --step science)
    runExposureQa science "instrument = '$INST' AND visit IN ($(joinVisits "$visits")) AND $cameraWhere"
}

step_export() {
    [[ -n "$EXPORT" && "$EXPORT" != / ]] || die "Bad export directory: '$EXPORT'"
    run rm -rf "$EXPORT"
    run exportPfsProducts.py -b "$DATASTORE" -i "$INST/raw/pfsConfig,$RERUN/science" -o "$EXPORT" -j "$CORES"
}

step_checks() {
    run rm -rf "$PREFIX/checks"  # Don't leave stale results
    run pfsPipe2dChecks.py run "$DATASTORE" --manifest "$MANIFEST" --rerun "$RERUN" \
        --outdir "$PREFIX/checks" --timings "$TIMINGS" ${MAX_WALL:+--max-wall-time "$MAX_WALL"}
}


#
# Driver
#

STEP_NAMES=()  # Steps run in this invocation
STEP_SECONDS=()  # Wall time of each step
STEP_STATUSES=()  # Status of each step: OK, FAIL or SKIP
NONFATAL_FAILED=()  # Non-fatal steps that failed
KILLED=()  # Background steps killed because the run stopped
FATAL_FAILED=  # Fatal step that failed in the background
CURRENT_STEP=  # Foreground step currently running
CURRENT_START=  # Start time of current step (epoch seconds)
BACKGROUND_PIDS=()  # Process IDs of the running background groups
BACKGROUND_RUNNING=()  # Those groups (comma-separated steps)
STARTED_GROUPS=" "  # Background groups started
BACKGROUND_DIR="$PREFIX/background"  # Progress of the background groups
START_TIME=$(date +%s)

# Record timing of a step in this invocation and in the timings file
# Usage: recordStep NAME START END STATUS
recordStep() {
    STEP_NAMES+=("$1")
    STEP_SECONDS+=($(($3 - $2)))
    STEP_STATUSES+=("$4")
    printf '%s\t%d\t%d\t%s\n' "$1" "$2" "$3" "$4" >> "$TIMINGS"
}

# Usage: banner TEXT...
banner() {
    echo "==================== $(date '+%Y-%m-%d %H:%M:%S') $* ===================="
}

# Usage: statusName EXIT_STATUS
statusName() {
    case $1 in
        0) echo OK ;;
        "$SKIP_STATUS") echo SKIP ;;
        *) echo FAIL ;;
    esac
}

# Run a step in a subshell, so 'set -e' applies inside it
#
# Don't call this in a conditional context (e.g., 'runStep NAME || ...'):
# 'set -e' would be ignored inside the step.
# Usage: runStep NAME
runStep() {
    (
        set -e
        if $PROFILE; then
            rm -rf "${PROFILE_DIR:?}/$1"
            export PFS_PIPE2D_PROFILE="$PROFILE_DIR/$1"
        fi
        "step_$1"
    )
}

# Note that a step failed, and whether that stops the run
# Usage: stepFailed NAME
stepFailed() {
    if [[ " $NONFATAL_STEPS " == *" $1 "* ]]; then
        warn "Step $1 failed; carrying on, but the final status will be nonzero"
        NONFATAL_FAILED+=("$1")
        return 0
    fi
    return 1
}

# Print the background group containing a step, if any (and not -S)
# Usage: groupOf NAME
groupOf() {
    local group
    $SERIAL && return 0
    for group in $BACKGROUND_GROUPS; do
        if [[ ",$group," == *",$1,"* ]]; then
            echo "$group"
            return 0
        fi
    done
}

# Run the selected steps of a background group in order, writing their
# progress to a file (read by recordGroup)
#
# The rest of the group is skipped after a fatal failure.
# Usage: runGroup GROUP PROGRESS_FILE
runGroup() {
    local name start status stepStatus inputs
    usePipetaskCores "$BG_CORES"  # We're in a background job, so this doesn't affect the foreground
    for name in ${1//,/ }; do
        isSelected "$name" || continue
        acquireSlot
        start=$(date +%s)
        printf 'START\t%s\t%d\n' "$name" "$start" >> "$2"
        clearStamp "$name"
        inputs=$(stepInputs "$name") || inputs=
        set +e
        runStep "$name" > "$LOGDIR/$name.log" 2>&1
        status=$?
        set -e
        releaseSlot
        stepStatus=$(statusName "$status")
        [[ "$stepStatus" == FAIL ]] || writeStamp "$name" "$inputs"
        printf 'END\t%s\t%d\t%d\t%s\n' "$name" "$start" "$(date +%s)" "$stepStatus" >> "$2"
        if [[ "$stepStatus" == FAIL && " $NONFATAL_STEPS " != *" $name "* ]]; then
            return 1
        fi
    done
}

# Wait for a slot to run a background step (if MAX_BG is set)
#
# The slots are directories (mkdir is atomic); the slot held is SLOT.
acquireSlot() {
    local ii
    SLOT=
    [[ -n "$MAX_BG" ]] || return 0
    while true; do
        for ((ii = 1; ii <= MAX_BG; ii++)); do
            if mkdir "$BACKGROUND_DIR/slot.$ii" 2>/dev/null; then
                SLOT="$BACKGROUND_DIR/slot.$ii"
                return 0
            fi
        done
        sleep 5
    done
}

# Release the slot held (if any)
releaseSlot() {
    [[ -n "$SLOT" ]] && rmdir "$SLOT"
    SLOT=
    return 0
}

# Start a background group
# Usage: startGroup GROUP
startGroup() {
    local group=$1 name names=
    for name in ${group//,/ }; do
        isSelected "$name" && names+=" $name"
    done

    echo
    banner "START${names} (in the background; log in $LOGDIR/<step>.log)"
    : > "$BACKGROUND_DIR/${group//,/+}"
    runGroup "$group" "$BACKGROUND_DIR/${group//,/+}" &
    BACKGROUND_PIDS+=($!)
    BACKGROUND_RUNNING+=("$group")
    STARTED_GROUPS+="$group "
}

# Record the steps of a finished (or killed) background group
# Usage: recordGroup GROUP KILLED
recordGroup() {
    local group=$1 killed=$2 kind name start end status pending= pendingStart= started=" "
    while IFS=$'\t' read -r kind name start end status; do
        case $kind in
            START)
                pending=$name
                pendingStart=$start
                started+="$name "
                ;;
            END)
                pending=
                recordStep "$name" "$start" "$end" "$status"
                banner "END $name: $status ($((end - start)) s; background; log in $LOGDIR/$name.log)"
                if [[ "$status" == FAIL ]] && ! stepFailed "$name"; then
                    FATAL_FAILED=${FATAL_FAILED:-$name}
                fi
                ;;
        esac
    done < "$BACKGROUND_DIR/${group//,/+}"
    if [[ -n "$pending" ]]; then
        end=$(date +%s)
        recordStep "$pending" "$pendingStart" "$end" FAIL
        if $killed; then
            banner "END $pending: KILLED ($((end - pendingStart)) s; background; log in $LOGDIR/$pending.log)"
            KILLED+=("$pending")
        else
            banner "END $pending: FAIL ($((end - pendingStart)) s; background; log in $LOGDIR/$pending.log)"
            stepFailed "$pending" || FATAL_FAILED=${FATAL_FAILED:-$pending}
        fi
    fi
    if $killed; then
        # Steps of the group that never started need to be run too
        for name in ${group//,/ }; do
            if isSelected "$name" && [[ "$started" != *" $name "* ]]; then
                KILLED+=("$name")
            fi
        done
    fi
}

# Wait for the background groups containing any of the named steps, and record
# their steps
# Usage: joinSteps NAME...
joinSteps() {
    local ii name group wanted pids=() groups=()
    for ((ii = 0; ii < ${#BACKGROUND_PIDS[@]}; ii++)); do
        [[ -n "${BACKGROUND_PIDS[$ii]}" ]] || continue  # Already joined
        group=${BACKGROUND_RUNNING[$ii]}
        wanted=false
        for name in "$@"; do
            [[ ",$group," == *",$name,"* ]] && wanted=true
        done
        if $wanted; then
            wait "${BACKGROUND_PIDS[$ii]}" || true
            # No longer running: if we're interrupted while recording or
            # waiting for the next, killBackground mustn't record it again
            BACKGROUND_PIDS[ii]=
            BACKGROUND_RUNNING[ii]=
            recordGroup "$group" false
        else
            pids+=("${BACKGROUND_PIDS[$ii]}")
            groups+=("$group")
        fi
    done
    BACKGROUND_PIDS=("${pids[@]}")
    BACKGROUND_RUNNING=("${groups[@]}")
}

# Print the descendants of a process
# Usage: descendants PID
descendants() {
    local child
    for child in $(ps -A -o pid=,ppid= | awk -v parent="$1" '$2 == parent { print $1 }'); do
        echo "$child"
        descendants "$child"
    done
}

# Kill a process and its descendants
#
# We stop them first, so that none starts another process meanwhile.
# Usage: killTree PID
killTree() {
    local pids
    pids="$1 $(descendants "$1")"
    # shellcheck disable=SC2086
    kill -STOP $pids 2>/dev/null || true
    pids="$1 $(descendants "$1")"
    # shellcheck disable=SC2086
    kill -TERM $pids 2>/dev/null || true
    # shellcheck disable=SC2086
    kill -CONT $pids 2>/dev/null || true
}

# Is a background job of this shell still running?
# (Checking with 'jobs', not 'kill -0', which could find a reused process ID)
# Usage: isRunning PID
isRunning() {
    [[ " $(jobs -pr | tr '\n' ' ') " == *" $1 "* ]]
}

# Kill the running background groups (the run is stopping), and record them
killBackground() {
    local ii
    for ((ii = 0; ii < ${#BACKGROUND_PIDS[@]}; ii++)); do
        [[ -n "${BACKGROUND_PIDS[$ii]}" ]] || continue  # Already joined
        if isRunning "${BACKGROUND_PIDS[$ii]}"; then
            echo "Killing background step(s) ${BACKGROUND_RUNNING[$ii]//,/, }"
            killTree "${BACKGROUND_PIDS[$ii]}"
        fi
        wait "${BACKGROUND_PIDS[$ii]}" 2>/dev/null || true
        recordGroup "${BACKGROUND_RUNNING[$ii]}" true
    done
    BACKGROUND_PIDS=()
    BACKGROUND_RUNNING=()
}

summary() {
    local status=$? ii total=0 fatal=() name
    if [[ -n "$CURRENT_STEP" ]]; then
        # Interrupted
        recordStep "$CURRENT_STEP" "$CURRENT_START" "$(date +%s)" FAIL
        CURRENT_STEP=
    fi
    if [[ ${#BACKGROUND_PIDS[@]} -gt 0 ]]; then
        killBackground
    fi
    echo
    echo "==================== PFS $TITLE summary ===================="
    printf '%-21s %8s  %s\n' STEP SECONDS STATUS
    for name in "${KEPT_STEPS[@]}"; do
        printf '%-21s %8s  %s\n' "$name" - KEPT
    done
    for ((ii = 0; ii < ${#STEP_NAMES[@]}; ii++)); do
        name=${STEP_NAMES[$ii]}
        printf '%-21s %8d  %s\n' "$name" "${STEP_SECONDS[$ii]}" "${STEP_STATUSES[$ii]}"
        total=$((total + STEP_SECONDS[ii]))
        if [[ "${STEP_STATUSES[$ii]}" == FAIL && " ${NONFATAL_FAILED[*]} ${KILLED[*]} " != *" $name "* ]]
        then
            fatal+=("$name")  # Stopped the run (a background one may have failed meanwhile)
        fi
    done
    printf '%-21s %8d  (summed over steps, some of which overlap)\n' TOTAL "$total"
    if $PROFILE && [[ -d "$PROFILE_DIR" ]]; then
        unset PFS_PIPE2D_PROFILE
        if pfsProfileReport.py "$PROFILE_DIR" > "$PROFILE_DIR/report.txt"; then
            echo "Profile summary in $PROFILE_DIR/report.txt"
        else
            warn "Unable to summarize the profiles in $PROFILE_DIR"
        fi
    fi
    echo "Elapsed: $(($(date +%s) - START_TIME)) seconds; timings in $TIMINGS"
    for name in "${NONFATAL_FAILED[@]}"; do
        echo "Non-fatal step '$name' FAILED; see $LOGDIR/$name.log"
    done
    for name in "${KILLED[@]}"; do
        echo "Background step '$name' was killed (or never started) when the run stopped"
    done
    for name in "${fatal[@]}"; do
        echo "FAILED in step '$name'; see $LOGDIR/$name.log"
    done
    if [[ ${#fatal[@]} -gt 0 || ${#KILLED[@]} -gt 0 || ${#NONFATAL_FAILED[@]} -gt 0 ]]; then
        [[ ${#fatal[@]} -gt 0 ]] || echo "FAILED in non-fatal step(s): ${NONFATAL_FAILED[*]}"
        [[ $status -ne 0 ]] || status=1
    elif [[ $status -ne 0 ]]; then
        echo "FAILED (exit status $status)"
    fi
    if [[ $status -ne 0 ]]; then
        # Steps that failed (or were killed) have no stamp, so -R reruns them
        # (and whatever depends on them)
        echo "Once fixed, resume with:"
        echo "    $RESUME_COMMAND"
    else
        echo "Done with $TITLE."
    fi
    exit "$status"
}

trap summary EXIT
trap 'exit 130' INT TERM

if isSelected repo && [[ -e "$TIMINGS" ]]; then
    mv "$TIMINGS" "$TIMINGS.prev"
fi
mkdir -p "$LOGDIR"
eups list -s > "$LOGDIR/versions.txt" 2>&1 || warn "Unable to record the package versions"
rm -rf "$BACKGROUND_DIR"
mkdir -p "$BACKGROUND_DIR"
if $PROFILE; then
    # Python imports usercustomize at startup, if user site customization is enabled
    python -c 'import site, sys; sys.exit(not site.ENABLE_USER_SITE)' ||
        die "Can't profile: Python user site customization is disabled (PYTHONNOUSERSITE or -s?)"
    export PYTHONPATH="${PFS_PIPE2D_DIR:?pfs_pipe2d is not set up}/etc/profiling${PYTHONPATH:+:$PYTHONPATH}"
    # A fresh run starts with no profiles; otherwise keep those of steps not rerun
    isSelected repo && rm -rf "${PROFILE_DIR:?}"
    mkdir -p "$PROFILE_DIR"
fi

for name in $ALL_STEPS; do
    isSelected "$name" || continue
    # Wait for the background steps that this one needs
    waits=$(waitsFor "$name")
    if [[ -n "$waits" ]]; then
        # shellcheck disable=SC2086
        joinSteps $waits
        [[ -z "$FATAL_FAILED" ]] || exit 1
    fi

    group=$(groupOf "$name")
    if [[ -n "$group" ]]; then
        [[ "$STARTED_GROUPS" == *" $group "* ]] || startGroup "$group"
        continue
    fi

    echo
    banner "START $name"
    CURRENT_STEP=$name
    CURRENT_START=$(date +%s)
    if [[ "$name" == repo ]]; then
        clearAllStamps  # A new repo invalidates everything
    else
        clearStamp "$name"
    fi
    inputs=$(stepInputs "$name") || inputs=  # What the step uses, as it starts
    set +e
    runStep "$name" 2>&1 | tee "$LOGDIR/$name.log"
    status=${PIPESTATUS[0]}
    set -e
    end=$(date +%s)
    CURRENT_STEP=
    stepStatus=$(statusName "$status")
    [[ "$stepStatus" == FAIL ]] || writeStamp "$name" "$inputs"
    recordStep "$name" "$CURRENT_START" "$end" "$stepStatus"
    banner "END $name: $stepStatus ($((end - CURRENT_START)) s)"
    if [[ "$stepStatus" == FAIL ]] && ! stepFailed "$name"; then
        exit "$status"
    fi
done
# shellcheck disable=SC2086
joinSteps ${BACKGROUND_GROUPS//,/ }
[[ -z "$FATAL_FAILED" ]] || exit 1
if [[ ${#NONFATAL_FAILED[@]} -gt 0 ]]; then
    exit 1
fi
