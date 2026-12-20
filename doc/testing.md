# Testing the 2D pipeline

Two tests run the whole 2D DRP, from bias to `pfsCoadd`, on real Subaru data,
then run drp_qa on the products, then run pass/fail checks. They differ in
what they're for:

- The **integration test** (`pfs_integration_test.sh`) is for routine testing
  of ticket branches before they're merged. It's small (Run 31 data for b1 and
  r1, from the `drp_stella_data` package), and deliberately leaves out some
  functionality (e.g., the m and n arms, multiple spectrographs, and most
  fibers beyond extraction) so that it doesn't stand in the way of rapid
  development.
- The **weekly test** (`weekly/process_weekly.sh`) is for more complete
  testing of the entire pipeline, including multiple spectrographs and the n
  arm (Run 30; spectrographs 1 and 3, arms b, r, m and n).

**PREFIX** (or WORKDIR, for the weekly) is a working directory you choose.
Everything the test makes goes under it: a butler repository, logs and the
check results. The test writes each step's outputs to the collection
`RERUN/<step>`, where RERUN is `integration` (or `weekly`) unless you change it
with `-r`.


## Integration test

### Prerequisites

- **An installed stack**, set up as below.
- **fluxmodeldata** (`fluxmodeldata-ambre-20230608-small`), a separate data
  package; the test stops at once without it. It's on the Hilo server; if you
  can't find it, ask on the #drp2d Slack channel.
- **drp_qa**, cloned from <https://github.com/Subaru-PFS/drp_qa>. It's
  optional, but without it the drp_qa steps and checks SKIP, so the test is
  incomplete.
