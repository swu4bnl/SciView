"""
Image Browser Tab Module

This module contains the ImageBrowserApp class which provides comprehensive
image loading, browsing, and management functionality with multiple data sources.
"""

import os
import sys
import time
import numpy as np
import glob
from pathlib import Path
from typing import List, Dict, Optional, Tuple

from PyQt6.QtWidgets import (
    QApplication, QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout,
    QAbstractScrollArea, QListWidget, QListWidgetItem, QCheckBox, QComboBox, QLineEdit,
    QFileDialog, QMessageBox, QScrollArea, QSplitter,
    QSizePolicy, QStyle, QSlider, QDoubleSpinBox, QAbstractItemView,
    QStyledItemDelegate, QStyleOptionViewItem,
)
from PyQt6.QtCore import QEvent, QItemSelectionModel, QSignalBlocker, Qt, QThread, pyqtSignal, QTimer, QSize
from PyQt6.QtGui import QAction, QColor, QIcon, QKeySequence, QPalette

# Import base class and configuration
from tabs.base_image_tab import BaseImageTab
from sciview.interfaces.theme.app_style import (
    AppStyle,
    apply_info_style,
    apply_input_style,
    apply_toolbar_symbol_button_style,
    setup_splitter_layout,
)
from sciview.interfaces.text import tr
from sciview.interfaces.stable_qt.widgets.image_annotations import ImageAnnotations
from sciview.settings.app_settings import SUPPORTED_FORMATS, IMAGE_BROWSER_SETTINGS
from sciview.core.image_collection import (
    COLOR_MANAGED_COMPARISON_MODES,
    ComparisonDisplay,
    ComparisonMode,
    ImageCollection,
    ImageReference,
    comparable_image_arrays,
    compare_image_arrays,
    split_column,
)
from sciview.settings.viewer_config import DIVERGING_IMAGE_COLORMAPS

# Import centralized tiled client manager
from sciview.sources.tiled_client import tiled_manager

# Import shared utilities
from sciview.interfaces.services.image_service import ImageService
from sciview.sources.filesystem_source import FolderListing, list_folder
from sciview.interfaces.stable_qt.utils.image_utils import ImageShapeConverter, ImageCacheManager
from sciview.session.session_cache import choose_path, load_dialog_state, save_dialog_state


# On the last of the rows that stand above a folder's own: the pinned reference, or the checked images of other folders.
LAST_RETAINED_ROLE = Qt.ItemDataRole.UserRole + 3
# On a file row: the figure that is being given images has this file already.
MEMBER_ROLE = Qt.ItemDataRole.UserRole + 4


class DisplayedImageDelegate(QStyledItemDelegate):
    """How a file row looks.

    In the ordinary list bold text tells the displayed frame from the native multi-selection,
    and the row's icon is an eye.
    While a figure is being given images a row has a checkbox, and its background is the image
    looked at; the pointer leaves a neutral trace. The name of a file the figure has is gray,
    checked or not; its checkbox is as any other.
    """

    muted = QColor("#808080")

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.data(Qt.ItemDataRole.CheckStateRole) is None and index.data(Qt.ItemDataRole.UserRole + 2):
            option.font.setBold(True)
        if index.data(MEMBER_ROLE):
            for role in (QPalette.ColorRole.Text, QPalette.ColorRole.HighlightedText):
                option.palette.setColor(role, self.muted)

    def paint(self, painter, option, index):
        if index.data(Qt.ItemDataRole.CheckStateRole) is not None and option.state & QStyle.StateFlag.State_MouseOver:
            option = QStyleOptionViewItem(option)
            option.state &= ~QStyle.StateFlag.State_MouseOver
            if not option.state & QStyle.StateFlag.State_Selected:
                trace = QColor(option.palette.color(QPalette.ColorRole.Text))
                trace.setAlpha(28)
                painter.fillRect(option.rect, trace)
        super().paint(painter, option, index)
        if index.data(LAST_RETAINED_ROLE):
            # A hairline: the folder's own rows begin below.
            line = QColor(option.palette.color(QPalette.ColorRole.Text))
            line.setAlpha(90)
            painter.fillRect(option.rect.left(), option.rect.bottom(), option.rect.width(), 1, line)


class FileList(QListWidget):
    """The folder's files. A row that becomes current is opened, so keyboard focus alone chooses none."""

    def focusInEvent(self, event):
        # An item view makes its first row current when focus arrives and no row is: a tab coming
        # back on screen would open that file by itself.
        QAbstractScrollArea.focusInEvent(self, event)
        self.viewport().update()


def file_key(path: str) -> str:
    """One spelling of a file's path: a figure and a folder's listing may write the same file differently."""
    return os.path.normcase(os.path.abspath(path))


# The icon of each comparison, and of a playback speed from the slowest to the fastest.
COMPARISON_ICON_FILES = {
    ComparisonMode.SPLIT: 'tool_compare_split.svg',
    ComparisonMode.OPACITY: 'tool_compare_fade.svg',
    ComparisonMode.ADD: 'tool_compare_add.svg',
    ComparisonMode.DIFFERENCE: 'tool_compare_subtract.svg',
}
# The playback speeds from slowest to fastest: what each is called, and the figure that shows it.
PLAYBACK_SPEEDS = (
    ('slow', 'tool_speed_slow.svg'),
    ('medium', 'tool_speed_medium.svg'),
    ('fast', 'tool_speed_fast.svg'),
)


class WeightSpin(QDoubleSpinBox):
    """A percentage of any size, written without idle decimals: 100%, 87.5%, 250%."""

    def textFromValue(self, value: float) -> str:
        text, point = super().textFromValue(value), self.locale().decimalPoint()
        return text.rstrip("0").rstrip(point) if point in text else text


