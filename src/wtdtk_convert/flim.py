from pathlib import Path
from typing import cast

import dask.array as da
from ome_zarr import OMEZarrImage, OMEZarrLabels, OMEZarrMultiscale
from ome_zarr_models.common.image_label_types import LabelBase
from skimage.measure import regionprops_table

from .util import CHUNK_YX, bioio_load_2d, units


def convert_flim(path: Path) -> OMEZarrMultiscale:
    fluorescence_image, fl_scale = bioio_load_2d(path / "fluorescence.ome.tiff")
    lifetime_image, _ = bioio_load_2d(path / "lifetime.ome.tiff", fl_scale)

    segmentation, seg_scale = bioio_load_2d(
        path / "segmentation_after_qc.ome.tiff", rechunk=CHUNK_YX, astype="uint32"
    )
    lifetime_feature_map, _ = bioio_load_2d(
        path / "single_nuclear_lifetime.ome.tiff", seg_scale
    )

    oz_img_seg = OMEZarrImage(
        segmentation,
        axes="yx",
        scale=cast(dict[str, float], seg_scale),
        axes_units=units(),
        name="NuclearSegmentation",
    )

    oz_ms_seg = OMEZarrLabels(oz_img_seg)

    rprops = regionprops_table(
        segmentation.compute(),
        intensity_image=lifetime_feature_map.compute(),
        properties=["label", "intensity_mean"],
    )
    measurements = dict(zip(rprops["label"], rprops["intensity_mean"]))

    assert oz_ms_seg.image_label is not None
    image_labels = oz_ms_seg.image_label.model_dump()
    for prop in image_labels["properties"]:
        if prop["label_value"] not in measurements:
            continue
        prop["lifetime"] = float(measurements[prop["label_value"]])

    oz_ms_seg.image_label = LabelBase.model_validate(
        {
            "colors": image_labels["colors"],
            "properties": image_labels["properties"],
        }
    )

    channels_data = da.stack([fluorescence_image, lifetime_image]).rechunk(
        (1, 1024, 1024)
    )

    ngff_img_flim = OMEZarrImage(
        channels_data,
        axes="cyx",
        scale=cast(dict[str, float], fl_scale),
        axes_units=units(),
        name="FLIM",
    )

    ngff_ms_flim = OMEZarrMultiscale(
        ngff_img_flim, channel_names=["Fluorescence", "Lifetime"], labels=oz_ms_seg
    )

    return ngff_ms_flim
