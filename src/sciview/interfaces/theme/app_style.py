"""
Global Qt Style Configuration

Centralized styling configuration for the SciAnalysis GUI application.
This module provides consistent styling across all tabs and components.
"""

from pathlib import Path
from copy import deepcopy
from hashlib import sha256
import logging
from typing import TYPE_CHECKING
import xml.etree.ElementTree as ET

from PyQt6.QtWidgets import QApplication, QPushButton, QToolBar, QToolButton
from PyQt6.QtCore import Qt, QSize, QTimer, QDataStream, QFile, QIODevice, QSaveFile, QStandardPaths, QT_VERSION_STR
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPalette, QPixmap, QPixmapCache
from PyQt6.QtSvg import QSvgRenderer

if TYPE_CHECKING:
    from pyqtgraph import PlotItem

logger = logging.getLogger(__name__)


class AppStyle:
    """Global application styling configuration"""

    ASSETS_RELATIVE_DIR = Path("src/sciview/interfaces/theme/assets")
    _ICON_CACHE_LIMIT = 256
    _ICON_CACHE_HEADER = b'SciView icon v1\n'
    _ICON_SIZES = (16, 18, 20, 22, 24, 28, 32)
    _ICON_STATES = ((QIcon.Mode.Normal, QIcon.State.Off), (QIcon.Mode.Normal, QIcon.State.On), (QIcon.Mode.Disabled, QIcon.State.Off))

    TAB_UI = {
        'icon_size': 24,
        'min_width': 88,   # reduced from 112 — short tabs (Info, Batch) were forced too wide
        'min_height': 48,
        'padding_vertical': 5,
    }

    # Single source of truth for button sizing/form-factor across the app.
    BUTTON_FORM = {
        'default_height': 34,
        'default_min_width': 124,
        'protocol_selector_height': 46,
        'compact_text_height': 34,
        'compact_text_min_width': 64,
        'corner_height': 28,
        'corner_min_width': 28,
        'corner_icon_size': 22,
        'symbol_size': 36,
        'mask_tool_width': 44,
        'mask_tool_height': 40,
        'mask_tool_icon_size': 28,
    }

    CORNER_BUTTON_UI = {
        'spacing': 2,
    }
    TEXT_SCALE_OPTIONS = (50, 60, 75, 100, 125, 150, 175, 200, 250)
    HIGH_CONTRAST_COLORS = {
        'dark': {
            'window': '#000000', 'base': '#000000', 'text': '#ffffff',
            'muted': '#bfbfbf', 'grid': '#bfbfbf', 'accent': '#ffff00',
            'border': '#ffffff', 'control_bg': '#000000', 'control_hover': '#333333',
            'checked_fg': '#000000', 'icon': '#ffffff',
        },
        'light': {
            'window': '#ffffff', 'base': '#ffffff', 'text': '#000000',
            'muted': '#595959', 'grid': '#595959', 'accent': '#000080',
            'border': '#000000', 'control_bg': '#ffffff', 'control_hover': '#e0e0e0',
            'checked_fg': '#ffffff', 'icon': '#000000',
        },
    }
    _STANDARD_APPEARANCE_PROPERTY = 'sciview_standard_appearance'
    _GLOBAL_STYLE_PROPERTY = 'sciview_global_style'

    FORM_UI = {
        'section_label_width': 58,
        'field_label_width': 48,
        'input_min_width': 92,          # used by tiled_browser form fields
        'wide_input_min_width': 150,
        'colormap_min_width': 128,      # swatch, a short name and the arrow
        'compact_input_min_width': 92,  # same value; distinct semantic role
        'inline_label_width': 52,
        'unit_label_width': 18,
        'status_led_size': 14,          # small round non-interactive status dot
    }

    CORNER_ICON_FILES = {
        'refresh': 'refresh.svg',
        'app_update': 'app_update.svg',
        'sci_update': 'sci_update.svg',
        'clear_session': 'tool_delete.svg',
        'high_contrast': 'tool_high_contrast.svg',
        'text_smaller': 'tool_text_smaller.svg',
        'text_larger': 'tool_text_larger.svg',
        'light_mode': 'tool_light_mode.svg',
        'dark_mode': 'tool_dark_mode.svg',
        'style_inspector': 'tool_style_inspector.svg',
        'more_tabs': 'tool_more.svg',
        'hide_tab': 'tool_close.svg',
    }

    TAB_ICON_FILES = {
        'image_browser': 'tab_image_browser.svg',
        'tiled_browser': 'tab_tiled_browser.svg',
        'calibration': 'tab_calibration.svg',
        'mask_editing': 'tab_mask_editing.svg',
        'reduction': 'tab_reduction.svg',
        'transform': 'tab_transform.svg',
        'batch': 'tab_batch.svg',
        'info': 'tab_info.svg',
        'results': 'tab_notebook.svg',
    }
    
    # Fallback color palette — consumed internally by theme_colors() only.
    # Templates must not reference COLORS directly; use resolved_colors() instead.
    COLORS = {
        'primary': '#0078D4',      # Microsoft Blue
        'secondary': '#106EBE',    # Darker blue
        'accent': '#00BCF2',       # Light blue accent
        'success': '#16C60C',      # Green
        'warning': '#FFB900',      # Orange
        'error': '#D13438',        # Red
        'background': '#FFFFFF',   # White background
        'surface': '#F8F9FA',      # Very light gray
        'surface_alt': '#E9ECEF',  # Light gray
        'border': '#DEE2E6',       # Border gray
        'border_active': '#0078D4', # Active border
        'text_primary': '#212529', # Dark text
        'text_secondary': '#6C757D', # Medium gray text
        'text_muted': '#ADB5BD',   # Light gray text
        'shadow': 'rgba(0, 0, 0, 0.1)' # Subtle shadow
    }
    
    # Typography
    FONTS = {
        'family': 'Source Sans 3',
        'scale_pct': 100,
        'h1': '30px',
        'h2': '24px',
        'h3': '20px',
        'body': '18px',
        'caption': '16px',
        'small': '14px'
    }
    BUNDLED_FONT_FILES = (
        'source-sans-3/SourceSans3-Regular.ttf',
        'source-sans-3/SourceSans3-Bold.ttf',
        'noto-sans-cjk-sc/NotoSansCJKsc-Regular.otf',
        'noto-sans-cjk-sc/NotoSansCJKsc-Bold.otf',
    )

    FONT_ROLE_PROPERTY = "sciview_font_role"
    THEME_KEY_PROPERTY = "sciview_theme_key"
    STYLE_KEY_PROPERTY = "sciview_style_key"

    FONT_ROLE_MAP = {
        'title': ('h1', QFont.Weight.Bold),
        'subtitle': ('h2', QFont.Weight.Bold),
        'section': ('h3', QFont.Weight.Bold),
        'body': ('body', QFont.Weight.Normal),
        'info': ('body', QFont.Weight.Normal),
        'status': ('caption', QFont.Weight.Normal),
        'button': ('body', QFont.Weight.Normal),
        'button_emphasis': ('body', QFont.Weight.Bold),
        'protocol_selector': ('h3', QFont.Weight.Bold),
        'toolbar_symbol': ('h3', QFont.Weight.Bold),
        'toolbar_text': ('small', QFont.Weight.Normal),
        'input': ('body', QFont.Weight.Normal),
        'group_box': ('h3', QFont.Weight.Bold),
    }
    
    # ---------------------------------------------------------------------------
    # CSS_TOKENS — values injected into QSS WIDGET_STYLES strings.
    # Hot-reloadable: changing these and calling apply_global_style() takes
    # effect instantly without rebuilding any widgets.
    # ---------------------------------------------------------------------------
    CSS_TOKENS: dict = {
        # Text / label spacing
        'label_padding_v': 1,     # vertical padding on text labels
        'label_padding_h': 0,     # horizontal padding on text labels
        # Button spacing
        'btn_padding_v': 3,       # vertical padding on buttons
        'btn_padding_h': 8,       # horizontal padding on buttons
        # Input / combo spacing
        'input_padding_v': 2,     # vertical padding on inputs / combos
        'input_padding_h': 4,     # horizontal padding on inputs / combos
        # GroupBox spacing
        'group_margin_top': 6,    # QGroupBox outer top margin
        'group_padding_top': 10,  # QGroupBox inner top padding
        'group_title_left': 6,    # QGroupBox title indent
        'group_title_padding': 3, # QGroupBox title side padding
        # Dimension hints used as CSS min-height / border-radius
        'border_radius': 2,
        'button_height': 22,    # keep in sync with BUTTON_FORM['default_height']
        'input_height': 22,
        'tab_padding_h': 10,    # horizontal padding inside tab bar tabs
        # Toolbar button internals — hot-editable in style inspector
        'toolbar_padding_horizontal': 8,
    }

    # ---------------------------------------------------------------------------
    # LAYOUT — Python construction-time parameters.
    # These are passed to setContentsMargins(), setSpacing(), setHandleWidth(),
    # setMinimumWidth() etc. at widget build time.
    # Changing them requires a tab rebuild (Ctrl+R) to take effect.
    # ---------------------------------------------------------------------------
    LAYOUT: dict = {
        # Splitter ratios
        'main_splitter_ratio': [2, 1],
        'viz_splitter_ratio': [2, 1],
        'preview_sidebar_ratio': [1, 2],
        'controls_splitter_ratio': [1, 1, 2, 1],
        'tiled_main_splitter_ratio': [1, 2],
        # Tiled browser panel constraints
        'tiled_controls_min_width': 280,
        'tiled_controls_max_width': 460,
        'tiled_metadata_max_height': 72,
        'tiled_results_min_height': 260,
        'tiled_results_column_widths': [70, 100, 150, 95, 85, 120, 60, 145],
        'tiled_auth_dialog_width': 460,
        'tiled_auth_progress_height': 4,
        # Mask panel ratios
        'mask_controls_ratio': [14, 20, 3, 6],
        # Splitter handle (also used in CSS via format_style; kept here so
        # setup_splitter_layout can read it for setHandleWidth())
        'splitter_handle_width': 2,
        # Panel minimums
        'control_panel_min_height': 80,
        # Python layout spacing (setContentsMargins / setSpacing)
        'panel_margin': 4,       # outer margins of panel sections
        'panel_inner_margin': 2, # inner margins of content sub-panels
        'panel_spacing': 3,
        'toolbar_spacing': 4,    # spacing inside icon/button toolbars
        'toolbar_group_spacing': 12,
        'viewer_toolbar_icon_ratio': 0.58,
        'tool_label_spacing': 1, # spacing between a tool icon and its caption
        'section_spacing': 6,    # spacing between major items in right-panel layouts
        # Image browser specifics
        'image_browser_current_label_max_height': 30,
        # Each of these is reused by 2+ tabs for the same semantic role:
        'compact_panel_max_height': 150,  # a secondary sub-panel that must not dominate its form
        'payload_view_min_height': 150,   # the YAML recipe/payload text editor in recipe-driven tabs
        'record_list_min_height': 120,    # a scrollable list/table of session records (layers, results)
    }
    _BASE_LAYOUT: dict = deepcopy(LAYOUT)
    
    # Widget styles grouped by scope:
    #   Text atoms   — title_label, subtitle_label, body_text, small_text, info_label, status_label
    #   Interactive  — primary_button, secondary_button, toolbar_symbol_button, toolbar_text_button
    #   Structural   — input_field, group_box, splitter
    GLOBAL_STYLE_KEYS = ('input_field', 'tooltip', 'group_box', 'splitter')

    WIDGET_STYLES = {
        # ── Text atoms ────────────────────────────────────────────────────────
        'title_label': """
            font-weight: bold;
            font-size: {title_font};
            color: {text_primary};
            padding: {label_padding_v}px {label_padding_h}px;
            border-bottom: 2px solid {surface_alt};
            margin-bottom: 0px;
        """,
        
        'subtitle_label': """
            font-weight: bold;
            font-size: {subtitle_font};
            color: {text_primary};
            padding: {label_padding_v}px {label_padding_h}px;
            margin-bottom: 0px;
        """,

        'body_text': """
            font-size: {body_font};
            color: {text_primary};
            padding: {label_padding_v}px {label_padding_h}px;
        """,

        'small_text': """
            font-size: {small};
            color: {text_secondary};
            padding: {label_padding_v}px {label_padding_h}px;
        """,

        'info_label': """
            font-size: {body_font};
            color: {text_secondary};
            padding: {label_padding_v}px {label_padding_h}px;
            line-height: 1.2;
        """,

        'status_label': """
            font-size: {caption_font};
            color: {text_secondary};
            background-color: {surface};
            padding: {label_padding_v}px {btn_padding_h}px;
            border: 1px solid {border};
            border-radius: {border_radius}px;
            margin: {label_padding_v}px 0px;
        """,

        # ── Interactive components ───────────────────────────────────────────
        'primary_button': """
            QPushButton {{
                background-color: {primary};
                color: {checked_fg};
                font-weight: normal;
                font-size: {body_font};
                border: none;
                padding: {btn_padding_v}px {btn_padding_h}px;
                border-radius: {border_radius}px;
                min-height: {button_height}px;
            }}
            QPushButton:hover {{
                background-color: {secondary};
            }}
            QPushButton:pressed {{
                background-color: {secondary};
            }}
            QPushButton:disabled {{
                background-color: {surface_alt};
                color: {text_muted};
            }}
        """,

        'secondary_button': """
            QPushButton {{
                background-color: {surface};
                color: {text_primary};
                font-size: {body_font};
                border: 1px solid {border};
                padding: {btn_padding_v}px {btn_padding_h}px;
                border-radius: {border_radius}px;
                min-height: {button_height}px;
            }}
            QPushButton:hover {{
                background-color: {surface_alt};
                border-color: {border_active};
            }}
            QPushButton:pressed {{
                background-color: {border};
            }}
        """,

        'protocol_selector_button': """
            QPushButton {{
                background-color: {surface};
                color: {text_primary};
                font-size: {subtitle_font};
                font-weight: bold;
                border: 2px solid {border};
                border-radius: 4px;
                padding: 7px 12px;
            }}
            QPushButton:hover:!checked {{
                background-color: {surface_alt};
                border: 2px solid {border_active};
            }}
            QPushButton:focus:!checked {{
                border: 2px solid {border_active};
            }}
            QPushButton:pressed:!checked {{
                background-color: {border};
            }}
            QPushButton:checked {{
                background-color: {border_active};
                color: {checked_fg};
                border: 2px solid {border_active};
                font-weight: bold;
            }}
        """,

        # ── Structural components ───────────────────────────────────────────
        'input_field': """
            QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox {{
                border: 1px solid {border};
                border-radius: 4px;
                padding: {input_padding_v}px {input_padding_h}px;
                font-size: {body_font};
                color: {text_primary};
                background-color: {input_surface};
                min-height: {input_height}px;
            }}
            QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QAbstractSpinBox:focus {{
                border: 2px solid {border_active};
                background-color: {input_surface};
            }}
            /* A filter field whose filter is leaving something out: a tint, apart from the focus border. */
            QLineEdit[sciview_filtering="true"], QLineEdit[sciview_filtering="true"]:focus {{
                background-color: {accent_tint};
            }}
            QComboBox {{
                border: 1px solid {border};
                border-radius: 4px;
                padding: {input_padding_v}px {input_padding_h}px;
                font-size: {body_font};
                color: {text_primary};
                background-color: {input_surface};
                min-height: {input_height}px;
            }}
            QComboBox:focus {{
                border: 2px solid {border_active};
            }}
            QComboBox::drop-down {{
                border: none;
                width: 20px;
            }}
            QComboBox::down-arrow {{
                width: 12px;
                height: 12px;
            }}
            QComboBox QAbstractItemView {{
                color: {text_primary};
                background-color: {input_surface};
                selection-color: {checked_fg};
                selection-background-color: {border_active};
            }}
        """,

        'tooltip': """
            QToolTip {{
                color: {text_primary};
                background-color: {input_surface};
                border: 1px solid {border};
            }}
        """,

        'group_box': """
            QGroupBox {{
                font-weight: bold;
                font-size: {subtitle_font};
                color: {text_primary};
                border: 1px solid {border};
                border-radius: {border_radius}px;
                margin-top: {group_margin_top}px;
                padding-top: {group_padding_top}px;
                background-color: {surface};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: {group_title_left}px;
                padding: 0 {group_title_padding}px 0 {group_title_padding}px;
                background-color: {surface};
            }}
        """,
        
        'status_led': """
            QLabel {{
                background-color: {led_color};
                border: 1px solid {border};
                border-radius: {led_radius}px;
            }}
        """,

        'splitter': """
            QSplitter::handle {{
                background-color: {border};
            }}
            QSplitter::handle:horizontal {{
                width: {handle_width}px;
                margin: 0px;
            }}
            QSplitter::handle:vertical {{
                height: {handle_width}px;
                margin: 0px;
            }}
            QSplitter::handle:hover {{
                background-color: {border_active};
            }}
            QSplitter::handle:pressed {{
                background-color: {primary};
            }}
        """,

        'viewer_toolbar': """
            QWidget {{
                background-color: transparent;
                color: {text_primary};
            }}
            QWidget#imageViewerToolbar {{
                background-color: {surface};
            }}
        """,
        'toolbar_symbol_button': """
            QPushButton {{
                background-color: {surface};
                color: {text_primary};
                font-size: {toolbar_symbol_font_size};
                font-weight: bold;
                padding: 0;
                border: 1px solid {border};
                border-radius: {border_radius}px;
            }}
            QPushButton:hover {{
                background-color: {surface_alt};
                border-color: {border_active};
            }}
            QPushButton:pressed {{
                background-color: {border};
            }}
            QPushButton:checked {{
                background-color: {border_active};
                color: {checked_fg};
                border-color: {border_active};
            }}
            QPushButton:disabled {{
                background-color: {surface_alt};
                color: {text_muted};
                border-color: {border};
            }}
        """,

        'toolbar_text_button': """
            QPushButton {{
                background-color: {surface};
                color: {text_primary};
                font-size: {toolbar_text_font_size};
                font-weight: normal;
                padding: 0 {toolbar_padding_horizontal}px;
                border: 1px solid {border};
                border-radius: {border_radius}px;
            }}
            QPushButton:hover {{
                background-color: {surface_alt};
                border-color: {border_active};
            }}
            QPushButton:pressed {{
                background-color: {border};
            }}
            QPushButton:checked {{
                background-color: {border_active};
                color: {checked_fg};
                border-color: {border_active};
            }}
            QPushButton:disabled {{
                background-color: {surface_alt};
                color: {text_muted};
                border-color: {border};
            }}
        """
    }

    @classmethod
    def resolved_colors(cls) -> dict:
        """Single resolved variable dict for QSS template substitution.

        All templates must read from here only — never from COLORS directly.
        COLORS is a static fallback palette consumed internally by theme_colors().
        """
        theme = cls.theme_colors()

        success = QColor(cls.COLORS['success'])

        return {
            # --- semantic roles from active theme ---
            'primary':        theme['accent'].name(),
            'secondary':      theme['control_hover'].name(),
            'surface':        theme['window'].name(),
            'input_surface':  theme['base'].name(),
            'surface_alt':    theme['control_hover'].name(),
            'border':         theme['border'].name(),
            'border_active':  theme['accent'].name(),
            'accent_tint':    cls._mixed(theme['base'], theme['accent'], 0.22).name(),
            'text_primary':   theme['text'].name(),
            'text_secondary': theme['muted'].name(),   # muted but legible
            'text_muted':     theme['muted'].name(),   # disabled / very quiet
            'checked_fg':     theme['checked_fg'].name(),
            # --- non-theme semantic colors from COLORS palette ---
            'success':        cls.COLORS['success'],
            'success_hover':  success.darker(108).name(),
            'success_pressed': success.darker(116).name(),
            'warning':        cls.COLORS['warning'],
            'error':          cls.COLORS['error'],
            'shadow':         cls.COLORS['shadow'],
            # --- typography (scaled) ---
            'title_font':     f"{cls.font_px('h1')}px",
            'subtitle_font':  f"{cls.font_px('h2')}px",
            'body_font':      f"{cls.font_px('body')}px",
            'caption_font':   f"{cls.font_px('caption')}px",
            'small':          f"{cls.font_px('small')}px",
            'toolbar_symbol_font_size': f"{cls.font_px('h3')}px",
            'toolbar_text_font_size':   f"{cls.font_px('small')}px",
            # --- compact control dimensions ---
            **{key: cls.control_px(value) for key, value in cls.CSS_TOKENS.items()},
            # --- layout scalars used in QSS ---
            'handle_width': cls.LAYOUT['splitter_handle_width'],
        }

    @staticmethod
    def _mixed(color: QColor, other: QColor, share: float) -> QColor:
        """``color`` with ``share`` of ``other`` mixed in."""
        return QColor(*(
            round(a + (b - a) * share)
            for a, b in zip((color.red(), color.green(), color.blue()), (other.red(), other.green(), other.blue()))
        ))

    @classmethod
    def format_style(cls, style_key, **extra_vars):
        """Format a named WIDGET_STYLES template with resolved design tokens."""
        style_template = cls.WIDGET_STYLES.get(style_key)
        if not style_template:
            return ""
        variables = cls.resolved_colors()
        variables.update(extra_vars)
        return style_template.format(**variables)

    @classmethod
    def _global_style_rules(cls, app):
        base_styles = [
            "QWidget {"
            f'font-family: "{cls.effective_font_family(app)}", "Noto Sans CJK SC";'
            f"font-size: {cls.font_px('body')}px;"
            "}",
            cls.tab_widget_stylesheet(),
            *(cls.format_style(style_key) for style_key in cls.GLOBAL_STYLE_KEYS),
        ]
        return "\n".join(style for style in base_styles if style.strip())

    @classmethod
    def apply_global_style(cls, app, preserve_existing=False, *, base_stylesheet=None):
        """Compose the final stylesheet before applying it to live widgets."""
        base = base_stylesheet if base_stylesheet is not None else (
            app.styleSheet() if preserve_existing else ""
        )
        previous_rules = app.property(cls._GLOBAL_STYLE_PROPERTY) or ""
        if previous_rules and base.endswith(previous_rules):
            base = base[:-len(previous_rules)].rstrip()
        rules = cls._global_style_rules(app)
        app.setProperty(cls._GLOBAL_STYLE_PROPERTY, rules)
        stylesheet = "\n".join(style for style in (base, rules) if style.strip())
        if app.styleSheet() != stylesheet:
            app.setStyleSheet(stylesheet)
        cls.refresh_runtime_theme(app, clear_widget_styles=False)

    @classmethod
    def set_high_contrast(cls, enabled: bool, app: QApplication | None = None) -> None:
        """Switch contrast mode without discarding the preceding theme."""
        app = app or QApplication.instance()
        if app is None or enabled == cls.high_contrast_enabled(app):
            return
        if not enabled:
            previous = app.property(cls._STANDARD_APPEARANCE_PROPERTY)
            app.setProperty(cls.THEME_KEY_PROPERTY, previous['theme'])
            app.setPalette(previous['palette'])
            app.setProperty(cls._GLOBAL_STYLE_PROPERTY, previous['rules'])
            app.setProperty(cls._STANDARD_APPEARANCE_PROPERTY, None)
            cls.apply_global_style(app, base_stylesheet=previous['stylesheet'])
            return

        app.setProperty(cls._STANDARD_APPEARANCE_PROPERTY, {
            'theme': cls.current_theme_key(app),
            'palette': app.palette(),
            'stylesheet': app.styleSheet(),
            'rules': app.property(cls._GLOBAL_STYLE_PROPERTY),
        })
        variant = 'dark' if cls.theme_is_dark(app) else 'light'
        app.setProperty(cls.THEME_KEY_PROPERTY, f'high-contrast:{variant}')
        cls._apply_high_contrast_palette(app)
        cls.apply_global_style(app)

    @classmethod
    def _apply_high_contrast_palette(cls, app):
        colors = cls.theme_colors(app)
        palette = QPalette(app.palette())
        for role, key in (
            (QPalette.ColorRole.Window, 'window'), (QPalette.ColorRole.WindowText, 'text'),
            (QPalette.ColorRole.Base, 'base'), (QPalette.ColorRole.AlternateBase, 'control_hover'),
            (QPalette.ColorRole.Text, 'text'), (QPalette.ColorRole.Button, 'control_bg'),
            (QPalette.ColorRole.ButtonText, 'text'), (QPalette.ColorRole.Highlight, 'accent'),
            (QPalette.ColorRole.HighlightedText, 'checked_fg'), (QPalette.ColorRole.ToolTipBase, 'base'),
            (QPalette.ColorRole.ToolTipText, 'text'), (QPalette.ColorRole.Link, 'accent'),
        ):
            palette.setColor(role, colors[key])
        for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, colors['muted'])
        app.setPalette(palette)

    @classmethod
    def high_contrast_enabled(cls, app: QApplication | None = None) -> bool:
        return str(cls.current_theme_key(app) or '').startswith('high-contrast:')

    @classmethod
    def tab_widget_stylesheet(cls):
        """Return stylesheet for top-level tab sizing and typography."""
        colors = cls.theme_colors()
        return (
            "QTabBar {"
            f"font-size: {cls.font_px('h2')}px;"
            "font-weight: normal;"
            "}"
            "QTabWidget::pane {"
            f"border: 1px solid {colors['border'].name()};"
            "border-top: none;"
            f"background: {colors['window'].name()};"
            "}"
            "QTabBar::tab {"
            f"background: {colors['control_bg'].name()};"
            f"color: {colors['text'].name()};"
            f"border: 1px solid {colors['border'].name()};"
            "border-bottom: none;"
            f"padding: {cls.control_px(cls.TAB_UI['padding_vertical'])}px {cls.control_px(cls.CSS_TOKENS['tab_padding_h'])}px;"
            f"min-height: {cls.tab_min_height()}px;"
            f"min-width: {cls.control_px(cls.TAB_UI['min_width'])}px;"
            "margin-right: 2px;"
            "margin-bottom: -1px;"
            "}"
            # The trailing icon-only More tab only needs room for its icon.
            "QTabBar::tab:last {"
            "min-width: 0px;"
            "}"
            "QTabBar::tab:selected {"
            f"background: {colors['accent'].name()};"
            f"color: {colors['checked_fg'].name()};"
            f"border-color: {colors['accent'].name()};"
            "font-weight: bold;"
            "border-bottom: none;"
            "}"
            "QTabBar::tab:hover:!selected {"
            f"background: {colors['control_hover'].name()};"
            "}"
        )

    @classmethod
    def update_css_tokens(cls, token_values):
        """Apply numeric CSS token updates with validation."""
        for key, value in token_values.items():
            if key not in cls.CSS_TOKENS:
                continue
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                continue
            cls.CSS_TOKENS[key] = max(0, parsed)

    @classmethod
    def update_font_tokens(cls, token_values):
        """Apply font-token updates with basic validation."""
        for key, value in token_values.items():
            if key not in cls.FONTS and key != 'family':
                continue
            if key == 'family':
                family = str(value).strip()
                if family:
                    cls.FONTS['family'] = family
                elif 'family' in cls.FONTS:
                    del cls.FONTS['family']
                continue

            if key == 'scale_pct':
                try:
                    cls.FONTS[key] = max(50, min(250, int(value)))
                except (TypeError, ValueError):
                    continue
                continue

            try:
                px_value = max(6, int(value))
            except (TypeError, ValueError):
                continue
            cls.FONTS[key] = f"{px_value}px"

    @classmethod
    def update_layout_tokens(cls, token_values):
        """Apply validated construction-time layout overrides."""
        for key, value in token_values.items():
            if key not in cls.LAYOUT:
                continue
            current = cls.LAYOUT[key]
            if isinstance(current, list):
                if isinstance(value, (list, tuple)) and len(value) == len(current):
                    try:
                        cls.LAYOUT[key] = [max(0.1, float(v)) for v in value]
                    except (TypeError, ValueError):
                        continue
                continue

            try:
                parsed = float(value)
            except (TypeError, ValueError):
                continue

            if isinstance(current, int):
                cls.LAYOUT[key] = max(0, int(parsed))
            else:
                cls.LAYOUT[key] = max(0.0, parsed)

    @classmethod
    def apply_qdarktheme(cls, variant: str = 'auto', app=None) -> bool:
        """Apply qdarktheme dark/light/auto. Returns False if qdarktheme is unavailable."""
        app = app or QApplication.instance()
        if app is None:
            return False
        try:
            qdarktheme = __import__('qdarktheme')
            actual = variant
            if variant == 'auto':
                darkdetect = __import__('darkdetect')
                actual = str(darkdetect.theme() or 'dark').lower()
            contrast = cls.high_contrast_enabled(app)
            # Install qdarktheme's proxy style once, before widgets exist.
            if not app.property('sciview_qdarktheme_initialized'):
                qdarktheme.setup_theme(actual)
                app.setProperty('sciview_qdarktheme_initialized', True)
            else:
                qdarktheme.stop_sync()
            base = qdarktheme.load_stylesheet(actual)
            # Qt 6: the for_stylesheet palette variant leaves accent and light-mode surfaces wrong;
            # the plain palette matches the stylesheet.
            app.setPalette(qdarktheme.load_palette(actual))
            app.setProperty(cls.THEME_KEY_PROPERTY, f'qdarktheme:{actual}')
            if contrast:
                rules = cls._global_style_rules(app)
                app.setProperty(cls._STANDARD_APPEARANCE_PROPERTY, {
                    'theme': cls.current_theme_key(app),
                    'palette': app.palette(),
                    'stylesheet': base + "\n" + rules,
                    'rules': rules,
                })
                app.setProperty(cls.THEME_KEY_PROPERTY, f'high-contrast:{actual}')
                cls._apply_high_contrast_palette(app)
                base = ""
            cls.apply_global_style(app, base_stylesheet=base)
            return True
        except Exception:
            logger.exception("Could not apply qdarktheme appearance")
            return False

    @classmethod
    def tab_font(cls):
        """Return the native tab-bar font, aligned with H2 section headings."""
        return cls.make_font('h2')

    @classmethod
    def tab_min_height(cls):
        """Return a native-friendly tab height derived from the H2 font size."""
        return max(cls.control_px(cls.TAB_UI['min_height']), cls.font_px('h2') + cls.control_px((cls.TAB_UI['padding_vertical'] * 2) + 6))

    @classmethod
    def tab_icon_size(cls):
        """Return standard tab icon size."""
        size = max(cls.control_px(cls.TAB_UI['icon_size']), cls.font_px('h2'))
        return QSize(size, size)

    @classmethod
    def corner_button_icon_size(cls):
        """Return standard corner-button icon size."""
        size = max(cls.control_px(cls.BUTTON_FORM['corner_icon_size']), cls.font_px('caption') + cls.control_px(4))
        return QSize(size, size)

    @classmethod
    def corner_button_size(cls):
        """Return standard corner-button size."""
        height = max(cls.control_px(cls.BUTTON_FORM['corner_height']), cls.font_px('caption') + cls.control_px(10))
        width = max(cls.control_px(cls.BUTTON_FORM['corner_min_width']), height)
        return QSize(width, height)

    @classmethod
    def toolbar_symbol_button_size(cls):
        """Return standard square toolbar-symbol button size."""
        size = max(cls.control_px(cls.BUTTON_FORM['symbol_size']), cls.font_px('body') + cls.control_px(18))
        return QSize(size, max(cls.standard_button_min_height(), size - cls.control_px(2)))

    @classmethod
    def viewer_toolbar_button_size(cls, caption_height=None):
        """Return the fixed tool-button size for the image viewer toolbar.

        Sized so a tool cell (button + caption) is as tall as the two rows of
        display fields beside it. ``caption_height`` is the caption as it is
        laid out, which makes the two line up exactly; without one, the height
        is estimated from the caption font.
        """
        field_height = cls.toolbar_symbol_button_size().height()
        if caption_height is None:
            caption_height = cls.font_px('caption') + (cls.control_px(cls.CSS_TOKENS['label_padding_v']) * 2)
        size = max(
            field_height,
            (2 * field_height) + cls.LAYOUT['toolbar_spacing'] - caption_height - cls.LAYOUT['tool_label_spacing'],
        )
        return QSize(size, size)

    @classmethod
    def viewer_toolbar_icon_size(cls, button_side=None):
        """Return the themed icon size for viewer toolbar buttons of ``button_side`` pixels.

        Snapped to the nearest size pre-rendered by load_icon() so icons are
        never rescaled on the fly.
        """
        if button_side is None:
            button_side = cls.viewer_toolbar_button_size().width()
        target = button_side * cls.LAYOUT['viewer_toolbar_icon_ratio']
        size = min((16, 18, 20, 22, 24, 28, 32), key=lambda bucket: abs(bucket - target))
        return QSize(size, size)

    @classmethod
    def mask_tool_button_size(cls):
        """Return larger button size for mask drawing tool icons."""
        width = max(cls.control_px(cls.BUTTON_FORM['mask_tool_width']), cls.font_px('body') + cls.control_px(24))
        height = max(cls.control_px(cls.BUTTON_FORM['mask_tool_height']), cls.font_px('body') + cls.control_px(20))
        return QSize(width, height)

    @classmethod
    def mask_tool_icon_size(cls):
        """Return larger icon size for mask drawing tools."""
        size = max(cls.control_px(cls.BUTTON_FORM['mask_tool_icon_size']), cls.font_px('body') + cls.control_px(6))
        return QSize(size, size)

    @staticmethod
    def color_swatch_icon(color, size=18):
        """Render a color sample for display on a native Qt button."""
        value = QColor(color)
        if not value.isValid():
            raise ValueError(f"Invalid color: {color!r}")
        pixmap = QPixmap(size, size)
        pixmap.fill(value)
        return QIcon(pixmap)

    @classmethod
    def toolbar_text_button_height(cls):
        """Return standard toolbar text-button height."""
        return cls.control_px(cls.BUTTON_FORM['compact_text_height'])

    @classmethod
    def toolbar_text_button_min_width(cls):
        """Return standard minimum width for toolbar text buttons."""
        return cls.control_px(cls.BUTTON_FORM['compact_text_min_width'])

    @classmethod
    def wide_input_min_width(cls):
        """Return standard minimum width for prominent numeric entry fields."""
        return cls.control_px(cls.FORM_UI['wide_input_min_width'])

    @classmethod
    def compact_input_min_width(cls):
        """Return standard minimum width for compact numeric entry fields."""
        return cls.control_px(cls.FORM_UI['compact_input_min_width'])

    @classmethod
    def inline_label_width(cls):
        """Return standard inline label width for small control rows."""
        return cls.control_px(cls.FORM_UI['inline_label_width'])

    @classmethod
    def unit_label_width(cls):
        """Return standard inline unit-label width for small control rows."""
        return cls.control_px(cls.FORM_UI['unit_label_width'])

    @classmethod
    def status_led_size(cls):
        """Return standard diameter for a small round non-interactive status dot."""
        return cls.control_px(cls.FORM_UI['status_led_size'])

    @classmethod
    def action_button_min_width(cls):
        """Return standard minimum width for emphasized action buttons."""
        return cls.control_px(cls.BUTTON_FORM['default_min_width'])

    @classmethod
    def standard_button_min_height(cls):
        """Return standard minimum height for buttons across the app."""
        return max(cls.control_px(cls.BUTTON_FORM['default_height']), cls.font_px('body') + cls.control_px(14))

    @classmethod
    def standard_button_min_width(cls):
        """Return standard minimum width for text buttons across the app."""
        return cls.control_px(cls.BUTTON_FORM['default_min_width'])

    @classmethod
    def icon_directory(cls, workspace_root: Path) -> Path:
        """Return absolute icon directory for this workspace."""
        return workspace_root / cls.ASSETS_RELATIVE_DIR

    @classmethod
    def _icon_pixel_sizes(cls) -> tuple[int, ...]:
        """The pixel sizes an icon is rendered at: every icon size at 100% and at each screen's scale.

        A display scaled to 150% draws a 20-point icon on 30 pixels; with no pixmap of that size Qt
        resamples the nearest one, and the icon is blurred.
        """
        ratios = {1.0} | {screen.devicePixelRatio() for screen in QApplication.screens()}
        return tuple(sorted({round(size * ratio) for size in cls._ICON_SIZES for ratio in ratios}))

    @classmethod
    def load_icon(cls, workspace_root: Path, filename: str) -> QIcon:
        """Load a themed icon file if available, else return an empty icon."""
        path = cls.icon_directory(workspace_root) / filename
        if not path.exists():
            return QIcon()
        if path.suffix.lower() != '.svg':
            return QIcon(str(path))

        colors = cls.theme_colors()
        sizes = cls._icon_pixel_sizes()
        identity = cls._ICON_CACHE_HEADER + path.read_bytes() + repr((
            QT_VERSION_STR, sizes, colors['icon'].rgba(), colors['checked_fg'].rgba(),
            colors['muted'].rgba(),
        )).encode('ascii')
        key = sha256(identity).hexdigest()
        cached = QIcon()
        for size in sizes:
            for mode, state in cls._ICON_STATES:
                pixmap = QPixmapCache.find(f'sciview:{key}:{size}:{mode}:{state}')
                if pixmap is None:
                    break
                cached.addPixmap(pixmap, mode, state)
            else:
                continue
            break
        else:
            return cached
        cache_root = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericCacheLocation)
        cache_path = Path(cache_root) / 'sciview' / 'icons-v1' / f'{key}.icon' if cache_root else None
        icon = QIcon()
        if cache_path is not None and cache_path.is_file():
            source = QFile(str(cache_path))
            if source.open(QIODevice.OpenModeFlag.ReadOnly):
                stream = QDataStream(source)
                stream.setVersion(QDataStream.Version.Qt_5_15)
                header = stream.readRawData(len(cls._ICON_CACHE_HEADER))
                if header == cls._ICON_CACHE_HEADER and source.size() <= 1024 * 1024:
                    stream >> icon
                valid = stream.status() == QDataStream.Status.Ok and not icon.isNull()
                source.close()
                if valid:
                    cls._remember_icon(key, icon, sizes)
                    return QIcon(icon)
            logger.warning("Could not read icon cache %s; regenerating", cache_path)
            icon = QIcon()
        for size in sizes:
            icon.addPixmap(cls._render_svg_pixmap(path, size, colors['icon']))
            icon.addPixmap(
                cls._render_svg_pixmap(path, size, colors['checked_fg']),
                QIcon.Mode.Normal, QIcon.State.On,
            )
            icon.addPixmap(cls._render_svg_pixmap(path, size, colors['muted']), QIcon.Mode.Disabled)
        if cache_path is not None:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                target = QSaveFile(str(cache_path))
                if not target.open(QIODevice.OpenModeFlag.WriteOnly):
                    raise OSError(target.errorString())
                stream = QDataStream(target)
                stream.setVersion(QDataStream.Version.Qt_5_15)
                stream.writeRawData(cls._ICON_CACHE_HEADER)
                stream << icon
                if stream.status() != QDataStream.Status.Ok:
                    target.cancelWriting()
                    raise OSError("Could not serialize icon")
                if not target.commit():
                    raise OSError(target.errorString())
                entries = sorted(cache_path.parent.glob('*.icon'), key=lambda p: p.stat().st_mtime)
                for obsolete in entries[:-cls._ICON_CACHE_LIMIT]:
                    obsolete.unlink()
            except OSError:
                logger.warning("Could not persist icon cache %s", cache_path, exc_info=True)
        cls._remember_icon(key, icon, sizes)
        return QIcon(icon)

    @classmethod
    def _remember_icon(cls, key: str, icon: QIcon, sizes: tuple[int, ...]) -> None:
        # Qt owns this bounded cache and clears pixmaps before GUI teardown.
        # A scale of 1 asks for the pixmap as it was rendered, not for one resampled to the screen.
        for size in sizes:
            for mode, state in cls._ICON_STATES:
                QPixmapCache.insert(
                    f'sciview:{key}:{size}:{mode}:{state}',
                    icon.pixmap(QSize(size, size), 1.0, mode, state),
                )

    @classmethod 
    def get_layout_ratios(cls):
        """Get standard layout ratios for consistent UI"""
        return cls.LAYOUT

    @classmethod
    def apply_gui_settings(cls, gui_settings):
        """Apply optional runtime GUI ratio overrides from configuration."""
        if not gui_settings:
            return

        def _positive_number(value, fallback):
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return fallback
            return parsed if parsed > 0 else fallback

        viz_ratio = _positive_number(gui_settings.get('visualization_ratio'), cls.LAYOUT['main_splitter_ratio'][0])
        ctrl_ratio = _positive_number(gui_settings.get('controls_ratio'), cls.LAYOUT['main_splitter_ratio'][1])
        image_ratio = _positive_number(gui_settings.get('image_plot_ratio'), cls.LAYOUT['viz_splitter_ratio'][0])
        plot_ratio = _positive_number(gui_settings.get('plot_ratio'), cls.LAYOUT['viz_splitter_ratio'][1])

        cls.LAYOUT = deepcopy(cls._BASE_LAYOUT)
        cls.update_layout_tokens(
            {
                'main_splitter_ratio': [viz_ratio, ctrl_ratio],
                'viz_splitter_ratio': [image_ratio, plot_ratio],
            }
        )

    @classmethod
    def current_theme_key(cls, app=None):
        """Return the active theme key recorded on the QApplication."""
        app = app or QApplication.instance()
        return app.property(cls.THEME_KEY_PROPERTY) if app is not None else None

    @classmethod
    def theme_is_dark(cls, app=None):
        """Return True when the current theme should be treated as dark."""
        theme_key = str(cls.current_theme_key(app) or '').lower()
        if any(token in theme_key for token in ('qdarkstyle', 'qdarktheme:dark', 'high-contrast:dark', 'dark_')):
            return True

        app = app or QApplication.instance()
        if app is None:
            return False
        return app.palette().color(QPalette.ColorRole.Window).lightness() < 128

    @classmethod
    def theme_colors(cls, app=None):
        """Return theme-derived colors for icons and plotting surfaces."""
        app = app or QApplication.instance()
        theme_key = str(cls.current_theme_key(app) or '')
        if cls.high_contrast_enabled(app):
            variant = 'dark' if cls.theme_is_dark(app) else 'light'
            return {
                role: QColor(value)
                for role, value in cls.HIGH_CONTRAST_COLORS[variant].items()
            }
        if app is None:
            return {
                'window': QColor('#f5f5f5'),
                'base': QColor('#ffffff'),
                'text': QColor('#202020'),
                'muted': QColor('#808080'),
                'grid': QColor('#c0c0c0'),
                'accent': QColor('#308cc6'),
                'border': QColor('#a0a0a0'),
                'control_bg': QColor('#ffffff'),
                'control_hover': QColor('#f0f4f8'),
                'checked_fg': QColor('#ffffff'),
                'icon': QColor('#202020'),
            }

        material_theme = cls._qt_material_theme_values(theme_key)
        if material_theme is not None:
            accent = QColor(material_theme.get('primaryColor', cls.COLORS['accent']))
            window = QColor(material_theme.get('secondaryColor', '#f5f5f5'))
            base = QColor(material_theme.get('secondaryDarkColor', material_theme.get('secondaryLightColor', '#ffffff')))
            text_name = material_theme.get('secondaryTextColor' if cls.theme_is_dark(app) else 'primaryTextColor', '#202020')
            text = QColor(text_name)
            muted = QColor(material_theme.get('secondaryLightColor' if cls.theme_is_dark(app) else 'secondaryTextColor', '#808080'))
            grid = QColor(material_theme.get('secondaryLightColor' if cls.theme_is_dark(app) else 'secondaryDarkColor', '#c0c0c0'))
            control_bg = QColor(material_theme.get('secondaryDarkColor' if cls.theme_is_dark(app) else 'secondaryColor', window.name()))
            control_hover = QColor(material_theme.get('secondaryLightColor' if cls.theme_is_dark(app) else 'secondaryDarkColor', control_bg.name()))
            border = QColor(material_theme.get('primaryLightColor', accent.name()))
            checked_fg = QColor(material_theme.get('primaryTextColor', '#ffffff'))

            return {
                'window': window,
                'base': base,
                'text': text,
                'muted': muted,
                'grid': grid,
                'accent': accent,
                'border': border,
                'control_bg': control_bg,
                'control_hover': control_hover,
                'checked_fg': checked_fg,
                'icon': text,
            }

        palette = app.palette()
        if cls.theme_is_dark(app):
            window = palette.color(QPalette.ColorRole.Window)
            text = palette.color(QPalette.ColorRole.WindowText)
            if window.lightness() >= 128:
                window = QColor('#232629')
            if text.lightness() <= 128:
                text = QColor('#f2f2f2')
            base = palette.color(QPalette.ColorRole.Base)
            if base.lightness() >= 128:
                base = QColor('#1b1e20')
            muted = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
            if muted.lightness() <= 96:
                muted = QColor('#9aa0a6')
            grid = QColor('#5f6368')
        else:
            window = palette.color(QPalette.ColorRole.Window)
            base = palette.color(QPalette.ColorRole.Base)
            text = palette.color(QPalette.ColorRole.WindowText)
            muted = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
            grid = palette.color(QPalette.ColorRole.Mid)

        accent = palette.color(QPalette.ColorRole.Highlight)
        if not accent.isValid():
            accent = QColor(cls.COLORS['accent'])
        border = accent if cls.theme_is_dark(app) else palette.color(QPalette.ColorRole.Mid)
        control_bg = base if cls.theme_is_dark(app) else window
        control_hover = control_bg.lighter(115) if cls.theme_is_dark(app) else control_bg.darker(104)
        checked_fg = QColor('#ffffff') if accent.lightness() < 170 else QColor('#111111')

        return {
            'window': window,
            'base': base,
            'text': text,
            'muted': muted,
            'grid': grid,
            'accent': accent,
            'border': border,
            'control_bg': control_bg,
            'control_hover': control_hover,
            'checked_fg': checked_fg,
            'icon': text,
        }

    @classmethod
    def compact_button_stylesheet(cls):
        """Return a small explicit style for compact toolbar buttons."""
        colors = cls.theme_colors()
        return (
            "QPushButton, QToolButton {"
            f"color: {colors['text'].name()};"
            f"background-color: {colors['control_bg'].name()};"
            f"border: 1px solid {colors['border'].name()};"
            "border-radius: 4px;"
            "padding: 0px;"
            "margin: 0px;"
            "}"
            "QPushButton:hover, QToolButton:hover {"
            f"background-color: {colors['control_hover'].name()};"
            f"border-color: {colors['accent'].name()};"
            "}"
            "QPushButton:checked, QToolButton:checked, QPushButton:pressed, QToolButton:pressed {"
            f"background-color: {colors['accent'].name()};"
            f"color: {colors['checked_fg'].name()};"
            f"border-color: {colors['accent'].name()};"
            "}"
            "QPushButton:disabled, QToolButton:disabled {"
            f"color: {colors['muted'].name()};"
            f"border-color: {colors['muted'].name()};"
            "}"
        )

    @classmethod
    def emphasis_button_stylesheet(cls, app=None):
        """Return a filled accent style for important action buttons."""
        colors = cls.theme_colors(app)
        accent = colors['accent'].name()
        checked_fg = colors['checked_fg'].name()
        hover = colors['control_hover'].name()
        border = colors['border'].name()
        muted = colors['muted'].name()
        text = colors['text'].name()

        return (
            "QPushButton {"
            f"color: {checked_fg};"
            f"background-color: {accent};"
            f"border: 1px solid {accent};"
            "border-radius: 5px;"
            "padding: 4px 12px;"
            f"min-height: {cls.control_px(cls.CSS_TOKENS['button_height'])}px;"
            "}"
            "QPushButton:hover {"
            f"background-color: {hover};"
            f"color: {text};"
            f"border-color: {border};"
            "}"
            "QPushButton:pressed {"
            f"background-color: {accent};"
            f"color: {checked_fg};"
            "}"
            "QPushButton:disabled {"
            f"color: {muted};"
            f"border-color: {muted};"
            "background-color: transparent;"
            "}"
        )

    @classmethod
    def banner_stylesheet(cls, style_key, app=None):
        """Styles of a banner in the accent colour: something temporary that waits for a decision.

        ``banner`` is the band and its labels, ``banner_button`` an outlined button on it and
        ``banner_action_button`` its main action, filled in the band's text colour.
        """
        colors = cls.theme_colors(app)
        accent, ink = colors['accent'], colors['checked_fg']
        faint = f"rgba({ink.red()}, {ink.green()}, {ink.blue()}, 0.2)"
        if style_key == 'banner':
            return (
                f"QFrame {{ background-color: {accent.name()}; border: none; }}"
                f"QLabel {{ color: {ink.name()}; }}"
            )
        fill, text = (ink.name(), accent.name()) if style_key == 'banner_action_button' else ("transparent", ink.name())
        return (
            "QPushButton {"
            f"color: {text};"
            f"background-color: {fill};"
            f"border: 1px solid {ink.name()};"
            "border-radius: 5px;"
            "padding: 4px 12px;"
            f"min-height: {cls.control_px(cls.CSS_TOKENS['button_height'])}px;"
            "}"
            f"QPushButton:hover {{ background-color: {faint}; color: {ink.name()}; }}"
            f"QPushButton:disabled {{ color: {faint}; border-color: {faint}; background-color: transparent; }}"
        )

    @classmethod
    def qt_material_readability_stylesheet(cls, app=None):
        """Return dark-theme overrides for qt-material input/widget readability."""
        app = app or QApplication.instance()
        theme_key = str(cls.current_theme_key(app) or '')
        if not theme_key.startswith('qt-material:') or not cls.theme_is_dark(app):
            return ""

        colors = cls.theme_colors(app)
        text = colors['text'].name()
        muted = colors['muted'].name()
        base = colors['base'].name()
        window = colors['window'].name()
        border = colors['border'].name()
        accent = colors['accent'].name()
        checked_fg = colors['checked_fg'].name()

        return (
            "QWidget {"
            f"color: {text};"
            "}"
            "QLabel, QGroupBox, QCheckBox, QRadioButton, QMenu, QMenu::item {"
            f"color: {text};"
            "}"
            "QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QSpinBox, QDoubleSpinBox, QComboBox {"
            f"color: {text};"
            f"background-color: {base};"
            f"selection-color: {checked_fg};"
            f"selection-background-color: {accent};"
            f"border: 1px solid {border};"
            "}"
            "QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled, QAbstractSpinBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {"
            f"color: {muted};"
            f"border: 1px solid {muted};"
            "}"
            "QComboBox QAbstractItemView, QListView, QListWidget, QTreeView, QTableView, QHeaderView::section {"
            f"color: {text};"
            f"background-color: {window};"
            f"selection-color: {checked_fg};"
            f"selection-background-color: {accent};"
            "}"
        )

    @classmethod
    def font_px(cls, token_name, fallback=None):
        """Return a font size token as integer pixels."""
        raw_value = cls.FONTS.get(token_name, fallback if fallback is not None else '11px')
        try:
            base_px = int(str(raw_value).replace('px', '').strip())
        except ValueError:
            base_px = int(str(fallback if fallback is not None else '11px').replace('px', '').strip())
        return max(1, int(round(base_px * cls.font_scale_factor())))

    @classmethod
    def control_px(cls, pixels: int) -> int:
        """Compact control dimensions below 100%, preserving larger-scale sizing."""
        return max(0, round(pixels * min(1.0, cls.font_scale_factor())))

    @classmethod
    def font_scale_factor(cls):
        """Return the configured global font scaling factor."""
        raw_scale = cls.FONTS.get('scale_pct', 100)
        try:
            scale_pct = float(raw_scale)
        except (TypeError, ValueError):
            scale_pct = 100.0
        if scale_pct <= 0:
            scale_pct = 100.0
        return scale_pct / 100.0

    @classmethod
    def make_font(cls, token_name, weight=QFont.Weight.Normal):
        """Build a QFont from a size token and native regular/bold weight."""
        font = QFont()
        family = cls.effective_font_family()
        font.setFamilies([family, 'Noto Sans CJK SC'])
        font.setStyleHint(QFont.StyleHint.SansSerif)
        font.setPixelSize(cls.font_px(token_name))
        font.setWeight(weight)
        return font

    @classmethod
    def effective_font_family(cls, app=None):
        """Return the configured UI family, independent of theme and locale."""
        return str(cls.FONTS.get('family', 'Source Sans 3')).split(',')[0].strip().strip("'\"") or 'Source Sans 3'

    @classmethod
    def apply_bundled_fonts(cls, app: QApplication | None = None) -> None:
        """Register package fonts with Qt and Matplotlib before creating views."""
        app = app or QApplication.instance()
        if app is None:
            raise RuntimeError("A QApplication is required to register bundled fonts.")
        from matplotlib import font_manager, rcParams

        font_root = Path(__file__).resolve().parents[1] / 'fonts'
        registered_qt = set(app.property('sciview_registered_fonts') or [])
        registered_mpl = {Path(font.fname).resolve() for font in font_manager.fontManager.ttflist}
        for relative_path in cls.BUNDLED_FONT_FILES:
            path = font_root / relative_path
            if not path.is_file():
                raise FileNotFoundError(f"Bundled font is missing: {path}")
            if str(path) not in registered_qt:
                font_id = QFontDatabase.addApplicationFont(str(path))
                if font_id < 0:
                    raise RuntimeError(f"Qt could not register bundled font: {path}")
                registered_qt.add(str(path))
                app.setProperty('sciview_registered_fonts', sorted(registered_qt))
            if path.resolve() not in registered_mpl:
                font_manager.fontManager.addfont(str(path))
        rcParams['font.family'] = ['Source Sans 3', 'Noto Sans CJK SC']
        rcParams['font.sans-serif'] = ['Source Sans 3', 'Noto Sans CJK SC']
        app.setFont(cls.make_font('body'))

    @classmethod
    def matplotlib_font_size(cls, token_name, fallback=None):
        """Return a scaled Matplotlib-friendly font size in points."""
        px_size = cls.font_px(token_name, fallback=fallback)
        return max(1.0, round(px_size * 0.75, 1))

    @classmethod
    def apply_pyqtgraph_plot_theme(cls, plot: "PlotItem") -> None:
        """Refresh plot annotations without changing data or display ranges."""
        colors = cls.theme_colors()
        for name in ('left', 'bottom', 'right', 'top'):
            axis = plot.getAxis(name)
            axis.setTickFont(cls.make_font('body'))
            axis.setPen(colors['text'])
            axis.setTextPen(colors['text'])
            axis.setLabel(
                axis.labelText, units=axis.labelUnits,
                **{
                    **axis.labelStyle,
                    'color': colors['text'].name(),
                    'font-size': f"{cls.font_px('body')}px",
                },
            )

    @classmethod
    def apply_matplotlib_figure_theme(cls, figure):
        """Apply theme-derived colors to a Matplotlib figure and its axes."""
        colors = cls.theme_colors()
        text_color = colors['text'].name()
        base_color = colors['base'].name()
        window_color = colors['window'].name()
        grid_color = colors['grid'].name()

        figure.patch.set_facecolor(window_color)
        for axis in figure.axes:
            axis.set_facecolor(base_color)
            axis.title.set_color(text_color)
            axis.xaxis.label.set_color(text_color)
            axis.yaxis.label.set_color(text_color)
            axis.xaxis.get_offset_text().set_color(text_color)
            axis.yaxis.get_offset_text().set_color(text_color)
            axis.tick_params(colors=text_color, labelcolor=text_color)
            for text in axis.texts:
                text.set_color(text_color)
            legend = axis.get_legend()
            if legend is not None:
                legend.get_title().set_color(text_color)
                for text in legend.get_texts():
                    text.set_color(text_color)
            for spine in axis.spines.values():
                spine.set_color(grid_color)
            for line in axis.get_xgridlines() + axis.get_ygridlines():
                line.set_color(grid_color)
                line.set_alpha(0.35)

        if getattr(figure, 'canvas', None) is not None:
            figure.canvas.draw_idle()

    @classmethod
    def refresh_runtime_theme(cls, app=None, clear_widget_styles=False):
        """Re-apply fonts and theme-aware visuals to live widgets."""
        app = app or QApplication.instance()
        if app is None:
            return

        app.setFont(cls.make_font('body'))
        for widget in app.allWidgets():
            style_key = widget.property(cls.STYLE_KEY_PROPERTY)
            if isinstance(style_key, str) and style_key:
                cls.apply_widget_style(widget, style_key, remember=False)
            cls.apply_font_role(widget)
            if isinstance(widget, QPushButton):
                if widget.property("sciview_compact_button"):
                    cls.apply_widget_style(widget, 'compact_button')
                    compact_size = cls.corner_button_size()
                    widget.setMinimumHeight(compact_size.height())
                    widget.setMinimumWidth(compact_size.width())
                    widget.setMaximumHeight(compact_size.height())
                    widget.setMaximumWidth(compact_size.width())
                elif widget.property("sciview_toolbar_text_button"):
                    compact_height = cls.toolbar_text_button_height()
                    widget.setMinimumHeight(compact_height)
                    widget.setMaximumHeight(compact_height)
                    widget.setMinimumWidth(cls.toolbar_text_button_min_width())
                elif widget.property(cls.STYLE_KEY_PROPERTY) == 'compact_button':
                    # toolbar symbol button — re-apply its fixed size so min-width
                    # from the generic branch never overrides the intended compact size
                    size = cls.toolbar_symbol_button_size()
                    widget.setFixedSize(size)
                    widget.setMinimumSize(size)
                elif widget.property(cls.STYLE_KEY_PROPERTY) == 'protocol_selector_button':
                    widget.setFixedHeight(cls.control_px(cls.BUTTON_FORM['protocol_selector_height']))
                else:
                    if not style_key:
                        theme_key_check = str(cls.current_theme_key(app) or '')
                        if not theme_key_check.startswith('qt:'):
                            # Only auto-register on styled themes; native themes render natively.
                            cls.apply_widget_style(widget, 'secondary_button', remember=True)
                    widget.setMinimumHeight(cls.standard_button_min_height())
                    widget.setMinimumWidth(cls.standard_button_min_width())
            elif isinstance(widget, QToolButton):
                if widget.property("sciview_square_tool_button"):
                    size = cls.toolbar_symbol_button_size()
                    side = max(size.width(), size.height())
                    widget.setFixedSize(side, side)
                elif not widget.property("sciview_viewer_tool_button"):
                    widget.setMinimumHeight(cls.standard_button_min_height())
            elif isinstance(widget, QToolBar):
                icon_size = widget.property("sciview_base_icon_size")
                if not isinstance(icon_size, QSize):
                    icon_size = widget.iconSize()
                    widget.setProperty("sciview_base_icon_size", icon_size)
                widget.setIconSize(QSize(cls.control_px(icon_size.width()), cls.control_px(icon_size.height())))
            input_width = widget.property("sciview_input_width")
            if input_width in cls.FORM_UI:
                widget.setMinimumWidth(cls.control_px(cls.FORM_UI[input_width]))
            label_width = widget.property("sciview_label_width")
            if label_width in cls.FORM_UI:
                widget.setMinimumWidth(cls.control_px(cls.FORM_UI[label_width]))
            if widget.property("sciview_display_control"):
                widget.setFixedHeight(cls.toolbar_symbol_button_size().height())
            if hasattr(widget, 'refresh_theme'):
                widget.refresh_theme()
            elif hasattr(widget, 'figure'):
                cls.apply_matplotlib_figure_theme(widget.figure)

    @classmethod
    def apply_widget_style(cls, widget, style_key, remember=True):
        """Apply a registered style key to a widget."""
        if remember:
            widget.setProperty(cls.STYLE_KEY_PROPERTY, style_key)

        if style_key == 'compact_button':
            cls._set_widget_stylesheet(widget, cls.compact_button_stylesheet())
            return
        if style_key in ('banner', 'banner_button', 'banner_action_button'):
            cls._set_widget_stylesheet(widget, cls.banner_stylesheet(style_key))
            return

        if style_key == 'emphasis_button':
            # Native Qt themes: let the platform render the default-button highlight.
            # External themes (qdarkstyle, qt-material, etc.): use our custom accent QSS.
            theme_key = str(cls.current_theme_key() or '')
            if theme_key.startswith('qt:'):
                cls._set_widget_stylesheet(widget, '')
                if isinstance(widget, QPushButton):
                    widget.setDefault(True)
            else:
                if isinstance(widget, QPushButton):
                    widget.setDefault(False)
                cls._set_widget_stylesheet(widget, cls.emphasis_button_stylesheet())
            return

        # Content-button styles pass through to native rendering on native Qt themes.
        if style_key in ('primary_button', 'secondary_button', 'toolbar_text_button'):
            theme_key = str(cls.current_theme_key() or '')
            if theme_key.startswith('qt:'):
                cls._set_widget_stylesheet(widget, '')
                return

        cls._set_widget_stylesheet(widget, cls.format_style(style_key))

    @staticmethod
    def _set_widget_stylesheet(widget, stylesheet):
        if widget.styleSheet() != stylesheet:
            widget.setStyleSheet(stylesheet)

    @classmethod
    def set_font_role(cls, widget, role_name):
        """Record and apply a semantic font role for a widget."""
        widget.setProperty(cls.FONT_ROLE_PROPERTY, role_name)
        cls.apply_font_role(widget)

    @classmethod
    def apply_font_role(cls, widget):
        """Apply a configured font role to a widget if one is registered."""
        role_name = widget.property(cls.FONT_ROLE_PROPERTY)
        if not role_name:
            return

        token_name, weight = cls.FONT_ROLE_MAP.get(role_name, ('body', QFont.Weight.Normal))
        widget.setFont(cls.make_font(token_name, weight=weight))

    @classmethod
    def _render_svg_pixmap(cls, path: Path, size: int, color: QColor) -> QPixmap:
        """Render an SVG icon to a tinted pixmap for the active theme."""
        renderer = QSvgRenderer(str(path))
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), color)
        painter.end()
        return pixmap

    @classmethod
    def _qt_material_theme_values(cls, theme_key: str):
        """Return key colors from a qt-material XML theme when active."""
        if not theme_key.startswith('qt-material:'):
            return None

        theme_name = theme_key.split(':', 1)[1]
        try:
            qt_material = __import__('qt_material')
            theme_path = Path(qt_material.__file__).resolve().parent / 'themes' / theme_name
            root = ET.fromstring(theme_path.read_text(encoding='utf-8'))
        except Exception:
            return None

        values = {}
        for color_node in root.findall('color'):
            name = color_node.attrib.get('name')
            if name and color_node.text:
                values[name] = color_node.text.strip()
        return values


