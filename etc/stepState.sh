# State of the steps of the integration test (bin/pfs_integration_test.sh)
#
# Sourced by the driver; not executable on its own.
#
# When a step succeeds (or is skipped), the driver writes a stamp file,
# STATE_DIR/STEP, recording:
#   id      a unique identifier for this execution of the step
#   inputs  a fingerprint of what the step used: its manifest sections, the
#           options that affect it, and the ids of the steps it depends on
#   date    when it finished
#   code    then one "PACKAGE VERSION" line per set-up package (local git
#           packages have their 'git describe' appended), for information
#
# A step is current if its stamp's inputs match the fingerprint computed now:
# rerunning a step gives it a new id, which makes the steps that depend on it
# stale, and so on down the chain. Changes to the code are deliberately not
# part of the fingerprint (fixing the code and resuming is what resuming is
# for), but kept steps done with different code are reported.
#
# Requires these from the driver: ALL_STEPS, STATE_DIR, TIMINGS, RERUN,
# DATASTORE, FIBER_FRACTION, MAX_WALL, and the functions 'manifest' (runs
# pfsManifest.py on the manifest), 'die' and 'warn'.

# Print the direct dependencies of a step: the steps whose products it reads
#
# A step not listed here depends on every step before it (safe, if slow).
# Usage: dependsOn STEP
dependsOn() {
    local name result=
    case $1 in
        repo) ;;
        ingest) echo repo ;;
        flat | nirCalibs | bias) echo ingest ;;
        dark) echo bias ;;
        bootstrap) echo dark flat nirCalibs ;;
        imagePsf) echo bootstrap ;;
        detectorMap) echo imagePsf ;;
        fiberProfiles | measureFiberProfiles) echo detectorMap ;;
        fiberProfilesQa | detectorMapQa | fiberNorms) echo fiberProfiles ;;
        fiberNormsQa | observing | science) echo fiberNorms ;;
        observingQa) echo observing ;;
        scienceQa | export) echo science ;;
        *)
            for name in $ALL_STEPS; do
                [[ "$name" == "$1" ]] && break
                result+="$name "
            done
            echo "${result% }"
            ;;
    esac
}

# Print the arguments of 'pfsManifest.py fingerprint' for a step: the steps
# whose manifest sections it reads
#
# The ingest step's fingerprint includes the visits of every step and the
# fiberProfiles groups: they determine the raw data ingested, the trimming of
# the pfsConfigs, and the definitions that can be made only once per repo (the
# fiberProfiles inputs and the science combination). So a change to any of
# them makes ingest stale, and resuming from ingest starts a new repo.
# Usage: manifestSections STEP
manifestSections() {
    case $1 in
        ingest) echo --definitions ingest ;;
        detectorMapQa) echo detectorMap ;;
        # science provides the default visit of these
        fiberProfilesQa | observing | observingQa) echo "$1" science ;;
        measureFiberProfiles) echo measureFiberProfiles fiberProfiles ;;  # fiberProfiles is the default
        *) echo "$1" ;;
    esac
}

# Print the driver's options that affect a step's products
# Usage: stepOptions STEP
stepOptions() {
    echo "rerun $RERUN"
    echo "datastore $DATASTORE"
    case $1 in
        ingest) echo "fraction $FIBER_FRACTION" ;;
        checks) echo "maxWall $MAX_WALL" ;;
        *Qa) echo "drpQa ${DRP_QA_DIR:+available}" ;;  # They're skipped without drp_qa
    esac
}

# Print a short hash of stdin
hashOf() {
    if command -v sha256sum >/dev/null; then
        sha256sum | cut -c1-16
    else
        shasum -a 256 | cut -c1-16
    fi
}

# Print a field of a step's stamp (empty if there's no stamp)
# Usage: stampField STEP KEY
stampField() {
    [[ -f "$STATE_DIR/$1" ]] || return 0
    awk -v key="$2" '$1 == key { print $2; exit }' "$STATE_DIR/$1"
}

# Print the fingerprint of a step's inputs, as they are now
#
# Call it in an assignment and check the status: errors aren't fatal in a
# command substitution.
# Usage: stepInputs STEP
stepInputs() {
    local step=$1 dep sections fingerprint
    sections=$(manifestSections "$step")
    # shellcheck disable=SC2086
    fingerprint=$(manifest fingerprint $sections) || return 1
    {
        echo "step $step"
        echo "manifest $fingerprint"
        stepOptions "$step"
        for dep in $(dependsOn "$step"); do
            echo "after $dep $(stampField "$dep" id)"
        done
    } | hashOf
}

