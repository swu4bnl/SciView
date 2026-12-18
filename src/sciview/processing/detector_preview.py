"""A small detector picture of what an integration will read: mask, region and beam center."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
from typing import Any

import numpy as np

from sciview.processing.provenance import calibration_from_geometry
from sciview.processing.reduction import scianalysis_sector
from sciview.processing.waterfall import load_waterfall_image

MASK_COLOR = np.array([226.0, 74.0, 64.0])
CENTER_COLOR = (0, 229, 255)
OUTSIDE_BRIGHTNESS = 0.28


@dataclass(frozen=True, slots=True)
class DetectorPreview:
    png: bytes
    # Share of the detector's pixels the integration reads, 0 to 1.
    integrated: float
    # False when the beam center lies outside the image and cannot be drawn.
    center_visible: bool


def _blocks(array: np.ndarray, step: int) -> np.ndarray:
    """Average ``step`` × ``step`` blocks, dropping the incomplete edge."""
    rows, columns = array.shape[0] // step, array.shape[1] // step
    return array[: rows * step, : columns * step].reshape(rows, step, columns, step).mean(axis=(1, 3))


@lru_cache(maxsize=8)
def _reduced_image(path: str, _modified: int, _size: int, limit: int) -> tuple[np.ndarray, int, tuple[int, int]]:
    image = np.asarray(load_waterfall_image(path), dtype=float)
    if image.ndim != 2:
        raise ValueError("The file does not contain a single detector image.")
    step = max(1, math.ceil(max(image.shape) / limit))
    reduced = _blocks(np.where(np.isfinite(image), image, 0.0), step)
    reduced.setflags(write=False)
    return reduced, step, tuple(image.shape)


def _gray(image: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Logarithmic brightness between the low and high intensities of the unmasked pixels."""
    values = image[valid & (image > 0)]
    if values.size == 0:
        return np.zeros(image.shape)
    low, high = np.percentile(values, [2.0, 99.9])
    low = max(float(low), 1e-12)
    high = max(float(high), low * 1.0001)
    scaled = (np.log(np.clip(image, low, high)) - math.log(low)) / (math.log(high) - math.log(low))
    return 0.08 + 0.92 * scaled


def detector_preview(path: str, inputs: Any, limit: int = 420) -> DetectorPreview:
    """Draw one detector image as the ``WaterfallInputs`` would integrate it.

    Masked pixels are tinted, pixels outside the integration region are dimmed and the
    beam center is marked. The region uses the calibration maps and the sector selection
    of the backend, so it shows what will be averaged. Raises for an unreadable image.
    """
    from PIL import Image, ImageDraw

    status = Path(path).stat()
    image, step, shape = _reduced_image(path, status.st_mtime_ns, status.st_size, limit)
    rows, columns = image.shape
    masked = np.zeros(image.shape)
    mask = inputs.applied_mask
    if mask is not None and mask.shape == shape:
        masked = _blocks(mask.array.astype(float), step)

    region = np.ones(image.shape, dtype=bool)
    center = None
    if inputs.calibration is not None:
        geometry = dict(inputs.calibration.geometry)
        # A reduced pixel is the average of a block, so its center sits (step - 1) / 2 pixels in.
        offset = (step - 1) / 2.0
        center = ((geometry["beam_x"] - offset) / step, (geometry["beam_y"] - offset) / step)
        geometry.update(
            pixel_size_um=geometry["pixel_size_um"] * step, beam_x=center[0], beam_y=center[1],
        )
        calibration = calibration_from_geometry(geometry, (rows, columns))
        q_map = np.asarray(calibration.q_map())
        if inputs.operation == "sector_average":
            angle, width = scianalysis_sector(
                inputs.values["angle_start_deg"], inputs.values["angle_end_deg"], calibration,
            )
            region &= np.abs(np.asarray(calibration.angle_map()) - angle) < width / 2.0
        if inputs.values.get("q_min") is not None:
            region &= q_map >= inputs.values["q_min"]
        if inputs.values.get("q_max") is not None:
            region &= q_map <= inputs.values["q_max"]

    brightness = _gray(image, masked < 0.5) * np.where(region, 1.0, OUTSIDE_BRIGHTNESS)
    pixels = np.repeat((brightness * 255.0)[:, :, None], 3, axis=2)
    tint = (0.62 * masked)[:, :, None]
    pixels = pixels * (1.0 - tint) + MASK_COLOR * tint
    picture = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8), "RGB")

    center_visible = center is not None and 0 <= center[0] < columns and 0 <= center[1] < rows
    if center_visible:
        draw = ImageDraw.Draw(picture)
        x, y = center
        arm, gap = max(9, columns // 26), 3
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            start = (x + dx * gap, y + dy * gap)
            end = (x + dx * arm, y + dy * arm)
            draw.line([start, end], fill=(0, 0, 0), width=3)
            draw.line([start, end], fill=CENTER_COLOR, width=1)
    output = BytesIO()
    picture.save(output, format="PNG", optimize=True)
    integrated = float(np.mean(np.where(region, 1.0 - masked, 0.0)))
    return DetectorPreview(output.getvalue(), integrated, bool(center_visible))