# Convenience functions for applying styles
def apply_title_style(widget):
    """Apply title style to a widget"""
    AppStyle.apply_widget_style(widget, 'title_label')
    AppStyle.set_font_role(widget, 'title')

def apply_body_style(widget):
    """Apply body text style to a widget"""
    AppStyle.apply_widget_style(widget, 'body_text')
    AppStyle.set_font_role(widget, 'body')

def apply_small_text_style(widget):
    """Apply small text style to a widget"""
    AppStyle.apply_widget_style(widget, 'small_text')
    AppStyle.set_font_role(widget, 'small')

def apply_subtitle_style(widget):
    """Apply subtitle style to a widget"""
    AppStyle.apply_widget_style(widget, 'subtitle_label')
    AppStyle.set_font_role(widget, 'subtitle')

def apply_info_style(widget):
    """Apply info label style to a widget"""
    AppStyle.apply_widget_style(widget, 'info_label')
    AppStyle.set_font_role(widget, 'info')

def apply_status_style(widget):
    """Apply status label style to a widget"""
    AppStyle.apply_widget_style(widget, 'status_label')
    AppStyle.set_font_role(widget, 'status')

def apply_primary_button_style(widget):
    """Apply primary button style to a widget"""
    AppStyle.apply_widget_style(widget, 'primary_button')
    AppStyle.set_font_role(widget, 'button')