class ElidedLabel(QLabel):
    """One-line hint that shortens with an ellipsis instead of widening its row."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:
        self._full_text = text
        self.setAccessibleName(text)
        self._show_elided()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._show_elided()

    def _show_elided(self) -> None:
        # The style's padding is part of the size hint but not of the text.
        metrics = self.fontMetrics()
        padding = super().sizeHint().width() - metrics.horizontalAdvance(self.text())
        super().setText(
            metrics.elidedText(self._full_text, Qt.TextElideMode.ElideRight, self.width() - padding)
        )


class ImageLoadWorker(QThread):
    """Background worker for loading images without blocking UI"""
    tiled_manager = tiled_manager

    progress_updated = pyqtSignal(int, str)  # progress, status message
    image_loaded = pyqtSignal(object, str, dict)   # image_data, file_path, metadata
    loading_finished = pyqtSignal()
    error_occurred = pyqtSignal(str)
    retry_detected = pyqtSignal(int, str)   # attempt number, message

    def __init__(self, load_method, **kwargs):
        super().__init__()
        self.load_method = load_method
        self.kwargs = kwargs
        self.is_cancelled = False

    def run(self):
        """Execute the loading operation in background"""
        try:
            if self.load_method == 'folder':
                self._load_from_folder()
            elif self.load_method == 'tiled':
                self._load_from_tiled()
            elif self.load_method == 'file':
                self._load_single_file()
        except Exception as e:
            self.error_occurred.emit(str(e))
        finally:
            self.loading_finished.emit()
    
    def cancel(self):
        """Cancel the loading operation"""
        self.is_cancelled = True

    # ------------------------------------------------------------------
    # Tiled progress / retry callbacks (called from worker thread)
    # ------------------------------------------------------------------

    def _tiled_chunk_callback(self, chunks_done: int, total_chunks: int) -> None:
        """Called by TiledClientManager after each chunk download.

        Maps chunk progress (0..total) onto the 10-90 % range of the
        progress bar that is used for single-scan loads so the bar
        advances visibly as tiles arrive.
        """
        if total_chunks > 1:
            pct = 10 + int(chunks_done / total_chunks * 70)
        else:
            pct = 50 if chunks_done == 0 else 80

        label = (
            tr(
                "image_browser.progress.reading_tile",
                completed=chunks_done,
                total=total_chunks,
            )
            if total_chunks > 1
            else tr("image_browser.progress.reading_image")
        )
        self.progress_updated.emit(pct, label)

    def _tiled_retry_callback(self, attempt: int, message: str) -> None:
        """Called by TiledClientManager when the HTTP client retries a request."""
        self.retry_detected.emit(attempt, message)
    
    def _load_from_folder(self):
        """Load images from folder with pattern matching using deferred loading.
        
        Creates file references without loading data into memory. This allows
        efficient handling of large image collections. Data is loaded on-demand
        when each image is accessed.
        """
        folder_path = self.kwargs['folder_path']
        pattern = self.kwargs['pattern']
        
        # Find matching files
        search_pattern = os.path.join(folder_path, pattern)
        file_paths = glob.glob(search_pattern)
        file_paths.sort()  # Sort for consistent ordering
        
        total_files = len(file_paths)
        self.progress_updated.emit(
            0,
            tr("image_browser.progress.matching_files", count=total_files),
        )
        
        # Get parent reference if available to add images to session
        # Note: This worker doesn't directly access session manager
        # Images are added via the image_loaded signal which the parent handles
        for i, file_path in enumerate(file_paths):
            if self.is_cancelled:
                break
            
            # Emit reference without loading data - parent will add as deferred reference
            self.image_loaded.emit(None, file_path)  # None signals this is a reference only
            
            # Update progress
            progress = int((i + 1) * 100 / total_files)
            self.progress_updated.emit(
                progress,
                tr(
                    "image_browser.progress.added_file",
                    current=i + 1,
                    total=total_files,
                    filename=os.path.basename(file_path),
                ),
            )
    
    def _load_from_tiled(self):
        """Load images from tiled client using scan ID (single or range)"""
        if not self.tiled_manager.is_available():
            import_error = self.tiled_manager.get_import_error() or tr(
                "image_browser.error.unknown_import"
            )
            self.error_occurred.emit(
                tr("image_browser.error.tiled_unavailable", error=import_error)
            )
            return
        
        # Use configuration-based defaults from the manager
        default_profile, default_detector = self.tiled_manager.get_default_settings()
        
        profile_name = self.kwargs.get('profile', default_profile)
        scan_id = self.kwargs.get('scan_id')
        scan_range = self.kwargs.get('scan_range')  # Tuple (start, end) if loading range
        detector = self.kwargs.get('detector', default_detector)
        show_progress = self.kwargs.get('show_progress', True)

        # Build callback references (None when progress reporting is disabled)
        progress_cb = self._tiled_chunk_callback if show_progress else None
        retry_cb = self._tiled_retry_callback if show_progress else None

        # Determine if loading single scan or range
        if scan_range is not None:
            # Load multiple scans in range
            start_id, end_id = scan_range
            total_scans = end_id - start_id + 1
            loaded_count = 0
            skipped_count = 0
            processed_count = 0
            
            for current_scan_id in range(start_id, end_id + 1):
                if self.is_cancelled:
                    self.progress_updated.emit(
                        100,
                        tr(
                            "image_browser.progress.cancelled_range",
                            loaded=loaded_count,
                            skipped=skipped_count,
                            processed=processed_count,
                        ),
                    )
                    break
                
                processed_count += 1
                progress = int((processed_count / total_scans) * 100)
                self.progress_updated.emit(
                    progress,
                    tr(
                        "image_browser.progress.scan_range",
                        scan_id=current_scan_id,
                        loaded=loaded_count,
                        skipped=skipped_count,
                        processed=processed_count,
                    ),
                )
                
                try:
                    # Attempt to load this scan
                    image_array, metadata = self.tiled_manager.load_image_data(
                        scan_id=current_scan_id,
                        detector=detector,
                        profile_name=profile_name,
                        progress_callback=progress_cb,
                        retry_callback=retry_cb,
                    )
                    
                    if image_array is not None:
                        image_array = self._convert_image_shape(image_array)
                        pseudo_path = self.tiled_manager.create_pseudo_path(current_scan_id, detector, profile_name)
                        
                        # Prepare metadata for session tracking
                        image_metadata = {
                            'scan_id': current_scan_id,
                            'detector': detector,
                            'profile': profile_name,
                            'tiled_metadata': metadata
                        }
                        
                        self.image_loaded.emit(image_array, pseudo_path, image_metadata)
                        loaded_count += 1
                    else:
                        # Scan not found or detector missing - skip quietly
                        skipped_count += 1
                        error_msg = metadata.get('error', 'Unknown')
                        if 'not found' not in error_msg.lower():
                            # Only log non-trivial errors
                            print(f"Skipped scan {current_scan_id}: {error_msg}")
                        
                except Exception as e:
                    skipped_count += 1
                    print(f"Skipped scan {current_scan_id}: {e}")
                    
            if not self.is_cancelled:
                self.progress_updated.emit(
                    100,
                    tr(
                        "image_browser.progress.complete_range",
                        loaded=loaded_count,
                        skipped=skipped_count,
                        total=total_scans,
                    ),
                )
            
        else:
            # Load single scan
            try:
                self.progress_updated.emit(
                    10,
                    tr("image_browser.progress.connecting_tiled", profile=profile_name),
                )
                
                # Use centralized tiled manager for loading; pass progress/retry
                # callbacks so the bar advances as tiles arrive.
                image_array, metadata = self.tiled_manager.load_image_data(
                    scan_id=scan_id,
                    detector=detector,
                    profile_name=profile_name,
                    progress_callback=progress_cb,
                    retry_callback=retry_cb,
                )
                
                if image_array is None:
                    error_msg = metadata.get('error', 'Unknown tiled loading error')
                    # Check if it's a "not found" error vs connection error
                    if 'not found' in error_msg.lower():
                        self.error_occurred.emit(
                            tr("image_browser.error.scan_not_found", scan_id=scan_id)
                        )
                    else:
                        self.error_occurred.emit(error_msg)
                    return
                
                self.progress_updated.emit(
                    90, tr("image_browser.progress.processing_image")
                )
                
                # Convert image shape for display compatibility
                image_array = self._convert_image_shape(image_array)
                
                # Create pseudo file path for tracking with metadata
                pseudo_path = self.tiled_manager.create_pseudo_path(scan_id, detector, profile_name)
                
                # Prepare metadata for session tracking
                image_metadata = {
                    'scan_id': scan_id,
                    'detector': detector,
                    'profile': profile_name,
                    'tiled_metadata': metadata
                }
                
                # Emit the loaded image with metadata
                self.image_loaded.emit(image_array, pseudo_path, image_metadata)
                self.progress_updated.emit(
                    100,
                    tr("image_browser.progress.tiled_complete", scan_id=scan_id),
                )
                
            except Exception as e:
                self.error_occurred.emit(
                    tr("image_browser.error.tiled_loading", error=str(e))
                )
                import traceback
                print(f"Detailed tiled error: {traceback.format_exc()}")
    
    def _load_single_file(self):
        """Load a single image file"""
        file_path = self.kwargs['file_path']
        
        try:
            self.progress_updated.emit(
                50,
                tr(
                    "image_browser.progress.loading_file",
                    filename=os.path.basename(file_path),
                ),
            )
            image_data = self._load_image_file(file_path)
            
            if image_data is not None:
                # File loading doesn't have Tiled metadata
                file_metadata = {'source': 'file'}
                self.image_loaded.emit(image_data, file_path, file_metadata)
                self.progress_updated.emit(
                    100, tr("image_browser.progress.file_complete")
                )
            else:
                self.error_occurred.emit(
                    tr("image_browser.error.file_load_failed", path=file_path)
                )
                
        except Exception as e:
            self.error_occurred.emit(
                tr("image_browser.error.loading_file", error=str(e))
            )
    
    def _load_image_file(self, file_path):
        """Load image data from file path with shape conversion"""
        try:
            # Check if SciAnalysis is available for proper loading
            try:
                from SciAnalysis.XSAnalysis.Data import Data2DScattering
                image_data = Data2DScattering(file_path)
                return self._convert_image_shape(image_data.data if hasattr(image_data, 'data') else image_data)
            except ImportError:
                # Fallback to basic image loading
                try:
                    from PIL import Image
                    image_array = np.array(Image.open(file_path))
                    return self._convert_image_shape(image_array)
                except ImportError:
                    # Final fallback using matplotlib
                    import matplotlib.image as mpimg
                    image_array = mpimg.imread(file_path)
                    return self._convert_image_shape(image_array)
        except Exception as e:
            print(f"Error loading image file {file_path}: {e}")
            return None
    
    def _convert_image_shape(self, image_array):
        """
        Convert image array to standard 2D format using shared utility
        
        This method now delegates to the shared ImageShapeConverter utility
        for consistency across all image-loading tabs and applications.
        
        Args:
            image_array: Input image array with arbitrary shape
            
        Returns:
            numpy.ndarray: 2D image array suitable for analysis
        """
        return ImageShapeConverter.convert_to_2d(image_array)


class ImageSessionManager:
    """
    Manages the list of images loaded in the current session.
    
    Combines image metadata tracking with the shared ImageCacheManager
    for deferred data loading and LRU cache eviction.
    
    Features:
    - Lazy loading: images referenced without loading data immediately
    - LRU caching: automatic eviction of least-recently-used images
    - Session tracking: maintains current image index and metadata
    - Callbacks: notifies UI of session changes
    """
    
    def __init__(self, cache_limit: int = 5):
        self.collection = ImageCollection()
        self.callbacks = []  # Callbacks for when image list changes
        self._pinned_data = None
        # The pinned reference, its array and the comparison shown with it, while they are set aside.
        self._suspended_pin = None
        
        # Use shared cache manager for data caching
        self.cache_manager = ImageCacheManager(cache_limit=cache_limit)

    @property
    def images(self):
        """References in collection order."""
        return self.collection.references

    @property
    def current_index(self):
        return self.collection.current_index

    @current_index.setter
    def current_index(self, index):
        self.collection.current_index = index
    
    def add_image(self, image_data, file_path, metadata=None, lazy=False):
        """Add an image to the session with optional deferred data loading.
        
        Args:
            image_data: Image data array. Can be None if lazy=True to defer loading.
            file_path: Path or identifier for the image.
            metadata: Optional metadata dict for image properties.
            lazy: If True, stores only the reference without loading data into memory.
        """
        path = str(file_path)
        reference = ImageReference(
            path=path,
            filename=self._extract_display_filename(path, metadata),
            metadata=metadata or {},
            size=tuple(image_data.shape) if image_data is not None and hasattr(image_data, 'shape') else None,
            source=self._determine_source(path),
            lazy=lazy,
            cache_key=path,
        )
        self.collection.add(reference)
        
        # Add to cache if not lazy
        if not lazy and image_data is not None:
            self.cache_manager.put(path, image_data)
        
        self._notify_callbacks()
    
    def add_image_reference(self, file_path, metadata=None, estimated_size=None):
        """Add an image reference without loading data (deferred loading)."""
        self.add_image(None, file_path, metadata=metadata, lazy=True)
        if estimated_size:
            self.images[-1].size = tuple(estimated_size)
    
    def get_current_image(self, load_data=False, loader_callback=None):
        """Get the currently selected image with optional on-demand loading."""
        reference = self.collection.current_reference
        if reference is not None:
            img = {
                'path': reference.path,
                'filename': reference.filename,
                'timestamp': reference.timestamp,
                'metadata': reference.metadata,
                'size': reference.size,
                'source': reference.source,
                'lazy': reference.lazy,
                'cache_key': reference.cache_key,
            }
            
            # Trigger on-demand loading if data is needed
            if load_data:
                if loader_callback:
                    # Use shared cache manager's get method
                    # The loader_callback will be called if data is not in cache
                    loaded_data = self.cache_manager.get(img['cache_key'],
                                                        loader_callback=lambda k: loader_callback(img['path'], img['metadata']))
                    if loaded_data is not None:
                        if img['size'] is None and hasattr(loaded_data, 'shape'):
                            img['size'] = tuple(loaded_data.shape)
                            reference.size = tuple(loaded_data.shape)
                        img['data'] = loaded_data
                    else:
                        # Loader returned None (loading failed)
                        img['data'] = None
                else:
                    # No loader callback provided, just try to get from cache
                    img['data'] = self.cache_manager.get(img['cache_key'])
            
            return img
        return None
    
    def set_current_index(self, index):
        """Set the current image by index"""
        if self.collection.select(index):
            self._notify_callbacks()
            return True
        return False
    
    def remove_image(self, index):
        """Remove an image from the session"""
        if 0 <= index < len(self.images):
            # Remove from cache
            removed = self.collection.remove(index)
            if removed is not None:
                self.cache_manager.remove(removed.cache_key)
                if self.collection.pinned_path is None:
                    self._pinned_data = None
            self._notify_callbacks()
    
    def clear_session(self):
        """Clear all images from session"""
        self.collection.clear()
        self._pinned_data = None
        self.cache_manager.clear()
        self._notify_callbacks()
    
    def get_cache_info(self):
        """Get cache information from shared cache manager"""
        info = self.cache_manager.get_cache_info()
        info['total_images'] = len(self.images)
        return info
    
    def get_image_list(self):
        """Get list of all images in session"""
        return [reference.filename for reference in self.images]

    def pin_current(self, loader_callback=None):
        """Pin the active image and retain its data independently of LRU eviction."""
        current = self.get_current_image(load_data=True, loader_callback=loader_callback)
        if current is None or current.get('data') is None:
            return None
        if not self.collection.pin_current():
            return None
        self._pinned_data = current['data']
        self._notify_callbacks()
        return self.get_pinned_image()

    def get_pinned_image(self):
        """Return the pinned reference and its retained array, if available."""
        reference = self.collection.pinned_reference
        if reference is None or self._pinned_data is None:
            return None
        return {
            'path': reference.path,
            'filename': reference.filename,
            'metadata': reference.metadata,
            'size': reference.size,
            'source': reference.source,
            'data': self._pinned_data,
        }

    def unpin(self):
        """Clear the pinned image reference."""
        self.collection.unpin()
        self._pinned_data = None
        self._notify_callbacks()

    def suspend_pin(self):
        """Set the pinned reference aside: nothing is pinned until ``resume_pin`` brings it back."""
        if self._suspended_pin is None and self.collection.pinned_path is not None:
            self._suspended_pin = (self.collection.pinned_path, self._pinned_data, self.collection.comparison_mode)
            self.unpin()

    def resume_pin(self):
        """Pin the reference that was set aside again, with the comparison it was shown in."""
        suspended, self._suspended_pin = self._suspended_pin, None
        if suspended is not None and any(image.path == suspended[0] for image in self.images):
            self.collection.pinned_path, self._pinned_data, self.collection.comparison_mode = suspended
            self._notify_callbacks()
    
    def add_callback(self, callback):
        """Add callback for session changes"""
        self.callbacks.append(callback)
    
    def _notify_callbacks(self):
        """Notify all callbacks of session changes"""
        for callback in self.callbacks:
            try:
                callback(self)
            except Exception as e:
                print(f"Callback error: {e}")
    
    def _determine_source(self, file_path):
        """Determine the source type of the image"""
        if file_path.startswith('tiled://'):
            return 'tiled'
        elif os.path.isfile(file_path):
            return 'file'
        else:
            return 'unknown'
    
    def _extract_display_filename(self, file_path, metadata=None):
        """Extract a meaningful display filename from path and metadata.
        
        For Tiled images, extracts scan ID from metadata.
        For file paths, extracts basename.
        """
        if file_path.startswith('tiled://') and metadata:
            # Extract scan_id from metadata for Tiled images
            scan_id = metadata.get('scan_id')
            detector = metadata.get('detector', 'unknown')
            if scan_id is not None:
                return f"Scan {scan_id} ({detector})"
        
        # Default: use filename for regular files
        return os.path.basename(file_path)


class ImageBrowserApp(BaseImageTab):
    """Image Browser application widget with multiple loading options"""

    selection_changed = pyqtSignal()

    def __init__(self, parent_app):
        super().__init__(parent_app)
        
        # Session manager for image tracking
        self.session_manager = ImageSessionManager()
        self.session_manager.add_callback(self._on_session_changed)
        
        self.is_batch_loading = False  # Flag to prevent display updates during batch operations
        
        # Tiled manager is kept only for lazy-loading legacy tiled:// session refs.
        self.tiled_manager = tiled_manager

        self.folder_play_timer = QTimer(self)
        self.folder_play_timer.timeout.connect(self._advance_folder_playback)
        self._hold_shows_selected = False
        self._updating_comparison_display = False
        self._comparison_display_mode: ComparisonMode | None = None
        self._comparison_auto_pending = False
        self._folder_playback_rates = tuple(IMAGE_BROWSER_SETTINGS["playback_rates_fps"])
        self._folder_playback_rate_index = self._folder_playback_rates.index(
            IMAGE_BROWSER_SETTINGS["default_playback_rate_fps"]
        )
        self.folder_refresh_timer = QTimer(self)
        self.folder_refresh_timer.setInterval(2000)
        self.folder_refresh_timer.timeout.connect(self._auto_refresh_folder_browser)
        self._folder_browser_paths = []
        self._folder_listing_key: tuple | None = None
        self._folder_list_image_paths = []
        self._folder_browser_dirs: list[str] = []
        self._added_folder_paths: list[str] = []
        self._last_browsed_folder: str = ""
        self._folder_dir_count: int = 0
        # While a Notebook figure is being given images, rows have a checkbox and the checked images
        # are the selection, in the order ``_in_folder_order`` gives. Rows keep their folder's order;
        # checked images of other folders are rows above them. ``_figure_members`` are the files the
        # figure has, each with its place in the figure; None for a Waterfall not made yet.
        self._keeps_selection = False
        self._figure_members: dict[str, int] | None = None
        self._folder_top_count = 0
        self._folder_rank: dict[str, int] = {}
        # The row a range of checkboxes starts from; the checkbox the pointer is held on, with the state it was given.
        self._check_anchor: str | None = None
        self._check_drag: tuple[str, bool] | None = None
        self._navigating_sequence = False
        self._browser_load_worker: ImageLoadWorker | None = None
        self._pending_browser_path: str | None = None
        self._browser_closing = False
        self._show_selected_frame = False
        self._displayed_frame_path: str | None = None
        QApplication.instance().aboutToQuit.connect(self._shutdown_browser_loading)

        # Build UI
        self._build_ui()
        self._refresh_folder_browser(stop_playback=False, force=True)
        self._update_folder_auto_refresh()
        self.image_viewer.comparison_opacity_adjusted.connect(
            self._adjust_overlay_opacity_from_canvas
        )
        
        # Connect to parent app for synchronization
        self._setup_parent_sync()

    def update_display_settings(self, **kwargs):
        """Route toolbox display edits to the active view.

        Calculated comparison views keep their own display settings so a signed
        difference cannot change shared settings used by other tabs.
        """
        if self._active_comparison_display() is not None:
            self._update_comparison_display(**kwargs)
            return
        self.display_settings.update(kwargs)
        if hasattr(self.parent_app, 'publish_shared_display_settings'):
            self.parent_app.publish_shared_display_settings(kwargs, source_tab=self)
        self._apply_display_settings_to_viewer()

    def get_display_values(self):
        display = self._active_comparison_display()
        if display is None:
            return super().get_display_values()
        vmin, vmax = display.levels if display.levels is not None else (None, None)
        return {
            'vmin': vmin,
            'vmax': vmax,
            'cmap': display.colormap,
            'scale': display.scale,
        }

    def sync_display_controls(self):
        super().sync_display_controls()
        if not hasattr(self, 'vmin_input'):
            return
        mode = self._comparison_display_mode
        self.img_scale_combo.setEnabled(mode != ComparisonMode.DIFFERENCE)
        if mode is None:
            return
        values = self.get_display_values()
        controls = (self.vmin_input, self.vmax_input, self.cmap_selector, self.img_scale_combo)
        blockers = [QSignalBlocker(control) for control in controls]
        for field, value in ((self.vmin_input, values['vmin']), (self.vmax_input, values['vmax'])):
            field.setText("" if value is None else format(value, ".6g"))
        self.cmap_selector.setCurrentText(values['cmap'])
        self.img_scale_combo.setCurrentIndex(self.img_scale_combo.findData(values['scale']))
        del blockers
        self._show_leading_limit_digits()

    def _on_viewer_levels_changed(self, vmin: float, vmax: float) -> None:
        if self._updating_comparison_display:
            return
        if self._active_comparison_display() is None:
            super()._on_viewer_levels_changed(vmin, vmax)
            return
        self._update_comparison_display(vmin=vmin, vmax=vmax)

    def _on_viewer_colormap_changed(self, colormap: str) -> None:
        if self._active_comparison_display() is None:
            super()._on_viewer_colormap_changed(colormap)
            return
        self._update_comparison_display(cmap=colormap)

    def _active_comparison_display(self) -> ComparisonDisplay | None:
        if self._comparison_display_mode is None:
            return None
        return self.session_manager.collection.comparison_displays.get(
            self._comparison_display_mode
        )

    def _update_comparison_display(self, **kwargs) -> None:
        mode = self._comparison_display_mode
        display = self._active_comparison_display()
        levels = display.levels
        if 'vmin' in kwargs or 'vmax' in kwargs:
            if mode == ComparisonMode.DIFFERENCE:
                # Keep signed differences centered on zero, following the edited bound.
                limit = max(abs(float(kwargs.get(bound, 0.0))) for bound in ('vmin', 'vmax'))
                levels = (-limit, limit)
            else:
                previous = levels if levels is not None else (None, None)
                low = kwargs.get('vmin', previous[0])
                high = kwargs.get('vmax', previous[1])
                if low is not None and high is not None:
                    levels = (float(low), float(high))
        try:
            self.session_manager.collection.set_comparison_display(
                mode,
                ComparisonDisplay(
                    colormap=kwargs.get('cmap', display.colormap),
                    scale=kwargs.get('scale', display.scale),
                    levels=levels,
                ),
            )
        except (TypeError, ValueError) as error:
            self.parent_app.show_status(
                tr("image_browser.compare.invalid_display", error=str(error))
            )
        self.sync_display_controls()
        self._apply_display_settings_to_viewer()

    def _active_display_levels(self, mode: ComparisonMode) -> tuple[float, float] | None:
        display = self.session_manager.collection.comparison_displays.get(mode)
        return display.levels if display is not None else None

    def _set_comparison_display_mode(self, mode: ComparisonMode | None) -> None:
        self._comparison_display_mode = mode
        self.image_viewer.set_auto_levels_handler(
            self._request_comparison_auto if mode is not None else None
        )
        self.sync_display_controls()

    def _request_comparison_auto(self) -> None:
        self._comparison_auto_pending = True
        self._update_display()

    def _auto_comparison_display(
        self,
        mode: ComparisonMode,
        values: np.ndarray,
    ) -> None:
        """Choose display settings suited to the data shown by a comparison view."""
        collection = self.session_manager.collection
        display = collection.comparison_displays.get(mode)
        colormap = display.colormap if display is not None else self.display_settings['cmap']
        scale = display.scale if display is not None else self.display_settings['scale']
        if mode == ComparisonMode.DIFFERENCE:
            if colormap not in DIVERGING_IMAGE_COLORMAPS:
                colormap = DIVERGING_IMAGE_COLORMAPS[0]
            scale = 'linear'
            robust = self.image_viewer.auto_levels_for_array(values, scale)
            limit = max(abs(robust[0]), abs(robust[1])) if robust is not None else 0.0
            levels = (-limit, limit) if limit > 0 else (-1.0, 1.0)
        else:
            levels = self.image_viewer.auto_levels_for_array(values, scale)
        collection.set_comparison_display(
            mode,
            ComparisonDisplay(colormap=colormap, scale=scale, levels=levels),
        )

    def _build_ui(self):
        """Build the main user interface"""
        # Main layout with splitter
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        # Main horizontal splitter: visualization | controls
        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        
        # Left panel: Image visualization with navigation
        visualization_panel = self._create_image_browser_panel()
        main_splitter.addWidget(visualization_panel)

        # Right panel: Image loading options
        layout_ratios = AppStyle.get_layout_ratios()
        loading_panel = self._create_loading_panel()
        main_splitter.addWidget(loading_panel)
        # Set main splitter to match other tabs: 3:1 visualization to controls
        setup_splitter_layout(main_splitter, layout_ratios['main_splitter_ratio'])
        
        main_layout.addWidget(main_splitter, 1)

    def _create_loading_panel(self):
        """Create the loading options panel"""
        panel = QWidget()
        layout = QVBoxLayout(panel)

        folder_panel = self._create_folder_loading_tab()
        
        # Connect filter/sort signals for live folder browsing.
        self.folder_path_input.editingFinished.connect(self._refresh_folder_browser)
        self.folder_path_input.editingFinished.connect(self._update_folder_auto_refresh)
        self.pattern_input.textChanged.connect(self._refresh_folder_browser)
        self.folder_sort_combo.currentIndexChanged.connect(self._refresh_folder_browser)
        layout.addWidget(folder_panel)
        
        # Status label
        self.loading_status_label = QLabel(tr("image_browser.status.ready"))
        apply_info_style(self.loading_status_label)

        return panel

    def _create_folder_loading_tab(self):
        """Create folder browsing tab"""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        
        # Folder selection
        folder_layout = QHBoxLayout()
        self.folder_path_combo = QComboBox()
        self.folder_path_combo.setEditable(True)
        self.folder_path_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.folder_path_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.folder_path_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.folder_path_combo.setToolTip(tr("image_browser.folder.path.tooltip"))
        self.folder_path_input = self.folder_path_combo.lineEdit()
        self.folder_path_input.setPlaceholderText(
            tr("image_browser.folder.path.placeholder")
        )
        self.folder_path_combo.textActivated.connect(self._go_to_folder)
        folder_layout.addWidget(self.folder_path_combo, 1)
        
        self.folder_up_button = QPushButton()
        self.folder_up_button.setToolTip(tr("image_browser.folder.parent.tooltip"))
        self.folder_up_button.setAccessibleName(tr("image_browser.folder.parent.tooltip"))
        apply_toolbar_symbol_button_style(self.folder_up_button)
        self._apply_tool_icon(self.folder_up_button, 'tool_folder_up.svg')
        self.folder_up_button.clicked.connect(self._navigate_folder_up)
        self.folder_up_button.setEnabled(False)
        folder_layout.addWidget(self.folder_up_button)

        self.folder_choose_button = QPushButton()
        self.folder_choose_button.setToolTip(tr("image_browser.folder.choose.tooltip"))
        self.folder_choose_button.setAccessibleName(tr("image_browser.folder.choose.tooltip"))
        self.folder_choose_button.clicked.connect(self._browse_folder)
        apply_toolbar_symbol_button_style(self.folder_choose_button)
        self._apply_tool_icon(self.folder_choose_button, 'tool_folder_open.svg')
        folder_layout.addWidget(self.folder_choose_button)
        self._populate_recent_folders()
        layout.addLayout(folder_layout)

        filter_layout = QHBoxLayout()
        filter_layout.addWidget(QLabel(tr("image_browser.folder.filter.label")))
        self.pattern_input = QLineEdit()
        self.pattern_input.setPlaceholderText(
            tr("image_browser.folder.filter.placeholder")
        )
        # While it holds a filter the field has a button that clears it; Escape does the same.
        self.filter_clear_action = QAction(tr("image_browser.folder.filter.clear"), self.pattern_input)
        self.filter_clear_action.setIcon(self._load_browser_icon('tool_close.svg'))
        self.filter_clear_action.triggered.connect(self.pattern_input.clear)
        self.pattern_input.addAction(self.filter_clear_action, QLineEdit.ActionPosition.TrailingPosition)
        self.filter_clear_action.setVisible(False)
        self.pattern_input.textChanged.connect(lambda text: self.filter_clear_action.setVisible(bool(text)))
        self.pattern_input.installEventFilter(self)
        filter_layout.addWidget(self.pattern_input, 1)

        filter_layout.addWidget(QLabel(tr("image_browser.folder.sort.label")))
        self.folder_sort_combo = QComboBox()
        self.folder_sort_combo.addItem(
            tr("image_browser.folder.sort.name_ascending"), "name_asc"
        )
        self.folder_sort_combo.addItem(
            tr("image_browser.folder.sort.name_descending"), "name_desc"
        )
        self.folder_sort_combo.addItem(
            tr("image_browser.folder.sort.newest_first"), "mtime_desc"
        )
        self.folder_sort_combo.addItem(
            tr("image_browser.folder.sort.oldest_first"), "mtime_asc"
        )
        filter_layout.addWidget(self.folder_sort_combo)
        layout.addLayout(filter_layout)

        contents_header = QHBoxLayout()
        contents_header.addWidget(QLabel(tr("image_browser.folder.contents.title")))
        contents_header.addStretch()
        self.folder_contents_count_label = QLabel(
            tr("image_browser.folder.contents.empty")
        )
        apply_info_style(self.folder_contents_count_label)
        contents_header.addWidget(self.folder_contents_count_label)

        self.folder_auto_refresh_button = QCheckBox(
            tr("image_browser.folder.auto_refresh.label")
        )
        self.folder_auto_refresh_button.setToolTip(
            tr("image_browser.folder.auto_refresh.tooltip")
        )
        self.folder_auto_refresh_button.setChecked(True)
        self.folder_auto_refresh_button.toggled.connect(self._update_folder_auto_refresh)
        contents_header.addWidget(self.folder_auto_refresh_button)
        layout.addLayout(contents_header)

        self.folder_files_list = FileList()
        self.folder_files_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.folder_files_list.setItemDelegate(DisplayedImageDelegate(self.folder_files_list))
        self.folder_files_list.setDragEnabled(False)
        self.folder_files_list.itemSelectionChanged.connect(self._on_folder_selection_changed)
        self.folder_files_list.currentItemChanged.connect(self._open_folder_file)
        self.folder_files_list.itemClicked.connect(self._reopen_folder_file)
        self.folder_files_list.itemDoubleClicked.connect(self._handle_folder_list_double_click)
        self.folder_files_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.folder_files_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        # Every row is one line with one icon; uniform sizes avoid measuring
        # each row, which keeps folders with many thousands of files responsive.
        self.folder_files_list.setUniformItemSizes(True)
        self.folder_files_list.setIconSize(AppStyle.corner_button_icon_size())
        self._pin_hover_row = -1
        self._load_row_icons()
        self.folder_files_list.viewport().setMouseTracking(True)
        self.folder_files_list.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.folder_files_list.viewport().installEventFilter(self)
        self.folder_files_list.installEventFilter(self)
        layout.addWidget(self.folder_files_list, 1)

        controls_layout = QHBoxLayout()
        controls_layout.setSpacing(AppStyle.LAYOUT['toolbar_spacing'])
        self.folder_playback_widget = QWidget()
        self.folder_playback_widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        playback_layout = QHBoxLayout(self.folder_playback_widget)
        playback_layout.setContentsMargins(0, 0, 0, 0)
        playback_layout.setSpacing(AppStyle.LAYOUT['toolbar_spacing'])

        self.folder_play_button = QPushButton()
        self.folder_play_button.setToolTip(tr("image_browser.play.tooltip"))
        self.folder_play_button.setAccessibleName(tr("image_browser.play.tooltip"))
        apply_toolbar_symbol_button_style(self.folder_play_button)
        self._apply_tool_icon(self.folder_play_button, 'tool_play.svg')
        self.folder_play_button.setCheckable(True)
        self.folder_play_button.clicked.connect(self._toggle_folder_playback)
        playback_layout.addWidget(self.folder_play_button)

        # A click moves to the next speed; the figure on the button walks, runs or sprints.
        self.folder_playback_speed_button = QPushButton()
        apply_toolbar_symbol_button_style(self.folder_playback_speed_button)
        self._update_folder_playback_speed_button()
        self.folder_playback_speed_button.clicked.connect(self._cycle_folder_playback_speed)
        playback_layout.addWidget(self.folder_playback_speed_button)

        self.folder_loop_button = QPushButton()
        self.folder_loop_button.setAccessibleName(tr("image_browser.play.repeat.tooltip"))
        self.folder_loop_button.setToolTip(tr("image_browser.play.repeat.tooltip"))
        self.folder_loop_button.setCheckable(True)
        apply_toolbar_symbol_button_style(self.folder_loop_button)
        self._apply_tool_icon(self.folder_loop_button, 'tool_infinite.svg')
        playback_layout.addWidget(self.folder_loop_button)
        controls_layout.addWidget(self.folder_playback_widget)

        self.comparison_controls_widget = QWidget()
        comparison_controls_layout = QHBoxLayout(self.comparison_controls_widget)
        comparison_controls_layout.setContentsMargins(0, 0, 0, 0)
        comparison_controls_layout.setSpacing(AppStyle.LAYOUT['toolbar_spacing'])
        self.comparison_buttons = {}
        for mode in (
            ComparisonMode.SPLIT, ComparisonMode.OPACITY,
            ComparisonMode.ADD, ComparisonMode.DIFFERENCE,
        ):
            button = QPushButton()
            button.setCheckable(True)
            button.setAccessibleName(tr(f"image_browser.compare.mode.{mode}"))
            button.setToolTip(tr(f"image_browser.compare.mode.{mode}.tooltip"))
            apply_toolbar_symbol_button_style(button)
            self._apply_tool_icon(button, COMPARISON_ICON_FILES[mode])
            button.clicked.connect(
                lambda _checked, task=mode.value: self._activate_exploration_task(task)
            )
            self.comparison_buttons[mode.value] = button
            comparison_controls_layout.addWidget(button)

        # Where the image on the canvas stands among the files that Play and the arrow keys step through.
        self.folder_frame_label = QLabel()
        apply_info_style(self.folder_frame_label)
        controls_layout.addWidget(self.folder_frame_label)
        controls_layout.addStretch(1)

        # Each mode shows only its own adjustment: a hint for hold-to-show and Split
        # (adjusted on the canvas), a slider running from the reference to the current
        # image for the fade, and a numeric weight on the current image for the calculations.
        self.comparison_hint_label = ElidedLabel()
        apply_info_style(self.comparison_hint_label)
        self.comparison_hint_label.hide()

        self.comparison_parameter_label = QLabel()
        apply_info_style(self.comparison_parameter_label)
        self.comparison_parameter_label.hide()

        self.comparison_parameter_slider = QSlider(Qt.Orientation.Horizontal)
        self.comparison_parameter_slider.setRange(0, 100)
        self.comparison_parameter_slider.setValue(50)
        self.comparison_parameter_slider.setAccessibleName(
            tr("image_browser.compare.parameter")
        )
        self.comparison_parameter_slider.setMinimumWidth(
            AppStyle.compact_input_min_width()
        )
        self.comparison_parameter_slider.valueChanged.connect(
            self._on_comparison_parameter_changed
        )
        self.comparison_parameter_slider.sliderPressed.connect(self._stop_folder_playback)
        self.comparison_parameter_slider.hide()
        self.comparison_fade_end_label = QLabel(tr("image_browser.compare.fade.end"))
        apply_info_style(self.comparison_fade_end_label)
        self.comparison_fade_end_label.hide()

        # Commits on Enter, an arrow step, or a wheel notch: never more often
        # than a slider tick, because each change recomputes the frame.
        # A weight may pass 100%: a background is scaled before it is subtracted.
        self.comparison_weight_spin = WeightSpin()
        self.comparison_weight_spin.setDecimals(2)
        self.comparison_weight_spin.setRange(0, 9999.99)
        self.comparison_weight_spin.setSuffix(tr("image_browser.compare.weight_suffix"))
        self.comparison_weight_spin.setKeyboardTracking(False)
        self.comparison_weight_spin.setAccelerated(True)
        self.comparison_weight_spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.comparison_weight_spin.setToolTip(tr("image_browser.compare.weight.tooltip"))
        apply_input_style(self.comparison_weight_spin)
        self.comparison_weight_spin.setFixedHeight(AppStyle.toolbar_text_button_height())
        self.comparison_weight_spin.valueChanged.connect(self._on_comparison_parameter_changed)
        # Typing pauses playback at once, so a frame change cannot discard the entry.
        self.comparison_weight_spin.lineEdit().textEdited.connect(
            lambda _text: self._stop_folder_playback(refresh_display=False)
        )
        self.comparison_weight_spin.hide()

        self.comparison_settings_widget = QWidget()
        comparison_settings_layout = QHBoxLayout(self.comparison_settings_widget)
        comparison_settings_layout.setContentsMargins(0, 0, 0, 0)
        comparison_settings_layout.setSpacing(AppStyle.LAYOUT["toolbar_spacing"])
        comparison_settings_layout.addWidget(self.comparison_hint_label, 1)
        comparison_settings_layout.addWidget(self.comparison_parameter_label)
        comparison_settings_layout.addWidget(self.comparison_parameter_slider, 1)
        comparison_settings_layout.addWidget(self.comparison_fade_end_label)
        comparison_settings_layout.addWidget(self.comparison_weight_spin)
        comparison_settings_layout.addStretch()
        self.comparison_settings_widget.hide()
        comparison_controls_layout.addWidget(self.comparison_settings_widget, 1)
        comparison_controls_layout.addStretch()

        self.add_all_folder_button = QPushButton()
        self.add_all_folder_button.setAccessibleName(tr("image_browser.batch.add_all.tooltip"))
        self.add_all_folder_button.setToolTip(tr("image_browser.batch.add_all.tooltip"))
        apply_toolbar_symbol_button_style(self.add_all_folder_button)
        self._apply_tool_icon(self.add_all_folder_button, 'tool_add_all.svg')
        self.add_all_folder_button.clicked.connect(self._load_from_folder)
        self.add_all_folder_button.setEnabled(False)
        controls_layout.addWidget(self.add_all_folder_button)
        self.clear_collection_button = QPushButton()
        self.clear_collection_button.setAccessibleName(tr("image_browser.batch.clear.tooltip"))
        self.clear_collection_button.setToolTip(tr("image_browser.batch.clear.tooltip"))
        apply_toolbar_symbol_button_style(self.clear_collection_button)
        self._apply_tool_icon(self.clear_collection_button, 'tool_delete.svg')
        self.clear_collection_button.clicked.connect(self._clear_collected_folders)
        self.clear_collection_button.hide()
        controls_layout.addWidget(self.clear_collection_button)
        layout.addLayout(controls_layout)
        layout.addWidget(self.comparison_controls_widget)
        self._folder_panel = tab
        self._fit_folder_panel()

        return tab

    def _fit_folder_panel(self) -> None:
        """Give the file panel the width its widest row needs at the text size in use.

        Each comparison shows its own controls. The panel is measured with each of them in turn,
        so no label is cut short and the panel keeps its width when the comparison changes;
        hidden controls still collapse afterward.
        """
        layout = self._folder_panel.layout()

        def retain_size(widgets, retained: bool) -> None:
            for widget in widgets:
                policy = widget.sizePolicy()
                policy.setRetainSizeWhenHidden(retained)
                widget.setSizePolicy(policy)

        self.comparison_parameter_slider.setMinimumWidth(AppStyle.compact_input_min_width())
        always_reserved = (
            self.comparison_parameter_label,
            self.comparison_settings_widget,
            self.clear_collection_button,
        )
        retain_size(always_reserved, True)
        minimum_width = 0
        for prefix, adjustment in (
            (
                tr("image_browser.compare.fade.start"),
                (self.comparison_parameter_slider, self.comparison_fade_end_label),
            ),
            (
                tr("image_browser.compare.weight_prefix"),
                (self.comparison_weight_spin,),
            ),
        ):
            self.comparison_parameter_label.setText(prefix)
            retain_size(adjustment, True)
            # Nested rows cache their size; refresh them before measuring.
            self.comparison_settings_widget.updateGeometry()
            self.comparison_controls_widget.updateGeometry()
            layout.invalidate()
            minimum_width = max(minimum_width, layout.minimumSize().width())
            retain_size(adjustment, False)
        self._folder_panel.setMinimumWidth(minimum_width)
        retain_size(always_reserved, False)
        # Measured at full width; the fade slider may then give way.
        self.comparison_parameter_slider.setMinimumWidth(AppStyle.toolbar_text_button_min_width())
        self._update_browser_controls()

    def _create_image_browser_panel(self):
        """Create image browser panel with viewer only — nav controls are in the folder toolbar."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        # Use base image panel without the redundant 'Raw Image' title and filename label.
        base_image_panel = self._create_image_panel(show_header=False)
        self.annotations = ImageAnnotations(self.image_viewer)
        self.post_display_hooks.append(lambda _viewer: self.annotations.refresh_image())
        layout.addWidget(base_image_panel, 1)
        return panel

    def _toggle_selected_pinned_image(self) -> None:
        item = self.folder_files_list.currentItem()
        if item is None or item.data(Qt.ItemDataRole.UserRole + 1) == "dir":
            return
        file_path = item.data(Qt.ItemDataRole.UserRole)
        if not file_path:
            return

        previous_pinned_path = self.session_manager.collection.pinned_path
        if previous_pinned_path == file_path:
            self.session_manager.unpin()
            self._hold_shows_selected = False
        else:
            existing_index = next(
                (index for index, image in enumerate(self.session_manager.images)
                 if image.path == file_path),
                None,
            )
            if existing_index is None:
                self.session_manager.add_image_reference(file_path)
            else:
                self.session_manager.set_current_index(existing_index)
            pinned = self.session_manager.pin_current(self._lazy_load_callback)
            if pinned is None:
                self.parent_app.show_status(
                    tr("image_browser.compare.pin_failed")
                )
                return
        # The pinned row goes to the top of the list, and back to its place when it is let go.
        # The rows in view stay.
        bar = self.folder_files_list.verticalScrollBar()
        position = bar.value()
        self._refresh_folder_browser(stop_playback=False)
        bar.setValue(position)
        self._refresh_file_row_markers((previous_pinned_path, file_path))
        self._update_display()

    def _load_row_icons(self) -> None:
        """Load the themed icons of the list's leading slot.

        A file's icon is quiet. The pinned reference has a filled pin and the displayed image an
        eye: what a row is. Under the pointer the slot shows an outlined pin, or on the reference
        a struck-out one: what a click there does.
        """
        self._folder_icon = self._load_browser_icon('list_folder.svg')
        plain, self._file_icon = self._load_browser_icon('list_file.svg'), QIcon()
        for size in plain.availableSizes():
            self._file_icon.addPixmap(plain.pixmap(size, 1.0, QIcon.Mode.Disabled))
        self._displayed_icon = self._load_browser_icon('status_displayed.svg')
        self._reference_icon = self._load_browser_icon('status_reference.svg')
        self._pin_icon = self._load_browser_icon('tool_pin.svg')
        self._unpin_icon = self._load_browser_icon('tool_unpin.svg')
        self.folder_files_list.itemDelegate().muted = AppStyle.theme_colors()['muted']

    def _checkbox_right(self, item) -> int:
        """Where a row's checkbox ends: a click up to there is on the checkbox, not on the name."""
        rows = self.folder_files_list
        option = QStyleOptionViewItem()
        option.initFrom(rows)
        option.rect = rows.visualItemRect(item)
        option.features |= QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        box = rows.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, rows)
        return box.right() + AppStyle.control_px(4)

    def _pin_target_row(self, pos) -> int:
        """Return the file row whose leading pin slot contains ``pos``, else -1."""
        rows = self.folder_files_list
        item = rows.itemAt(pos)
        # Beside checkboxes rows have no icon and nothing is pinned.
        if item is None or self._keeps_selection or item.data(Qt.ItemDataRole.UserRole + 1) == "dir":
            return -1
        left = rows.visualItemRect(item).left()
        if pos.x() > left + rows.iconSize().width() + AppStyle.control_px(12):
            return -1
        return rows.row(item)

    def _set_pin_hover_row(self, row: int) -> None:
        if row == self._pin_hover_row:
            return
        previous_row = self._pin_hover_row
        self._pin_hover_row = row
        viewport = self.folder_files_list.viewport()
        if row >= 0:
            viewport.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            viewport.unsetCursor()
        pinned_path = self.session_manager.collection.pinned_path
        for changed_row in (previous_row, row):
            if changed_row >= 0:
                self._apply_file_row_marker(changed_row, pinned_path)

    def _set_hold_shows_selected(self, held: bool) -> None:
        """Show the selected file while held; otherwise rest on the pinned image."""
        if held == self._hold_shows_selected:
            return
        if held and self.session_manager.collection.pinned_path is not None:
            self._stop_folder_playback(refresh_display=False)
            if self.session_manager.collection.comparison_mode == ComparisonMode.FLICKER:
                self._show_selected_frame = False
        self._hold_shows_selected = held
        if self.session_manager.collection.pinned_path is not None:
            self._update_display()

    def eventFilter(self, watched, event):
        if watched is self.pattern_input:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and watched.text():
                watched.clear()
                event.accept()
                return True
            return super().eventFilter(watched, event)
        if watched is self.folder_files_list and event.type() in (
            QEvent.Type.KeyPress,
            QEvent.Type.KeyRelease,
        ):
            if (
                event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down)
                and not event.modifiers()
                and not self._keeps_selection
                and len(self.session_manager.collection.selected_paths) > 1
            ):
                paths = self._folder_sequence_paths()
                current = self.session_manager.collection.current_reference
                if current is not None and current.path in paths:
                    step = -1 if event.key() == Qt.Key.Key_Up else 1
                    index = min(max(paths.index(current.path) + step, 0), len(paths) - 1)
                else:
                    index = len(paths) - 1 if event.key() == Qt.Key.Key_Up else 0
                self._seek_folder_sequence(index)
                event.accept()
                return True
            if self._keeps_selection and event.matches(QKeySequence.StandardKey.SelectAll):
                # All of the folder shown, as Ctrl+A selects all of it otherwise; what is checked elsewhere stays.
                if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
                    first = self._folder_top_count + self._folder_dir_count
                    self._check_rows(
                        [self.folder_files_list.item(first + rank) for rank in range(len(self._folder_rank))], True,
                    )
                event.accept()
                return True
            if event.key() == Qt.Key.Key_Space and not event.modifiers():
                if self._keeps_selection:
                    # Space is the checkbox of the row looked at.
                    item = self.folder_files_list.currentItem()
                    if (
                        event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat()
                        and item is not None and item.data(Qt.ItemDataRole.CheckStateRole) is not None
                    ):
                        self._check_anchor = item.data(Qt.ItemDataRole.UserRole)
                        self._check_rows([item], item.checkState() != Qt.CheckState.Checked)
                elif not event.isAutoRepeat():
                    self._set_hold_shows_selected(
                        event.type() == QEvent.Type.KeyPress
                    )
                event.accept()
                return True
        if watched is self.folder_files_list.viewport():
            if self._keeps_selection and self._check_by_mouse(event):
                return True
            if event.type() == QEvent.Type.MouseMove:
                self._set_pin_hover_row(self._pin_target_row(event.position().toPoint()))
            elif event.type() == QEvent.Type.Leave:
                self._set_pin_hover_row(-1)
            elif (
                event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._set_hold_shows_selected(False)
            elif (
                event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
            ):
                item = self.folder_files_list.itemAt(event.position().toPoint())
                if item is not None and item.data(Qt.ItemDataRole.UserRole + 1) != "dir":
                    if not event.modifiers() and self._pin_target_row(event.position().toPoint()) >= 0:
                        self.folder_files_list.setCurrentItem(item, QItemSelectionModel.SelectionFlag.NoUpdate)
                        self._toggle_selected_pinned_image()
                        event.accept()
                        return True
                    # Selecting the row on press renders it; release restores the reference.
                    if not event.modifiers():
                        self._set_hold_shows_selected(True)
                    if item is self.folder_files_list.currentItem():
                        self._update_display()
        return super().eventFilter(watched, event)

    def _update_browser_controls(self) -> None:
        self._update_folder_playback_controls()
        self._update_comparison_controls()

    def _update_comparison_controls(self) -> None:
        self._update_exploration_buttons()
        pinned = self.session_manager.get_pinned_image()
        current = self.session_manager.collection.current_reference
        mode = self.session_manager.collection.comparison_mode
        selected_item = self.folder_files_list.currentItem()
        has_selected_image = (
            selected_item is not None
            and selected_item.data(Qt.ItemDataRole.UserRole + 1) != "dir"
            and bool(selected_item.data(Qt.ItemDataRole.UserRole))
        )
        comparison_available = (
            pinned is not None
            and current is not None
            and self.session_manager.cache_manager.get(current.cache_key) is not None
            and (current.path != pinned["path"] or mode != ComparisonMode.FLICKER)
            and has_selected_image
            and selected_item.data(Qt.ItemDataRole.UserRole) == current.path
        )
        self._offer_calculated_save(comparison_available and mode in COLOR_MANAGED_COMPARISON_MODES)
        # With no operation the canvas rests on the reference, so say how to see the current
        # image; Split is adjusted on the canvas, so point there instead of offering a control.
        hint_ids = None
        if pinned is not None and mode == ComparisonMode.FLICKER:
            hint_ids = ("image_browser.compare.hold.hint", "image_browser.compare.hold.tooltip")
        elif comparison_available and mode == ComparisonMode.SPLIT:
            hint_ids = ("image_browser.compare.split.hint", "image_browser.compare.mode.split.tooltip")
        fades = comparison_available and mode == ComparisonMode.OPACITY
        weighs = comparison_available and mode in (ComparisonMode.ADD, ComparisonMode.DIFFERENCE)
        self.comparison_hint_label.setVisible(hint_ids is not None)
        self.comparison_parameter_label.setVisible(fades or weighs)
        self.comparison_parameter_slider.setVisible(fades)
        self.comparison_fade_end_label.setVisible(fades)
        self.comparison_weight_spin.setVisible(weighs)
        self.comparison_settings_widget.setVisible(hint_ids is not None or fades or weighs)
        if hint_ids is not None:
            self.comparison_hint_label.setText(tr(hint_ids[0]))
            self.comparison_hint_label.setToolTip(tr(hint_ids[1]))
        if not (fades or weighs):
            return
        percent = self._comparison_b_percentage(mode)
        self.comparison_parameter_label.setToolTip(self._comparison_parameter_text(mode, percent))
        if fades:
            self.comparison_parameter_label.setText(tr("image_browser.compare.fade.start"))
            self.comparison_fade_end_label.setToolTip(self._comparison_parameter_text(mode, percent))
            self.comparison_parameter_slider.setToolTip(self._comparison_parameter_text(mode, percent))
            with QSignalBlocker(self.comparison_parameter_slider):
                self.comparison_parameter_slider.setValue(round(percent))
        else:
            self.comparison_parameter_label.setText(tr("image_browser.compare.weight_prefix"))
            # Rewriting an unchanged value would discard text being typed.
            if self.comparison_weight_spin.value() != percent:
                with QSignalBlocker(self.comparison_weight_spin):
                    self.comparison_weight_spin.setValue(percent)
            self.comparison_weight_spin.setAccessibleName(
                tr(
                    "image_browser.compare.add.parameter"
                    if mode == ComparisonMode.ADD
                    else "image_browser.compare.difference.parameter"
                )
            )

    def _offer_calculated_save(self, offered: bool) -> None:
        """Save data stands beside the image while it shows a calculated one."""
        self.image_viewer.offer_data_save(self._save_calculated_image if offered else None)

    def _save_calculated_image(self) -> None:
        """Save the calculated comparison as a float TIFF in the browsed folder."""
        # Commit a weight still being typed, so the file matches the field.
        self.comparison_weight_spin.interpretText()
        collection = self.session_manager.collection
        pinned = self.session_manager.get_pinned_image()
        current = self.session_manager.get_current_image(
            load_data=True,
            loader_callback=self._lazy_load_callback,
        )
        if pinned is None or current is None or current["data"] is None:
            return
        try:
            data = collection.calculate_comparison(pinned["data"], current["data"])
        except ValueError as error:
            QMessageBox.warning(
                self,
                tr("image_browser.compare.save.title"),
                tr("image_browser.compare.save.failed", error=str(error)),
            )
            return

        folder = self.folder_path_input.text().strip()
        if not Path(folder).is_dir():
            folder = str(Path(current["path"]).parent)
        file_path, _ = choose_path(
            self,
            tr("image_browser.compare.save.title"),
            mode="save",
            default_name=collection.suggest_comparison_filename(
                pinned["filename"], current["filename"]
            ),
            file_filter=tr("image_browser.compare.save.filter"),
            key="calculated_image",
            start_dir=folder,
        )
        if not file_path:
            return
        target = Path(file_path)
        if not target.suffix:
            target = target.with_suffix(".tiff")
        description = (
            f"SciView calculated image: {collection.comparison_formula()}; "
            f"A={pinned['path']}; B={current['path']}"
        )
        try:
            saved = ImageService().save_array(target, data, description=description)
        except (OSError, ValueError) as error:
            QMessageBox.warning(
                self,
                tr("image_browser.compare.save.title"),
                tr("image_browser.compare.save.failed", error=str(error)),
            )
            return
        self.parent_app.show_status(
            tr("image_browser.compare.save.complete", path=str(saved))
        )
        self._refresh_folder_browser(stop_playback=False, force=True)

    def _comparison_b_percentage(self, mode: ComparisonMode) -> float:
        """Return the current image's percentage contribution for ``mode``."""
        collection = self.session_manager.collection
        if mode == ComparisonMode.OPACITY:
            return round(collection.opacity * 100)
        if mode == ComparisonMode.ADD:
            return collection.add_b_percentage
        return collection.subtract_b_percentage

    def _percent_text(self, percent: float) -> str:
        """A percentage as the weight field writes it, so a title and the field agree: 100, 87.5."""
        return self.comparison_weight_spin.textFromValue(percent)

    def _comparison_parameter_text(self, mode: ComparisonMode, percent: float) -> str:
        if mode == ComparisonMode.OPACITY:
            return tr(
                "image_browser.compare.opacity",
                reference_percent=self._percent_text(100 - percent),
                percent=self._percent_text(percent),
            )
        if mode == ComparisonMode.ADD:
            return tr("image_browser.compare.add.label", percent=self._percent_text(percent))
        return tr("image_browser.compare.difference.label", percent=self._percent_text(percent))

    def _folder_row_for_path(self, path: str | None) -> int:
        if path is None:
            return -1
        try:
            index = self._folder_list_image_paths.index(path)
        except ValueError:
            return -1
        return self._folder_row_at(index)

    def _folder_row_at(self, index: int) -> int:
        """The list row of the image at ``index``: checked images of other folders, then subfolders, then the folder's."""
        return index if index < self._folder_top_count else index + self._folder_dir_count

    def _refresh_file_row_markers(self, paths) -> None:
        """Update only the rows for ``paths`` (e.g. the old and new pinned file)."""
        pinned_path = self.session_manager.collection.pinned_path
        for path in paths:
            row = self._folder_row_for_path(path)
            if row >= 0:
                self._apply_file_row_marker(row, pinned_path)

    def _apply_file_row_marker(self, row: int, pinned_path: str | None) -> None:
        """Give a file's row its icon and tooltip: what the row is, or under the pointer what a click does."""
        item = self.folder_files_list.item(row)
        if item is None or item.data(Qt.ItemDataRole.UserRole + 1) == "dir":
            return
        if item.data(Qt.ItemDataRole.CheckStateRole) is not None:
            self._plain_file_row(item)
            return
        reference = item.data(Qt.ItemDataRole.UserRole) == pinned_path
        displayed = bool(item.data(Qt.ItemDataRole.UserRole + 2))
        if row == self._pin_hover_row:
            item.setIcon(self._unpin_icon if reference else self._pin_icon)
            item.setToolTip(tr(
                "image_browser.compare.unpin_slot.tooltip" if reference
                else "image_browser.compare.pin_slot.tooltip"
            ))
            return
        item.setIcon(
            self._reference_icon if reference else self._displayed_icon if displayed else self._file_icon
        )
        roles = [
            tr(text_id) for text_id, held in (
                ("image_browser.compare.reference_row.tooltip", reference),
                ("image_browser.task.displayed_row.tooltip", displayed),
            ) if held
        ]
        item.setToolTip(item.text() + ("\n" + " · ".join(roles) if roles else ""))

    def _plain_file_row(self, item) -> None:
        """A row as it is made: the file's icon and its name in full, or beside a checkbox the name alone."""
        if item.data(Qt.ItemDataRole.CheckStateRole) is None:
            item.setIcon(self._file_icon)
            item.setToolTip(item.text())
            return
        item.setIcon(QIcon())
        path = item.data(Qt.ItemDataRole.UserRole)
        # The name in full; for an image of another folder, where it is.
        tip = item.text() if path in self._folder_rank else path
        if item.data(MEMBER_ROLE):
            tip += "\n" + tr("image_browser.member_row.tooltip")
        item.setToolTip(tip)

    def _file_row(self, path: str, name: str, checked: bool = False) -> QListWidgetItem:
        """The row of one image; with a checkbox while a figure is being given images."""
        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, path)
        if self._keeps_selection:
            item.setData(MEMBER_ROLE, self._is_member(path))
            # The box is checked by the Browser's own reading of the mouse and the keyboard.
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self._plain_file_row(item)
        return item

    def _activate_exploration_task(self, task: str) -> None:
        self._stop_folder_playback()
        if task == self.session_manager.collection.comparison_mode.value:
            self.session_manager.collection.comparison_mode = ComparisonMode.FLICKER
        else:
            mode = ComparisonMode(task)
            self.session_manager.collection.comparison_mode = mode
            self._comparison_auto_pending = mode in COLOR_MANAGED_COMPARISON_MODES
        self._show_selected_frame = False
        self._update_display()

    def _update_exploration_buttons(self) -> None:
        pinned = self.session_manager.collection.pinned_path is not None
        mode = self.session_manager.collection.comparison_mode
        self.comparison_controls_widget.setVisible(pinned)
        for task, button in self.comparison_buttons.items():
            button.setVisible(pinned)
            button.setChecked(pinned and task == mode.value)

    def _adjust_overlay_opacity_from_canvas(self, wheel_delta: int) -> None:
        if self.session_manager.collection.comparison_mode != ComparisonMode.OPACITY:
            return
        step = 5 if wheel_delta > 0 else -5
        self.comparison_parameter_slider.setValue(
            self.comparison_parameter_slider.value() + step
        )

    def _on_comparison_parameter_changed(self, value: float) -> None:
        collection = self.session_manager.collection
        mode = collection.comparison_mode
        if mode == ComparisonMode.OPACITY:
            collection.set_opacity(value / 100.0)
            current = collection.current_reference
            if (
                self._comparison_display_mode == ComparisonMode.OPACITY
                and self.image_viewer.isEnabled()
                and current is not None
                and current.path == self._displayed_frame_path
            ):
                # The two images are drawn already, one over the other: only the fade between them changes.
                # An image that playback stopped on and could not compare is not drawn, and is shown first.
                self._stop_folder_playback(refresh_display=False)
                self._show_fade()
                return
        elif mode == ComparisonMode.ADD:
            collection.set_add_b_percentage(value)
        elif mode == ComparisonMode.DIFFERENCE:
            collection.set_subtract_b_percentage(value)
        else:
            return
        self._stop_folder_playback(refresh_display=False)
        self._show_selected_frame = False
        self._update_display()

    def _fade_title(self, reference_name: str, current_name: str) -> str:
        percent = self._comparison_b_percentage(ComparisonMode.OPACITY)
        return tr(
            "image_browser.compare.overlay_title",
            reference=reference_name,
            current=current_name,
            reference_percent=self._percent_text(100 - percent),
            percent=self._percent_text(percent),
        )

    def _show_fade(self) -> None:
        """Show the fade now set between the two images the viewer has drawn."""
        pinned = self.session_manager.get_pinned_image()
        current = self.session_manager.get_current_image(load_data=False)
        self.image_viewer.set_comparison_reference_opacity(1.0 - self.session_manager.collection.opacity)
        title = self._fade_title(pinned["filename"], current["filename"])
        self.image_viewer.set_title(title)
        self.filename_label.setText(
            tr("image_browser.image.filename_source", filename=title, source=current["source"])
        )
        self._update_comparison_controls()

    def _on_viewer_cursor_moved(self, x, y, value):
        """Say what the pixel under the pointer holds in the view as it is drawn.

        A split and a fade draw two images, and no one raw value is the color of a fade: the status
        gives the raw value of each image on view at the pixel, by its role. A sum or a difference
        is calculated, and is written as its calculation rather than as a raw pixel.
        """
        if value is None:
            return
        where = {"x": int(x), "y": int(y)}
        samples = self.image_viewer.get_comparison_values_at(x, y)
        mode = self._comparison_display_mode
        if samples is not None:
            reference, current = (
                None if sample is None else self._pixel_value_text(sample) for sample in samples
            )
            if current is None:
                message = tr("image_browser.status.pixel.reference", reference=reference, **where)
            elif reference is None:
                message = tr("image_browser.status.pixel.current", current=current, **where)
            else:
                message = tr("image_browser.status.pixel.fade", reference=reference, current=current, **where)
        elif mode in (ComparisonMode.ADD, ComparisonMode.DIFFERENCE):
            message = tr(
                f"image_browser.status.pixel.{mode}",
                percent=self._percent_text(self._comparison_b_percentage(mode)),
                value=self._pixel_value_text(value),
                **where,
            )
        else:
            super()._on_viewer_cursor_moved(x, y, value)
            return
        self.parent_app.show_status(message)

    def _on_split_divider_changed(self, x: float) -> None:
        reference = self.session_manager.get_pinned_image()
        if reference is None or reference["data"].shape[1] == 0:
            return
        width = reference["data"].shape[1]
        collection = self.session_manager.collection
        collection.set_split_fraction(min(max(x / width, 0.0), 1.0))
        current = collection.current_reference
        if (
            self.image_viewer.split_columns is not None
            and self.image_viewer.isEnabled()
            and current is not None
            and current.path == self._displayed_frame_path
        ):
            # The two images are drawn already, side by side: only the cut between them moves.
            # An image that playback stopped on and could not compare is not drawn, and is shown first.
            self.image_viewer.set_split_columns(split_column(width, collection.split_fraction))
            self._place_split_divider(width)
            return
        self._update_display()

    def _place_split_divider(self, width: int) -> None:
        """Place the divider of a split of images ``width`` wide, with the file list's pin and eye.

        The divider item is kept alive so an active mouse drag continues. The pin and the eye flank
        it, each on its image's side and no larger than in the list; the title names the files.
        """
        divider_x = width * self.session_manager.collection.split_fraction
        self.image_viewer.set_vertical_divider(
            "comparison-divider",
            divider_x,
            self._on_split_divider_changed,
            group="image-comparison",
        )
        for overlay_id, icon, marker_id, anchor in (
            ("comparison-reference", self._reference_icon, "image_browser.compare.reference_marker", (1.0, 0.0)),
            ("comparison-current", self._displayed_icon, "image_browser.compare.current_marker", (0.0, 0.0)),
        ):
            self.image_viewer.set_icon_overlay(
                overlay_id,
                divider_x,
                0.0,
                icon,
                self.folder_files_list.iconSize(),
                tr(marker_id),
                group="image-comparison",
                anchor=anchor,
            )

    # Loading Methods
    def _load_from_folder(self):
        """Keep the current folder's visible images in the shared Batch list."""
        self._stop_folder_playback()
        file_paths = self._get_folder_image_paths()

        already_added = set(self._added_folder_paths)
        for file_path in file_paths:
            path_str = str(file_path)
            if path_str not in already_added:
                already_added.add(path_str)
                self._added_folder_paths.append(path_str)

        self._update_collection_status()
        self._publish_shared_file_list()
        message = tr(
            "image_browser.batch.kept_images",
            count=len(file_paths),
        )
        self.loading_status_label.setText(message)
        self.parent_app.show_status(message)

    def _clear_collected_folders(self) -> None:
        """Clear images kept from previously browsed folders."""
        self._added_folder_paths.clear()
        self._update_collection_status()
        self._publish_shared_file_list()
        self.loading_status_label.setText(
            tr("image_browser.batch.cleared_folders")
        )

    def _update_collection_status(self) -> None:
        count = len(self._added_folder_paths)
        self.clear_collection_button.setVisible(count > 0)
        self.add_all_folder_button.setToolTip(
            tr("image_browser.batch.add_all.tooltip")
            + ("\n" + tr("image_browser.batch.count", count=count) if count else "")
        )

    def _on_session_changed(self, session_manager):
        """Handle session changes"""
        if session_manager.collection.pinned_path is None:
            session_manager.collection.comparison_mode = ComparisonMode.FLICKER
        # Only update display if we're not in the middle of batch loading
        # This prevents triggering data loads for every reference added
        if not self.is_batch_loading:
            self._update_display()

    def _publish_shared_file_list(self) -> None:
        """Publish the current file-backed image list into app shared state."""
        if not hasattr(self.parent_app, "publish_shared_file_list"):
            return
        self.parent_app.publish_shared_file_list(
            self.get_current_file_list(),
            folder=self.folder_path_input.text().strip() if hasattr(self, "folder_path_input") else "",
            pattern=self.pattern_input.text().strip() if hasattr(self, "pattern_input") else "*",
            source="image_browser",
            source_tab=self,
        )

    def _update_display(self):
        """Render a cached frame, requesting uncached local data in the background."""
        self._update_browser_controls()
        # Keep the previous view while an uncached local frame loads.
        current_image = self.session_manager.get_current_image(load_data=True)
        if current_image is not None and current_image['data'] is None:
            if not current_image['path'].startswith('tiled://'):
                self._request_browser_image(current_image['path'])
                loading_message = tr(
                    "image_browser.image.loading", filename=current_image['filename']
                )
                self.loading_status_label.setText(loading_message)
                self.filename_label.setText(loading_message)
                self.image_viewer.set_title(loading_message)
                self.image_viewer.setEnabled(False)
                self._offer_calculated_save(False)
                return
            current_image = self.session_manager.get_current_image(
                load_data=True, loader_callback=self._lazy_load_callback
            )
        self.image_viewer.setEnabled(True)
        
        if current_image is None:
            self._mark_displayed_frame(None)
            self._set_comparison_display_mode(None)
            self.image_viewer.clear_overlays(group="image-comparison")
            self.image_viewer.clear_image(tr("image_browser.image.empty.viewer"))
            self.annotations.refresh_image()
            self.filename_label.setText(tr("image_browser.image.empty"))
            return
        
        # Check if data is available (might still be None if loading failed)
        if current_image['data'] is None:
            loading_message = tr(
                "image_browser.image.loading",
                filename=current_image["filename"],
            )
            self._set_comparison_display_mode(None)
            self.image_viewer.clear_overlays(group="image-comparison")
            self.image_viewer.clear_image(loading_message)
            self.annotations.refresh_image()
            self.filename_label.setText(loading_message)
            return
        
        # Extract data and other info from current_image dict
        # Do this before calling update_plot to minimize local references
        image_data = current_image['data']
        filename = current_image['filename']
        source = current_image['source']
        displayed_data = image_data
        pinned_image = self.session_manager.get_pinned_image()
        # Without a reference the title is just the file.
        if pinned_image is None:
            current_title = filename
        elif pinned_image["path"] == current_image["path"]:
            current_title = tr("image_browser.compare.reference_label", filename=filename)
        else:
            current_title = tr("image_browser.compare.current_label", filename=filename)
        title = current_title
        mode = self.session_manager.collection.comparison_mode
        comparison_available = (
            pinned_image is not None
            and (pinned_image["path"] != current_image["path"] or mode != ComparisonMode.FLICKER)
        )
        # False once the status bar says why these two images are not compared.
        compared = True
        if comparison_available:
            try:
                if mode != ComparisonMode.FLICKER:
                    self._validate_comparison_metadata(pinned_image, current_image)
            except ValueError as error:
                # The reference drawn over the last image goes, and with it the divider of a split.
                self.image_viewer.clear_comparison_overlay()
                self.image_viewer.clear_overlays(group="image-comparison")
                self.parent_app.show_status(
                    tr("image_browser.compare.incompatible", error=str(error))
                )
                if self.folder_play_timer.isActive():
                    self._stop_folder_playback(refresh_display=False)
                    self._offer_calculated_save(False)
                    return
                comparison_available = False
                compared = False

        if not comparison_available:
            self._offer_calculated_save(False)
            self.image_viewer.remove_overlay("comparison-divider")
            self.image_viewer.clear_comparison_overlay()
            self.image_viewer.clear_overlays(group="image-comparison")
            title = current_title
        else:
            try:
                if mode == ComparisonMode.FLICKER:
                    # Rest on the pinned image; holding a file or playback shows it.
                    if not (
                        self._hold_shows_selected
                        or self._show_selected_frame
                    ):
                        displayed_data = pinned_image["data"]
                        title = tr(
                            "image_browser.compare.reference_label",
                            filename=pinned_image["filename"],
                        )
                    else:
                        title = current_title
                elif mode == ComparisonMode.SPLIT:
                    # The viewer draws the two images side by side, the reference over this one
                    # left of the divider. They are checked as images are before they are joined.
                    comparable_image_arrays(pinned_image["data"], image_data)
                    title = tr(
                        "image_browser.compare.split_title",
                        reference=pinned_image["filename"],
                        current=filename,
                    )
                elif mode == ComparisonMode.OPACITY:
                    if (
                        np.asarray(pinned_image["data"]).ndim != 2
                        or np.asarray(image_data).ndim != 2
                        or pinned_image["data"].shape != image_data.shape
                    ):
                        raise ValueError(
                            "Overlay images must have matching two-dimensional shapes."
                        )
                    displayed_data = image_data
                    title = self._fade_title(pinned_image["filename"], filename)
                elif mode == ComparisonMode.ADD:
                    displayed_data = compare_image_arrays(
                        pinned_image["data"],
                        image_data,
                        mode,
                        current_weight=(
                            self.session_manager.collection.add_b_percentage / 100.0
                        ),
                    )
                    title = tr(
                        "image_browser.compare.add_title",
                        reference=pinned_image["filename"],
                        current=filename,
                        percent=self._percent_text(self.session_manager.collection.add_b_percentage),
                    )
                else:
                    weight = self.session_manager.collection.subtract_b_percentage / 100.0
                    displayed_data = compare_image_arrays(
                        pinned_image["data"],
                        image_data,
                        mode,
                        current_weight=weight,
                    )
                    title = tr(
                        "image_browser.compare.difference_title",
                        reference=pinned_image["filename"],
                        current=filename,
                        percent=self._percent_text(self.session_manager.collection.subtract_b_percentage),
                    )
            except ValueError as error:
                self.image_viewer.remove_overlay("comparison-divider")
                self.image_viewer.clear_comparison_overlay()
                self.image_viewer.clear_overlays(group="image-comparison")
                self._offer_calculated_save(False)
                self.parent_app.show_status(
                    tr("image_browser.compare.incompatible", error=str(error))
                )
                if self.folder_play_timer.isActive():
                    self._stop_folder_playback(refresh_display=False)
                    return
                title = current_title
                comparison_available = False
                compared = False

        display_mode = (
            mode
            if comparison_available and mode in COLOR_MANAGED_COMPARISON_MODES
            else None
        )
        if display_mode is not None and (
            self._comparison_auto_pending
            or self._active_display_levels(display_mode) is None
        ):
            auto_values = (
                np.concatenate(
                    (np.ravel(pinned_image["data"]), np.ravel(image_data))
                )
                if display_mode == ComparisonMode.OPACITY
                else displayed_data
            )
            self._auto_comparison_display(display_mode, auto_values)
        self._comparison_auto_pending = False
        self._set_comparison_display_mode(display_mode)

        split = comparison_available and mode == ComparisonMode.SPLIT
        if not (split or display_mode == ComparisonMode.OPACITY):
            # No reference is drawn over this view: the viewer lets go of the one it drew.
            self.image_viewer.clear_comparison_overlay()
        self._updating_comparison_display = display_mode is not None
        try:
            self.update_plot(displayed_data)
            if display_mode == ComparisonMode.OPACITY:
                self.image_viewer.set_comparison_overlay(
                    pinned_image["data"],
                    1.0 - self.session_manager.collection.opacity,
                )
            elif split:
                self.image_viewer.set_comparison_overlay(
                    pinned_image["data"],
                    columns=split_column(image_data.shape[1], self.session_manager.collection.split_fraction),
                )
        finally:
            self._updating_comparison_display = False

        if split:
            self._place_split_divider(image_data.shape[1])
        else:
            self.image_viewer.clear_overlays(group="image-comparison")

        self.image_viewer.set_title(title)
        displayed_path = (
            pinned_image["path"]
            if comparison_available and mode == ComparisonMode.FLICKER
            and not self._hold_shows_selected and not self._show_selected_frame
            else current_image["path"]
        )
        self._mark_displayed_frame(displayed_path)
        self.filename_label.setText(
            tr(
                "image_browser.image.filename_source",
                filename=title,
                source=source,
            )
        )
        if compared:
            # A pointer resting on the image is over other values now.
            self.image_viewer.report_cursor()

    def _mark_displayed_frame(self, path: str | None) -> None:
        previous_path = self._displayed_frame_path
        self._displayed_frame_path = path
        for changed_path in dict.fromkeys((previous_path, path)):
            row = self._folder_row_for_path(changed_path)
            if row >= 0:
                item = self.folder_files_list.item(row)
                item.setData(Qt.ItemDataRole.UserRole + 2, changed_path == path)
                self._apply_file_row_marker(row, self.session_manager.collection.pinned_path)

    @staticmethod
    def _validate_comparison_metadata(reference: dict, current: dict) -> None:
        """Reject known detector or coordinate-frame mismatches without resampling."""
        reference_metadata = reference.get("metadata", {})
        current_metadata = current.get("metadata", {})
        for key in ("detector", "profile", "coordinate_frame", "pixel_size_um"):
            reference_value = reference_metadata.get(key)
            current_value = current_metadata.get(key)
            if reference_value is not None or current_value is not None:
                if reference_value != current_value:
                    raise ValueError(
                        "Images have different or incomplete pixel-coordinate metadata."
                    )
    
    def _request_browser_image(self, path: str) -> None:
        """Coalesce uncached browser requests; only one disk read runs at a time."""
        if self._browser_closing:
            return
        if self._browser_load_worker is not None:
            self._pending_browser_path = (
                path if path != self._browser_load_worker.kwargs['file_path'] else None
            )
            return
        self._pending_browser_path = None
        worker = ImageLoadWorker('file', file_path=path)
        worker.setParent(QApplication.instance())
        worker.setObjectName("image-browser-load")
        worker.finished.connect(worker.deleteLater)
        self._browser_load_worker = worker
        worker.image_loaded.connect(self._browser_image_loaded)
        worker.error_occurred.connect(self._browser_image_failed)
        worker.finished.connect(self._finish_browser_image_load)
        worker.start()

    def _browser_image_loaded(self, data, path: str, _metadata: dict) -> None:
        if self._browser_closing:
            return
        self.session_manager.cache_manager.put(path, data)
        for reference in self.session_manager.images:
            if reference.path == path:
                reference.size = tuple(data.shape)
        current = self.session_manager.collection.current_reference
        if current is not None and current.path == path:
            self._update_display()
            self.loading_status_label.setText(
                tr("image_browser.folder.status.selected_file", filename=current.filename)
            )

    def _browser_image_failed(self, message: str) -> None:
        if self._browser_closing:
            return
        worker = self._browser_load_worker
        current = self.session_manager.collection.current_reference
        if worker is not None and current is not None and current.path == worker.kwargs['file_path']:
            self._stop_folder_playback()
            self.loading_status_label.setText(message)
            self.parent_app.show_status(message)
            self.image_viewer.setEnabled(True)
            self.image_viewer.clear_image(message)
            self._mark_displayed_frame(None)

    def _finish_browser_image_load(self) -> None:
        self._browser_load_worker = None
        path = self._pending_browser_path
        self._pending_browser_path = None
        current = self.session_manager.collection.current_reference
        if (
            not self._browser_closing
            and path is not None
            and current is not None
            and current.path == path
            and self.session_manager.cache_manager.get(path) is None
        ):
            self._request_browser_image(path)

    def _shutdown_browser_loading(self) -> None:
        self._browser_closing = True
        self.folder_play_timer.stop()
        self.folder_refresh_timer.stop()
        self._pending_browser_path = None
        if self._browser_load_worker is not None:
            self._browser_load_worker.cancel()

    def closeEvent(self, event) -> None:
        self._shutdown_browser_loading()
        super().closeEvent(event)

    def _lazy_load_callback(self, path, metadata):
        """Load image data on-demand when accessed.
        
        Called by the session manager when an image with deferred loading is accessed
        for the first time, or when a cached image has been evicted.
        Handles loading from both file paths and Tiled data sources.
        Result is automatically cached by the session manager.
        
        Args:
            path: File path or Tiled pseudo-path identifier.
            metadata: Metadata dict containing Tiled connection details if applicable.
            
        Returns:
            Loaded image data array (2D), or None if loading fails.
        """
        try:
            if path.startswith('tiled://'):
                # Load from tiled using metadata
                scan_id = metadata.get('scan_id')
                detector = metadata.get('detector')
                profile = metadata.get('profile')
                
                if scan_id is not None:
                    image_array, load_metadata = self.tiled_manager.load_image_data(
                        scan_id=scan_id,
                        detector=detector,
                        profile_name=profile
                    )
                    
                    if image_array is not None:
                        # Use the existing worker's conversion method
                        worker = ImageLoadWorker('file', file_path='')
                        return worker._convert_image_shape(image_array)
                    else:
                        error_msg = load_metadata.get('error', 'Unknown error')
                        print(f"Failed to load tiled scan {scan_id}: {error_msg}")
                        return None
            else:
                # Load from file
                worker = ImageLoadWorker('file', file_path='')
                return worker._load_image_file(path)
                
        except Exception as e:
            print(f"Error in lazy load callback: {e}")
            return None

    def _sync_to_parent(self, show_status: bool = True) -> bool:
        """Sync current image to parent application and other tabs
        
        IMPORTANT: For compatibility with tabs that expect SciAnalysis objects,
        this method loads the image data into memory (not deferred). The returned
        image from session_manager is a copy, so we must load_data=True to get
        the actual array content.
        """
        # MUST load_data=True to actually get the image data (not just the reference)
        current_image = self.session_manager.get_current_image(
            load_data=True,
            loader_callback=self._lazy_load_callback
        )
        if current_image is None or current_image['data'] is None:
            return False
        
        # Convert numpy array to SciAnalysis Data2DScattering object if needed
        try:
            image_data_obj = self._convert_to_scianalysis_format(current_image['data'], current_image['path'])
            
            print(f"DEBUG: Converted image data type: {type(image_data_obj)}")
            if hasattr(image_data_obj, 'circular_average_q_bin'):
                print("DEBUG: Object has SciAnalysis methods")
            else:
                print("DEBUG: Object is numpy array (SciAnalysis not available)")
                
        except Exception as e:
            print(f"DEBUG: Error in SciAnalysis conversion: {e}")
            # Fall back to raw numpy array
            image_data_obj = current_image['data']
        
        # Publish via centralized shared-state API.
        if hasattr(self.parent_app, 'publish_shared_image'):
            self.parent_app.publish_shared_image(
                image_data_obj,
                image_path=current_image['path'],
                source_tab=self,
            )
        else:
            # Legacy fallback path.
            self.parent_app.image_data = image_data_obj
            self.parent_app.image_path = current_image['path']

        if show_status:
            self.parent_app.show_status(
                tr(
                    "image_browser.status.synced_image",
                    filename=current_image["filename"],
                )
            )
        return True

    def auto_publish_current_image(self) -> bool:
        """Publish the current browser image when the user leaves the browser tab."""
        current_image = self.session_manager.get_current_image(load_data=False)
        if current_image is None:
            return False
        if getattr(self.parent_app, 'image_path', None) == current_image.get('path'):
            return False
        return self._sync_to_parent(show_status=False)

    def auto_publish_current_file_list(self) -> None:
        """Publish the current browser file-backed list when leaving the tab."""
        self._publish_shared_file_list()

    def get_session_state(self) -> dict:
        """Serialize last-browsed folder + selected file for restart restore."""
        folder = self.folder_path_input.text().strip() if hasattr(self, "folder_path_input") else ""
        current_image = self.session_manager.get_current_image(load_data=False)
        if not folder and current_image is None:
            return {}
        return {
            "folder": folder,
            "last_image_path": current_image.get("path") if current_image else None,
        }

    def restore_session_state(self, state: dict) -> None:
        """Re-open the last-browsed folder/file and re-sync it to other tabs."""
        folder = state.get("folder")
        last_path = state.get("last_image_path")

        if folder:
            self.folder_path_input.setText(folder)
            self._refresh_folder_browser(force=True)

        if not last_path:
            return

        for row in range(self.folder_files_list.count()):
            item = self.folder_files_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == last_path:
                self._select_folder_browser_row(row)
                break
        else:
            self.session_manager.add_image_reference(last_path)

        if self._sync_to_parent(show_status=False):
            self.parent_app.show_status(
                tr(
                    "image_browser.status.restored_image",
                    filename=os.path.basename(last_path),
                )
            )


    def get_current_file_list(self) -> list[str]:
        """Return the current folder's files plus files explicitly kept in Batch."""
        seen: set[str] = set()
        result: list[str] = []

        # The folder browser list was just read from disk, so its files exist.
        for p in self._folder_browser_paths:
            if p not in seen:
                seen.add(p)
                result.append(p)

        # Files explicitly added via "+ Add All", possibly from other folders.
        for p in self._added_folder_paths:
            if p not in seen and os.path.isfile(p):
                seen.add(p)
                result.append(p)

        return result
    
    def _convert_to_scianalysis_format(self, image_array, image_path):
        """Convert numpy array to SciAnalysis Data2DScattering object using beamline configuration"""
        # First check if SciAnalysis is available
        if not hasattr(self, 'scianalysis_available') or not self.scianalysis_available:
            print("DEBUG: SciAnalysis not available, returning raw numpy array")
            return image_array
        
        # Use the shared method from base class that properly handles measurement type detection
        # and applies the correct beamline configuration (SAXS/WAXS/MAXS)
        try:
            result = self.create_data2d_object(image_array, image_path)
            # print(f"DEBUG: create_data2d_object returned: {type(result)}")
            return result
        except Exception as e:
            print(f"DEBUG: Error in create_data2d_object: {e}")
            return image_array

    # Utility methods
    def _browse_folder(self):
        """Browse for folder"""
        folder, _ = choose_path(
            self,
            tr("image_browser.dialog.select_folder.title"),
            mode="directory",
            key="folder_select",
        )
        if folder:
            self._go_to_folder(folder)

    def _preview_folder_files(self):
        """Compatibility wrapper for older callers."""
        self._refresh_folder_browser()

    def _go_to_folder(self, folder_path: str) -> None:
        """Navigate the folder browser to folder_path (button, recent-list, or drill-down)."""
        self.folder_path_input.setText(folder_path)
        self._refresh_folder_browser(force=True)
        self._update_folder_auto_refresh()

    def _navigate_folder_up(self) -> None:
        """Go to the parent of the currently browsed folder."""
        current = self.folder_path_input.text().strip()
        if not current:
            return
        parent = Path(current).parent
        if str(parent) != current:
            self._go_to_folder(str(parent))

    def _handle_folder_list_double_click(self, item) -> None:
        """Descend into a subfolder row."""
        if item is None or item.data(Qt.ItemDataRole.UserRole + 1) != "dir":
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            self._go_to_folder(path)

    def _add_recent_folder(self, folder_path: str) -> None:
        """Persist folder_path at the front of the recent-folders list."""
        state = load_dialog_state()
        recents = state.get("recent_folders")
        recents = [p for p in recents if isinstance(p, str)] if isinstance(recents, list) else []
        recents = [p for p in recents if p != folder_path]
        recents.insert(0, folder_path)
        max_recent = IMAGE_BROWSER_SETTINGS.get("max_recent_files", 10)
        state["recent_folders"] = recents[:max_recent]
        save_dialog_state(state)
        self._populate_recent_folders()

    def _populate_recent_folders(self) -> None:
        """Populate the editable path control with existing recent folders."""
        state = load_dialog_state()
        recents = state.get("recent_folders")
        recents = [p for p in recents if isinstance(p, str)] if isinstance(recents, list) else []
        recents = [p for p in recents if Path(p).is_dir()]
        current = self.folder_path_input.text() if hasattr(self, "folder_path_input") else ""
        if not current:
            current = recents[0] if recents else str(Path.home())
        with QSignalBlocker(self.folder_path_combo):
            self.folder_path_combo.clear()
            self.folder_path_combo.addItems(recents)
            self.folder_path_combo.setEditText(current)

    def _list_current_folder(self) -> FolderListing:
        """Read the selected folder once, applying the filter and sort controls."""
        folder_path = self.folder_path_input.text().strip()
        empty = FolderListing(directory=Path(folder_path), file_names=(), subfolder_names=())
        if not folder_path or not Path(folder_path).is_dir():
            return empty
        sort_mode = (
            self.folder_sort_combo.currentData()
            if hasattr(self, 'folder_sort_combo')
            else "name_asc"
        ) or "name_asc"
        try:
            return list_folder(
                folder_path,
                patterns=SUPPORTED_FORMATS['image_files'].split(),
                name_filter=self.pattern_input.text(),
                sort_by="mtime" if sort_mode.startswith("mtime") else "name",
                descending=sort_mode.endswith("_desc"),
            )
        except OSError:
            return empty

    def _get_folder_image_paths(self):
        """Return supported image paths from the selected folder after filter and sort."""
        return list(self._list_current_folder().files)

    def _refresh_folder_browser(self, *_args, stop_playback=True, force=False, selected=None):
        """Refresh the folder image list without loading image data.

        ``selected`` are the paths to select instead of the rows that are selected now.
        """
        if stop_playback:
            self._stop_folder_playback()

        folder_path = self.folder_path_input.text().strip() if hasattr(self, "folder_path_input") else ""
        if folder_path != self._last_browsed_folder:
            self._last_browsed_folder = folder_path
            if folder_path and Path(folder_path).is_dir():
                self._add_recent_folder(folder_path)

        if hasattr(self, "folder_up_button"):
            parent = Path(folder_path).parent if folder_path else None
            can_go_up = bool(folder_path) and parent is not None and str(parent) != folder_path
            self.folder_up_button.setEnabled(can_go_up)

        listing = self._list_current_folder()
        # The pinned reference is the first row, whatever folder it is of and whatever is looked at.
        pinned_reference = self.session_manager.collection.pinned_reference
        pinned_path = pinned_reference.path if pinned_reference is not None else None
        # Polling compares plain names first; building 10,000+ paths for an
        # unchanged folder would otherwise dominate each auto-refresh.
        listing_key = (
            str(listing.directory),
            listing.file_names,
            listing.subfolder_names,
            listing.filtered_out,
            pinned_path,
        )
        if not force and listing_key == self._folder_listing_key:
            if self.folder_path_input.text() and hasattr(self, 'loading_status_label'):
                self.loading_status_label.setText(
                    tr(
                        "image_browser.folder.status.found_images",
                        count=len(listing.file_names),
                    )
                )
            # Nothing changed, so other tabs already hold this list.
            return
        self._folder_listing_key = listing_key

        directory_text = str(listing.directory)
        path_strings = [
            os.path.join(directory_text, name) for name in listing.file_names
        ]
        subfolder_strings = [
            os.path.join(directory_text, name) for name in listing.subfolder_names
        ]

        keeps = self._keeps_selection
        collection = self.session_manager.collection
        if keeps:
            # Beside checkboxes the selected row is the image that is looked at; a row where only
            # the keyboard stands is not.
            current_path = collection.current_reference.path if collection.current_reference is not None else None
        else:
            current_item = self.folder_files_list.currentItem()
            current_path = current_item.data(Qt.ItemDataRole.UserRole) if current_item is not None else None
        selected_paths = set(selected) if selected is not None else {
            item.data(Qt.ItemDataRole.UserRole) for item in self.folder_files_list.selectedItems()
            if item.data(Qt.ItemDataRole.UserRole + 1) != "dir"
        }
        # The folder's rows keep their places. Above them stand the pinned reference, or while a
        # figure is being given images its checked images of other folders, in the order they are added.
        self._folder_rank = {path: rank for rank, path in enumerate(path_strings)} if keeps else {}
        if keeps:
            collection.set_selection(self._in_folder_order(collection.selected_paths))
        checked = {file_key(path) for path in collection.selected_paths} if keeps else set()
        here = {file_key(path) for path in path_strings} if checked else set()
        if keeps:
            retained = [path for path in collection.selected_paths if file_key(path) not in here]
        else:
            retained = [pinned_path] if pinned_path is not None else []
        names = dict(zip(path_strings, listing.file_names))
        display_image_paths = [*retained, *(path for path in path_strings if path != pinned_path)]

        self._folder_dir_count = len(subfolder_strings)
        self._folder_top_count = len(retained)
        self._check_drag = None
        with QSignalBlocker(self.folder_files_list):
            self.folder_files_list.clear()
            self._pin_hover_row = -1

            def add(file_path):
                item = self._file_row(
                    file_path, names.get(file_path) or os.path.basename(file_path),
                    checked=file_key(file_path) in checked,
                )
                self.folder_files_list.addItem(item)
                if not keeps and file_path in selected_paths:
                    item.setSelected(True)

            for file_path in retained:
                add(file_path)
            if retained:
                self.folder_files_list.item(len(retained) - 1).setData(LAST_RETAINED_ROLE, True)
            for name, subfolder_path in zip(listing.subfolder_names, subfolder_strings):
                item = QListWidgetItem(self._folder_icon, name)
                item.setData(Qt.ItemDataRole.UserRole, subfolder_path)
                item.setData(Qt.ItemDataRole.UserRole + 1, "dir")
                self.folder_files_list.addItem(item)
            for file_path in display_image_paths[len(retained):]:
                add(file_path)
            if current_path in display_image_paths:
                self.folder_files_list.setCurrentRow(
                    self._folder_row_at(display_image_paths.index(current_path)),
                    QItemSelectionModel.SelectionFlag.ClearAndSelect if keeps
                    else QItemSelectionModel.SelectionFlag.NoUpdate,
                )

        self._folder_browser_dirs = subfolder_strings
        self._folder_browser_paths = path_strings
        self._folder_list_image_paths = display_image_paths
        self._mark_displayed_frame(self._displayed_frame_path)
        previous_selection = self.session_manager.collection.selected_paths
        self._sync_folder_selection()
        if previous_selection != self.session_manager.collection.selected_paths:
            self._stop_folder_playback()
        if len(self._folder_sequence_paths()) < 2:
            self._stop_folder_playback()
        # New rows already show the plain file icon; only the reference's row differs.
        if pinned_reference is not None:
            self._refresh_file_row_markers((pinned_reference.path,))
        self._update_browser_controls()
        self.add_all_folder_button.setEnabled(bool(path_strings))
        file_count = len(path_strings)
        folder_count = len(subfolder_strings)
        image_count_id = (
            "image_browser.folder.count.one_image"
            if file_count == 1
            else "image_browser.folder.count.images"
        )
        folder_count_id = (
            "image_browser.folder.count.one_folder"
            if folder_count == 1
            else "image_browser.folder.count.folders"
        )
        # A filter that leaves images out is marked at its field, and the count says of how many.
        filtered = listing.filtered_out > 0
        count_parts = [
            tr("image_browser.folder.count.filtered", shown=file_count, total=file_count + listing.filtered_out)
            if filtered else tr(image_count_id, count=file_count)
        ]
        if bool(self.pattern_input.property("sciview_filtering")) != filtered:
            self.pattern_input.setProperty("sciview_filtering", filtered)
            self.pattern_input.style().unpolish(self.pattern_input)
            self.pattern_input.style().polish(self.pattern_input)
        if folder_count:
            count_parts.append(tr(folder_count_id, count=folder_count))
        self.folder_contents_count_label.setText(" · ".join(count_parts))

        if self.folder_path_input.text() and hasattr(self, 'loading_status_label'):
            self.loading_status_label.setText(
                tr("image_browser.folder.status.found_images", count=file_count)
            )

        self._publish_shared_file_list()

    def _auto_refresh_folder_browser(self):
        """Poll the selected folder so newly created images appear in the list."""
        if not self.folder_path_input.text():
            self.folder_refresh_timer.stop()
            return

        self._refresh_folder_browser(stop_playback=False)

    def _update_folder_auto_refresh(self):
        """Start or stop folder polling based on the selected folder and checkbox."""
        if (
            hasattr(self, 'folder_auto_refresh_button')
            and self.folder_auto_refresh_button.isChecked()
            and self.folder_path_input.text()
        ):
            self.folder_refresh_timer.start()
        else:
            self.folder_refresh_timer.stop()

    def _open_folder_file(self, item):
        """Show the selected folder image using deferred loading."""
        if item is None or item.data(Qt.ItemDataRole.UserRole + 1) == "dir":
            return
        file_path = item.data(Qt.ItemDataRole.UserRole)
        if not file_path:
            return
        if self._keeps_selection and not item.isSelected():
            # Beside checkboxes the row that is looked at is the selected one, however it became current.
            item.setSelected(True)

        existing_index = next(
            (
                index for index, image in enumerate(self.session_manager.images)
                if image.path == file_path
            ),
            None,
        )

        if existing_index is None:
            self.session_manager.add_image_reference(file_path)
        else:
            self.session_manager.set_current_index(existing_index)

        if self.session_manager.cache_manager.get(file_path) is not None:
            self.loading_status_label.setText(
                tr(
                    "image_browser.folder.status.selected_file",
                    filename=os.path.basename(file_path),
                )
            )
    def _reopen_folder_file(self, item) -> None:
        """Reopen a selected folder row after session navigation."""
        if item is None or item.data(Qt.ItemDataRole.UserRole + 1) == "dir":
            return
        current_image = self.session_manager.get_current_image()
        file_path = item.data(Qt.ItemDataRole.UserRole)
        if (
            current_image is None
            or current_image['path'] != file_path
            or self.session_manager.cache_manager.get(file_path) is None
        ):
            self._open_folder_file(item)

    def _toggle_folder_playback(self):
        """Play the multi-selection, or the folder when a single file is selected."""
        paths = self._folder_sequence_paths()
        # A click has already changed the button's checked state, so playback itself decides.
        if self.folder_play_timer.isActive() or len(paths) < 2:
            self._stop_folder_playback()
            return
        self._show_selected_frame = True
        current = self.session_manager.collection.current_reference
        if current is None or current.path not in paths:
            self._seek_folder_sequence(0, pause=False)
        self.folder_play_timer.start(self._folder_playback_interval_ms())
        self._show_playback_state()
        self._update_display()

    def _show_playback_state(self) -> None:
        """Make the Play button say what playback does now: Pause while it runs, Play otherwise."""
        playing = self.folder_play_timer.isActive()
        action = tr("image_browser.play.pause.tooltip" if playing else "image_browser.play.tooltip")
        self.folder_play_button.setChecked(playing)
        self.folder_play_button.setToolTip(action)
        self.folder_play_button.setAccessibleName(action)
        self._apply_tool_icon(self.folder_play_button, 'tool_pause.svg' if playing else 'tool_play.svg')

    def _sync_folder_selection(self) -> None:
        # Beside checkboxes the checked images are the selection, and the selected row is only looked at.
        if not self._keeps_selection:
            items = sorted(
                self.folder_files_list.selectedItems(), key=self.folder_files_list.row
            )
            self.session_manager.collection.set_selection(
                item.data(Qt.ItemDataRole.UserRole) for item in items
                if item.data(Qt.ItemDataRole.UserRole + 1) != "dir" and item.data(Qt.ItemDataRole.UserRole)
            )
        if len(self._folder_sequence_paths()) < 2:
            self._show_selected_frame = False
        self.selection_changed.emit()

    # -- images selected for a Notebook figure ---------------------------------------------------

    def keep_selection(self, keep: bool, members=None) -> None:
        """Serve a figure that is being given images.

        While ``keep`` is set each image row has a checkbox, and the checked images are the
        selection, in the order ``_in_folder_order`` gives. Rows keep their folder's order; checked
        images of other folders are rows above them. The row that is selected is the image looked at,
        checked or not. ``members`` are the files a figure has: they start checked, and one that
        is unchecked is to be taken out of it. Nothing is pinned meanwhile: the reference is set
        aside and comes back afterwards. Without ``keep`` the selection is the selected rows of
        the folder shown, as it always was.
        """
        keys = None if members is None else {file_key(path): place for place, path in enumerate(members)}
        if keep == self._keeps_selection and keys == self._figure_members:
            return
        collection, selected = self.session_manager.collection, None
        if keep and keys is not None:
            # The figure's files, then what was checked to be added to it before its files changed.
            before = self._figure_members if self._keeps_selection else None
            collection.set_selection([*members, *(
                path for path in collection.selected_paths
                if before is not None and file_key(path) not in before and file_key(path) not in keys
            )])
        elif not keep:
            # The images checked for a new Waterfall are the selection of the folder shown again.
            # After a figure's, and with none checked there, that is the row looked at.
            selected = [] if self._figure_members is not None else [
                path for path in collection.selected_paths if path in self._folder_rank
            ]
            if not selected and collection.current_reference is not None:
                selected = [collection.current_reference.path]
        self._keeps_selection, self._figure_members = keep, keys
        if keep:
            self.session_manager.suspend_pin()
        else:
            self.session_manager.resume_pin()
        self.folder_files_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection if keep
            else QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self._refresh_folder_browser(force=True, stop_playback=False, selected=selected)

    def _check_by_mouse(self, event) -> bool:
        """Take the mouse input that is about checkboxes; True when ``event`` was.

        A click on a checkbox, or with Ctrl on a name, checks or unchecks that row. With Shift the
        folder's rows from the one checked last, else the one looked at, to the clicked one go
        with it. Moving on with the button held gives the folder's rows that are passed the same
        state. None of this changes the image looked at, and neither does moving on with a name held.
        """
        rows, kind = self.folder_files_list, event.type()
        if kind == QEvent.Type.MouseMove:
            if self._check_drag is None:
                # A name that is held shows its row and no other: the rows the pointer passes are not opened.
                return bool(event.buttons() & Qt.MouseButton.LeftButton)
            item = rows.itemAt(event.position().toPoint())
            if item is not None:
                path, checked = self._check_drag
                self._check_rows(self._folder_rows_between(path, item), checked)
            return True
        if kind not in (
            QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseButtonRelease,
        ) or event.button() != Qt.MouseButton.LeftButton:
            return False
        if kind == QEvent.Type.MouseButtonRelease:
            taken, self._check_drag = self._check_drag is not None, None
            return taken
        position = event.position().toPoint()
        item = rows.itemAt(position)
        if item is None or item.data(Qt.ItemDataRole.CheckStateRole) is None:
            return False
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if not (
            shift or event.modifiers() & Qt.KeyboardModifier.ControlModifier
            or position.x() <= self._checkbox_right(item)
        ):
            return False
        path, checked = item.data(Qt.ItemDataRole.UserRole), item.checkState() != Qt.CheckState.Checked
        ranged = []
        if shift:
            anchor = self._check_anchor
            if anchor not in self._folder_rank and rows.currentItem() is not None:
                anchor = rows.currentItem().data(Qt.ItemDataRole.UserRole)
            ranged = self._folder_rows_between(anchor, item)
        self._check_rows(ranged or [item], checked)
        self._check_anchor, self._check_drag = path, (path, checked)
        return True

    def _folder_rows_between(self, path, item) -> list:
        """The image rows of the folder shown from the row of ``path`` to ``item``; none unless both are among them."""
        start, end = self._folder_rank.get(path), self._folder_rank.get(item.data(Qt.ItemDataRole.UserRole))
        if start is None or end is None:
            return []
        first = self._folder_top_count + self._folder_dir_count
        return [self.folder_files_list.item(first + rank) for rank in range(min(start, end), max(start, end) + 1)]

    def _check_rows(self, items, checked: bool) -> None:
        """Check or uncheck image rows for the figure; the rows stay where they are.

        A file of another folder has a row only while it is checked.
        """
        rows, collection = self.folder_files_list, self.session_manager.collection
        # A newly checked one is last for now; ``_in_folder_order`` puts it where it belongs.
        selection = {file_key(path): path for path in collection.selected_paths}
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        changed = False
        with QSignalBlocker(rows):
            for item in items:
                if item.checkState() == state:
                    continue
                changed = True
                path = item.data(Qt.ItemDataRole.UserRole)
                if checked:
                    selection[file_key(path)] = path
                else:
                    selection.pop(file_key(path), None)
                if checked or path in self._folder_rank:
                    item.setCheckState(state)
                    continue
                if item is rows.currentItem():
                    rows.setCurrentRow(-1, QItemSelectionModel.SelectionFlag.Clear)
                rows.takeItem(rows.row(item))
                self._folder_list_image_paths.remove(path)
                self._folder_top_count -= 1
                if self._folder_top_count:
                    rows.item(self._folder_top_count - 1).setData(LAST_RETAINED_ROLE, True)
        if changed:
            collection.set_selection(self._in_folder_order(selection.values()))
            self._on_folder_selection_changed()

    def _is_member(self, path: str) -> bool:
        """Whether the figure that is being given images has this file."""
        return bool(self._figure_members) and file_key(path) in self._figure_members

    def _in_folder_order(self, paths) -> list[str]:
        """The checked images in the order a figure has them once they are added.

        A figure's own files come first, in the figure's order. The new images of one folder stand
        together, in the folder's order as it is listed, where the first of them was checked: folder
        after folder as they were gone through. This is done for the folder shown; the others were,
        when they were shown.
        """
        paths = list(paths)
        ordered = sorted(filter(self._is_member, paths), key=lambda path: self._figure_members[file_key(path)])
        here = sorted(
            (path for path in paths if path in self._folder_rank and not self._is_member(path)),
            key=self._folder_rank.get,
        )
        for path in paths:
            if self._is_member(path):
                continue
            if path not in self._folder_rank:
                ordered.append(path)
            elif here:
                ordered.extend(here)
                here = []
        return ordered

    def show_source_path(self, path: str):
        """Reveal a result's raw source without changing collection membership."""
        self._stop_folder_playback()
        self.session_manager.collection.comparison_mode = ComparisonMode.FLICKER
        self._show_selected_frame = True
        row = self._folder_row_for_path(path)
        if row >= 0:
            self._select_folder_browser_row(row, preserve_selection=True)
        else:
            index = next(
                (index for index, image in enumerate(self.session_manager.images) if image.path == path),
                None,
            )
            if index is None:
                self.session_manager.add_image_reference(path)
            else:
                self.session_manager.set_current_index(index)
        self._show_selected_frame = True
        self._update_display()

    def _on_folder_selection_changed(self) -> None:
        self._sync_folder_selection()
        if not self._navigating_sequence:
            self._stop_folder_playback()
        self._update_browser_controls()

    def _folder_sequence_paths(self) -> tuple[str, ...]:
        if self._keeps_selection:
            # The images the list has, from the top: a checkbox does not decide what is looked at.
            return tuple(self._folder_list_image_paths)
        selected = self.session_manager.collection.selected_paths
        return selected if len(selected) > 1 else tuple(self._folder_browser_paths)

    def _update_folder_playback_controls(self) -> None:
        if not hasattr(self, 'folder_frame_label'):
            return
        paths = self._folder_sequence_paths()
        current = self.session_manager.collection.current_reference
        index = paths.index(current.path) if current is not None and current.path in paths else -1
        self.folder_playback_widget.show()
        self.folder_play_button.setEnabled(len(paths) > 1)
        self.folder_playback_speed_button.setEnabled(len(paths) > 1)
        self.folder_loop_button.setEnabled(len(paths) > 1)
        self.folder_frame_label.setVisible(len(paths) > 1)
        self.folder_frame_label.setText(
            tr("image_browser.playback.position", current=index + 1, total=len(paths))
        )

    def _seek_folder_sequence(self, index: int, *, pause: bool = True) -> None:
        paths = self._folder_sequence_paths()
        if not 0 <= index < len(paths):
            return
        if pause:
            self._stop_folder_playback()
        self._show_selected_frame = True
        current = self.session_manager.collection.current_reference
        same_frame = current is not None and current.path == paths[index]
        row = self._folder_row_for_path(paths[index])
        if row >= 0:
            self._select_folder_browser_row(row)
        if same_frame:
            self._update_display()

    def _folder_playback_interval_ms(self) -> int:
        rate = self._folder_playback_rates[self._folder_playback_rate_index]
        return round(1000 / rate)

    def _folder_playback_delay_ms(self, frame_elapsed_ms: float) -> int:
        return max(1, round(self._folder_playback_interval_ms() - frame_elapsed_ms))

    def _cycle_folder_playback_speed(self) -> None:
        """Move to the next playback speed, and from the fastest back to the slowest."""
        self._folder_playback_rate_index = (
            self._folder_playback_rate_index + 1
        ) % len(self._folder_playback_rates)
        self._update_folder_playback_speed_button()
        if self.folder_play_timer.isActive():
            self.folder_play_timer.setInterval(self._folder_playback_interval_ms())

    def _update_folder_playback_speed_button(self) -> None:
        """Show the speed in use as the button's figure, and name it."""
        last = len(self._folder_playback_rates) - 1
        level = round(self._folder_playback_rate_index * (len(PLAYBACK_SPEEDS) - 1) / last) if last else 1
        name, filename = PLAYBACK_SPEEDS[level]
        button = self.folder_playback_speed_button
        self._apply_tool_icon(button, filename)
        speed = tr(f"image_browser.playback.speed.{name}")
        button.setToolTip(tr("image_browser.playback.speed.tooltip", speed=speed))
        button.setAccessibleName(speed)

    def _stop_folder_playback(self, *, refresh_display: bool = True):
        """Stop folder-list playback and return the Play button to Play."""
        was_playing = False
        if hasattr(self, 'folder_play_timer'):
            was_playing = self.folder_play_timer.isActive()
            self.folder_play_timer.stop()
        # A click that pauses has unchecked the button already, so what was playing decides too.
        if hasattr(self, 'folder_play_button') and (was_playing or self.folder_play_button.isChecked()):
            self._show_playback_state()
        if refresh_display and was_playing and self.session_manager.collection.pinned_path is not None:
            self._update_display()

    def hideEvent(self, event) -> None:
        self._stop_folder_playback()
        self._hold_shows_selected = False
        # The other tabs work on the image that is looked at; back here that image is the one shown,
        # with a reference pinned too.
        self._show_selected_frame = True
        super().hideEvent(event)

    def update_plot(self, image_data=None, *, display_name=None):
        """Draw ``image_data``; asked for the shared image, as when the tab comes back on screen,
        draw what the Browser's own list says is shown."""
        if image_data is None and self.session_manager.get_current_image(load_data=False) is not None:
            self._update_display()
        else:
            super().update_plot(image_data, display_name=display_name)

    def _load_browser_icon(self, filename: str):
        workspace_root = getattr(self.parent_app, '_workspace_root', Path(__file__).resolve().parents[1])
        return AppStyle.load_icon(workspace_root, filename)

    def _apply_tool_icon(self, button, filename: str) -> None:
        icon = self._load_browser_icon(filename)
        if not icon.isNull():
            size = AppStyle.toolbar_symbol_button_size()
            icon_px = max(16, min(size.width() - 8, size.height() - 8))
            button.setIcon(icon)
            button.setIconSize(QSize(icon_px, icon_px))
            button.setText("")

    def refresh_theme(self) -> None:
        """Re-tint toolbar icons for the active dark/light theme."""
        pairs = [
            (
                getattr(self, 'folder_play_button', None),
                'tool_pause.svg' if getattr(self, 'folder_play_button', None) is not None
                and self.folder_play_timer.isActive() else 'tool_play.svg',
            ),
            (getattr(self, 'folder_loop_button', None), 'tool_infinite.svg'),
            (getattr(self, 'folder_up_button', None), 'tool_folder_up.svg'),
            (getattr(self, 'folder_choose_button', None), 'tool_folder_open.svg'),
            (getattr(self, 'add_all_folder_button', None), 'tool_add_all.svg'),
            (getattr(self, 'clear_collection_button', None), 'tool_delete.svg'),
            *(
                (button, COMPARISON_ICON_FILES[ComparisonMode(task)])
                for task, button in getattr(self, 'comparison_buttons', {}).items()
            ),
        ]
        for button, filename in pairs:
            if button is not None:
                self._apply_tool_icon(button, filename)
        if getattr(self, 'folder_playback_speed_button', None) is not None:
            # After the global style pass, which resets the buttons' widths and fonts.
            QTimer.singleShot(0, self._update_folder_playback_speed_button)
            QTimer.singleShot(0, self._fit_folder_panel)
        if getattr(self, 'folder_files_list', None) is not None:
            self.filter_clear_action.setIcon(self._load_browser_icon('tool_close.svg'))
            self._load_row_icons()
            pinned_path = self.session_manager.collection.pinned_path
            for row in range(self.folder_files_list.count()):
                item = self.folder_files_list.item(row)
                if item.data(Qt.ItemDataRole.UserRole + 1) == "dir":
                    item.setIcon(self._folder_icon)
                else:
                    self._apply_file_row_marker(row, pinned_path)

    def _advance_folder_playback(self):
        """Advance only after the current lazy frame is ready."""
        started_at = time.perf_counter()
        paths = self._folder_sequence_paths()
        if len(paths) < 2:
            self._stop_folder_playback()
            return

        current = self.session_manager.get_current_image(load_data=True)
        if current is not None and current['data'] is None:
            return
        index = paths.index(current['path']) if current is not None and current['path'] in paths else -1
        next_index = index + 1
        if next_index >= len(paths):
            if not self.folder_loop_button.isChecked():
                self._stop_folder_playback()
                return
            next_index = 0

        self._seek_folder_sequence(next_index, pause=False)
        frame_elapsed_ms = (time.perf_counter() - started_at) * 1000
        self.folder_play_timer.setInterval(
            self._folder_playback_delay_ms(frame_elapsed_ms)
        )

    def _select_folder_browser_row(self, row, *, preserve_selection=False):
        """Select and display a row from the visible folder browser list."""
        if self.folder_files_list.item(row) is None:
            return

        self._navigating_sequence = True
        try:
            # Beside checkboxes the selected row is the image looked at, and always goes along.
            command = (
                QItemSelectionModel.SelectionFlag.NoUpdate
                if not self._keeps_selection
                and (preserve_selection or len(self.session_manager.collection.selected_paths) > 1)
                else QItemSelectionModel.SelectionFlag.ClearAndSelect
            )
            self.folder_files_list.setCurrentRow(row, command)
            item = self.folder_files_list.item(row)
            self.folder_files_list.scrollToItem(item)
            self._reopen_folder_file(item)
        finally:
            self._navigating_sequence = False

    def _export_session_list(self):
        """Export session file list"""
        if not self.session_manager.images:
            QMessageBox.information(
                self,
                tr("image_browser.export.empty.title"),
                tr("image_browser.export.empty.body"),
            )
            return
        
        file_path, _ = choose_path(
            self,
            tr("image_browser.export.session_list.title"),
            mode="save", default_name="session_list.txt",
            file_filter=tr("image_browser.export.session_list.filter"),
            key="session_export",
        )
        if file_path:
            with open(file_path, 'w') as f:
                for img in self.session_manager.images:
                    f.write(f"{img.path}\n")
            self.parent_app.show_status(
                tr("image_browser.export.session_list.complete", path=file_path)
            )

    def _export_session_data(self):
        """Export session data as HDF5 or similar"""
        # Placeholder for data export functionality
        QMessageBox.information(
            self,
            tr("image_browser.export.data.title"),
            tr("image_browser.export.data.unavailable"),
        )

    def _setup_parent_sync(self):
        """Setup synchronization with parent application"""
        # This could include callbacks or signals to keep tabs in sync
        pass

    def _add_tab_specific_status(self, info_lines):
        """Add image browser specific status information"""
        info_lines.append("")
        info_lines.append(tr("image_browser.debug.section_title"))
        info_lines.append(
            tr(
                "image_browser.debug.session_images",
                count=len(self.session_manager.images),
            )
        )
        
        # Cache information
        cache_info = self.session_manager.get_cache_info()
        info_lines.append(
            tr(
                "image_browser.debug.cache_summary",
                cached=cache_info["cached_images"],
                total=cache_info["total_images"],
                limit=cache_info["cache_limit"],
            )
        )
        
        current_image = self.session_manager.get_current_image(load_data=False)
        if current_image:
            info_lines.append(
                tr("image_browser.debug.current_image", filename=current_image["filename"])
            )
            info_lines.append(
                tr("image_browser.debug.source", source=current_image["source"])
            )
            # Show loading mode for developer context
            loading_mode = tr(
                "image_browser.debug.loading_mode.deferred"
                if current_image.get("lazy", False)
                else "image_browser.debug.loading_mode.immediate"
            )
            info_lines.append(
                tr("image_browser.debug.loading_mode.label", mode=loading_mode)
            )
            if current_image['size']:
                info_lines.append(
                    tr(
                        "image_browser.debug.dimensions",
                        width=current_image["size"][0],
                        height=current_image["size"][1],
                    )
                )
        
