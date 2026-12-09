"""Strict adapter for custom YOLOv8 parking-space occupancy weights."""
import threading
from pathlib import Path

from .occupancy import OCCUPIED, UNCERTAIN, VACANT, summarize

# Class names (lower-cased) that a compatible checkpoint may use.
VACANT_LABELS = frozenset({'vacant', 'empty', 'free'})
OCCUPIED_LABELS = frozenset({'occupied', 'full'})

# Two boxes overlapping at least this much (intersection-over-union) are treated
# as the same bay, even if the model emitted competing classes for it.
DUPLICATE_IOU_THRESHOLD = .75

# BGR colours for OpenCV drawing.
STATE_COLORS = {VACANT: (104, 173, 46), OCCUPIED: (74, 74, 217), UNCERTAIN: (40, 165, 240)}
LABEL_BACKGROUND = (28, 32, 38)


class InvalidImageError(ValueError):
    """The file could not be decoded as an image. The message is safe to show to the user."""


class ModelUnavailable(RuntimeError):
    """Raised when inference is requested but no compatible model is loaded."""


class ParkingDetector:
    def __init__(self, weights, confidence=.35):
        self.weights = Path(weights)
        self.confidence = float(confidence)
        self.model = None
        self.names = {}
        self.status = 'Custom parking weights are not configured.'
        # One shared model object: serialise predict() so threaded Flask workers
        # never run inference on it concurrently.
        self._predict_lock = threading.Lock()
        if not self.weights.is_file():
            self.status = f'Checkpoint file not found: {self.weights.resolve()}'
            return
        try:
            from ultralytics import YOLO
            model = YOLO(str(self.weights))
            self.names = {int(k): str(v).strip().lower() for k, v in model.names.items()}
            if self._valid_names():
                self.model = model
                self.status = f'Loaded custom weights: {self.weights.name} ({", ".join(self.names.values())}).'
            else:
                self.status = 'Weights must expose vacant/empty and occupied classes; generic COCO weights are unsupported.'
        except Exception as exc:
            self.status = f'Could not load checkpoint ({type(exc).__name__}): {exc}'

    def _valid_names(self):
        labels = set(self.names.values())
        return bool(labels & VACANT_LABELS) and bool(labels & OCCUPIED_LABELS)

    @property
    def ready(self):
        return self.model is not None

    @staticmethod
    def _classify(label):
        if label in VACANT_LABELS:
            return VACANT
        if label in OCCUPIED_LABELS:
            return OCCUPIED
        return UNCERTAIN

    def analyze(self, path, out_path):
        """Run inference on ``path``, write an annotated JPG to ``out_path``, return the summary."""
        if not self.ready:
            raise ModelUnavailable(self.status + ' Add a compatible YOLOv8s parking checkpoint or set PARKVISION_WEIGHTS to its path.')
        import cv2
        image = cv2.imread(str(path))
        if image is None:
            raise InvalidImageError('The uploaded file is not a readable image.')
        with self._predict_lock:
            result = self.model.predict(source=image, conf=self.confidence, verbose=False)[0]
        slots = self._collect_slots(result)
        annotated = image.copy()
        for slot in slots:
            self._draw_slot(cv2, annotated, slot)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_path), annotated)
        return summarize(slots)

    def _collect_slots(self, result):
        """Turn raw model boxes into slot dicts, dropping near-duplicate boxes.

        Ultralytics returns boxes sorted by confidence, so keeping the first of
        any duplicate group keeps the most confident one.
        """
        slots = []
        for box in result.boxes:
            label = self.names.get(int(box.cls.item()), 'unknown')
            confidence = float(box.conf.item())
            xy = [int(v) for v in box.xyxy[0].tolist()]
            if any(self._iou(xy, existing['bbox']) >= DUPLICATE_IOU_THRESHOLD for existing in slots):
                continue
            state = self._classify(label)
            slots.append({
                'slot_id': f'P{len(slots) + 1:02d}',
                'bbox': xy,
                'classification': state,
                'confidence': round(confidence, 4),
                'recommended': state == VACANT,
            })
        return slots

    @staticmethod
    def _draw_slot(cv2, annotated, slot):
        """Draw one bay rectangle plus a label that is kept inside the image."""
        x1, y1, x2, y2 = slot['bbox']
        color = STATE_COLORS[slot['classification']]
        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
        text = f"{slot['slot_id']} - {slot['classification']} - {slot['confidence']:.0%}"
        font, scale, thickness = cv2.FONT_HERSHEY_SIMPLEX, .55, 2
        (text_w, text_h), baseline = cv2.getTextSize(text, font, scale, thickness)
        tx = max(0, min(x1, annotated.shape[1] - text_w - 8))
        ty = max(text_h + 8, min(y1, annotated.shape[0] - baseline - 2))
        cv2.rectangle(annotated, (tx, ty - text_h - 8), (tx + text_w + 8, ty + baseline), LABEL_BACKGROUND, -1)
        cv2.putText(annotated, text, (tx + 4, ty - 3), font, scale, color, thickness, cv2.LINE_AA)

    @staticmethod
    def _iou(a, b):
        x1, y1 = max(a[0], b[0]), max(a[1], b[1])
        x2, y2 = min(a[2], b[2]), min(a[3], b[3])
        inter = max(0, x2 - x1) * max(0, y2 - y1)
        area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
        area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
        union = area_a + area_b - inter
        return inter / union if union else 0.0