def apply_secondary_button_style(widget):
    """Apply secondary button style to a widget"""
    AppStyle.apply_widget_style(widget, 'secondary_button')
    AppStyle.set_font_role(widget, 'button')

def apply_toolbar_symbol_button_style(widget):
    """Apply standard style and size to a symbol-only toolbar button."""
    widget.setFixedSize(AppStyle.toolbar_symbol_button_size())
    AppStyle.apply_widget_style(widget, 'compact_button')
    widget.setMinimumSize(AppStyle.toolbar_symbol_button_size())
    widget.setFont(AppStyle.make_font('h3', weight=QFont.Weight.Bold))
    widget.setProperty(AppStyle.FONT_ROLE_PROPERTY, 'toolbar_symbol')

def apply_toolbar_text_button_style(widget):
    """Apply standard style and size to a compact text toolbar button."""
    widget.setProperty("sciview_toolbar_text_button", True)
    widget.setMinimumWidth(AppStyle.toolbar_text_button_min_width())
    widget.setFixedHeight(AppStyle.toolbar_text_button_height())
    AppStyle.apply_widget_style(widget, 'toolbar_text_button')
    AppStyle.set_font_role(widget, 'toolbar_text')

def apply_emphasis_button_style(widget):
    """Apply accent styling to an important action button."""
    AppStyle.apply_widget_style(widget, 'emphasis_button')
    widget.setMinimumHeight(AppStyle.standard_button_min_height())
    AppStyle.set_font_role(widget, 'button_emphasis')

