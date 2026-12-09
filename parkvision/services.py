"""The upload -> validate -> detect -> record pipeline, shared by the web UI and the camera API."""
import logging
import time
import uuid
from pathlib import Path

from .detector import InvalidImageError, ModelUnavailable
from .imaging import ALLOWED_IMAGE_SUFFIXES, check_image_file
from .util import now

log = logging.getLogger(__name__)


class AnalysisError(Exception):
    """A failure that can be shown to the person (or API client) who caused it."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


class AnalysisService:
    def __init__(self, store, detector, upload_dir, result_dir, user_keep=500, lot_keep=2000):
        self.store = store
        self.detector = detector
        self.upload_dir = Path(upload_dir)
        self.result_dir = Path(result_dir)
        self.user_keep = user_keep
        self.lot_keep = lot_keep

    def analyze(self, upload, user_id=None, lot_id=None, source='uploaded_image', extra=None):
        """Validate and analyse one uploaded image, store the result and return the record.

        For a lot observation the original photo is deleted once analysed (it can show
        people and number plates); only the annotated image is kept for operators.
        Raises :class:`AnalysisError` with a suitable HTTP status on any failure.
        """
        if upload is None or not upload.filename:
            raise AnalysisError('Choose a parking image to analyze.')
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in ALLOWED_IMAGE_SUFFIXES:
            raise AnalysisError('Upload a JPG or PNG image.')

        ident = uuid.uuid4().hex
        original = self.upload_dir / (ident + suffix)
        annotated = self.result_dir / (ident + '.jpg')
        try:
            upload.save(original)
            try:
                check_image_file(original, suffix)
            except ValueError as exc:  # our own validation messages are safe to show
                raise AnalysisError(str(exc), 400) from None
            started = time.perf_counter()
            inference = self.detector.analyze(original, annotated)
            elapsed = round(time.perf_counter() - started, 3)
        except ModelUnavailable as exc:
            self._discard(original, annotated)
            raise AnalysisError(str(exc), 503) from None
        except (AnalysisError, InvalidImageError) as exc:
            self._discard(original, annotated)
            raise exc if isinstance(exc, AnalysisError) else AnalysisError(str(exc), 400) from None
        except Exception:
            self._discard(original, annotated)
            log.exception('Analysis failed')
            raise AnalysisError('Image analysis failed. Check image and model configuration.', 500) from None

        keep_original = lot_id is None
        record = {'id': ident, 'user_id': None if lot_id else user_id, 'lot_id': lot_id, 'timestamp': now(),
                  'source': source, 'original_image': (ident + suffix) if keep_original else None,
                  'annotated_image': ident + '.jpg', 'processing_time': elapsed, **(extra or {}), **inference}
        if not keep_original:
            original.unlink(missing_ok=True)
        try:
            removed = self.store.add_analysis(record, keep=self.lot_keep if lot_id else self.user_keep)
        except Exception:
            self._discard(original, annotated)
            log.exception('Could not store analysis')
            raise AnalysisError('The analysis could not be saved. Please try again.', 500) from None
        for old in removed:
            self._discard(self.upload_dir / Path(old.get('original_image') or '-').name,
                          self.result_dir / Path(old.get('annotated_image') or '-').name)
        return record

    def delete_files(self, observations):
        """Remove the image files that belonged to the given stored observations."""
        for old in observations:
            self._discard(self.upload_dir / Path(old.get('original_image') or '-').name,
                          self.result_dir / Path(old.get('annotated_image') or '-').name)

    @staticmethod
    def _discard(*paths):
        for path in paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                log.warning('Could not delete %s', path)
