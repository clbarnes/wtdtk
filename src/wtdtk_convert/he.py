import logging
from collections.abc import Sequence
from pathlib import Path
from random import Random
from typing import TypedDict

import dask.array as da
from bioio import BioImage
from ome_zarr import OMEZarrImage, OMEZarrMultiscale

logger = logging.getLogger(__name__)

HE_STAIN_FILENAME = "stain.ome.tiff"
SEED = 1991
U8_MAX = 2**8 - 1
RGB_MAX = 2 ** (8 * 3) - 1
U16_MAX = 2**16 - 1


class XYScale(TypedDict, closed=True):
    x: float
    y: float


def bioio_scale(bioimg: BioImage) -> XYScale:
    """Read the physical pixel size along both spatial axes."""
    sizes = bioimg.physical_pixel_sizes
    if sizes.X is None or sizes.Y is None:
        raise ValueError("Missing X or Y pixel size")
    return {"y": sizes.Y, "x": sizes.X}


class ColorGenerator:
    def __init__(self, seed: int | None, omit: None | set[str] = None):
        self.rng = Random(seed)
        self.omit = omit

    def _gen(self) -> str:
        """Generate a six-digit RGB hex colour."""
        num = self.rng.randint(0, RGB_MAX)
        return f"{num:06X}"

    def gen(self) -> str:
        count = 1
        while True:
            out = self._gen()
            if self.omit is None or out not in self.omit:
                return out
            logger.debug("Picked omitted colour %s; retry %s", out, count)
            count += 1


def units(dims: Sequence[str] = "xy", unit: str = "micrometer") -> dict[str, str]:
    """Defaults to unit `micrometer` in dimensions `x` and `y`"""
    return {d: unit for d in dims}


def convert_he(stain_path: Path) -> OMEZarrMultiscale:
    """Convert H&E data from a stain.ome.tiff file to an OME-Zarr multiscale."""
    bioimg = BioImage(stain_path)
    scale = bioio_scale(bioimg)
    ozimg = OMEZarrImage(
        da.squeeze(bioimg.dask_data).transpose((2, 0, 1)).rechunk((3, 1024, 1024)),
        axes="cyx",
        scale={"c": 1.0, "y": scale["y"], "x": scale["x"]},
        axes_units=units(),
        name="HE",
    )
    ozms = OMEZarrMultiscale(
        ozimg,
        channel_names=["HE (R)", "HE (G)", "HE (B)"],
        channel_colors=["FF0000", "00FF00", "0000FF"],
        contrast_limits=[(0, 255), (0, 255), (0, 255)],
        scale_factors=[2, 4, 8, 16, 32],
    )

    return ozms