def apply_banner_style(widget):
    """Apply the accent band of a temporary banner that waits for a decision."""
    widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    AppStyle.apply_widget_style(widget, 'banner')

def apply_banner_button_style(widget, *, action=False):
    """Apply the style of a button on a banner; ``action`` marks the banner's main button."""
    AppStyle.apply_widget_style(widget, 'banner_action_button' if action else 'banner_button')
    widget.setMinimumHeight(AppStyle.standard_button_min_height())
    widget.setMinimumWidth(AppStyle.standard_button_min_width())
    AppStyle.set_font_role(widget, 'button_emphasis' if action else 'toolbar_text')

def apply_protocol_selector_button_style(widget):
    """Apply the exclusive protocol-navigation button style."""
    widget.setCheckable(True)
    AppStyle.apply_widget_style(widget, 'protocol_selector_button')
    AppStyle.set_font_role(widget, 'protocol_selector')
    widget.setFixedHeight(AppStyle.control_px(AppStyle.BUTTON_FORM['protocol_selector_height']))

def apply_input_style(widget):
    """Apply input field style to a widget"""
    AppStyle.apply_widget_style(widget, 'input_field')
    AppStyle.set_font_role(widget, 'input')

def apply_group_box_style(widget):
    """Apply group box style to a widget"""
    AppStyle.apply_widget_style(widget, 'group_box')
    AppStyle.set_font_role(widget, 'group_box')

