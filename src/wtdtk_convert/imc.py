import logging
from pathlib import Path
from typing import Any, NamedTuple, cast

import dask.array as da
import numpy as np
import pandas as pd
from ome_zarr import OMEZarrImage, OMEZarrLabels, OMEZarrMultiscale
from ome_zarr_models.common.image_label_types import LabelBase
from skimage.measure import regionprops_table

from .util import CHUNK_YX, SEED, ColorGenerator, YXScale, bioio_load_2d, units

logger = logging.getLogger(__name__)


class _IMCConverter:
    PANORAMA_FNAME = "panorama.ome.tiff"
    CELL_SEGMENTATION_FNAME = "cell_segmentation.ome.tiff"
    ROI_LABEL_MAP_FNAME = "roi_label_map.ome.tiff"
    NUCLEUS_SEGMENTATION_FNAME = "nuclear_segmentation.ome.tiff"
    CELL_TYPES_FNAME = "cell_types.ome.tiff"
    CELL_TABLE_FNAME = "cell_table.csv"

    def __init__(self, path: Path, rechunk=CHUNK_YX) -> None:
        self.path = path
        self.rechunk = rechunk

    def _load_2d(
        self, path: Path, expected_scale: YXScale | None = None
    ) -> tuple[da.Array, YXScale]:
        return bioio_load_2d(path, expected_scale, self.rechunk)

    def _load_nuclei(self) -> OMEZarrLabels:
        im, scale = self._load_2d(self.path / self.NUCLEUS_SEGMENTATION_FNAME)

        ozim = OMEZarrImage(
            im,
            axes="yx",
            scale=cast(dict[str, float], scale),
            axes_units=units(),
            name="IMC_nuclear_segmentation",
        )
        return OMEZarrLabels(ozim)

    def _load_roi_labels(self) -> tuple[OMEZarrLabels, da.Array]:
        im, scale = self._load_2d(self.path / self.ROI_LABEL_MAP_FNAME)
        ozim = OMEZarrImage(
            im,
            axes="yx",
            scale=cast(dict[str, float], scale),
            axes_units=units(),
            name="IMC_roi_label_map",
        )
        return OMEZarrLabels(ozim), im

    def _load_cell_types(
        self, unique_cells: np.ndarray, scale: YXScale
    ) -> dict[int, float]:
        """Map from unique cell ID to the cell type ID."""
        p = self.path / self.CELL_TYPES_FNAME
        if not p.is_file():
            return {}

        im_delayed, _ = self._load_2d(p, scale)
        im = im_delayed.compute()

        measurements = regionprops_table(
            unique_cells,
            intensity_image=im.compute(),
            properties=["label", "intensity_mean"],
        )
        return dict(zip(measurements["label"], measurements["intensity_mean"]))

    def _load_cell_table(self) -> dict[tuple[int, int], dict[str, Any]]:
        p = self.path / self.CELL_TABLE_FNAME
        out = {}
        if not p.is_file():
            return out
        df = pd.read_csv(p)
        row_tup: NamedTuple
        for row_tup in df.itertuples(False):  # type:ignore
            k = (
                int(row_tup.row_id),  # type: ignore
                int(row_tup.label),  # type: ignore
            )
            out[k] = row_tup._asdict()
        return out

    def _load_cell_labels(self, rois: da.Array, scale: YXScale) -> OMEZarrLabels:
        cells, _ = self._load_2d(self.path / self.CELL_SEGMENTATION_FNAME, scale)
        cell_arr = cells.astype("uint32").compute()
        roi_arr = rois.astype("uint32").compute()
        label_offset = cell_arr.max() + 1
        unique_cells = np.where(cell_arr > 0, roi_arr * label_offset + cell_arr, 0)
        ozim = OMEZarrImage(
            da.from_array(unique_cells, chunks=CHUNK_YX),  # type:ignore
            axes="yx",
            scale=cast(dict[str, float], scale),
            axes_units=units(),
            name="IMC_cell_segmentation",
        )
        cell_lbl = OMEZarrLabels(ozim, auto_parse_labels=True)

        cell_id_to_type_id = self._load_cell_types(unique_cells, scale)

        assert cell_lbl.image_label is not None
        imglbl_dict = cell_lbl.image_label.model_dump()
        properties = imglbl_dict.get("properties") or {}
        colors = imglbl_dict.get("colors") or {}

        roi_label_properties = self._load_cell_table()
        for prop in properties:
            unique_label = prop["label_value"]
            type_id = cell_id_to_type_id.get(unique_label)
            if type_id is None:
                continue

            prop["cell_type"] = float(type_id)

            roi, orig_label = divmod(int(unique_label), label_offset)
            for d in roi_label_properties.get((roi, orig_label), {}):
                prop.update(d)

        cell_lbl.image_label = LabelBase.model_validate(
            {"properties": properties, "colors": colors}
        )

        return cell_lbl

    def convert_imc(self) -> OMEZarrMultiscale:
        """Stack IMC channel images into an OME-Zarr multiscale."""
        channel_paths = sorted(self.path.joinpath("channels").iterdir())
        if not channel_paths:
            raise FileNotFoundError("No IMC channels found")

        panorama_color = "FFFFFF"
        colors = ColorGenerator(SEED, {panorama_color})

        channel_names = []
        channel_colors = []
        contrast_limits = []

        dask_images = []
        scale = None
        for ch in channel_paths:
            im, scale = self._load_2d(ch, expected_scale=scale)
            dask_images.append(im)
            channel_names.append(ch.name)
            channel_colors.append(colors.gen())

        im, scale = self._load_2d(self.path / self.PANORAMA_FNAME, expected_scale=scale)
        dask_images.append(im)
        channel_names.append("Panorama")
        channel_colors.append(panorama_color)

        ch_stack = da.stack(dask_images)

        contrast_limits = list(
            zip(
                *da.compute(
                    ch_stack.min(axis=(1, 2)),
                    ch_stack.max(axis=(1, 2)),
                )
            )
        )

        ozimg = OMEZarrImage(
            ch_stack,
            axes="cyx",
            scale={"c": 1.0, **scale},
            axes_units=units(),
            name="IMC",
        )

        ozms = OMEZarrMultiscale(
            ozimg,
            channel_names=channel_names,
            channel_colors=channel_colors,
            contrast_limits=contrast_limits,
        )

        roi_labels, roi_array = self._load_roi_labels()

        ozms.labels = {
            "cell_segmentation": self._load_cell_labels(roi_array, scale),
            "nuclear_segmentation": self._load_nuclei(),
            "roi_label_map": roi_labels,
        }

        return ozms


def convert_imc(path: Path) -> OMEZarrMultiscale:
    return _IMCConverter(path).convert_imc()