# Print the versions of the set-up packages, one "PACKAGE VERSION" per line
#
# For a package set up from a git working directory (LOCAL:...), append the
# 'git describe' of its working directory.
codeVersions() {
    local name version dir describe
    eups list -s 2>/dev/null | while read -r name version _; do
        if [[ "$version" == LOCAL:* ]]; then
            dir=${version#LOCAL:}
            if describe=$(git -C "$dir" describe --always --dirty --abbrev=12 2>/dev/null); then
                version+="@$describe"
                if [[ "$describe" == *-dirty ]]; then
                    # Distinguish successive uncommitted states
                    version+=":$(git -C "$dir" diff HEAD 2>/dev/null | hashOf)"
                fi
            fi
        fi
        echo "$name $version"
    done
}

# Record the versions of the set-up packages (call once per run)
recordCodeVersions() {
    mkdir -p "$STATE_DIR"
    codeVersions > "$STATE_DIR/.code"
}

# Remove a step's stamp (before running it, so a failure leaves none)
# Usage: clearStamp STEP
clearStamp() {
    rm -f "$STATE_DIR/$1"
}

# Remove all stamps (a new repo invalidates everything)
clearAllStamps() {
    [[ -d "$STATE_DIR" ]] || return 0
    find "$STATE_DIR" -mindepth 1 -maxdepth 1 -type f ! -name '.*' -exec rm -f {} +
}

# Record that a step succeeded (or was skipped)
#
# INPUTS is the fingerprint of the step's inputs, computed (with stepInputs)
# when the step started, so that it describes what the step used even if the
# manifest changes while it runs; if empty, it's computed now (for adopting).
# Never fails: a step whose state can't be recorded is simply rerun on resume.
# Usage: writeStamp STEP [INPUTS [adopted]]
writeStamp() {
    local step=$1 inputs=$2 adopted=$3 id
    if [[ -z "$inputs" ]] && ! inputs=$(stepInputs "$step"); then
        warn "Unable to record the state of step $step: it will be rerun on resuming"
        return 0
    fi
    id=$(printf '%s %s %s %s %s\n' "$step" "$inputs" "$(date +%s)" "$$" "$RANDOM$RANDOM" | hashOf)
    mkdir -p "$STATE_DIR"
    {
        echo "id $id"
        echo "inputs $inputs"
        echo "date $(date '+%Y-%m-%dT%H:%M:%S')"
        echo "code"
        if [[ -z "$adopted" && -f "$STATE_DIR/.code" ]]; then
            cat "$STATE_DIR/.code"
        fi
    } > "$STATE_DIR/$step.tmp" && mv "$STATE_DIR/$step.tmp" "$STATE_DIR/$step" ||
        warn "Unable to record the state of step $step: it will be rerun on resuming"
    return 0
}

# Is a step current? (It has a stamp, and its inputs haven't changed.)
# Usage: isCurrent STEP
isCurrent() {
    local inputs
    [[ -f "$STATE_DIR/$1" ]] || return 1
    # The repo might have been deleted
    [[ "$1" != repo || -e "$DATASTORE/butler.yaml" ]] || return 1
    inputs=$(stepInputs "$1") || return 1
    [[ "$inputs" == "$(stampField "$1" inputs)" ]]
}

# Print the packages whose versions differ between a step's stamp and now
# ("unknown" if the stamp doesn't record them)
# Usage: changedCode STEP
changedCode() {
    [[ -f "$STATE_DIR/.code" ]] || return 0
    awk '
        FNR == 1 { file++ }
        file == 1 && inCode { old[$1] = $2; numOld++ }
        file == 1 && $1 == "code" { inCode = 1 }
        file == 2 { new[$1] = $2 }
        END {
            if (numOld == 0) { print "unknown"; exit }
            for (name in new) if (!(name in old) || old[name] != new[name]) print name
            for (name in old) if (!(name in new)) print name
        }' "$STATE_DIR/$1" "$STATE_DIR/.code" | sort | tr '\n' ' ' | sed 's/ $//'
}

# Warn about kept steps that were done with different code, grouped by the
# packages that changed
# Usage: reportChangedCode STEP...
reportChangedCode() {
    local name packages ii found keys=() values=()
    for name in "$@"; do
        packages=$(changedCode "$name")
        [[ -n "$packages" ]] || continue
        found=false
        for ((ii = 0; ii < ${#keys[@]}; ii++)); do
            if [[ "${keys[$ii]}" == "$packages" ]]; then
                values[ii]+=" $name"
                found=true
            fi
        done
        if ! $found; then
            keys+=("$packages")
            values+=("$name")
        fi
    done
    [[ ${#keys[@]} -gt 0 ]] || return 0
    warn "Keeping steps done with different code (rerun them with -s if that matters):"
    for ((ii = 0; ii < ${#keys[@]}; ii++)); do
        if [[ "${keys[$ii]}" == unknown ]]; then
            echo "    code not recorded (adopted from the timings): ${values[$ii]}" >&2
        else
            echo "    ${keys[$ii]} changed: ${values[$ii]}" >&2
        fi
    done
}

# Adopt the steps that succeeded according to the timings file
#
# For a work directory from before the state was recorded: a step is adopted
# if its last entry in the timings is OK or SKIP, and the steps it depends on
# were adopted and last finished before it last started (else it used their
# products from before they were rerun).
adoptTimings() {
    local name status start dep ok depEnd adopted=" " last
    [[ -f "$TIMINGS" ]] || return 0
    echo "No record of the state of the steps: adopting those that succeeded according to $TIMINGS"
    for name in $ALL_STEPS; do
        # Last entry: START END STATUS
        last=$(awk -F'\t' -v step="$name" '$1 == step { last = $2 " " $3 " " $4 } END { print last }' \
            "$TIMINGS")
        read -r start _ status <<< "$last"
        [[ "$status" == OK || "$status" == SKIP ]] || continue
        ok=true
        for dep in $(dependsOn "$name"); do
            if [[ "$adopted" != *" $dep "* ]]; then
                ok=false
                break
            fi
            depEnd=$(awk -F'\t' -v step="$dep" '$1 == step { end = $3 } END { print end }' "$TIMINGS")
            [[ -n "$depEnd" && "$depEnd" -le "$start" ]] || ok=false
        done
        $ok || continue
        writeStamp "$name" "" adopted
        adopted+="$name "
    done
}

# Prepare the state directory, and record the versions of the set-up packages
#
# A work directory used before the state was recorded (it has a timings file,
# but no state) adopts the steps that succeeded, unless it's starting afresh.
# Usage: initState FRESH
initState() {
    if [[ ! -f "$STATE_DIR/.code" && "$1" != true ]]; then
        adoptTimings
    fi
    recordCodeVersions
}

# Work out which of the candidate steps to run when resuming
#
# A candidate is kept if it's current and none of the steps it depends on will
# run; the checks always run. Resuming from 'ingest' requires a new repo (it
# refuses to ingest into an existing one), so that runs everything.
#
# Sets RUN_STEPS (" step step ... ", in order) and KEPT_STEPS (array).
# Usage: planResume CANDIDATE...
planResume() {
    local name dep keep candidates=" $* "
    RUN_STEPS=" "
    KEPT_STEPS=()
    for name in $ALL_STEPS; do
        [[ "$candidates" == *" $name "* ]] || continue
        keep=false
        if [[ "$name" != checks ]] && isCurrent "$name"; then
            keep=true
            for dep in $(dependsOn "$name"); do
                [[ "$RUN_STEPS" == *" $dep "* ]] && keep=false
            done
        fi
        if $keep; then
            KEPT_STEPS+=("$name")
        else
            RUN_STEPS+="$name "
        fi
    done
    if [[ "$RUN_STEPS" == *" ingest "* && "$RUN_STEPS" != *" repo "* ]]; then
        echo "The ingest step needs a new repo: running everything"
        RUN_STEPS=" "
        KEPT_STEPS=()
        for name in $ALL_STEPS; do
            [[ "$candidates" == *" $name "* || "$name" == repo ]] && RUN_STEPS+="$name "
        done
    fi
    return 0
}

# Print a command line, quoted for the shell, with -R added (once)
# Usage: resumeCommandLine COMMAND ARG...
resumeCommandLine() {
    local arg line
    line="$(printf '%q' "$1") -R"
    shift
    for arg in "$@"; do
        [[ "$arg" == -R ]] && continue
        line+=" $(printf '%q' "$arg")"
    done
    echo "$line"
}