- **Resources:** the test data are about 4 GB once cloned, and a full run
  uses about 30 GB of disk under PREFIX. A `reduceExposure`
  job needs up to about 8 GB of memory, and the test runs several at once
  (see [Background steps](#background-steps)). On a laptop, use `-j 2 -S`;
  `-j 4` runs short of memory. The checks WARN if the run takes longer than
  the manifest's `checks.maxWallTime` (2700 s).

Set up the stack first. Then set up and build a local clone of each package
you're testing, in this order: datamodel, pfs_utils, obs_pfs, drp_pfs_data,
drp_stella, pfs_pipe2d. To test the stack as installed, skip that part.

```sh
source /path/to/stack/loadLSST.bash
setup pfs_pipe2d                  # the PFS packages, as installed

cd /path/to/drp_stella            # for each package you're testing
setup -jr .
scons

setup -jr /path/to/drp_qa         # pure Python: no scons
setup -j fluxmodeldata
```

The test runs whatever is set up. A local pfs_pipe2d needs `scons` too: it
installs the commands in `bin/` (e.g., `pfsManifest.py`). `setup pfs_pipe2d`
puts `pfs_integration_test.sh` on the `PATH`.

### Run

```sh
# Clones drp_stella_data into PREFIX: branch tickets/PIPE2D-xxxx if it has one,
# otherwise master (the default without -b)
pfs_integration_test.sh -b tickets/PIPE2D-xxxx -j 2 -S /path/to/PREFIX

# Or use a drp_stella_data clone of your own (-G: no git clone or update)
git clone https://github.com/Subaru-PFS/drp_stella_data /path/to/drp_stella_data
setup -jr /path/to/drp_stella_data
pfs_integration_test.sh -G -j 2 -S /path/to/PREFIX
```

The first step deletes any repository already at `PREFIX/INTEGRATION`. Each
step writes its log to `PREFIX/logs/<step>.log`. For the options, see
[Options](#options).

### Did it pass?

The test passed if the script's exit status is 0, which is logged as
`Done with integration test.` at the end of a table of step times.

Otherwise it prints which step failed and its log, e.g.,
`FAILED in step 'detectorMap'; see PREFIX/logs/detectorMap.log`. The last
step, `checks`, fails if any check FAILs. Its results are in
`PREFIX/checks/summary.md`: the first line gives the overall status (PASS,
WARN or FAIL), and a table lists every result that isn't PASS. A WARN doesn't
fail the test, but read it: a metric that is better than the regression
baseline (metrics stored from an earlier run) is a WARN, which asks you to
[update the baseline](#updating-the-regression-baseline).

### Resume

A failed run ends by printing the command to resume with: the same command,
with `-R` added. Fix the problem, then run it:

```sh
pfs_integration_test.sh -R -G -j 2 -S /path/to/PREFIX
```

`-R` reruns the steps that failed, those whose settings changed, and those
that depend on them. Code changes don't count: `-R` warns about the steps it
keeps that were done with different code; rerun those with `-s STEPS` if that
matters (`-s` without `-R` runs exactly the steps listed).

To rerun the checks alone, without touching the repository:

```sh
pfsPipe2dChecks.py run PREFIX/INTEGRATION --manifest $DRP_STELLA_DATA_DIR/manifest.yaml \
    --rerun integration --outdir /tmp/checks --timings PREFIX/timings.tsv
```


## Weekly test

### Prerequisites

- **The same setup** as for the [integration test](#prerequisites). The test
  runs whatever is set up.
- **The weekly data directory**, given with `-d DATADIR` or in the environment
  variable `PFS_WEEKLY_DATA_DIR`. The data aren't in git (too large), and
  include proprietary SSP data, so the directory must not be made public. The
  data are ingested by link, so the directory must outlive the repositories
  made from it. If you can't find it on the Hilo server, ask on the #drp2d Slack
  channel. To make a new one, see
  [Building the weekly data](#building-the-weekly-data).
- **Resources:** the science jobs peak at about 19 GB of memory each; the
  defaults (`-j 16 -J 4 -K 2`) run up to 24 processes at once; lower them on
  a smaller machine (see [Background steps](#background-steps)). The checks
  WARN if the run takes longer than 14400 s (`checks.maxWallTime` in
  `weekly/manifest.yaml`).

### Run

`process_weekly.sh` isn't on the `PATH`, so give its full path:

```sh
$PFS_PIPE2D_DIR/weekly/process_weekly.sh -V -d /path/to/weekly-data /path/to/WORKDIR
```

`-V` verifies the data's checksums first. The repository is `WORKDIR/WEEKLY`.

### Did it pass?

As for the [integration test](#did-it-pass): the exit status (on success, it
prints `Done with weekly test.`), then `WORKDIR/checks/summary.md`. The regression baseline is
`weekly/baseline.json`.

### Resume

As for the [integration test](#resume): a failed run prints the
`process_weekly.sh` command to resume with (`-R`).


## Reference

### Options

Run either script with `-h` for the full list.

| Option | Meaning | Default |
|---|---|---|
| `-j CORES` | Cores for the foreground steps | 1 (weekly: 16) |
| `-J CORES` | Cores for each background step, and each bootstrap camera | as `-j` (weekly: 4) |
| `-K NUM` | Maximum background steps (and bootstrap cameras) at once | no limit (weekly: 2) |
| `-S` | Run every step in the foreground, one at a time: less memory, slower | |
| `-s STEPS` | Run only these steps (comma-separated) | all |
| `-R` | Resume: run only the steps that aren't current | |
| `-T` | Don't run the checks | |
| `-W SECONDS` | Wall time above which the checks WARN | manifest's `checks.maxWallTime` |
| `-r RERUN` | Prefix of the output collections | `integration` (weekly: `weekly`) |
| `-P` | Profile (see [Profiling](#profiling)) | |
| `-F` | Have `pipetask` spawn its processes rather than fork them from a forkserver (slower start-up) | |
| `-b BRANCH` | Integration only: drp_stella_data branch to clone | master |
| `-G` | Integration only: use the drp_stella_data set up, not a clone | |
| `-m MANIFEST` | Integration only: another manifest; implies `-G` unless `-b` | `$DRP_STELLA_DATA_DIR/manifest.yaml` |
| `-f FRACTION` | Integration only: fraction of SCIENCE fibers to process | manifest's `fibers.scienceFraction` |
| `-d DIRNAME` | Integration only: name of the repository directory | `INTEGRATION` |
| `-d DATADIR` | Weekly only: the data directory | `$PFS_WEEKLY_DATA_DIR` |
| `-V` | Weekly only: verify the data's checksums first | |

### Steps

Steps start in this order, and each can be run alone with `-s`. Steps marked
† run in the background. `pipetask` runs the pipelines; the drp_stella
pipelines are in `$DRP_STELLA_DIR/pipelines`, and drp_qa's in
`$DRP_QA_DIR/pipelines`.

| Step | What it does | Output collection |
|---|---|---|
| `repo` | Creates a new repository (`makePfsTestRepo.py`); **deletes any existing one** | |
| `ingest` | Ingests raws and pfsConfigs; writes curated calibs | `PFS/raw/sps`, `PFS/raw/pfsConfig`, `PFS/calib` |
| `flat` † | Makes and certifies a fake `fiberFlat` (`makeFakeFlat.py`) | `RERUN/fakeFlat` |
| `nirCalibs` † | n arm only (SKIP otherwise): ingests the NIR darks of the manifest's `calibs.nirDark`, installs its `calibs.makePfsCalibs` products from drp_pfs_data; certifies them | `RERUN/nirCalibs/...` |
| `bias` | `bias.yaml`; certify | `RERUN/bias` |
| `dark` | `dark.yaml`; certify | `RERUN/dark` |
| `bootstrap` | `bootstrap.yaml`, once per camera (with `-J` cores each, at most `-K` at once); certify `detectorMap_bootstrap` | `RERUN/bootstrap/<camera>` |
| `imagePsf` | `fitImagePsf.yaml#fit`, from the bootstrap detectorMap; certify `imagePsf` | `RERUN/imagePsf` |
| `detectorMap` | `detectorMap.yaml`, from the bootstrap; certify `detectorMap_calib` | `RERUN/detectorMap` |
| `fiberProfiles` | `defineFiberProfilesInputs.py` + `fitFiberProfiles.yaml`; certify. Groups for different cameras (see the manifest) are separate runs | `RERUN/fiberProfiles` |
| `fiberProfilesQa` † | drp_qa: `fiberProfilesQa.yaml` on the certified fiberProfiles | `RERUN/fiberProfilesQa` |
| `detectorMapQa` † | Reduces the `detectorMap` exposures with the certified detectorMap, and measures them with drp_qa | `RERUN/detectorMapQa` |
| `measureFiberProfiles` † | Smoke test of `measureFiberProfiles.yaml` on one exposure (never certified) | `RERUN/measureFiberProfiles` |
| `fiberNorms` | `fiberNorms.yaml`; certify `fiberNorms_calib` | `RERUN/fiberNorms` |
| `fiberNormsQa` † | drp_qa on the `fiberNorms` exposures | `RERUN/fiberNormsQa` |
| `observing` † | `observing.yaml` on the manifest's `observing` visits | `RERUN/observing` |
| `observingQa` † | drp_qa on the `observing` exposures | `RERUN/observingQa` |
| `science` | `defineCombination.py` + `science.yaml` (to `pfsCoadd`) | `RERUN/science` |
| `scienceQa` † | drp_qa on the science exposures | `RERUN/scienceQa` |
| `export` | `exportPfsProducts.py` of the science products | `PREFIX/INTEGRATION_export` (directory) |
| `checks` | `pfsPipe2dChecks.py run`; its exit status is the test's | `PREFIX/checks` (directory) |

The drp_qa steps (`*Qa`) SKIP if drp_qa isn't set up. A failure of
`measureFiberProfiles`, a drp_qa step or `export` doesn't stop the run, but
makes the exit status nonzero. Before a step runs, its output collections are
removed, together with the calibs certified from them. Each step appends a
line (`STEP START END OK|FAIL|SKIP`) to `PREFIX/timings.tsv`.

### Fibers processed

To save time, the integration test processes only some fibers beyond
extraction. The `ingest` step (`pfsTrimFibers.py`) sets the unwanted fibers to
`targetType=SCIENCE_MASKED` in the pfsConfigs (the per-exposure lists of what
each fiber was pointed at) of the visits of the manifest's `fibers.steps`.
These fibers are extracted, so they're modeled when extracting their
neighbors, and then dropped. They are:

- the fibers without a fiberProfile: the two profile groups cover about half
  the fibers; and
- all but a fraction (`fibers.scienceFraction`, or `-f`) of the SCIENCE
  fibers, chosen by `catId,objId` so that every visit keeps the same targets.

SKY and FLUXSTD fibers with profiles are always kept; `ingest` fails if fewer
than `fibers.minSky` or `fibers.minFluxStd` remain (with the defaults, each
science visit keeps 52 SCIENCE, 46 SKY and 18 FLUXSTD fibers). The unprofiled
fibers are lit but not modeled, so the spectra are a little worse than in
production.

### Background steps

Steps that nothing downstream reads (marked † above) run in the background,
overlapping the steps that follow; `checks` waits for them all. A background
step's log is only in `PREFIX/logs/<step>.log`, not on the terminal. If the
run stops (a failure, or Ctrl-C), the background steps are killed. At most
`-j` + `-J` x `-K` processes run at once; `-S` runs everything one step at a
time.

### Manifest

The manifest (`drp_stella_data/manifest.yaml`, or `weekly/manifest.yaml`)
describes the data; the script and the checks take everything about the data
from it, through `pfsManifest.py`. The visits and their roles are listed in
drp_stella_data's `README.md`.

```yaml
name: integration-run31
title: integration test       # optional: for banners and the summary
instrument: lsst.obs.pfs.PrimeFocusSpectrograph
instrumentName: PFS
validity: {begin: "2026-10-15T00:00:00", end: "2026-12-01T00:00:00"}  # certification window
cameras: [b1, r1]
dataRoot: "${PFS_WEEKLY_DATA_DIR}"  # optional; default: the manifest's directory
raw: {sps: raw/sps, pfsConfig: raw/pfsConfig, ramps: raw/ramps}       # relative to dataRoot
calibs:                       # optional: calibs that the test doesn't build
  nirDark: [{type: nirDark_irp4, path: calibs/nirDark}]  # reads DIR/<type>-<camera>.fits
  makePfsCalibs: [badRefPixels, h4Linearity]             # from drp_pfs_data
steps:
  bias: {visits: "152324..152326"}
  bootstrap:
    visits: [152439, 152445]
    config: ["bootstrap:targetType=[ENGINEERING]", ...]  # for the step's pipetask runs
    cameraConfig: {b1: ["bootstrap:spectralOffset=-10"], r1: ["bootstrap:spectralOffset=-5"]}
  imagePsf:
    cameraVisits: {b1: [155885, 152671], r1: [155885]}
  fiberProfiles:
    groups: [{bright: "153013..153017:2", dark: "153005..153006"}, ...]
  fiberProfilesQa: {visits: [149481]}  # optional
  observing:
    visits: [152652, 155085]
    config: ["reduceExposure:doApplySkyNorms=False"]
  ...
fibers:                       # see "Fibers processed"
  steps: [observing, science]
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
- `dataRoot` may refer to environment variables.
- Any step may have `config` (list of `label:field=value`), `cameraConfig`
  (added when that camera is processed alone), `cameraVisits` (replacing
  `visits` for those cameras), `cameras` (a subset of the top-level cameras)
  and `pipeline` (another pipeline YAML file).
- The keys of `cameraConfig` and `cameraVisits` are cameras or arms (e.g.,
  `m`, for all the step's m cameras); a camera key takes precedence.
- A fiberProfiles group may have `cameras` (cameras or arms; default: all).
  Cameras with the same groups are processed together.
- `fiberProfilesQa`: the visits that select the fiberProfiles to measure
  (default: the first science visit).
- Without an `observing` step, the fiberNorms visits plus the first science
  visit are used, with `reduceExposure:doApplySkyNorms=False`.
- `checks.thresholds.<name>` overrides a check's `warn` and/or `fail`, or
  those of one arm (e.g., `n: {warn: 0.7}`). Checks of products that combine
  arms (`goodSpectra`, `badPixels`, `zeroSpectra`, `skyResidual`, `coverage`,
  `fluxStandards`) can't have per-arm entries. A bad override is a FAIL
  (`setup.thresholds`).
- Other top-level keys are allowed.

```sh
M=$DRP_STELLA_DATA_DIR/manifest.yaml
pfsManifest.py $M validate           # are all raw and pfsConfig files present?
pfsManifest.py $M visits science
```

### Checks

`pfsPipe2dChecks.py run` reads the repository (without changing it) and
evaluates checks in tiers:

| Tier | What |
|---|---|
| `completeness` | Every calib certified; every product each step should write; fiber and target coverage |
| `sanity` | Pixel checks on the extracted, calibrated and coadded spectra; flux standards fit |
| `calibQuality` | imagePsf; detectorMap fits and adjustments; fiberProfiles coverage; fiberNorms |
| `drpQa` | drp_qa's own judgments of each `*Qa` step; SKIP without drp_qa |
| `performance` | Step status and wall time (from `timings.tsv`); CPU and memory per task |
| `regression` | Metrics against the baseline |

Statuses: `PASS`, `WARN`, `FAIL`, `SKIP` (couldn't be evaluated). The exit
status is 1 if anything FAILs. `pfsPipe2dChecks.py list` lists the checks;
`--tiers` and `--checks GLOB` select some of them.

Outputs in `PREFIX/checks`: `summary.md` (start here), `results.json` (every
result, with its message, and a traceback if a check crashed), `metrics.json`
(for regression) and `junit.xml` (for CI tools).

The baseline holds a value and a tolerance for each metric. Worse than the
baseline by more than the tolerance is a FAIL (a WARN for performance metrics,
`perf.*`, or an entry with `"severity": "warn"`); better is a WARN. Without a
baseline, the regression checks SKIP.

### Profiling

`-P` profiles every Python process, including the processes that `pipetask`
starts for its jobs, with a wall-clock sampler (`pfs.pipe2d.sampler`; its
docstring explains how, and how to profile other commands).

```sh
pfs_integration_test.sh -G -P -j 2 -S /path/to/PREFIX
pfsProfileReport.py PREFIX/profile --label FitImagePsfTask   # one task
```

Each step's profiles go in `PREFIX/profile/STEP` (viewable with, e.g.,
speedscope), and `PREFIX/profile/report.txt` summarizes them. Times are summed
over processes, including idle ones, so they exceed the elapsed time.


## Maintenance

### Updating the regression baseline

When a change is meant to change the results (or to create the first
baseline), run the test, look at the results, then:

```sh
pfsPipe2dChecks.py update-baseline --metrics PREFIX/checks/metrics.json \
    --baseline /path/to/drp_stella_data/checks/baseline.json
```

Tolerances already in the baseline are kept; new metrics get defaults.
`--exclude GLOB` (repeatable) leaves out matching metrics. Commit the updated
`baseline.json` to drp_stella_data on the same ticket branch as the change. For the weekly, update `weekly/baseline.json`, with
`--exclude 'perf.*'`: performance depends on the machine.

### Changing the integration data

See drp_stella_data's `README.md`.

### Building the weekly data

The weekly data directory holds the unmodified telescope files
(`raw/sps`, `raw/ramps`, `raw/pfsConfig`), NIR darks
(`calibs/nirDark/<type>-<camera>.fits`, copied from production because
building them takes hours) and `SHA256SUMS`. To make it, on the Hilo server:

```sh
weekly/collectWeeklyData.sh [-r /data/raw] DATADIR    # raw data and checksums
python weekly/fetchNirDarks.py REPO PFS/defaults DATADIR --visit 149481   # NIR darks
weekly/collectWeeklyData.sh -c DATADIR                # update the checksums
```

`REPO` is the Hilo production butler repository, whose `PFS/defaults`
collection has the NIR darks.

`collectWeeklyData.sh` copies the raw files that `weekly/manifest.yaml`
needs, finding them by the dates in `weekly/run30-visits.txt`, and can be
resumed. If the manifest changes, update `run30-visits.txt` and run it again.
