"""Helpers for checking spectra: target selection and pixel statistics

These work on duck-typed objects with the attributes of the PFS datamodel
classes (``PfsConfig``, ``PfsFiberArraySet``, ``PfsFiberArray``), so they can
be tested with simple stand-ins.
"""

from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import numpy as np

__all__ = (
    "ARM_RANGES",
    "TARGET_TYPES",
    "GOOD_FIBER_STATUS",
    "selectTargets",
    "selectIlluminated",
    "targetKeys",
    "wavelengthWindow",
    "maskBits",
    "SpectrumStats",
    "spectrumStats",
)

ARM_RANGES = {"b": (380.0, 650.0), "r": (630.0, 970.0), "m": (710.0, 885.0), "n": (940.0, 1260.0)}
"""Approximate wavelength range (nm) of each arm

Merged and coadded spectra are sampled over 370-1270 nm regardless of the arms
used, so pixel statistics are restricted to the ranges of the arms processed.
"""

TARGET_TYPES = (1, 2, 3)
"""Target types of real targets: SCIENCE, SKY, FLUXSTD (`TargetType` values)"""

GOOD_FIBER_STATUS = 1
"""`FiberStatus.GOOD`"""

ENGINEERING_TARGET_TYPE = 5
"""`TargetType.ENGINEERING`"""

SCIENCE_MASKED_TARGET_TYPE = 12
"""`TargetType.SCIENCE_MASKED`"""


def selectTargets(
    pfsConfig: Any, spectrographs: Iterable[int] | None = None, targetTypes: Sequence[int] = TARGET_TYPES
) -> np.ndarray:
    """Select good fibers on real targets

    Parameters
    ----------
    pfsConfig : `pfs.datamodel.PfsConfig`
        Fiber configuration.
    spectrographs : iterable of `int`, optional
        Spectrographs to select (default: all).
    targetTypes : sequence of `int`, optional
        Target types to select.

    Returns
    -------
    select : `numpy.ndarray` of `bool`
        Boolean array indicating the selected fibers.
    """
    select = np.isin(np.asarray(pfsConfig.targetType, dtype=int), [int(tt) for tt in targetTypes])
    select &= np.asarray(pfsConfig.fiberStatus, dtype=int) == GOOD_FIBER_STATUS
    if spectrographs is not None:
        select &= np.isin(np.asarray(pfsConfig.spectrograph, dtype=int), list(spectrographs))
    return select


def selectIlluminated(
    pfsConfig: Any, spectrographs: Iterable[int] | None = None, includeMasked: bool = False
) -> np.ndarray:
    """Select good fibers that are not engineering fibers

    These are the fibers expected to be illuminated by a lamp through the
    science slit (e.g., for detectorMap and fiberNorms visits).

    Parameters
    ----------
    pfsConfig : `pfs.datamodel.PfsConfig`
        Fiber configuration.
    spectrographs : iterable of `int`, optional
        Spectrographs to select (default: all).
    includeMasked : `bool`, optional
        Include ``SCIENCE_MASKED`` fibers? These are illuminated, but
        ``reduceExposure`` drops them after extraction (the integration test
        masks fibers it doesn't process; see `pfs.pipe2d.fibers`).

    Returns
    -------
    select : `numpy.ndarray` of `bool`
        Boolean array indicating the selected fibers.
    """
    targetType = np.asarray(pfsConfig.targetType, dtype=int)
    select = targetType != ENGINEERING_TARGET_TYPE
    if not includeMasked:
        select &= targetType != SCIENCE_MASKED_TARGET_TYPE
    select &= np.asarray(pfsConfig.fiberStatus, dtype=int) == GOOD_FIBER_STATUS
    if spectrographs is not None:
        select &= np.isin(np.asarray(pfsConfig.spectrograph, dtype=int), list(spectrographs))
    return select


