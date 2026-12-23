"""Pixel-accurate mask painting, independent of the interactive preview."""

from collections.abc import Sequence

import numpy as np

Pixel = tuple[int, int]


def paint_disk(mask: np.ndarray, center: Pixel, radius: int, value: bool) -> None:
    """Paint a clipped integer-radius disk at a (row, column) pixel."""
    row, col = center
    radius = max(0, int(radius))
    height, width = mask.shape
    y_min, y_max = max(0, row - radius), min(height, row + radius + 1)
    x_min, x_max = max(0, col - radius), min(width, col + radius + 1)
    if y_min >= y_max or x_min >= x_max:
        return
    yy, xx = np.ogrid[y_min:y_max, x_min:x_max]
    mask[y_min:y_max, x_min:x_max][(yy - row) ** 2 + (xx - col) ** 2 <= radius ** 2] = value


def paint_dot(mask: np.ndarray, center: Pixel, width: int, value: bool) -> None:
    """Paint a clipped round dot that is ``width`` pixels from end to end.

    An odd width is centred on the middle of the ``center`` pixel. An even width has no middle pixel and is centred
    on that pixel's low corner. A pixel is painted when its centre lies within the circle.
    """
    width = max(1, int(width))
    first_row, first_col = center[0] - width // 2, center[1] - width // 2
    height, columns = mask.shape
    y_min, y_max = max(0, first_row), min(height, first_row + width)
    x_min, x_max = max(0, first_col), min(columns, first_col + width)
    if y_min >= y_max or x_min >= x_max:
        return
    yy, xx = np.ogrid[y_min:y_max, x_min:x_max]
    # Twice the offset from the middle of the dot, a whole number for odd and even widths alike.
    dy, dx = 2 * (yy - first_row) - (width - 1), 2 * (xx - first_col) - (width - 1)
    mask[y_min:y_max, x_min:x_max][dy ** 2 + dx ** 2 <= width ** 2] = value


def paint_brush_segment(mask: np.ndarray, start: Pixel, end: Pixel, width: int, value: bool) -> None:
    """Paint a dot ``width`` pixels across at every pixel step between two pointer samples."""
    rows, cols = end[0] - start[0], end[1] - start[1]
    steps = max(abs(rows), abs(cols))
    if steps == 0:
        paint_dot(mask, end, width, value)
        return
    for index in range(steps + 1):
        # Whole-number steps: a rounded fraction could skip a pixel of a long segment.
        paint_dot(mask, (start[0] + index * rows // steps, start[1] + index * cols // steps), width, value)


def paint_line(mask: np.ndarray, start: Pixel, end: Pixel, width: int, value: bool) -> None:
    """Paint a dot ``width`` pixels across at every pixel of the Bresenham line between two points."""
    row, col = start
    end_row, end_col = end
    delta_row, delta_col = abs(end_row - row), abs(end_col - col)
    step_row = 1 if row < end_row else -1
    step_col = 1 if col < end_col else -1
    error = delta_row - delta_col
    while True:
        paint_dot(mask, (row, col), width, value)
        if (row, col) == end:
            break
        twice_error = 2 * error
        if twice_error > -delta_col:
            error -= delta_col
            row += step_row
        if twice_error < delta_row:
            error += delta_row
            col += step_col


def paint_rectangle(mask: np.ndarray, start: Pixel, end: Pixel, value: bool) -> None:
    """Paint a filled rectangle including both selected corner pixels."""
    row_min, row_max = sorted((start[0], end[0]))
    col_min, col_max = sorted((start[1], end[1]))
    row_end = max(0, min(mask.shape[0], row_max + 1))
    col_end = max(0, min(mask.shape[1], col_max + 1))
    mask[max(0, row_min):row_end, max(0, col_min):col_end] = value


def paint_circle(mask: np.ndarray, center: Pixel, end: Pixel, value: bool) -> None:
    """Paint the rounded integer radius used by the mask circle tool."""
    radius = int(round(np.hypot(end[0] - center[0], end[1] - center[1])))
    paint_disk(mask, center, radius, value)


def paint_polygon(mask: np.ndarray, points: Sequence[Pixel], value: bool) -> None:
    """Rasterize a polygon once, retaining the established pixel-boundary rule."""
    from matplotlib.path import Path

    if len(points) < 3:
        return
    # Path is used only for final pixel inclusion, never as a GUI backend.
    rows, cols = np.indices(mask.shape)
    vertices = np.asarray([(col, row) for row, col in points], dtype=float)
    vertices = np.vstack((vertices, vertices[0]))
    inside = Path(vertices, closed=True).contains_points(
        np.column_stack((cols.ravel(), rows.ravel())), radius=0.5,
    ).reshape(rows.shape)
    mask[inside] = value