def apply_status_led_style(widget, state='off'):
    """Style a small round status dot (non-interactive; not a checkbox/button).

    state: 'off' (unset), 'good', 'warn' (e.g. outlier), or 'error' (e.g. failed).
    """
    variables = AppStyle.resolved_colors()
    led_colors = {
        'off': variables['border'],
        'good': variables['success'],
        'warn': variables['warning'],
        'error': variables['error'],
    }
    led_color = led_colors.get(state, variables['border'])
    size = AppStyle.status_led_size()
    widget.setFixedSize(size, size)
    widget.setStyleSheet(AppStyle.format_style('status_led', led_color=led_color, led_radius=size // 2))

def setup_splitter_layout(splitter, ratios):
    """Setup splitter with consistent ratios and responsive stretch behavior."""

    # Normalize user-provided ratios to positive integer stretch factors.
    normalized = []
    for ratio in ratios:
        try:
            value = float(ratio)
        except (TypeError, ValueError):
            value = 1.0

        if value <= 0:
            value = 1.0

        normalized.append(value)

    factors = [max(1, int(round(value * 100))) for value in normalized]

    def _apply_ratio_sizes_from_geometry():
        count = splitter.count()
        if count <= 0:
            return

        if splitter.orientation() == Qt.Orientation.Horizontal:
            total = splitter.width()
        else:
            total = splitter.height()

        handle_total = splitter.handleWidth() * max(0, count - 1)
        usable = max(1, total - handle_total)
        if usable <= 1:
            return

        ratio_values = normalized[:count]
        if len(ratio_values) < count:
            ratio_values.extend([1.0] * (count - len(ratio_values)))

        ratio_sum = sum(ratio_values)
        if ratio_sum <= 0:
            return

        sizes = [max(1, int(round(usable * (value / ratio_sum)))) for value in ratio_values]
        size_delta = usable - sum(sizes)
        sizes[-1] = max(1, sizes[-1] + size_delta)
        splitter.setSizes(sizes)

    # Apply both initial size hint and stretch factors for resize behavior.
    splitter.setSizes(factors)
    for index, factor in enumerate(factors):
        splitter.setStretchFactor(index, factor)
        splitter.setCollapsible(index, False)

    splitter.setChildrenCollapsible(False)
    splitter.setHandleWidth(AppStyle.LAYOUT['splitter_handle_width'])

    # Re-apply ratio once geometry is finalized so size hints do not force 1:1 splits.
    _apply_ratio_sizes_from_geometry()
    QTimer.singleShot(0, _apply_ratio_sizes_from_geometry)