def targetKeys(pfsConfig: Any, select: np.ndarray) -> set[tuple[int, int]]:
    """Return the ``(catId, objId)`` of selected fibers with real catalogs"""
    catId = np.asarray(pfsConfig.catId)[select]
    objId = np.asarray(pfsConfig.objId)[select]
    return {(int(cc), int(oo)) for cc, oo in zip(catId, objId) if cc != -1}


def wavelengthWindow(wavelength: np.ndarray, arms: Iterable[str]) -> np.ndarray:
    """Return a boolean array selecting wavelengths covered by the arms"""
    wavelength = np.asarray(wavelength)
    select = np.zeros(wavelength.shape, dtype=bool)
    for arm in arms:
        low, high = ARM_RANGES[arm]
        select |= (wavelength >= low) & (wavelength <= high)
    return select


def maskBits(flags: Any, names: Iterable[str]) -> int:
    """Return the bitmask for the mask planes present in a `MaskHelper`"""
    present = [name for name in names if name in flags]
    return int(flags.get(*present)) if present else 0


@dataclass
class SpectrumStats:
    """Pixel statistics for a set of spectra (one value per spectrum)

    Parameters
    ----------
    goodFraction : `numpy.ndarray`
        Fraction of pixels (within the wavelength window) that are unmasked.
    badVariance : `numpy.ndarray`
        Number of unmasked pixels with non-finite or non-positive variance.
    badFlux : `numpy.ndarray`
        Number of unmasked pixels with non-finite flux.
    fluxAllZero : `numpy.ndarray`
        Whether the unmasked flux is all zero.
    skyAllZero : `numpy.ndarray`
        Whether the unmasked sky is all zero.
    numGood : `numpy.ndarray`
        Number of unmasked pixels within the window.
    """

    goodFraction: np.ndarray
    badVariance: np.ndarray
    badFlux: np.ndarray
    fluxAllZero: np.ndarray
    skyAllZero: np.ndarray
    numGood: np.ndarray


def spectrumStats(
    wavelength: np.ndarray,
    flux: np.ndarray,
    mask: np.ndarray,
    variance: np.ndarray,
    sky: np.ndarray | None,
    badMask: int,
    arms: Iterable[str],
) -> SpectrumStats:
    """Measure pixel statistics of spectra

    Parameters
    ----------
    wavelength, flux, mask, variance : `numpy.ndarray`
        Spectrum arrays, either 1D (a single spectrum) or 2D (fiber, pixel).
    sky : `numpy.ndarray`, optional
        Sky arrays (same shape), if available.
    badMask : `int`
        Bitmask of pixels to treat as masked.
    arms : iterable of `str`
        Arms processed, defining the wavelength window.

    Returns
    -------
    stats : `SpectrumStats`
        Statistics, one value per spectrum.
    """
    flux = np.atleast_2d(np.asarray(flux, dtype=float))
    shape = flux.shape
    wavelength = np.broadcast_to(np.atleast_2d(np.asarray(wavelength, dtype=float)), shape)
    mask = np.broadcast_to(np.atleast_2d(np.asarray(mask)), shape)
    variance = np.broadcast_to(np.atleast_2d(np.asarray(variance, dtype=float)), shape)
    window = wavelengthWindow(wavelength, list(arms))
    good = window & ((mask & badMask) == 0)
    numWindow = window.sum(axis=1)
    numGood = good.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        goodFraction = np.where(numWindow > 0, numGood / np.maximum(numWindow, 1), 0.0)
        badVariance = (good & ~(np.isfinite(variance) & (variance > 0))).sum(axis=1)
    badFlux = (good & ~np.isfinite(flux)).sum(axis=1)
    fluxAllZero = ~np.any(good & (flux != 0), axis=1)
    if sky is not None:
        sky = np.broadcast_to(np.atleast_2d(np.asarray(sky, dtype=float)), shape)
        skyAllZero = ~np.any(good & (sky != 0), axis=1)
    else:
        skyAllZero = np.zeros(shape[0], dtype=bool)
    return SpectrumStats(goodFraction, badVariance, badFlux, fluxAllZero, skyAllZero, numGood)
