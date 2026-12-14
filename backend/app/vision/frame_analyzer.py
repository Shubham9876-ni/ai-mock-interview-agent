"""Decode sampled JPEGs and estimate face count and approximate head direction."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Lock

MODEL_PATH = Path(__file__).parent / "assets" / "face_detection_yunet_2023mar.onnx"
MAX_FRAME_BYTES = 512_000
MAX_FRAME_DIMENSION = 640


class FrameAnalysisError(ValueError):
    """Raised when a submitted frame is invalid or cannot be analyzed."""


class VisionUnavailable(RuntimeError):
    """Raised when OpenCV or its face-detection model is unavailable."""


@dataclass(frozen=True)
class FrameAnalysis:
    """Objective observations for one ephemeral frame."""

    face_count: int
    head_direction: str | None
    looking_away: bool


def classify_head_direction(
    pitch_degrees: float | None,
    yaw_degrees: float | None,
    *,
    yaw_threshold: float = 25.0,
    pitch_threshold: float = 20.0,
) -> tuple[str, bool]:
    """Classify an approximate camera-relative direction using configured thresholds."""
    if pitch_degrees is None or yaw_degrees is None:
        return "unknown", False
    if yaw_degrees >= yaw_threshold:
        return "right", True
    if yaw_degrees <= -yaw_threshold:
        return "left", True
    if pitch_degrees <= -pitch_threshold:
        return "up", True
    if pitch_degrees >= pitch_threshold:
        return "down", True
    return "center", False


def estimate_head_pose(
    landmarks: Sequence[Sequence[float]], width: int, height: int
) -> tuple[float, float] | None:
    """Estimate pitch/yaw from YuNet's two eyes, nose and two mouth landmarks."""
    if len(landmarks) != 5:
        return None
    import cv2
    import numpy as np

    try:
        image_points = np.asarray(landmarks, dtype=np.float64)
        # YuNet order: subject-right eye, subject-left eye, nose, right mouth,
        # left mouth. Coordinates use the corresponding generic 3D face points.
        model_points = np.asarray(
            [
                (-225.0, 170.0, -135.0),
                (225.0, 170.0, -135.0),
                (0.0, 0.0, 0.0),
                (-150.0, -150.0, -125.0),
                (150.0, -150.0, -125.0),
            ],
            dtype=np.float64,
        )
        focal_length = float(width)
        camera_matrix = np.asarray(
            [[focal_length, 0, width / 2], [0, focal_length, height / 2], [0, 0, 1]],
            dtype=np.float64,
        )
        success, rotation_vector, _translation = cv2.solvePnP(
            model_points,
            image_points,
            camera_matrix,
            np.zeros((4, 1), dtype=np.float64),
            flags=cv2.SOLVEPNP_SQPNP,
        )
        if not success:
            return None
        rotation_matrix, _ = cv2.Rodrigues(rotation_vector)
        angles = cv2.RQDecomp3x3(rotation_matrix)[0]
        return float(angles[0]), float(angles[1])
    except (cv2.error, AttributeError, IndexError, TypeError, ValueError):
        return None


def analyze_detections(
    faces: Sequence[Sequence[float]] | None,
    width: int,
    height: int,
    *,
    yaw_threshold: float = 25.0,
    pitch_threshold: float = 20.0,
    pose_estimator=estimate_head_pose,
) -> FrameAnalysis:
    """Convert detector rows into face count and one approximate head direction."""
    face_count = len(faces) if faces is not None else 0
    if face_count == 0:
        return FrameAnalysis(0, None, False)
    if face_count > 1:
        return FrameAnalysis(face_count, None, False)
    row = faces[0]
    if len(row) < 14:
        return FrameAnalysis(face_count, "unknown", False)
    points = [[float(row[index]), float(row[index + 1])] for index in range(4, 14, 2)]
    pose = pose_estimator(points, width, height)
    direction, looking_away = classify_head_direction(
        pose[0] if pose else None,
        pose[1] if pose else None,
        yaw_threshold=yaw_threshold,
        pitch_threshold=pitch_threshold,
    )
    return FrameAnalysis(face_count, direction, looking_away)


class YuNetFrameAnalyzer:
    """Reusable, lock-protected YuNet analyzer that does not retain source frames."""

    def __init__(self) -> None:
        if not MODEL_PATH.is_file():
            raise VisionUnavailable("Face detection model asset is unavailable")
        try:
            import cv2

            self._cv2 = cv2
            self._detector = cv2.FaceDetectorYN_create(
                str(MODEL_PATH), "", (320, 320), 0.75, 0.3, 5000
            )
            self._lock = Lock()
        except Exception as exc:
            raise VisionUnavailable("OpenCV face detector could not be initialized") from exc

    def analyze(self, jpeg: bytes, *, yaw_threshold: float, pitch_threshold: float) -> FrameAnalysis:
        """Decode and analyze one bounded JPEG in memory, then discard its pixels."""
        if not jpeg or len(jpeg) > MAX_FRAME_BYTES or not jpeg.startswith(b"\xff\xd8"):
            raise FrameAnalysisError("Frame must be a non-empty JPEG under 512 KB")
        import numpy as np

        image = self._cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), self._cv2.IMREAD_COLOR)
        if image is None:
            raise FrameAnalysisError("JPEG frame could not be decoded")
        height, width = image.shape[:2]
        if width > MAX_FRAME_DIMENSION or height > MAX_FRAME_DIMENSION or width < 64 or height < 64:
            raise FrameAnalysisError("Frame dimensions must be between 64 and 640 pixels")
        try:
            with self._lock:
                self._detector.setInputSize((width, height))
                _status, faces = self._detector.detect(image)
        except self._cv2.error as exc:
            raise FrameAnalysisError("Frame analysis failed") from exc
        return analyze_detections(
            faces,
            width,
            height,
            yaw_threshold=yaw_threshold,
            pitch_threshold=pitch_threshold,
        )


@lru_cache(maxsize=1)
def get_face_detector() -> YuNetFrameAnalyzer:
    """Return one lazily initialized YuNet detector per API process."""
    return YuNetFrameAnalyzer()


def analyze_frame(jpeg: bytes, *, yaw_threshold: float, pitch_threshold: float) -> FrameAnalysis:
    """Analyze one frame with a process-local detector."""
    return get_face_detector().analyze(
        jpeg, yaw_threshold=yaw_threshold, pitch_threshold=pitch_threshold
    )
