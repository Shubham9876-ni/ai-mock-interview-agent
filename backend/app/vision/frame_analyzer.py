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
# Generic 3D positions of YuNet's five landmarks, in the same orientation as
# OpenCV's camera and image coordinates: x to the image's right, y DOWN the
# image, z AWAY from the camera. A face looking straight at the camera then has
# no rotation (pitch = yaw = 0). The eyes sit above the nose (negative y), the
# mouth below it (positive y), and both lie behind the nose tip (positive z).
# The order is: eye on the image's left, eye on the image's right, nose tip,
# mouth corner on the image's left, mouth corner on the image's right.
#
# Units are millimetres for an average adult face. YuNet marks eye CENTRES, so
# the eyes are 63 mm apart (interpupillary distance), not the ~90 mm between
# the outer eye corners. The nose tip is 36 mm below the eye line and the
# mouth corners 50 mm apart, 72 mm below it. The eyes sit about 30 mm and the
# mouth corners about 28 mm behind the nose tip. An earlier model used outer
# eye-corner widths with a shallow nose, so a small nose offset (or a sideways
# head tilt) became a large turn: a face looking at the camera read as ~38°.
FACE_MODEL_POINTS = (
    (-31.5, -36.0, 30.0),
    (31.5, -36.0, 30.0),
    (0.0, 0.0, 0.0),
    (-25.0, 36.0, 28.0),
    (25.0, 36.0, 28.0),
)
# Angles beyond this are not plausible for a face YuNet can still detect, so
# such a pose solution is reported as unknown rather than as a direction.
MAX_PLAUSIBLE_ANGLE_DEGREES = 80.0
# Eyes closer together than this (in pixels) cannot give a usable pose.
MIN_EYE_DISTANCE_PIXELS = 4.0
# YuNet confidence needed for a detection to count as a face. A partly hidden
# or turned second person in the background scores about 0.65-0.9 at 640 px,
# so the old 0.75 cut-off at 320 px missed them; 0.7 at 640 px keeps them.
FACE_SCORE_THRESHOLD = 0.7
# Detections narrower than this (in pixels) are too small to be a real face in
# a 640 px frame and are treated as noise.
MIN_FACE_WIDTH_PIXELS = 16.0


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
    """Classify head direction from the candidate's own point of view.

    ``yaw`` is positive when the candidate turns to their own right and
    ``pitch`` is positive when they tilt their head down (see
    ``estimate_head_pose``). Angles strictly inside the thresholds count as
    ``center``, so small natural movements do not change the direction.
    """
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


def _ordered_landmarks(landmarks: Sequence[Sequence[float]]) -> list[list[float]]:
    """Put each eye pair and mouth-corner pair in image left-to-right order.

    This matches ``FACE_MODEL_POINTS`` without relying on how the detector
    labels the left and right points.
    """
    left_eye, right_eye = sorted(landmarks[:2], key=lambda point: point[0])
    left_mouth, right_mouth = sorted(landmarks[3:5], key=lambda point: point[0])
    return [list(left_eye), list(right_eye), list(landmarks[2]), list(left_mouth), list(right_mouth)]


def estimate_head_pose(
    landmarks: Sequence[Sequence[float]], width: int, height: int
) -> tuple[float, float] | None:
    """Estimate (pitch, yaw) in degrees from YuNet's five face landmarks.

    The frame is the raw, unmirrored camera image, so the candidate's right
    side appears on the image's left. Returned signs:

    * yaw > 0: the candidate turned to their own right (nose moves toward the
      image's left); yaw < 0: turned to their left.
    * pitch > 0: head tilted down (nose drops relative to the eyes);
      pitch < 0: head tilted up.

    Returns ``None`` when the landmarks are invalid or the pose is implausible.
    """
    if len(landmarks) != 5:
        return None
    import math

    import cv2
    import numpy as np

    try:
        if any(len(point) != 2 for point in landmarks):
            return None
        points = _ordered_landmarks(landmarks)
        image_points = np.asarray(points, dtype=np.float64)
        if not np.all(np.isfinite(image_points)):
            return None
        if math.dist(points[0], points[1]) < MIN_EYE_DISTANCE_PIXELS:
            return None
        model_points = np.asarray(FACE_MODEL_POINTS, dtype=np.float64)
        focal_length = float(width)
        camera_matrix = np.asarray(
            [[focal_length, 0, width / 2], [0, focal_length, height / 2], [0, 0, 1]],
            dtype=np.float64,
        )
        success, rotation_vector, translation = cv2.solvePnP(
            model_points,
            image_points,
            camera_matrix,
            np.zeros((4, 1), dtype=np.float64),
            flags=cv2.SOLVEPNP_SQPNP,
        )
        # A real face is in front of the camera (positive depth).
        if not success or float(translation[2][0]) <= 0:
            return None
        rotation_matrix, _ = cv2.Rodrigues(rotation_vector)
        angles = cv2.RQDecomp3x3(rotation_matrix)[0]
        # Measure the head against the line of sight to the camera, not the
        # camera's optical axis: a face off to one side of the frame that looks
        # straight at the camera is turned by exactly its viewing angle.
        tx, ty, tz = (float(value) for value in translation.ravel())
        pitch = float(angles[0]) + math.degrees(math.atan2(ty, tz))
        yaw = float(angles[1]) - math.degrees(math.atan2(tx, tz))
        if not (math.isfinite(pitch) and math.isfinite(yaw)):
            return None
        if abs(pitch) > MAX_PLAUSIBLE_ANGLE_DEGREES or abs(yaw) > MAX_PLAUSIBLE_ANGLE_DEGREES:
            return None
        return pitch, yaw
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
    """Convert detector rows into face count and one approximate head direction.

    Rows narrower than ``MIN_FACE_WIDTH_PIXELS`` are ignored. With more than one
    face, the head direction is that of the largest face (the candidate, who
    sits closest to the camera), but looking away is not reported because it
    cannot be attributed to the candidate with confidence.
    """
    rows = [
        row
        for row in (faces if faces is not None else [])
        if len(row) < 4 or float(row[2]) >= MIN_FACE_WIDTH_PIXELS
    ]
    face_count = len(rows)
    if face_count == 0:
        return FrameAnalysis(0, None, False)
    row = max(rows, key=lambda item: float(item[2]) * float(item[3]) if len(item) >= 4 else 0.0)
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
    return FrameAnalysis(face_count, direction, looking_away and face_count == 1)


class YuNetFrameAnalyzer:
    """Reusable, lock-protected YuNet analyzer that does not retain source frames."""

    def __init__(self) -> None:
        if not MODEL_PATH.is_file():
            raise VisionUnavailable("Face detection model asset is unavailable")
        try:
            import cv2

            self._cv2 = cv2
            self._detector = cv2.FaceDetectorYN_create(
                str(MODEL_PATH), "", (320, 320), FACE_SCORE_THRESHOLD, 0.3, 5000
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
