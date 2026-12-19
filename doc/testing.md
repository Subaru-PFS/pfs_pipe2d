# Integration test

The integration test (`bin/pfs_integration_test.sh`) runs the whole 2D DRP,
from bias to `pfsCoadd`, on a small subset of real Subaru data. It then runs
drp_qa on the products, and finally runs pass/fail checks
(`pfsPipe2dChecks.py`).

The weekly test (`weekly/process_weekly.sh`) runs the same script on a larger
set of real data (two spectrographs, all four arms): see
[Weekly test](#weekly-test) below.


## Data

The data are in the `drp_stella_data` package (git-lfs). They are a Run 31
subset of b1 and r1 data, as unmodified telescope files:

- `raw/sps/PFSA%06d%1d%1d.fits`: 54 raw images (27 visits x {b1, r1}).
- `raw/pfsConfig/pfsConfig-0x%016x-%06d.fits`: one per visit.
- `manifest.yaml`: describes what each visit is for (see below).
- `checks/baseline.json`: regression baseline for the checks.
- `README.md`: provenance of each visit.

Visit roles (from `manifest.yaml`):

| Step | Visits | What |
|---|---|---|
| bias | 152324..152326 | biases |
| dark | 152348..152350 | darks |
| bootstrap | 152439, 152445 | IIS Ne arc + IIS quartz (engineering fibers) |
| imagePsf | b1: 155885, 152671; r1: 155885 | sparse ("shaka") Ne arc; plus a dense HgCd arc for b, where Ne has few lines |
| detectorMap | 152652, 152662, 152665, 152668, 152671, 152675 | quartz trace + one arc per lamp (Ar, Xe, Kr, HgCd, Ne) |
| fiberProfiles | 2 of the 4 MOD4 groups: 153013..153017:2 + darks 153005..153006; 153645..153649:2 + darks 153637..153638 | 3 slit dithers (home, -0.2 pix, +0.2 pix) + 2 darks per group |
| fiberNorms | 152652 | quartz |
| science | 155085, 155086 | specz_cos, one pfsDesign, combined into `pfsCoadd` |

### Fibers processed

To save time, only some of the fibers are processed beyond extraction.
In the `ingest` step, `pfsTrimFibers.py` writes copies of the pfsConfigs of the
`observing` and `science` visits (into `PREFIX/pfsConfig`, which is what gets
ingested) with unwanted fibers set to `targetType=SCIENCE_MASKED`.
`reduceExposure` extracts those fibers (so they're modeled when extracting
their neighbours) and then drops them from the `pfsArm`, so nothing downstream
sees them. The fibers masked are:

- fibers without a fiberProfile: the two profile groups cover about half of the
  fibers, so the other half can't be extracted; and
- all but a fraction (`fibers.scienceFraction` in the manifest, or `-f`) of the
  SCIENCE fibers, chosen by `catId,objId` so the same targets are kept in every
  visit.

SKY and FLUXSTD fibers with profiles are always kept; the test fails in the
`ingest` step if fewer than `fibers.minSky`/`fibers.minFluxStd` remain. With
the defaults, each science visit keeps 52 SCIENCE, 46 SKY and 18 FLUXSTD
fibers on SM1. The detectorMap is still fit using all fibers.

The fibers without profiles are lit in the quartz and science exposures, but
not modeled, so a little of their light leaks into their neighbours'
extraction, and the scattered-light model misses their light: the extracted
spectra are a little worse than in production. That is the price of a fast
test.


## Steps

Steps start in this order. Each one can be run on its own with `-s`.
Steps marked † run in the background (see below).

| Step | What it does | Output collection |
|---|---|---|
| `repo` | Creates a new repo (`makePfsTestRepo.py`); **deletes any existing one** | |
| `ingest` | Ingests raws and pfsConfigs; writes curated calibs | `PFS/raw/sps`, `PFS/raw/pfsConfig`, `PFS/calib` |
| `flat` † | Makes and ingests a fake `fiberFlat` (`makeFakeFlat.py`, with `--doNir` if there are n cameras); certifies it | `$RERUN/fakeFlat` |
| `nirCalibs` † | n arm only (SKIP otherwise): ingests the NIR darks from the manifest's `calibs.nirDark` files, and installs its `calibs.makePfsCalibs` products (`badRefPixels`, `h4Linearity`) from drp_pfs_data with `makePfsCalibs.py`; certifies them (the n defects are curated calibs, from `ingest`) | `$RERUN/nirCalibs/...` |
| `bias` | `bias.yaml`; certify | `$RERUN/bias` |
| `dark` | `dark.yaml`; certify | `$RERUN/dark` |
| `bootstrap` | `bootstrap.yaml`, once per camera (in parallel, with `-J` cores each, at most `-K` at once); then certify `detectorMap_bootstrap` | `$RERUN/bootstrap/<camera>` |
| `imagePsf` | `fitImagePsf.yaml#fit`, starting from the bootstrap detectorMap, with boxcar extraction (there are no fiberProfiles yet); certify `imagePsf` (used to correct the trace centroids in the detectorMap fit and the reductions) | `$RERUN/imagePsf` |
| `detectorMap` | `detectorMap.yaml`, starting from the bootstrap; certify `detectorMap_calib` | `$RERUN/detectorMap` |
| `fiberProfiles` | `defineFiberProfilesInputs.py` + `fitFiberProfiles.yaml`; certify. Groups that apply to different cameras (see the manifest) are separate fiberProfiles runs (`$RERUN_1`, `$RERUN_2`, ...), each processed for its cameras only | `$RERUN/fiberProfiles` |
| `fiberProfilesQa` † | drp_qa: `fiberProfilesQa.yaml` on the certified fiberProfiles (selected with the first science visit, or the manifest's `fiberProfilesQa` visits) | `$RERUN/fiberProfilesQa` |
| `detectorMapQa` † | Validates the certified detectorMap, as drp_qa's `calib detectorMaps measure`: reduces the `detectorMap` exposures with it (`reduceExposure.yaml`, no fiberNorms; the `detectorMap` step's ISR and CR masks are reused if `pfsCompareConfigs.py` finds that they were made with `reduceExposure.yaml`'s configs, apart from the CR grouping), then `drpQA.yaml#imageQualityQa,dmLineResiduals,reductionStats`. It needs the fiberProfiles, so it follows them | `$RERUN/detectorMapQa` |
| `measureFiberProfiles` † | Smoke test of `measureFiberProfiles.yaml` on one bright profile exposure (output renamed `fiberProfiles_measured`, never certified) | `$RERUN/measureFiberProfiles` |
| `fiberNorms` | `fiberNorms.yaml`; certify `fiberNorms_calib` | `$RERUN/fiberNorms` |
| `fiberNormsQa` † | drp_qa: `drpQA.yaml#imageQualityQa,dmLineResiduals,reductionStats` on the `fiberNorms` exposures | `$RERUN/fiberNormsQa` |
| `observing` † | `observing.yaml` on the manifest's `observing` visits (the quartz and the first science visit; that is also the default if the manifest has no `observing` step) | `$RERUN/observing` |
| `observingQa` † | drp_qa: `drpQA.yaml#imageQualityQa,dmLineResiduals,reductionStats` on the `observing` exposures | `$RERUN/observingQa` |
| `science` | `defineCombination.py` + `science.yaml` (to `pfsCoadd`) | `$RERUN/science` |
| `scienceQa` † | drp_qa: `drpQA.yaml#imageQualityQa,dmLineResiduals,reductionStats` on the science exposures | `$RERUN/scienceQa` |
| `export` | `exportPfsProducts.py` of the science products | `$PREFIX/<DIRNAME>_export` (directory) |
| `checks` | `pfsPipe2dChecks.py run`; its exit status is the test's | `$PREFIX/checks` |

Each drp_qa step (`*Qa`) follows the step whose products it measures as soon
as it can, so a problem shows up early. They are skipped if drp_qa isn't set
up. The checks judge each step's measurements separately, so a visit reduced
by more than one step (e.g., the fiberNorms quartz and the first science visit,
which the `observing` step also reduces) is judged for each reduction.

Steps off the critical path (†) run in the background, overlapping the steps
that follow, since nothing downstream reads their products: the fake flat
and NIR calibs (until `bootstrap`, whose ISR applies them), the drp_qa steps,
`measureFiberProfiles`, and `observing` (with `observingQa`), which is
independent of `science` (`science.yaml` reduces its exposures itself). The
`checks` step waits for all of them. A background step's log is only in
`$PREFIX/logs/<step>.log`, not on the terminal; its start is announced, and its
end when the driver next waits for it. If the run stops (a failure, or Ctrl-C),
the background steps are killed. Running steps at the same time takes more
memory (several `pipetask` runs at once; a `reduceExposure` quantum needs up
to ~8 GB). `-J CORES` sets the cores of each background step (default: as
`-j`), and `-K NUM` the maximum number of background steps running at once
(default: no limit), so at most `-j` + `-J` x `-K` processes run. `-S` runs
everything one step at a time.

Calibs are certified into `PFS/calib` with the manifest's validity window.
The default rerun is `integration` and the default repo directory is
`$PREFIX/INTEGRATION`.

Each step writes its log to `$PREFIX/logs/<step>.log` and appends a line
(`STEP START END OK|FAIL|SKIP`) to `$PREFIX/timings.tsv`. At the end the script
prints a table of step times. If a step fails, it names the step and its log,
and prints the command to resume with (see below).


## Running by hand

Set up the stack, the packages under test, drp_qa and fluxmodeldata:

```sh
source /path/to/stack/loadLSST.bash
setup pfs_pipe2d                      # or setup -jr for each package being tested:
setup -jr /path/to/datamodel
setup -jr /path/to/obs_pfs             # the imagePsf needs drp_stella and obs_pfs with PIPE2D-1823
setup -jr /path/to/drp_pfs_data
setup -jr /path/to/drp_stella
setup -jr /path/to/drp_qa             # optional: without it the *Qa steps and drp_qa checks SKIP
setup -jr /path/to/pfs_pipe2d
setup -jr /path/to/fluxmodeldata      # required (fitFluxReference), e.g. ambre-20230608-small
```

Then:

```sh
# Full run: clones drp_stella_data (branch tickets/PIPE2D-xxxx, or master) into PREFIX
pfs_integration_test.sh -b tickets/PIPE2D-xxxx -j 4 /path/to/PREFIX

# Use the drp_stella_data that is already set up (no git clone/update)
setup -jr /path/to/drp_stella_data
pfs_integration_test.sh -G -j 4 /path/to/PREFIX

# Use a different manifest
pfs_integration_test.sh -G -m /path/to/manifest.yaml -j 4 /path/to/PREFIX

# Process all the SCIENCE fibers (that have profiles)
pfs_integration_test.sh -G -f 1 -j 4 /path/to/PREFIX

# Process everything but don't run the checks
pfs_integration_test.sh -G -T -j 4 /path/to/PREFIX
```

Options: `-b BRANCH` (drp_stella_data branch), `-r RERUN`, `-d DIRNAME`,
`-j CORES` (`-c` is a deprecated alias), `-J CORES` and `-K NUM` (background
steps; see above), `-G`, `-m MANIFEST` (implies `-G` unless `-b` is given),
`-f FRACTION` (fraction of SCIENCE fibers to process), `-s STEPS`, `-R`
(resume; see below), `-S`
(serial: no background steps), `-F` (no forkserver; see below), `-T`, `-P`
(profile; see below), `-W SECONDS` (wall time above which the checks WARN;
default: the manifest's `checks.maxWallTime`).

`pipetask` runs with `--no-versions` (recording the package versions runs
`git diff` on every locally set-up package, which takes several seconds per
run); instead, the set-up packages are listed once in
`$PREFIX/logs/versions.txt`. If obs_lsst is set up (it's an optional dependency of cp_pipe), the
script unsets it up, as every `butler` command would import it.

`pipetask` starts its processes with a forkserver
(`--start-method forkserver`) rather than spawning each one: spawning a
process re-imports `pipetask` and the pipeline's modules (several seconds), and
`pipetask` starts them one at a time. `-F` spawns them instead
(`--start-method spawn`), in case the forkserver causes trouble.

A failure of `measureFiberProfiles`, a drp_qa step (`*Qa`) or `export` doesn't stop the run, but
makes the exit status nonzero (and the checks report the failed step).

### Resuming

Fix the problem, then run the command that the failed run printed: the same
command, with `-R` added. For example:

```sh
pfs_integration_test.sh -R -G -j 4 /path/to/PREFIX
```

With `-R`, only the steps that aren't current run. Each step that succeeds
(or is skipped) writes a stamp, `$PREFIX/state/<step>`, so the driver knows:

- which steps succeeded: a step that failed, or a background step that was
  killed when the run stopped, has no stamp, so it runs again;
- what each step used: the stamp records a fingerprint of the step's manifest
  sections (`steps.<step>`, plus everything at the top level but `title`,
  `dataRoot`, `steps` and `checks`), the options that affect it (`-r`, `-d`;
  `-f` for `ingest`; whether drp_qa is set up, for the `*Qa` steps, which are
  skipped without it), and the identifiers of the stamps of the steps it
  depends on. Editing a step's config in the manifest reruns that step.
  Changing the visits or cameras of any step, or the fiberProfiles groups,
  changes the raw data and the definitions made once per repo (the
  fiberProfiles inputs and the science combination), so that reruns
  everything, from a new repo.
- what depends on what: rerunning a step gives it a new stamp, which makes
  the steps that depend on it stale, so they run too. The dependencies are
  listed in `etc/stepState.sh` (`dependsOn`).

The checks always run. Changes to the code don't make a step stale: fixing
the code and resuming is what `-R` is for. But each stamp records the versions
of the set-up packages (with the `git describe` of those set up from a
working directory), and `-R` warns about steps it keeps that were done with
different code; rerun them with `-s` if that matters. `-R` with `-s` considers
only the steps listed. Resuming from `ingest` (or without the repo) needs a
new repo, so it runs everything. The first time the driver runs in a work
directory from before the stamps existed, it adopts the steps that succeeded
according to `timings.tsv` (without their code versions), provided the steps
they depend on didn't run again after them.

`-s` without `-R` runs exactly the steps listed, whether or not they're
current; the steps that depend on them become stale, so a later `-R` reruns
them.

Before a step runs, its own output collections (`$RERUN/<step>` and the runs
under it) are removed. Their certified calibs go with them, so re-certifying
doesn't conflict. If certification still conflicts (e.g., something was
certified by hand), the step fails and prints the `butlerDecertify.py` command
to run. `defineFiberProfilesInputs.py` can't be redone, so it's skipped if
its outputs already exist. Nor can `defineCombination.py` with the same name,
so the science combination is named after a hash of its visits
(`object-<hash>`): an existing combination with that name has the same visits,
and is reused.

You can also rerun the checks alone, without touching the repo:

```sh
pfsPipe2dChecks.py run PREFIX/INTEGRATION --manifest $DRP_STELLA_DATA_DIR/manifest.yaml \
    --rerun integration --outdir /tmp/checks --timings PREFIX/timings.tsv
```

### Profiling

`-P` profiles every Python process (including the process that `pipetask`
spawns for each quantum) with a simple wall-clock sampler
(`pfs.pipe2d.sampler`). We don't use cProfile (or `pipetask --profile`):
on Python 3.12 and 3.13 it loses the callers of pybind11 methods, so the
time spent in functions like `run` goes unattributed.

```sh
pfs_integration_test.sh -G -P -j 4 /path/to/PREFIX
```

Each step's profiles go in `PREFIX/profile/STEP` (replaced when the step is
rerun; a run that includes the `repo` step starts afresh): one file of "collapsed"
stacks per process (viewable with, e.g., speedscope or `flamegraph.pl`). At the
end, `PREFIX/profile/report.txt` summarizes them: time per step, then for each
step the time per task, and the top functions (inclusive and exclusive) and
lines. To summarize again, or for a single task:

```sh
pfsProfileReport.py PREFIX/profile --label FitImagePsfTask
```

Notes:

- Times are summed over processes, so with `-j` (and background steps) they
  add up to more than the elapsed time. Idle processes count too (e.g., the `pipetask` parent waiting
  for its children); each process is labelled (by task, or by program), so
  they're easy to tell apart.
- Only the main thread is sampled. While a C++ call holds the GIL, the
  sampler can't run; that time goes to the stack when the sampler next runs.
- The sampler starts from a `usercustomize` module in
  `$PFS_PIPE2D_DIR/etc/profiling`, put on the `PYTHONPATH`; user site
  customization must be enabled (no `PYTHONNOUSERSITE`). The sampler
  restarts in each process forked by the forkserver. To profile anything
  else: `PYTHONPATH=$PFS_PIPE2D_DIR/etc/profiling:$PYTHONPATH
  PFS_PIPE2D_PROFILE=/path/to/profiles COMMAND`.


## Jenkins

`jenkins/trigger_integrationTest.py BRANCH` starts a Jenkins build, which runs
`jenkins/jenkins_integrationTest.sh`. That script:

1. Clones and builds datamodel, pfs_utils, obs_pfs, drp_pfs_data, drp_stella,
   drp_qa and pfs_pipe2d on `BRANCH`, falling back to the default branch
   (`master`, or `main` for drp_qa). drp_qa is pure python, so it is set up
   but not built with scons.
2. Sets up fluxmodeldata.
3. Runs `pfs_integration_test.sh -b BRANCH -j CORES WORKDIR`. This also clones
   drp_stella_data on `BRANCH`, falling back to master.
4. Notifies the user who started the build (Slack and e-mail) with the result.
   The notification includes the first lines of `WORKDIR/checks/summary.md`
   (overall status, counts and total wall time), when it exists.

So, to test changes in several packages together, use the same ticket branch
name in each of them.


## Manifest

`drp_stella_data/manifest.yaml` describes the data; the script and the checks
take everything about the data from it, through `pfsManifest.py`.

```yaml
name: integration-run31
instrument: lsst.obs.pfs.PrimeFocusSpectrograph
instrumentName: PFS
validity: {begin: "2026-10-15T00:00:00", end: "2026-12-01T00:00:00"}  # certification window
cameras: [b1, r1]
raw: {sps: raw/sps, pfsConfig: raw/pfsConfig, ramps: raw/ramps}       # relative to the manifest
steps:
  bias: {visits: "152324..152326"}
  bootstrap:
    visits: [152439, 152445]
    config: ["bootstrap:targetType=[ENGINEERING]", ...]  # applied to the step's pipetask runs
    cameraConfig: {b1: ["bootstrap:spectralOffset=-10"], r1: ["bootstrap:spectralOffset=-5"]}
  fiberProfiles:
    groups: [{bright: "153013..153017:2", dark: "153005..153006"}, ...]
  observing:
    visits: [152652, 155085]
    config: ["reduceExposure:doApplySkyNorms=False"]
  science:
    visits: [155085, 155086]
    config: ["reduceExposure:doApplySkyNorms=False"]
  ...
fibers:                       # fibers processed beyond extraction (see above)
  steps: [observing, science] # visits whose pfsConfigs are modified
  scienceFraction: 0.25
  minSky: 20
  minFluxStd: 10
checks:
  maxWallTime: 2700           # seconds; exceeding it is a WARN
  baseline: checks/baseline.json
  thresholds:                 # optional overrides of check thresholds
    detectorMapRmsX: {warn: 0.1, fail: 0.3}
```

- Visits: an int, `"a..b"` (inclusive), `"a..b:s"` (step `s`), or a list of
  these.
- Any step may have `cameraVisits` (mapping of camera to visits), which
  replaces the step's `visits` for those cameras (e.g., the imagePsf uses an
  extra arc for b). A key may also be an arm (e.g., `m`), applying to all the
  step's cameras of that arm; a camera key takes precedence.
- Any step may have `config` (list of `label:field=value`), `cameraConfig`
  (appended when that camera is processed alone; keys are cameras or arms),
  `cameras` (subset of the top-level cameras) and `pipeline` (alternative
  pipeline yaml).
- A fiberProfiles group may have `cameras` (cameras or arms; default: all the
  step's cameras). Cameras with the same groups are processed as one
  fiberProfiles run.
- Optional `fiberProfilesQa` step: the visits that select the fiberProfiles to
  measure (default: the first science visit).
- Optional top-level keys: `title` (for banners and the summary; default
  `integration test`); `dataRoot` (directory against which the data paths are
  resolved, which may refer to environment variables; default: the manifest's
  directory); `calibs` (calibs that the test doesn't build: `nirDark`, a list
  of `{type: nirDark|nirDark_irp4, path: DIR, cameras: [...]}` read from
  `DIR/<type>-<camera>.fits`; `makePfsCalibs`, a list of products for
  `makePfsCalibs.py`).
- The `observing` step is optional: without it, the fiberNorms visits plus the
  first science visit are used, with `reduceExposure:doApplySkyNorms=False`.
- `checks.thresholds.<name>` overrides a check threshold: `warn` and/or
  `fail`, and/or per-arm entries (e.g., `n: {warn: 0.2, fail: 0.4}`) that
  override those for that arm. Thresholds evaluated on products that combine
  arms (`goodSpectra`, `badPixels`, `zeroSpectra`, `skyResidual`, `coverage`,
  `fluxStandards`) can't have per-arm entries. A bad override is a FAIL
  (`setup.thresholds`).
- Unknown top-level keys are allowed.

Useful commands:

```sh
M=$DRP_STELLA_DATA_DIR/manifest.yaml
pfsManifest.py $M validate           # are all raw and pfsConfig files present?
pfsManifest.py $M visits science
pfsManifest.py $M where detectorMap  # butler WHERE clause
pfsManifest.py $M config bootstrap --camera b1
pfsManifest.py $M profileRuns        # cameras and defineFiberProfilesInputs.py arguments
```


## Checks

`pfsPipe2dChecks.py run` reads the repo (read-only) and evaluates checks in
tiers:

| Tier | What |
|---|---|
| `completeness` | Every calib certified; every product each step should write, per camera/visit; fiber/target coverage of pfsMerged, pfsCalibrated, pfsCoadd |
| `sanity` | Pixel checks on pfsMerged, pfsArm, pfsCalibrated, pfsCoadd (unmasked fraction over b+r, finite positive variance, sky, LSF); flux standards fitted by fitFluxReference |
| `calibQuality` | imagePsf size, and that the detectorMap fit corrected its traces with it (and how much of the correction was interpolated over an unreliable PSF model); detectorMap fit (reserved robust RMS and softening, chi^2, lines, fibers used); science detectorMap adjustment (RMS, softening), and the adjustment of each detectorMap exposure with the certified detectorMap (`validation*` thresholds: single-lamp exposures are looser); metrics only, for regression: the lines and traces of each fit separately, and the reserved lines before outlier rejection; fiberProfiles coverage; fiberNorms |
| `drpQa` | drp_qa's own `gate` per image of each per-exposure `*Qa` step; `reductionStats`; fiberProfilesQa wing excess (WARN if a profile is over drp_qa's FAIL limit); slit offset outliers (per MTP ferrule, drp_qa's `flagOutliers`) of the certified detectorMap. SKIP if drp_qa isn't set up |
| `performance` | Step status and wall time from `timings.tsv` (the total is the time covered by the steps, which may overlap; over `maxWallTime` is a WARN); per-task CPU and max RSS (not for `nirCalibs`, which runs no pipetask) |
| `regression` | Metrics against `checks/baseline.json` |

Statuses: `PASS`, `WARN`, `FAIL`, `SKIP` (couldn't be evaluated). The exit
status is 1 if anything FAILs. `pfsPipe2dChecks.py list` lists the checks;
`--tiers` and `--checks GLOB` select some of them.

Outputs in `$PREFIX/checks`:

- `summary.md`: overall status and counts, the non-PASS results, headline
  metrics. Start here.
- `results.json`: every result, with its message (and traceback, if a check
  crashed).
- `metrics.json`: flat `name -> value`, for regression.
- `junit.xml`: for Jenkins.

### Regression baseline and calibration mode

`checks/baseline.json` in drp_stella_data holds a value and a tolerance for
each metric (`rel` or `abs`, and `direction`: `lower`, `higher` or `both` is
better). Worse than the baseline by more than the tolerance is a FAIL (a WARN
for performance metrics, `perf.*`, or any entry with `"severity": "warn"`); better
by more than the tolerance is a WARN, prompting an update. If the baseline is
missing or empty, the regression checks SKIP ("calibration mode"); everything
else is still evaluated.

When a change intentionally changes the results (or to create the first
baseline), run the test, look at the results, then:

```sh
pfsPipe2dChecks.py update-baseline --metrics PREFIX/checks/metrics.json \
    --baseline /path/to/drp_stella_data/checks/baseline.json
```

Existing per-metric tolerances are kept; new metrics get defaults by name.
`--exclude GLOB` (repeatable) leaves out matching metrics (and removes them
from the baseline).
Commit the updated `baseline.json` to drp_stella_data on the same ticket
branch as the PR that changes the behaviour, so that Jenkins uses it.


## Regenerating the data

The raw data were collected on the Hilo server from the telescope directory
(`/data/raw/YYYY-MM-DD/{sps,ramps,pfsConfig}`) with
`drp_stella_data/scripts/collectRaw.sh`:

```sh
scripts/collectRaw.sh [-r /data/raw] [-c b1,r1] DESTDIR scripts/integration-visits.txt
```

`integration-visits.txt` lists `VISIT YYYY-MM-DD` (exposure date) per line.
The script copies the raws for the given cameras, and the pfsConfig, into
`DESTDIR/{sps,ramps,pfsConfig}`, can be resumed, and lists missing files at
the end. To change the data:

1. Edit `scripts/integration-visits.txt` and run `collectRaw.sh` into the
   package's `raw/` directory.
2. Update `manifest.yaml` (and the provenance table in `README.md`).
3. Check with `pfsManifest.py manifest.yaml validate`.
4. Run the integration test, then update the baseline as above.


# Weekly test

The weekly test (`weekly/process_weekly.sh`) is a more thorough regression test
of the week's merged work. It runs the integration test script on a larger set
of Run 30 data, described by `weekly/manifest.yaml`: spectrographs 1 and 3, arms
b, r, m and n, all fibers (all four MOD4 fiberProfiles groups), and science to
`pfsCoadd`: six SSP_CO pairs (b, r, n; the Run 30 visits of the science
weekly) and SSP_GA_m31 test exposures (b, m, n). Because they include SSP
data, the weekly data must not be made public. The n arm is
expensive to process (ramps), so it uses fewer calibration exposures than the
other arms;
it is not used for `measureFiberProfiles`. The NIR darks are
not built (that takes hours), but copied from production calibs; the
`badRefPixels` and `h4Linearity` come from drp_pfs_data.

```sh
process_weekly.sh -d /path/to/weekly-data WORKDIR
```

Options: `-d DATADIR` (default `$PFS_WEEKLY_DATA_DIR`), `-r RERUN` (default
`weekly`), `-j CORES` (default 16), `-J CORES` (cores per background step;
default 4), `-K NUM` (background steps at once; default 2), `-W SECONDS`,
`-s STEPS`, `-R` (resume), `-V` (verify the data checksums first), and `-S`,
`-F`, `-T`, `-P` as above. The repo is `WORKDIR/WEEKLY`. A failed run prints
the `process_weekly.sh` command to resume with (`-R`; see
[Resuming](#resuming)).

## Weekly data

The data aren't in git (too large); they're in a directory (`DATADIR`) with:

- `raw/sps`, `raw/ramps`, `raw/pfsConfig`: telescope files, unmodified.
- `calibs/nirDark/<type>-<camera>.fits`: NIR darks.
- `SHA256SUMS`: checksums of the above.

The raw data are ingested by link, so the directory must outlive the repos
made from it. To make it (on the Hilo server):

```sh
weekly/collectWeeklyData.sh [-r /data/raw] DATADIR     # raw data and checksums
python weekly/fetchNirDarks.py REPO PFS/defaults DATADIR --visit 149481   # NIR darks
weekly/collectWeeklyData.sh -c DATADIR                 # update the checksums
```

`collectWeeklyData.sh` copies the raw files that the manifest needs (with
`pfsManifest.py rawFiles`), finding them by the dates in
`weekly/run30-visits.txt`; it can be resumed. If the manifest changes, update
`run30-visits.txt` and run it again.

The regression baseline is `weekly/baseline.json`. It shouldn't include
the performance metrics, which depend on the machine:
`pfsPipe2dChecks.py update-baseline --exclude 'perf.*' ...`.
