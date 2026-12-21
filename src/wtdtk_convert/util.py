import logging
import re
from collections.abc import Sequence
from pathlib import Path
from random import Random
from typing import TypedDict

import dask.array as da
from bioio import BioImage
from obstore.store import LocalStore, ObjectStore, from_url

logger = logging.getLogger(__name__)

SEED = 1991
U8_MAX = 2**8 - 1
RGB_MAX = 2 ** (8 * 3) - 1
U16_MAX = 2**16 - 1
CHUNK_YX = (1024, 1024)


class YXScale(TypedDict, closed=True):
    y: float
    x: float


def bioio_scale(bioimg: BioImage) -> YXScale:
    """Read the physical pixel size along both spatial axes."""
    sizes = bioimg.physical_pixel_sizes
    if sizes.X is None or sizes.Y is None:
        raise ValueError("Missing X or Y pixel size")
    return {"y": sizes.Y, "x": sizes.X}


def bioio_load_2d(
    path: Path,
    expected_scale: YXScale | None = None,
    rechunk: None | tuple[int, int] = None,
    astype: str | None = None,
) -> tuple[da.Array, YXScale]:
    im = BioImage(path)
    d = da.squeeze(im.dask_data)
    if astype is not None:
        d = d.astype(astype)
    if rechunk is not None:
        d = d.rechunk(rechunk)
    newscale = bioio_scale(im)
    if expected_scale is not None and expected_scale != newscale:
        raise ValueError(f"Expected scale {expected_scale}, got {newscale}")
    return (d, newscale)


class ColorGenerator:
    """Generate 24-bit RGB values as upper-case hexadecimal strings.

    Instances can be used as an iterator or with the `.gen()` method.
    Uniqueness is not guaranteed.
    """

    def __init__(self, seed: int | None = None, omit: None | set[str] = None):
        self.rng = Random(seed)
        self.omit = omit

    def _gen(self) -> str:
        """Generate a six-digit RGB hex colour."""
        num = self.rng.randint(0, RGB_MAX)
        return f"{num:06X}"

    def gen(self) -> str:
        """Generate a random color."""
        count = 1
        while True:
            out = self._gen()
            if self.omit is None or out not in self.omit:
                return out
            logger.debug("Picked omitted colour %s; retry %s", out, count)
            count += 1

    def __next__(self) -> str:
        return self.gen()


def units(dims: Sequence[str] = "xy", unit: str = "micrometer") -> dict[str, str]:
    """Defaults to unit `micrometer` in dimensions `x` and `y`"""
    return {d: unit for d in dims}


type DPath = str | Path | ObjectStore


SCHEME_RE = re.compile(r"^\w+(\+\w+)*://.*")


def normalise_dpath(p: DPath) -> ObjectStore:
    if isinstance(p, Path):
        return LocalStore(p)
    if isinstance(p, str):
        if SCHEME_RE.match(p):
            return from_url(p)
        else:
            return LocalStore(p)
    return p
