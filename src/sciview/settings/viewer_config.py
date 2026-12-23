"""Configuration values for stable Qt image viewing and mask drawing."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ViewerColors:
    background: str = "w"
    message: tuple[int, int, int] = (180, 180, 180)
    default_point: str = "#00ffff"
    default_line: str = "#ffffff"
    default_circle: str = "#ff0000"
    default_crosshair: str = "#ff0000"
    default_mask: str = "#ef4444"
    default_annotation: str = "#16C60C"
    label_backing: tuple[int, int, int, int] = (0, 0, 0, 150)
    mask_preview: str = "#facc15"


@dataclass(frozen=True)
class ViewerBehavior:
    aspect_ratio: float = 1.0
    circle_sample_points: int = 240
    default_point_size: float = 8.0
    default_line_width: float = 1.5
    default_annotation_width: int = 5
    divider_grip_size: float = 14.0
    auto_level_percentiles: tuple[float, float] = (1.0, 99.5)


@dataclass(frozen=True)
class ViewerToolbarAction:
    key: str
    label_id: str
    tooltip_id: str


@dataclass(frozen=True)
class ViewerToolbarGroup:
    key: str
    actions: tuple[str, ...]


@dataclass(frozen=True)
class ArtistPalette:
    key: str
    label: str
    artist: str
    artwork: str
    source: str
    colors: tuple[str, ...]


VIEWER_COLORS = ViewerColors()
VIEWER_BEHAVIOR = ViewerBehavior()

SUPPORTED_IMAGE_COLORMAPS = (
    "gray",
    "viridis",
    "cividis",
    "plasma",
    "inferno",
    "magma",
    "turbo",
    "jet",
    "coolwarm",
    "Spectral",
    "RdYlBu",
    "cubehelix",
    "gist_earth",
    "terrain",
    "ocean",
    "CMRmap",
    "nipy_spectral",
)
SUPPORTED_IMAGE_SCALES = ("linear", "log")
# Zero-centered colormaps suitable for signed data such as image differences.
DIVERGING_IMAGE_COLORMAPS = ("coolwarm", "RdYlBu", "Spectral")

ARTIST_IMAGE_PALETTES = (
    ArtistPalette(
        "artist:mona_lisa",
        "Mona Lisa",
        "Leonardo da Vinci",
        "Mona Lisa",
        "Color Lisa",
        ("#A88B4C", "#C8B272",  "#A0A584", "#697153", "#43362A"),
    ),
    ArtistPalette(
        "artist:great_wave",
        "Great Wave",
        "Katsushika Hokusai",
        "The Great Wave off Kanagawa",
        "Color Lisa",
        ("#1F284C", "#2D4472", "#6E6352", "#D9CCAC", "#ECE2C6"),
    ),
    ArtistPalette(
        "artist:golden_cloud",
        "Golden Cloud",
        "Gretchen Albrecht",
        "Golden Cloud",
        "Color Lisa",
        ("#171635", "#00225D", "#763262", "#CA7508", "#E9A621"),
    ),
    ArtistPalette(
        "artist:persistence_memory",
        "Persistence of Memory",
        "Salvador Dali",
        "The Persistence of Memory",
        "Color Lisa",
        ("#40798C", "#BCA455", "#BFB37F", "#805730", "#514A2E"),
    ),
    ArtistPalette(
        "artist:monet_parasol",
        "Woman with a Parasol",
        "Claude Monet",
        "Woman with a Parasol",
        "Color Lisa",
        ("#82A4BC", "#4C7899", "#2F5136", "#B1B94C", "#E5DCBE"),
    ),
    ArtistPalette(
        "artist:picasso_dream",
        "The Dream",
        "Pablo Picasso",
        "The Dream",
        "Color Lisa",
        ("#4E7989", "#A9011B", "#E4A826", "#80944E", "#DCD6B2"),
    ),
    ArtistPalette(
        "artist:mondrian_broadway",
        "Broadway Boogie Woogie",
        "Piet Mondrian",
        "Broadway Boogie Woogie",
        "Color Lisa",
        ("#314290", "#4A71C0", "#F1F2ED", "#F0D32D", "#AB3A2C"),
    ),
    ArtistPalette(
        "artist:van_gogh_starry_night",
        "The Starry Night",
        "Vincent van Gogh",
        "The Starry Night",
        "Color Lisa",
        ("#1A3431", "#2B41A7", "#6283C8", "#CCC776", "#C7AD24"),
    ),
    ArtistPalette(
        "artist:van_gogh_bedroom",
        "Bedroom in Arles",
        "Vincent van Gogh",
        "Bedroom in Arles",
        "Color Lisa",
        ("#374D8D", "#93A0CB", "#82A866", "#C4B743", "#A35029"),
    ),
    ArtistPalette(
        "artist:vermeer_pearl_earring",
        "Girl with a Pearl Earring",
        "Johannes Vermeer",
        "Girl with a Pearl Earring",
        "Color Lisa",
        ("#0C0B10", "#707DA6", "#CCAD9D", "#B08E4A", "#863B34"),
    ),
    ArtistPalette(
        "artist:vermeer_milkmaid",
        "The Milkmaid",
        "Johannes Vermeer",
        "The Milkmaid",
        "Color Lisa",
        ("#022F69", "#D6C17A", "#D8D0BE", "#6B724B", "#7C3E2F"),
    ),
    ArtistPalette(
        "artist:warhol_marilyn",
        "Marilyn Monroe",
        "Andy Warhol",
        "Marilyn Monroe, 1967",
        "Color Lisa",
        ("#FD0C81", "#FFED4D", "#C34582", "#EBA49E", "#272324"),
    ),
    ArtistPalette(
        "artist:kahlo_self_portrait",
        "Self-Portrait",
        "Frida Kahlo",
        "Self-Portrait",
        "Color Lisa",
        ("#121510", "#6D8325", "#D6CFB7", "#E5AD4F", "#BD5630"),
    ),
    ArtistPalette(
        "artist:kandinsky_white_zig_zags",
        "White Zig Zags",
        "Wassily Kandinsky",
        "White Zig Zags",
        "Color Lisa",
        ("#C13C53", "#DA73A8", "#4052BD", "#EFE96D", "#D85143"),
    ),
    ArtistPalette(
        "artist:lichtenstein_kiss_ii",
        "Kiss II",
        "Roy Lichtenstein",
        "Kiss II",
        "Color Lisa",
        ("#3229AD", "#BC000E", "#E7CFB7", "#FFEC04", "#090109"),
    ),
    ArtistPalette(
        "artist:rembrandt_night_watch",
        "The Night Watch",
        "Rembrandt",
        "The Night Watch",
        "Color Lisa",
        ("#DBC99A", "#A68329", "#5B5224", "#8A350C", "#090A04"),
    ),
)
ARTIST_IMAGE_COLORMAPS = {palette.key: palette for palette in ARTIST_IMAGE_PALETTES}


def _relative_luminance(red: float, green: float, blue: float) -> float:
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _ordered_palette_colors(colors: tuple[str, ...]) -> tuple[str, ...]:
    """Order raw artist-palette colors into a visually sensible gradient.

    Palettes are curated in an aesthetic order, not a gradient order, so this
    sorts by luminance (then hue, then lightness) before building a colormap.
    Shared by the pyqtgraph LUT builder and the matplotlib colormap resolver
    so both stay visually consistent with each other.
    """
    import colorsys
    from matplotlib.colors import to_rgb

    def sort_key(color: str) -> tuple[float, float, float]:
        red, green, blue = to_rgb(color)
        hue, lightness, _saturation = colorsys.rgb_to_hls(red, green, blue)
        return (_relative_luminance(red, green, blue), hue, lightness)

    return tuple(sorted(colors, key=sort_key))


def resolve_matplotlib_colormap(name: str):
    """Return a colormap matplotlib can use for the given viewer colormap name.

    Standard matplotlib names pass through unchanged. Custom "artist:*" palettes
    (built for the pyqtgraph-based image viewer's LUT) are not registered with
    matplotlib, so they are converted to a matplotlib Colormap from the same
    ordered source colors instead.
    """
    palette = ARTIST_IMAGE_COLORMAPS.get(name)
    if palette is None:
        return name
    from matplotlib.colors import LinearSegmentedColormap
    return LinearSegmentedColormap.from_list(name, _ordered_palette_colors(palette.colors), N=256)


def colormap_lut(name: str):
    """Return the 256-entry RGB lookup table shared by image views and notebook figures."""
    if name not in SUPPORTED_IMAGE_COLORMAPS and name not in ARTIST_IMAGE_COLORMAPS:
        raise ValueError(f"Unsupported colormap: {name}")
    import matplotlib as mpl
    import numpy as np

    colormap = resolve_matplotlib_colormap(name)
    if isinstance(colormap, str):
        colormap = mpl.colormaps[colormap]
    return (colormap(np.linspace(0.0, 1.0, 256))[:, :3] * 255).astype(np.ubyte)

VIEWER_TOOLBAR_ACTIONS = (
    ViewerToolbarAction("pan", "viewer.pan.label", "viewer.pan.tooltip"),
    ViewerToolbarAction("zoom", "viewer.zoom.label", "viewer.zoom.tooltip"),
    ViewerToolbarAction("fit", "viewer.fit.label", "viewer.fit.tooltip"),
    ViewerToolbarAction("beam_center", "viewer.beam_center.label", "viewer.beam_center.tooltip"),
    ViewerToolbarAction("mask", "viewer.mask.label", "viewer.mask.tooltip"),
    # Curve viewers keep their own Home command; image viewers use Fit.
    ViewerToolbarAction("home", "viewer.home.label", "viewer.home.tooltip"),
    ViewerToolbarAction("auto", "viewer.auto.label", "viewer.auto.tooltip"),
    ViewerToolbarAction("save_data", "viewer.save_data.label", "viewer.save_data.tooltip"),
    ViewerToolbarAction("snapshot", "viewer.snapshot.label", "viewer.snapshot.tooltip"),
    ViewerToolbarAction("copy", "viewer.copy.label", "viewer.copy.tooltip"),
    ViewerToolbarAction("save", "viewer.save.label", "viewer.save.tooltip"),
)

# The groups of the image toolbar, left to right. The display group begins with the tab's
# color controls, so Auto stands beside the Max/Min limits it sets; the last group is what is
# taken from the view.
VIEWER_TOOLBAR_GROUPS = (
    ViewerToolbarGroup("navigation", ("pan", "zoom", "fit")),
    ViewerToolbarGroup("overlays", ("beam_center", "mask")),
    ViewerToolbarGroup("display", ("auto",)),
    ViewerToolbarGroup("output", ("save_data", "snapshot")),
)

# What the Snapshot button's menu offers.
VIEWER_SNAPSHOT_ACTIONS = ("copy", "save")

VIEWER_TOOL_ICON_FILES = {
    "pan": "viewer_pan.svg",
    "zoom": "viewer_zoom.svg",
    "fit": "viewer_fit.svg",
    "beam_center": "tab_calibration.svg",
    "mask": "tab_mask_editing.svg",
    "home": "viewer_home.svg",
    "auto": "viewer_auto.svg",
    "save_data": "viewer_save.svg",
    "snapshot": "viewer_snapshot.svg",
    "copy": "viewer_copy.svg",
    "save": "viewer_save_snapshot.svg",
}

# Overlay toggles show what they control together with an eye for its visibility.
VIEWER_OVERLAY_ICON_FILES = {
    "beam_center": ("viewer_beam_center_visible.svg", "viewer_beam_center_hidden.svg"),
    "mask": ("viewer_mask_visible.svg", "viewer_mask_hidden.svg"),
}

MASK_TOOL_NAMES = ("Brush", "Eraser", "Line", "Rectangle", "Circle", "Polygon", "Smart Fill")
MASK_TOOL_ICON_FILES = {
    "Brush": "tool_pen.svg",
    "Eraser": "tool_eraser.svg",
    "Line": "tool_line.svg",
    "Rectangle": "tool_rect.svg",
    "Circle": "tool_circle.svg",
    "Polygon": "tool_polygon.svg",
    "Smart Fill": "tool_fill.svg",
}
MASK_DRAWING_DEFAULTS = {
    "brush_size": 5,
    "corner_zone_ratio": 0.15,
}