#!/usr/bin/env python
"""Copy NIR darks from a butler repository into the weekly test's data

The weekly test doesn't build the NIR darks (that takes hours): it ingests
files from its data directory (``calibs/nirDark/<type>-<camera>.fits``; see
``calibs.nirDark`` in ``weekly/manifest.yaml``). This copies the darks that
are valid for a visit from a repository's calibration collection.
"""

import argparse
import os
import shutil
import sys

from lsst.daf.butler import Butler

NIR_DARK_TYPES = ("nirDark", "nirDark_irp4")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", help="Butler repository with the NIR darks")
    parser.add_argument("collections", help="Collection(s) to search (comma-separated), e.g., PFS/defaults")
    parser.add_argument("datadir", help="Weekly data directory")
    parser.add_argument("--visit", type=int, required=True, help="Visit for which the darks must be valid")
    parser.add_argument("--cameras", nargs="+", default=["n1", "n3"], help="NIR cameras")
    parser.add_argument("--types", nargs="+", default=list(NIR_DARK_TYPES), help="Dataset types")
    args = parser.parse_args(argv)

    butler = Butler(args.repo)
    registry = butler.registry
    collections = args.collections.split(",")
    visit = list(registry.queryDimensionRecords("visit", instrument="PFS", visit=args.visit))
    if len(visit) != 1:
        print(f"Can't find visit {args.visit}", file=sys.stderr)
        return 1
    timespan = visit[0].timespan
    outdir = os.path.join(args.datadir, "calibs", "nirDark")
    os.makedirs(outdir, exist_ok=True)
    missing = 0
    for datasetType in args.types:
        for camera in args.cameras:
            arm, spectrograph = camera[0], int(camera[1:])
            ref = registry.findDataset(
                datasetType,
                instrument="PFS",
                arm=arm,
                spectrograph=spectrograph,
                collections=collections,
                timespan=timespan,
            )
            if ref is None:
                print(f"No {datasetType} for {camera} valid for visit {args.visit}")
                missing += 1
                continue
            source = butler.getURI(ref).ospath
            target = os.path.join(outdir, f"{datasetType}-{camera}.fits")
            shutil.copyfile(source, target)
            size = os.path.getsize(target) / 2**30
            print(f"{datasetType} {camera}: {ref.run} {ref.id} -> {target} ({size:.1f} GiB)")
    return 0 if missing < len(args.types) * len(args.cameras) else 1


if __name__ == "__main__":
    sys.exit(main())
