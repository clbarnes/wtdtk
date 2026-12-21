from collections.abc import Iterable
from pathlib import Path
from typing import cast

import dask.array as da
import pandas as pd
import scanpy as sc
from ome_zarr import OMEZarrImage, OMEZarrMultiscale
from scipy.sparse import csr_matrix

from .util import CHUNK_YX, SEED, ColorGenerator, bioio_load_2d, units

ROI_LABEL_MAP_FNAME = "roi_label_map.ome.tiff"


def _convert_st_image_single(
    day_dpath: Path, color_gen: ColorGenerator | None = None
) -> OMEZarrMultiscale:
    if color_gen is None:
        color_gen = ColorGenerator(omit={"FFFFFF"})

    channel_names = []
    to_stack = []
    channel_colors = []
    scale = None
    for p in sorted(day_dpath.joinpath("channels").iterdir()):
        channel_names.append(p.name.split(".", 1)[0])
        arr, scale = bioio_load_2d(p, scale)
        to_stack.append(arr)
        channel_colors.append(color_gen.gen())

    if scale is None:
        raise FileNotFoundError("No channel files found")

    stacked = da.stack(to_stack)
    ngff_image_st = OMEZarrImage(
        stacked, axes="cyx", scale={"c": 1.0, **scale}, axes_units=units(), name="ST"
    )

    ngff_ms_st = OMEZarrMultiscale(
        ngff_image_st,
        channel_names=channel_names,
        channel_colors=channel_colors,
        contrast_limits=[(0, 255) for _ in channel_names],
    )

    labels = {}

    roi_arr, roi_scale = bioio_load_2d(
        day_dpath / ROI_LABEL_MAP_FNAME, rechunk=CHUNK_YX
    )

    labels["roi_label_map"] = OMEZarrImage(
        roi_arr,
        axes="yx",
        scale=cast(dict[str, float], roi_scale),
        axes_units=units(),
        name="roi_label_map",
    )

    for fpath in sorted(day_dpath.joinpath("segmentations").iterdir()):
        if not fpath.is_file():
            continue
        fname = fpath.name.split(".", 1)[0]
        arr, scale = bioio_load_2d(fpath, rechunk=CHUNK_YX)
        labels[fname] = OMEZarrImage(
            arr,
            axes="yx",
            scale=cast(dict[str, float], scale),
            axes_units=units(),
            name=fname,
        )

    ngff_ms_st.labels = labels

    return ngff_ms_st


def convert_st_image(path: Path) -> Iterable[tuple[str, OMEZarrMultiscale]]:
    ps = sorted(filter(lambda p: p.is_dir(), path.glob("day_*")))
    if len(ps) == 0:
        raise FileNotFoundError("No directories found like day_*")

    color_gen = ColorGenerator(SEED, {"FFFFFF"})
    for p in ps:
        name = p.name.split("_", 1)[-1]
        yield name, _convert_st_image_single(p, color_gen)


def convert_st(csv_path: Path) -> sc.AnnData:
    df = pd.read_csv(csv_path)
    gene_cols = [c for c in df.columns if c.endswith("_log")]
    sparse_counts = csr_matrix(df[gene_cols].to_numpy())

    adata = sc.AnnData(
        X=sparse_counts,
        obs=df[
            [
                "Sample_ID",
                "Patient_ID",
                "ROICoordinateX",
                "ROICoordinateY",
                "Response",
                "sTILs",
            ]
        ],
        var=pd.DataFrame(index=gene_cols),
        obsm={"spatial": df[["ROICoordinateX", "ROICoordinateY"]].to_numpy()},  # type: ignore
    )

    adata.var["gene_symbol"] = gene_cols

    adata.uns["experiment_info"] = {
        "scan_data": df["Scan.Date"].iloc[0],
        "panel": df["Panel"].iloc[0],
        "WTA_atlas": df["WTA.Atlas"].iloc[0],
    }

    return adata
