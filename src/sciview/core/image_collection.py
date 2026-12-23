"""Shared, GUI-independent image collection and comparison state."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import PurePath
from typing import Any

import numpy as np


class ComparisonMode(StrEnum):
    """Available ways to compare a pinned image with the active image.

    ``FLICKER`` is the default: the pinned image is shown at rest and the
    active image is revealed only while the user holds it.
    """

    FLICKER = "flicker"
    OPACITY = "opacity"
    ADD = "add"
    SPLIT = "split"
    DIFFERENCE = "difference"


COLOR_MANAGED_COMPARISON_MODES = (
    ComparisonMode.OPACITY,
    ComparisonMode.ADD,
    ComparisonMode.DIFFERENCE,
)


@dataclass
class ComparisonDisplay:
    """Display settings owned by one color-managed comparison view."""

    colormap: str
    scale: str = "linear"
    levels: tuple[float, float] | None = None


@dataclass
class ImageReference:
    """A lightweight reference to an image in an ordered collection."""

    path: str
    filename: str
    metadata: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    size: tuple[int, ...] | None = None
    source: str = "unknown"
    lazy: bool = False
    cache_key: str = ""


@dataclass
class ImageCollection:
    """Ordered image references and the active comparison state."""

    references: list[ImageReference] = field(default_factory=list)
    current_index: int = -1
    pinned_path: str | None = None
    comparison_mode: ComparisonMode = ComparisonMode.FLICKER
    opacity: float = 0.5
    add_b_percentage: float = 100
    subtract_b_percentage: float = 100
    split_fraction: float = 0.5
    comparison_displays: dict[ComparisonMode, ComparisonDisplay] = field(
        default_factory=dict
    )
    selected_paths: tuple[str, ...] = ()

    @property
    def current_reference(self) -> ImageReference | None:
        if 0 <= self.current_index < len(self.references):
            return self.references[self.current_index]
        return None

    @property
    def pinned_reference(self) -> ImageReference | None:
        return next(
            (reference for reference in self.references if reference.path == self.pinned_path),
            None,
        )

    def add(self, reference: ImageReference) -> None:
        self.references.append(reference)
        self.current_index = len(self.references) - 1

    def select(self, index: int) -> bool:
        if not 0 <= index < len(self.references):
            return False
        self.current_index = index
        return True

    def set_selection(self, paths: Iterable[str]) -> None:
        """Keep unique selected paths in browser order, without loading arrays."""
        self.selected_paths = tuple(dict.fromkeys(paths))

    def pin_current(self) -> bool:
        reference = self.current_reference
        if reference is None:
            return False
        self.pinned_path = reference.path
        return True

    def unpin(self) -> None:
        self.pinned_path = None

    def remove(self, index: int) -> ImageReference | None:
        if not 0 <= index < len(self.references):
            return None
        removed = self.references.pop(index)
        self.selected_paths = tuple(path for path in self.selected_paths if path != removed.path)
        if removed.path == self.pinned_path:
            self.unpin()
        if self.current_index >= len(self.references):
            self.current_index = len(self.references) - 1
        elif self.current_index > index:
            self.current_index -= 1
        return removed

    def clear(self) -> None:
        self.references.clear()
        self.current_index = -1
        self.selected_paths = ()
        self.unpin()

    def set_opacity(self, value: float) -> None:
        if not np.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("Opacity must be between 0 and 1.")
        self.opacity = float(value)

    def set_add_b_percentage(self, value: float) -> None:
        self.add_b_percentage = _validated_percentage(value)

    def set_subtract_b_percentage(self, value: float) -> None:
        self.subtract_b_percentage = _validated_percentage(value)

    def set_split_fraction(self, value: float) -> None:
        if not np.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("Split fraction must be between 0 and 1.")
        self.split_fraction = float(value)

    def set_comparison_display(
        self,
        mode: ComparisonMode,
        display: ComparisonDisplay,
    ) -> None:
        """Store display settings for a color-managed comparison mode."""
        if mode not in COLOR_MANAGED_COMPARISON_MODES:
            raise ValueError(f"{mode!r} does not own comparison display settings.")
        if display.levels is not None:
            vmin, vmax = display.levels
            if not (np.isfinite(vmin) and np.isfinite(vmax) and vmax > vmin):
                raise ValueError("Display limits must be finite and increasing.")
            display.levels = (float(vmin), float(vmax))
        if mode == ComparisonMode.DIFFERENCE:
            if display.scale != "linear":
                raise ValueError("Signed differences must use a linear scale.")
            if display.levels is not None and display.levels[0] != -display.levels[1]:
                raise ValueError("Difference limits must be centered on zero.")
        self.comparison_displays[mode] = display

    def comparison_weight(self) -> float:
        """Return the selected image's fractional contribution for the active mode."""
        if self.comparison_mode == ComparisonMode.OPACITY:
            return self.opacity
        if self.comparison_mode == ComparisonMode.ADD:
            return self.add_b_percentage / 100.0
        if self.comparison_mode == ComparisonMode.DIFFERENCE:
            return self.subtract_b_percentage / 100.0
        raise ValueError(f"{self.comparison_mode!r} does not calculate a new image.")

    def calculate_comparison(
        self,
        reference: np.ndarray,
        current: np.ndarray,
    ) -> np.ndarray:
        """Return the calculated A → B, A + B, or A − B image for saving or display."""
        weight = self.comparison_weight()
        return compare_image_arrays(
            reference,
            current,
            self.comparison_mode,
            opacity=weight,
            current_weight=weight,
        )

    def comparison_formula(self) -> str:
        """Return a plain-ASCII formula describing the calculated image."""
        weight = self.comparison_weight()
        if self.comparison_mode == ComparisonMode.OPACITY:
            return f"A*{1.0 - weight:.2f} + B*{weight:.2f}"
        if self.comparison_mode == ComparisonMode.ADD:
            return f"A + B*{_weight_text(weight)}"
        return f"A - B*{_weight_text(weight)}"

    def suggest_comparison_filename(
        self,
        reference_name: str,
        current_name: str,
        *,
        stem_limit: int = 24,
    ) -> str:
        """Suggest a TIFF filename that mirrors the on-screen calculation.

        Names are only shortened by length, never parsed for structure.
        """
        weight = self.comparison_weight()
        reference_stem = _short_stem(reference_name, stem_limit)
        current_stem = _short_stem(current_name, stem_limit)
        if self.comparison_mode == ComparisonMode.OPACITY:
            percent = round(weight * 100)
            stem = (
                f"{reference_stem}_{100 - percent}pct_to_"
                f"{current_stem}_{percent}pct"
            )
        elif self.comparison_mode == ComparisonMode.ADD:
            stem = f"{reference_stem}_plus_{current_stem}_x{_weight_text(weight)}"
        else:
            stem = f"{reference_stem}_minus_{current_stem}_x{_weight_text(weight)}"
        return f"{stem}.tiff"


