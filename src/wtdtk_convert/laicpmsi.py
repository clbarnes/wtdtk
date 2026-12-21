import logging
from collections.abc import Iterable
from pathlib import Path

import dask.array as da
from ome_zarr import OMEZarrImage, OMEZarrMultiscale

from .util import SEED, ColorGenerator, bioio_load_2d, units

logger = logging.getLogger(__name__)


def _convert_laicpmsi_single(
    channels_dpath: Path, color_gen: ColorGenerator | None = None
) -> OMEZarrMultiscale:
    if color_gen is None:
        color_gen = ColorGenerator(SEED)

    channel_names = []
    to_stack = []
    scale = None
    for p in channels_dpath.iterdir():
        arr, scale = bioio_load_2d(p, scale)
        channel_names.append(p.name.split(".", 1)[0])
        to_stack.append(arr)

    if scale is None:
        raise FileNotFoundError("No channels")

    darr = da.stack(to_stack)

    ngff_img_laicpmsi = OMEZarrImage(
        darr,
        axes="cyx",
        scale={"c": 1.0, **scale},
        axes_units=units(),
        name="LAICPMSI",
    )

    ngff_ms_laicpmsi = OMEZarrMultiscale(
        ngff_img_laicpmsi,
        channel_names=channel_names,
        channel_colors=[color_gen.gen() for _ in channel_names],
        contrast_limits=[(0, 255) for _ in channel_names],
    )

    return ngff_ms_laicpmsi


def convert_laicpmsi(path: Path) -> Iterable[tuple[str, OMEZarrMultiscale]]:
    ps = sorted(path.glob("island_*/channels"))
    if not ps:
        raise FileNotFoundError(f"No directories found like {path}/island_*/channels/")

    color_gen = ColorGenerator(SEED)

    for p in ps:
        island = p.parent.name.split("_", 1)[-1]
        yield island, _convert_laicpmsi_single(p, color_gen)