_INVALID_FILENAME_CHARACTERS = str.maketrans({character: "_" for character in '<>:"/\\|?*'})


def _short_stem(name: str, limit: int) -> str:
    """Keep the start and end of a filename stem, marking any removed middle with ``~``."""
    stem = PurePath(name.translate(_INVALID_FILENAME_CHARACTERS)).stem.strip() or "image"
    if len(stem) <= limit:
        return stem
    kept = limit - 1
    head = kept // 2
    return f"{stem[:head]}~{stem[-(kept - head):]}"


def _validated_percentage(value: float) -> float:
    """A weight on B as a percentage: any amount, as a background is scaled before it is subtracted."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value) or value < 0:
        raise ValueError("B weight must be a finite percentage of 0 or more.")
    return value


def _weight_text(weight: float) -> str:
    """A weight with two decimals, and more only where it has them: 0.80, 1.25, 0.875."""
    text = f"{weight:.4f}"
    while text.endswith("0") and len(text.split(".")[1]) > 2:
        text = text[:-1]
    return text


def comparable_image_arrays(reference: np.ndarray, current: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The two images as arrays, when they can be compared: real numeric 2D arrays of one shape."""
    reference_array = np.asarray(reference)
    current_array = np.asarray(current)
    if (
        reference_array.ndim != 2
        or current_array.ndim != 2
        or reference_array.shape != current_array.shape
    ):
        raise ValueError("Images must have matching two-dimensional shapes.")
    if (
        not np.issubdtype(reference_array.dtype, np.number)
        or not np.issubdtype(current_array.dtype, np.number)
        or np.issubdtype(reference_array.dtype, np.complexfloating)
        or np.issubdtype(current_array.dtype, np.complexfloating)
    ):
        raise ValueError("Images must contain real numeric data.")
    return reference_array, current_array


def split_column(width: int, split_fraction: float) -> int:
    """The first column a split of images ``width`` wide takes from the current image.

    The columns left of it are the reference's. A view that draws the two images side by side
    cuts them here, where ``compare_image_arrays`` joins them.
    """
    if not np.isfinite(split_fraction) or not 0.0 <= split_fraction <= 1.0:
        raise ValueError("Split fraction must be between 0 and 1.")
    return int(round(width * split_fraction))


def compare_image_arrays(
    reference: np.ndarray,
    current: np.ndarray,
    mode: ComparisonMode,
    *,
    opacity: float = 0.5,
    current_weight: float = 1.0,
    split_fraction: float = 0.5,
) -> np.ndarray:
    """Combine compatible numeric 2D arrays for image comparison."""
    reference_array, current_array = comparable_image_arrays(reference, current)

    if mode == ComparisonMode.OPACITY:
        if not np.isfinite(opacity) or not 0.0 <= opacity <= 1.0:
            raise ValueError("Opacity must be between 0 and 1.")
        return (
            np.asarray(reference_array, dtype=np.float64) * (1.0 - opacity)
            + np.asarray(current_array, dtype=np.float64) * opacity
        )
    if mode in (ComparisonMode.ADD, ComparisonMode.DIFFERENCE):
        if not np.isfinite(current_weight) or current_weight < 0.0:
            raise ValueError("B weight must be finite and 0 or more.")
    if mode == ComparisonMode.ADD:
        weighted = np.multiply(current_array, current_weight, dtype=np.float64)
        return np.add(reference_array, weighted, out=weighted)
    if mode == ComparisonMode.SPLIT:
        boundary = split_column(reference_array.shape[1], split_fraction)
        combined = np.array(reference_array, copy=True)
        combined[:, boundary:] = current_array[:, boundary:]
        return combined
    if mode == ComparisonMode.DIFFERENCE:
        weighted = np.multiply(current_array, current_weight, dtype=np.float64)
        return np.subtract(reference_array, weighted, out=weighted)
    raise ValueError(f"Unsupported numerical comparison mode: {mode!r}")
