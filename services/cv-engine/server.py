#!/usr/bin/env python3
"""
ProjectKV CV Engine — single ONNX Runtime CPU inference service.

Issue #608 Phase P1: the serving contract is one runtime (ONNX Runtime CPU), one
YOLOv8n detect graph, one taxonomy (motorcycle/car/bus/truck), and one response
shape (`POST /predict` v2). Segmentation, monocular depth, physical hazard levels,
directional capacity, calibration, OpenVINO, CUDA and INT8 are not part of this
process. A frame the detector cannot measure yields `UNKNOWN`, never `CLEAR`.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections import OrderedDict
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from io import BytesIO
from typing import Any, Dict, List, Optional, Sequence, Tuple

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("cv-engine")

PORT = int(os.environ.get("CV_PORT", os.environ.get("MODEL_PORT", 8000)))
MODEL_DIR = os.environ.get("MODEL_DIR", "/app/models")

# The graph is chosen by the operator, never by a filename convention that could
# silently pick a segmentation head or a quantized peer. A missing file leaves the
# process in standby and every inference request returns 503/no_model.
CV_ONNX_MODEL = (os.environ.get("CV_ONNX_MODEL") or "").strip() or os.path.join(
    MODEL_DIR, "yolov8n.onnx"
)

# Load-shedding contract (ADR-012 §1.2 F5 / Issue #379). Request headers can only
# select the two sizes the serving loop is dimensioned for; 640 is a deliberate,
# restart-scoped operator choice through CV_INPUT_RESOLUTION.
HEADER_INPUT_RESOLUTIONS: Tuple[int, ...] = (320, 416)
ENV_INPUT_RESOLUTIONS: Tuple[int, ...] = (320, 416, 640)
DEFAULT_INPUT_RESOLUTION = 640

# Response quality gates. A flat frame is rejected before inference; darkness is
# reported as `night` rather than treated as blur, because IR night frames are a
# supported input.
NIGHT_LUMA_THRESHOLD = float(os.environ.get("CV_NIGHT_LUMA_THRESHOLD", 60))
BLUR_REJECT_THRESHOLD = float(os.environ.get("CV_BLUR_REJECT_THRESHOLD", 0.95))

# Output post-processing.
CONF_THRESHOLD = 0.25
IOU_THRESHOLD = 0.45

# Opt-in production guard: unconfigured policy is a development convenience, but
# a deployment that forgot to mount the allowlist should fail at startup rather
# than serve every camera on defaults. Default is off so local runs keep working.
CV_REQUIRE_POLICY = os.environ.get("CV_REQUIRE_POLICY", "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}

PIL_AVAILABLE = False
try:
    from PIL import Image
    import numpy as np

    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - the image always installs both
    logger.warning("Pillow/NumPy not installed. Running in standby/mock mode.")
    np = None  # type: ignore[assignment]

# Serving state. `compiled_model` is an ORTModel once the graph is loaded.
compiled_model: Optional["ORTModel"] = None
resolution_mode = "unknown"
compiled_input_shape: Optional[List[Optional[int]]] = None
loaded_model_file: str = ""
ort_providers: List[str] = []

# Per-camera serving policy (#608 P4). A camera that is not in the allowlist has
# never been calibrated for this geometry, so the engine answers UNKNOWN instead
# of lending it another camera's severity thresholds. `unconfigured` is a
# development-only state: deployed compose files set CV_CAMERA_POLICY.
camera_policy: Optional[Dict[str, Any]] = None
camera_policy_status = "unconfigured"
camera_policy_path = ""
camera_policy_error = ""


def load_camera_policy() -> None:
    """Load `CV_CAMERA_POLICY`; a configured-but-broken policy fails closed."""
    global camera_policy, camera_policy_status, camera_policy_path, camera_policy_error
    raw_path = (os.environ.get("CV_CAMERA_POLICY") or "").strip()
    camera_policy_path = raw_path
    if not raw_path:
        camera_policy = None
        camera_policy_status = "unconfigured"
        camera_policy_error = ""
        if CV_REQUIRE_POLICY:
            raise SystemExit(
                "CV_REQUIRE_POLICY is enabled but CV_CAMERA_POLICY is not set; "
                "refusing to start without a per-camera allowlist"
            )
        logger.warning(
            "CV_CAMERA_POLICY is not set: serving without a per-camera allowlist (development mode)"
        )
        return
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from serving_contract import load_policy_file

        camera_policy = load_policy_file(raw_path)
        camera_policy_status = "loaded"
        camera_policy_error = ""
        logger.info(
            "camera policy %s loaded: %d allowlisted cameras",
            camera_policy.get("policy_version"),
            len(camera_policy.get("cameras") or {}),
        )
    except Exception as exc:  # noqa: BLE001 - every failure must fail closed
        camera_policy = None
        camera_policy_status = "error"
        camera_policy_error = str(exc)
        logger.error(
            "camera policy failed to load from %s: %s; every camera will answer UNKNOWN",
            raw_path,
            exc,
        )
        if CV_REQUIRE_POLICY:
            raise SystemExit(
                f"CV_REQUIRE_POLICY is enabled and the policy failed to load: {exc}"
            ) from exc


def severity_calibration() -> Optional[Sequence[Sequence[float]]]:
    calibration = (camera_policy or {}).get("severity_confidence_calibration") or {}
    return calibration.get("points")


def apply_confidence_calibration(
    score: float, points: Optional[Sequence[Sequence[float]]]
) -> float:
    """Apply the policy's isotonic map through the shared serving contract."""
    if not points:
        return max(0.0, min(1.0, float(score)))
    from serving_contract import calibrate_confidence

    return calibrate_confidence(score, points)


def evaluate_camera_policy(
    camera_id: str,
) -> Tuple[bool, Optional[Dict[str, int]], str]:
    """Decide whether this camera may be served, and under which thresholds."""
    if camera_policy_status == "unconfigured":
        return True, None, "policy_unconfigured"
    if camera_policy_status == "error":
        return False, None, "camera_policy_error"
    if not camera_id:
        return False, None, "camera_id_required"
    entry = (camera_policy or {}).get("cameras", {}).get(camera_id.strip().lower())
    if entry is None:
        return False, None, "camera_not_in_allowlist"
    return True, entry.get("thresholds"), "listed"


def policy_version() -> str:
    if not camera_policy:
        return ""
    return str(camera_policy.get("policy_version") or "")



def resolve_input_resolution(
    header_value: Optional[str],
    env_value: Optional[str],
    model_shape: Optional[Sequence[int]] = None,
) -> Tuple[int, int]:
    """Resolve the (width, height) used for inference preprocessing.

    Precedence: header (320/416), environment (320/416/640), static model shape,
    then 640. Out-of-contract values are ignored with a warning rather than
    silently changing the serving resolution.
    """
    sources = (
        ("X-Target-Resolution header", header_value, HEADER_INPUT_RESOLUTIONS),
        ("CV_INPUT_RESOLUTION", env_value, ENV_INPUT_RESOLUTIONS),
    )
    for source, raw, allowed in sources:
        if raw is None:
            continue
        candidate = raw.strip()
        if not candidate:
            continue
        if candidate.isascii() and candidate.isdigit() and int(candidate) in allowed:
            size = int(candidate)
            return size, size
        logger.warning(
            "Ignoring %s=%r: allowed values are %s",
            source,
            raw,
            ", ".join(str(v) for v in allowed),
        )

    if model_shape is not None and len(model_shape) == 4:
        try:
            height = int(model_shape[2])
            width = int(model_shape[3])
        except (TypeError, ValueError):
            height = width = 0
        if height > 0 and width > 0:
            return width, height

    return DEFAULT_INPUT_RESOLUTION, DEFAULT_INPUT_RESOLUTION


def spatial_dims_are_dynamic(model_shape: Optional[Sequence[int]]) -> bool:
    """Return True when a 4-D NCHW shape has no fixed spatial height/width."""
    if model_shape is None or len(model_shape) != 4:
        return True
    for dim in model_shape[2:]:
        if dim is None:
            return True
        try:
            if int(dim) <= 0:
                return True
        except (TypeError, ValueError):
            return True
    return False


def resolve_feed_resolution(
    target_w: int,
    target_h: int,
    mode: str,
    model_shape: Optional[Sequence[int]],
) -> Tuple[int, int]:
    """Return the (width, height) the loaded graph can actually execute.

    A static graph can only run the shape baked into it, so the request is served
    at that shape and the response reports what was really fed.
    """
    if mode == "dynamic" or spatial_dims_are_dynamic(model_shape):
        return target_w, target_h

    try:
        model_h = int(model_shape[2])
        model_w = int(model_shape[3])
    except (TypeError, ValueError, IndexError):
        return target_w, target_h
    if model_h <= 0 or model_w <= 0:
        return target_w, target_h

    if (model_w, model_h) != (target_w, target_h):
        logger.warning(
            "Loaded model is static (%dx%d); cannot execute at requested %dx%d. "
            "Running at model shape.",
            model_w,
            model_h,
            target_w,
            target_h,
        )
    return model_w, model_h


def model_input_metadata(model: Any) -> Tuple[str, Optional[Sequence[int]]]:
    """Return the resolution mode and input shape for the loaded model."""
    mode = getattr(model, "resolution_mode", None) or resolution_mode
    shape = getattr(model, "input_shape", None)
    if shape is None:
        shape = compiled_input_shape
    return mode, shape


def resolve_onnx_model_path(
    explicit_path: Optional[str] = None,
    model_dir: Optional[str] = None,
) -> str:
    """Return the ONNX graph to serve.

    An explicit CV_ONNX_MODEL wins and is returned even when it does not exist, so
    the process reports standby instead of silently serving a different file.
    Otherwise search the model dir for the 640 export, then the generic name, then
    any single `yolov8n*.onnx` in deterministic order.
    """
    if explicit_path is not None and explicit_path.strip():
        return explicit_path.strip()

    base_dir = model_dir or MODEL_DIR
    search_dirs = [base_dir, "models", "data/models"]
    for directory in search_dirs:
        for name in ("yolov8n_640.onnx", "yolov8n.onnx"):
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate):
                return candidate
    for directory in search_dirs:
        if not os.path.isdir(directory):
            continue
        candidates = sorted(
            os.path.join(directory, name)
            for name in os.listdir(directory)
            if name.endswith(".onnx") and name.startswith("yolov8n")
        )
        if candidates:
            return candidates[0]
    return os.path.join(base_dir, "yolov8n.onnx")


def ort_input_shape(session: Any) -> List[Optional[int]]:
    """Return the session's NCHW input shape, with symbolic dims as None."""
    model_input = session.get_inputs()[0]
    shape: List[Optional[int]] = []
    for dim in model_input.shape:
        if isinstance(dim, int):
            shape.append(dim)
        else:
            try:
                shape.append(int(dim))
            except (TypeError, ValueError):
                shape.append(None)
    return shape


def resolve_ort_thread_counts() -> Tuple[int, int]:
    """Return (intra_op_num_threads, inter_op_num_threads) from environment.

    Defaults to (1, 1) so a 1-vCPU container never spawns nproc intra-op threads
    per inference slot and thrashes on CPU CFS quota.
    """

    def _parse(env_key: str, default: int) -> int:
        raw = (os.environ.get(env_key) or "").strip()
        if not raw:
            return default
        try:
            val = int(raw)
            if val >= 1:
                return val
        except ValueError:
            pass
        logger.warning("Ignoring invalid %s=%r; using %d", env_key, raw, default)
        return default

    return _parse("ORT_NUM_THREADS", 1), _parse("ORT_INTER_OP_THREADS", 1)


def open_ort_session(model_path: str) -> Tuple[Any, Sequence[str]]:
    """Create the single supported ONNX Runtime CPU session."""
    import onnxruntime as ort

    intra_threads, inter_threads = resolve_ort_thread_counts()
    sess_options = ort.SessionOptions()
    sess_options.intra_op_num_threads = intra_threads
    sess_options.inter_op_num_threads = inter_threads
    if hasattr(ort, "ExecutionMode"):
        sess_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL

    session = ort.InferenceSession(
        model_path, sess_options=sess_options, providers=["CPUExecutionProvider"]
    )
    logger.info(
        "Configured ORT CPU SessionOptions (intra_op_num_threads=%d, inter_op_num_threads=%d)",
        intra_threads,
        inter_threads,
    )
    return session, list(session.get_providers())


class ORTInferenceResult:
    """Read-only view of ORT output arrays under the keys the handler probes."""

    def __init__(self, outputs: Sequence["np.ndarray"]) -> None:
        self._outputs = list(outputs)

    def get(self, key: Any, default: Any = None) -> Any:
        if isinstance(key, int) and 0 <= key < len(self._outputs):
            return self._outputs[key]
        return default

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, slice):
            return self._outputs[key]
        return self._outputs[int(key)]

    def __len__(self) -> int:
        return len(self._outputs)


class ORTInferRequest:
    """Single-shot inference handle mirroring session.run."""

    def __init__(self, model: "ORTModel") -> None:
        self._model = model

    def infer(self, feeds: Dict[Any, "np.ndarray"]) -> ORTInferenceResult:
        tensor = feeds.get(0)
        if tensor is None and len(feeds) == 1:
            tensor = next(iter(feeds.values()))
        if tensor is None:
            raise ValueError("ORT infer() requires the image tensor under key 0")
        return ORTInferenceResult(self._model.run(tensor))


class ORTModel:
    """The loaded CPU session plus the resolution metadata the handler reports."""

    def __init__(
        self,
        session: Any,
        input_name: str,
        input_shape: Sequence[Optional[int]],
        providers: Sequence[str],
        model_path: str = "",
    ) -> None:
        self.session = session
        self.input_name = input_name
        self.input_shape: List[Optional[int]] = list(input_shape)
        self.providers: List[str] = list(providers)
        self.model_path = model_path
        self.resolution_mode = (
            "dynamic" if spatial_dims_are_dynamic(self.input_shape) else "static"
        )

    def run(self, tensor: "np.ndarray") -> Any:
        return self.session.run(None, {self.input_name: tensor})

    def create_infer_request(self) -> ORTInferRequest:
        return ORTInferRequest(self)


def load_model() -> None:
    """Load the configured ONNX graph and publish the serving metadata."""
    global compiled_model, resolution_mode, compiled_input_shape, loaded_model_file
    global ort_providers

    compiled_model = None
    resolution_mode = "unknown"
    compiled_input_shape = None
    loaded_model_file = ""
    ort_providers = []

    explicit = CV_ONNX_MODEL if os.environ.get("CV_ONNX_MODEL") else None
    model_path = resolve_onnx_model_path(explicit_path=explicit, model_dir=MODEL_DIR)
    if not os.path.isfile(model_path):
        logger.warning(
            "ONNX model %s does not exist; running in standby mode.", model_path
        )
        return

    started = time.perf_counter()
    logger.info("Loading ONNX Runtime CPU model from %s...", model_path)
    try:
        session, providers = open_ort_session(model_path)
        input_name = session.get_inputs()[0].name
        shape = ort_input_shape(session)
        model = ORTModel(session, input_name, shape, providers, model_path)
        compiled_model = model
        compiled_input_shape = list(shape)
        resolution_mode = model.resolution_mode
        ort_providers = list(providers)
        loaded_model_file = model_path
        duration = (time.perf_counter() - started) * 1000
        logger.info(
            "ONNX Runtime session created in %.1f ms (providers=%s, input=%s %s, mode=%s)",
            duration,
            providers,
            input_name,
            shape,
            resolution_mode,
        )
    except Exception as exc:
        logger.error("Failed to create ONNX Runtime session for %s: %s", model_path, exc)


def letterbox(image: "Image.Image", target_size: Tuple[int, int] = (640, 640)):
    """Resize preserving aspect ratio and pad to target_size."""
    w, h = image.size
    target_w, target_h = target_size
    scale = min(target_w / w, target_h / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resample_filter = getattr(Image, "Resampling", Image).BILINEAR
    image_resized = image.resize((nw, nh), resample_filter)
    new_image = Image.new("RGB", target_size, (114, 114, 114))
    pad_x = (target_w - nw) // 2
    pad_y = (target_h - nh) // 2
    new_image.paste(image_resized, (pad_x, pad_y))
    return new_image, scale, pad_x, pad_y


def nms_cpu(boxes: "np.ndarray", scores: "np.ndarray", iou_thresh: float = IOU_THRESHOLD):
    """Standard per-class non-maximum suppression on [cx, cy, w, h] boxes."""
    if len(boxes) == 0:
        return []

    x1 = boxes[:, 0] - boxes[:, 2] / 2.0
    y1 = boxes[:, 1] - boxes[:, 3] / 2.0
    x2 = boxes[:, 0] + boxes[:, 2] / 2.0
    y2 = boxes[:, 1] + boxes[:, 3] / 2.0
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)

    order = scores.argsort()[::-1]
    keep: List[int] = []
    while order.size > 0:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1)
        h = np.maximum(0.0, yy2 - yy1)
        inter = w * h
        union = areas[i] + areas[order[1:]] - inter
        iou = np.where(union > 0, inter / union, 0.0)
        inds = np.where(iou <= iou_thresh)[0]
        order = order[inds + 1]
    return keep


def _parse_polygon_points(reg: Dict[str, Any]) -> List[List[float]]:
    """Extract normalized [x, y] polygon vertices from a region dict."""
    pts_raw = reg.get("polygon") or reg.get("points") or []
    pts: List[List[float]] = []
    for p in pts_raw:
        if isinstance(p, dict):
            pts.append([float(p.get("x", p.get("X", 0.0))), float(p.get("y", p.get("Y", 0.0)))])
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            pts.append([float(p[0]), float(p[1])])
    return pts


def rasterize_polygon_mask(
    polygon: List[List[float]], shape: Tuple[int, int]
) -> "np.ndarray":
    """Rasterize a normalized [0, 1] polygon onto a boolean (H, W) mask."""
    h, w = shape
    if not PIL_AVAILABLE or len(polygon) < 3:
        return np.zeros((h, w), dtype=bool)
    from PIL import ImageDraw

    img = Image.new("L", (w, h), 0)
    pts = [(int(round(pt[0] * w)), int(round(pt[1] * h))) for pt in polygon]
    ImageDraw.Draw(img).polygon(pts, outline=1, fill=1)
    return np.array(img, dtype=bool)


def _build_region_union_mask(
    regions: List[Dict[str, Any]], shape: Tuple[int, int]
) -> Optional["np.ndarray"]:
    """Build a boolean (H, W) union mask for all valid polygons in regions."""
    if not PIL_AVAILABLE or not regions:
        return None
    union: Optional["np.ndarray"] = None
    for reg in regions:
        pts = _parse_polygon_points(reg)
        if len(pts) < 3:
            continue
        mask = rasterize_polygon_mask(pts, shape)
        union = mask if union is None else np.logical_or(union, mask)
    if union is None or not union.any():
        return None
    return union


def apply_roi_mask(
    image: "Image.Image",
    regions: Optional[List[Dict[str, Any]]],
    fill_color: Tuple[int, int, int] = (114, 114, 114),
) -> "Image.Image":
    """Fill pixels outside the region union with letterbox grey before inference."""
    if not PIL_AVAILABLE or not regions:
        return image
    mask = _build_region_union_mask(regions, (image.height, image.width))
    if mask is None:
        return image
    arr = np.array(image, dtype=np.uint8).copy()
    arr[~mask] = fill_color
    return Image.fromarray(arr)


def _extract_image_and_regions(
    content_type: str, post_data: bytes
) -> Tuple[bytes, List[Dict[str, Any]]]:
    """Extract image bytes and optional regions metadata from the POST body.

    `application/octet-stream` is the serving path. Multipart is retained while
    the Go client rolls off directional metadata so an old caller cannot be served
    a decode error; the regions only mask the frame and never appear in the v2
    response.
    """
    regions: List[Dict[str, Any]] = []
    image_bytes = post_data
    if "multipart/form-data" in content_type:
        try:
            from email.parser import BytesParser
            from email.policy import default

            msg = BytesParser(policy=default).parsebytes(
                b"Content-Type: "
                + content_type.encode("latin1", errors="replace")
                + b"\r\n\r\n"
                + post_data
            )
            found_image = False
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if name in ("frame", "image", "file", "snapshot") or (
                    not found_image and part.get_filename()
                ):
                    payload = part.get_payload(decode=True)
                    if payload:
                        image_bytes = payload
                        found_image = True
                elif name in ("meta", "metadata", "regions"):
                    raw_meta = part.get_payload(decode=True)
                    if raw_meta:
                        try:
                            meta_json = json.loads(raw_meta.decode("utf-8"))
                            if isinstance(meta_json, dict) and "regions" in meta_json:
                                regions = meta_json["regions"]
                            elif isinstance(meta_json, list):
                                regions = meta_json
                        except Exception as meta_exc:
                            logger.warning("Failed to parse multipart meta JSON: %s", meta_exc)
        except Exception as mp_exc:
            logger.warning("Failed to parse multipart payload: %s", mp_exc)
    return image_bytes, regions


def _jpeg_to_gray64(jpeg_bytes: bytes) -> Optional["np.ndarray"]:
    """Decode jpeg_bytes and return a 64x64 uint8 grayscale array, or None."""
    if not PIL_AVAILABLE:
        return None
    try:
        img = Image.open(BytesIO(jpeg_bytes)).convert("L")
        return np.array(img.resize((64, 64), Image.BILINEAR), dtype=np.uint8)
    except Exception:
        return None


def compute_blur_score(gray: "np.ndarray") -> float:
    """Return 0.0 for a sharp frame and 1.0 for a flat, uninformative frame.

    The score is `1 - var(Laplacian) / (var(Laplacian) + 100)`. It is a relative
    quality signal, not a physical blur measurement; the threshold only rejects
    near-flat frames, which is why night frames are exempt (they are dark, not
    necessarily out of focus).
    """
    try:
        arr = np.asarray(gray, dtype=np.float32)
        if arr.ndim == 3:
            arr = arr.mean(axis=2)
        if arr.shape[0] < 3 or arr.shape[1] < 3:
            return 1.0
        lap = (
            4.0 * arr[1:-1, 1:-1]
            - arr[:-2, 1:-1]
            - arr[2:, 1:-1]
            - arr[1:-1, :-2]
            - arr[1:-1, 2:]
        )
        variance = float(lap.var())
        return round(min(1.0, max(0.0, 1.0 - variance / (variance + 100.0))), 3)
    except Exception:
        return 0.0


def compute_quality(image: "Image.Image") -> Dict[str, Any]:
    """Return the measured quality block for a decoded frame."""
    gray = image.convert("L")
    mean_luma = float(np.asarray(gray, dtype=np.float32).mean())
    return {
        "night": mean_luma < NIGHT_LUMA_THRESHOLD,
        # A single RGB frame carries no reliable rain evidence. Publishing a
        # boolean here would fabricate a measurement; null means not assessed.
        "rain": None,
        "blur": compute_blur_score(gray),
        "detector_coverage": 0.0,
    }


def compute_luma_diff(
    prev_gray64: "np.ndarray",
    curr_gray64: "np.ndarray",
    osd_crop_ratio: float = 0.15,
    region_mask64: Optional["np.ndarray"] = None,
) -> float:
    """Return mean-absolute-error between two 64x64 grayscale arrays."""
    osd_rows = max(1, int(round(64 * osd_crop_ratio)))
    p = prev_gray64[osd_rows:].astype(np.int16)
    c = curr_gray64[osd_rows:].astype(np.int16)
    diff = np.abs(p - c)
    if region_mask64 is not None:
        mask = region_mask64[osd_rows:]
        if mask.sum() > 0:
            return float(diff[mask].mean())
    return float(diff.mean())


def is_blackout_or_fog(
    gray64: "np.ndarray",
    luma_threshold: float = 10,
    contrast_threshold: float = 5,
) -> bool:
    """Return True if the frame is too dark or too featureless to analyse."""
    return float(gray64.mean()) < luma_threshold or float(gray64.std()) < contrast_threshold


def _build_region_mask64(regions: List[Dict[str, Any]]) -> Optional["np.ndarray"]:
    return _build_region_union_mask(regions, (64, 64))


class InferenceQueueManager:
    """Adaptive inference queue with backpressure and corridor priority."""

    def __init__(
        self,
        max_queue_depth: int = 10,
        high_load_threshold: int = 5,
        max_frame_staleness_seconds: float = 60.0,
        concurrency_limit: int = 4,
    ) -> None:
        self.max_queue_depth = max_queue_depth
        self.high_load_threshold = high_load_threshold
        self.max_frame_staleness_seconds = max_frame_staleness_seconds
        self.concurrency_limit = concurrency_limit
        self._lock = threading.Lock()
        self._active_count = 0
        self._queued_count = 0
        self._shed_count = 0
        self._processed_count = 0
        self._semaphore = threading.Semaphore(concurrency_limit)

    def check_admissibility(self, is_corridor: bool) -> Tuple[bool, str]:
        with self._lock:
            in_flight = self._active_count + self._queued_count
            if in_flight >= self.max_queue_depth and not is_corridor:
                self._shed_count += 1
                return False, "queue_full_backpressure"
            self._queued_count += 1
            return True, "admitted"

    def acquire_slot(self, timeout: float = 5.0) -> bool:
        acquired = self._semaphore.acquire(timeout=timeout)
        with self._lock:
            self._queued_count = max(0, self._queued_count - 1)
            if acquired:
                self._active_count += 1
            else:
                self._shed_count += 1
        return acquired

    def release_slot(self) -> None:
        with self._lock:
            self._active_count = max(0, self._active_count - 1)
            self._processed_count += 1
        self._semaphore.release()

    def abort_admission(self) -> None:
        with self._lock:
            self._queued_count = max(0, self._queued_count - 1)

    def record_shed(self) -> None:
        with self._lock:
            self._shed_count += 1

    def should_downscale(self) -> bool:
        with self._lock:
            return (self._active_count + self._queued_count) >= self.high_load_threshold

    @property
    def queue_depth(self) -> int:
        with self._lock:
            return self._active_count + self._queued_count

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            in_flight = self._active_count + self._queued_count
            return {
                "active_inferences": self._active_count,
                "queued_inferences": self._queued_count,
                "total_in_flight": in_flight,
                "max_queue_depth": self.max_queue_depth,
                "high_load_threshold": self.high_load_threshold,
                "concurrency_limit": self.concurrency_limit,
                "max_frame_staleness_seconds": self.max_frame_staleness_seconds,
                "shed_count": self._shed_count,
                "processed_count": self._processed_count,
                "adaptive_downscale_active": in_flight >= self.high_load_threshold,
            }

    def reset(self) -> None:
        with self._lock:
            self._active_count = 0
            self._queued_count = 0
            self._shed_count = 0
            self._processed_count = 0
        self._semaphore = threading.Semaphore(self.concurrency_limit)


CV_QUEUE_MAX = int(os.environ.get("CV_QUEUE_MAX", 10))
CV_HIGH_LOAD_THRESHOLD = int(os.environ.get("CV_HIGH_LOAD_THRESHOLD", 5))
CV_MAX_STALENESS_SECONDS = float(os.environ.get("CV_MAX_STALENESS_SECONDS", 60.0))
CV_INFERENCE_CONCURRENCY = int(os.environ.get("CV_INFERENCE_CONCURRENCY", 4))
CV_CORRIDOR_CAMERAS = tuple(
    c.strip() for c in os.environ.get("CV_CORRIDOR_CAMERAS", "").split(",") if c.strip()
)

queue_manager = InferenceQueueManager(
    max_queue_depth=CV_QUEUE_MAX,
    high_load_threshold=CV_HIGH_LOAD_THRESHOLD,
    max_frame_staleness_seconds=CV_MAX_STALENESS_SECONDS,
    concurrency_limit=CV_INFERENCE_CONCURRENCY,
)

FRAME_DIFF_LUMA_THRESHOLD = float(os.environ.get("FRAME_DIFF_LUMA_THRESHOLD", 10))
FRAME_DIFF_CONTRAST_THRESHOLD = float(os.environ.get("FRAME_DIFF_CONTRAST_THRESHOLD", 5))
FRAME_DIFF_MAE_THRESHOLD_PCT = float(os.environ.get("FRAME_DIFF_MAE_THRESHOLD_PCT", 2.0))
FRAME_DIFF_OSD_CROP_RATIO = float(os.environ.get("FRAME_DIFF_OSD_CROP_RATIO", 0.15))
FRAME_DIFF_HEARTBEAT = int(os.environ.get("FRAME_DIFF_HEARTBEAT", 10))
FRAME_DIFF_MAX_CAMERAS = int(os.environ.get("FRAME_DIFF_MAX_CAMERAS", 2048))


class FrameDiffGate:
    """Per-camera luma-diff skip gate (Issue #593 Tier C)."""

    def __init__(
        self,
        mae_threshold_pct: float = FRAME_DIFF_MAE_THRESHOLD_PCT,
        heartbeat: int = FRAME_DIFF_HEARTBEAT,
        max_cameras: int = FRAME_DIFF_MAX_CAMERAS,
    ) -> None:
        self._lock = threading.Lock()
        self._mae_threshold_pct = mae_threshold_pct
        self._heartbeat = heartbeat
        self._max_cameras = max(1, max_cameras)
        # Bounded: camera_id comes from an unauthenticated header, so an unbounded
        # map would let a client grow memory by varying the header.
        self._state: "OrderedDict[str, Tuple[np.ndarray, int, Optional[dict]]]" = OrderedDict()

    def _remember(
        self, camera_id: str, state: Tuple["np.ndarray", int, Optional[dict]]
    ) -> None:
        self._state[camera_id] = state
        self._state.move_to_end(camera_id)
        while len(self._state) > self._max_cameras:
            self._state.popitem(last=False)

    def check(
        self,
        camera_id: str,
        jpeg_bytes: bytes,
        regions: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[bool, Optional[dict]]:
        if not PIL_AVAILABLE:
            return False, None
        curr_gray = _jpeg_to_gray64(jpeg_bytes)
        if curr_gray is None:
            return False, None
        if is_blackout_or_fog(curr_gray, FRAME_DIFF_LUMA_THRESHOLD, FRAME_DIFF_CONTRAST_THRESHOLD):
            return False, None

        region_mask = _build_region_mask64(regions) if regions else None
        with self._lock:
            prev_state = self._state.get(camera_id)
            if prev_state is None:
                self._remember(camera_id, (curr_gray, 0, None))
                return False, None

            prev_gray, skip_count, cached = prev_state
            mae = compute_luma_diff(
                prev_gray, curr_gray, FRAME_DIFF_OSD_CROP_RATIO, region_mask
            )
            mae_pct = mae / 255.0 * 100.0
            if mae_pct >= self._mae_threshold_pct:
                self._remember(camera_id, (curr_gray, 0, cached))
                return False, None
            if skip_count >= self._heartbeat - 1:
                self._remember(camera_id, (curr_gray, 0, cached))
                return False, None

            self._remember(camera_id, (prev_gray, skip_count + 1, cached))
            if cached is None:
                return False, None
            return True, cached

    def record_verdict(self, camera_id: str, response: dict) -> None:
        if not PIL_AVAILABLE:
            return
        with self._lock:
            prev_state = self._state.get(camera_id)
            if prev_state is not None:
                gray, skip_count, _ = prev_state
                self._remember(camera_id, (gray, skip_count, response))


frame_diff_gate = FrameDiffGate()

DEFAULT_CORRIDOR_KEYWORDS: Tuple[str, ...] = (
    "cong_hoa",
    "cong-hoa",
    "vo_van_kiet",
    "vo-van-kiet",
    "dien_bien_phu",
    "dien-bien-phu",
    "truong_chinh",
    "truong-chinh",
    "xa_lo_ha_noi",
    "xa-lo-ha-noi",
    "corridor",
    "hotset",
    "arterial",
)


def is_corridor_request(
    camera_id: str,
    headers: Any,
    configured_corridors: Optional[Sequence[str]] = None,
) -> bool:
    """Determine whether an inference request is for an arterial corridor camera."""
    if headers:
        corridor_hdr = headers.get("X-Corridor")
        if corridor_hdr and corridor_hdr.strip().lower() not in ("0", "false", "no"):
            return True
        priority_hdr = (headers.get("X-Priority") or "").strip().lower()
        if priority_hdr in ("high", "critical", "corridor", "hotset", "1"):
            return True
        hotset_hdr = (headers.get("X-Hotset") or "").strip().lower()
        if hotset_hdr in ("true", "1", "yes"):
            return True

    cid = camera_id.lower().strip()
    if not cid:
        return False
    if configured_corridors:
        for corridor in configured_corridors:
            if corridor and corridor.lower() in cid:
                return True
    return any(keyword in cid for keyword in DEFAULT_CORRIDOR_KEYWORDS)


def parse_capture_timestamp(headers: Any) -> Optional[float]:
    """Extract and parse frame capture timestamp from request headers."""
    if not headers:
        return None
    raw_ts = (
        headers.get("X-Capture-Timestamp")
        or headers.get("X-Frame-Timestamp")
        or headers.get("X-OSD-Timestamp")
        or headers.get("X-Timestamp")
    )
    if not raw_ts:
        return None
    raw_ts = raw_ts.strip()
    try:
        return float(raw_ts)
    except ValueError:
        pass
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        return dt.timestamp()
    except Exception:
        return None


def decode_detections(
    output_data: Any,
    conf_threshold: float = CONF_THRESHOLD,
    iou_threshold: float = IOU_THRESHOLD,
) -> Tuple[Dict[str, int], List[float], List["np.ndarray"]]:
    """Decode a YOLOv8 detect head into the four-class taxonomy.

    Supported layouts: COCO 80-class (>= 84 channels), the 4-class Vietnamese
    detector (8 channels, rows 4-7 = motorcycle/car/bus/truck), and the legacy
    5-class DatapolisX head (9 channels, rows 4-7). A segmentation head (42
    channels) is not a serving contract and yields no detections.
    """
    counts = {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0}
    scores_kept: List[float] = []
    boxes_kept: List["np.ndarray"] = []

    if output_data is None or not hasattr(output_data, "shape"):
        return counts, scores_kept, boxes_kept

    data = output_data
    if data.ndim == 3:
        dim1, dim2 = int(data.shape[1]), int(data.shape[2])
        channel_counts = {8, 9, 42, 84, 85}
        if dim1 in channel_counts:
            data = data[0]
        elif dim2 in channel_counts:
            data = data[0].T
        elif dim1 < dim2:
            data = data[0]
        else:
            data = data[0].T
    if data.ndim != 2:
        return counts, scores_kept, boxes_kept

    channels = data.shape[0]
    if channels >= 84:
        class_rows = {"car": 6, "motorcycle": 7, "bus": 9, "truck": 11}
    elif channels == 8:
        class_rows = {"motorcycle": 4, "car": 5, "bus": 6, "truck": 7}
    elif channels == 9:
        class_rows = {"motorcycle": 4, "car": 5, "bus": 6, "truck": 7}
    else:
        return counts, scores_kept, boxes_kept

    for cls_name, row_idx in class_rows.items():
        if row_idx >= channels:
            continue
        scores = data[row_idx, :]
        valid = scores > conf_threshold
        if not np.any(valid):
            continue
        indices = np.where(valid)[0]
        candidate_boxes = np.column_stack(
            [
                data[0, indices],
                data[1, indices],
                data[2, indices],
                data[3, indices],
            ]
        )
        candidate_scores = scores[indices]
        keep = nms_cpu(candidate_boxes, candidate_scores, iou_thresh=iou_threshold)
        counts[cls_name] = len(keep)
        for k in keep:
            scores_kept.append(float(candidate_scores[k]))
            boxes_kept.append(candidate_boxes[k])
    return counts, scores_kept, boxes_kept


def compute_detector_coverage(
    boxes: Sequence["np.ndarray"],
    actual_w: int,
    actual_h: int,
    pad_x: int,
    pad_y: int,
) -> float:
    """Fraction of the unpadded frame covered by detected boxes."""
    content_w = max(1, actual_w - 2 * max(0, pad_x))
    content_h = max(1, actual_h - 2 * max(0, pad_y))
    covered = 0.0
    for box in boxes:
        try:
            cx, cy, w, h = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
        except (TypeError, ValueError, IndexError):
            continue
        if w <= 0 or h <= 0:
            continue
        x1 = max(0.0, cx - w / 2.0 - pad_x)
        y1 = max(0.0, cy - h / 2.0 - pad_y)
        x2 = min(float(content_w), cx + w / 2.0 - pad_x)
        y2 = min(float(content_h), cy + h / 2.0 - pad_y)
        covered += max(0.0, x2 - x1) * max(0.0, y2 - y1)
    return round(min(1.0, covered / float(content_w * content_h)), 3)


def classify_traffic(
    vehicles: int,
    mean_detection_score: float,
    thresholds: Optional[Dict[str, int]] = None,
    calibration: Optional[Sequence[Sequence[float]]] = None,
) -> Tuple[str, float]:
    """Map a detection count to traffic severity; zero detections is UNKNOWN.

    `thresholds` is the per-camera policy entry. Without one the engine falls back
    to the pre-P4 global boundaries, which is only reachable in the development
    `unconfigured` policy state.

    `calibration` is the isotonic score -> P(severity correct) map from the policy.
    A raw detection score is not a probability that the severity label is right, so
    the reported confidence is the mapped value; without a map it passes through.
    """
    if vehicles == 0:
        return "UNKNOWN", 0.0
    from serving_contract import classify_severity

    severity = classify_severity(vehicles, thresholds)
    if severity == "UNKNOWN":
        return "UNKNOWN", 0.0
    confidence = apply_confidence_calibration(
        max(0.0, min(0.99, mean_detection_score)), calibration
    )
    return severity, round(confidence, 2)


def model_tag_for(path: str, resolution: int) -> str:
    """Return the model identifier reported by /predict."""
    stem = os.path.splitext(os.path.basename(path))[0] if path else "yolov8n"
    if stem.endswith(f"_{resolution}"):
        return stem
    return f"{stem}_{resolution}"


class CVServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server with resilient socket disconnect handling."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def handle_error(self, request, client_address):
        exc_type, exc_val, _ = sys.exc_info()
        if exc_type in (BrokenPipeError, ConnectionResetError):
            logger.warning("Client %s disconnected abruptly: %s", client_address, exc_val)
            return
        super().handle_error(request, client_address)


class CVRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler for CV inference and health monitoring."""

    def _send_json(
        self,
        status_code: int,
        data: dict,
        extra_headers: Optional[Dict[str, str]] = None,
    ):
        try:
            # Every JSON response, including 4xx/5xx and pre-inference rejections,
            # states which policy answered. A client that got UNKNOWN must be able
            # to tell "camera not calibrated" from "policy missing".
            payload = dict(data)
            payload["policy_version"] = policy_version() or None
            payload["camera_policy_status"] = camera_policy_status
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for hdr_k, hdr_v in extra_headers.items():
                    self.send_header(hdr_k, hdr_v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError) as exc:
            logger.warning("Client disconnected before response could be sent: %s", exc)

    def _send_text(
        self,
        status_code: int,
        text: str,
        content_type: str = "text/plain; version=0.0.4; charset=utf-8",
    ):
        try:
            body = text.encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError) as exc:
            logger.warning("Client disconnected before response could be sent: %s", exc)

    def do_GET(self):
        if self.path in ("/healthz", "/health"):
            policy_degraded = camera_policy_status == "error"
            self._send_json(
                200,
                {
                    "status": "degraded" if policy_degraded else "healthy",
                    "service": "cv-engine",
                    "backend": "ort",
                    "model_loaded": compiled_model is not None,
                    "camera_policy_status": camera_policy_status,
                    "policy_version": policy_version() or None,
                    "cameras_allowlisted": len((camera_policy or {}).get("cameras") or {}),
                    "error": camera_policy_error or None,
                    "timestamp": int(time.time()),
                },
            )
            return

        if self.path == "/metrics":
            stats = queue_manager.stats()
            model_loaded_val = 1 if compiled_model is not None else 0
            downscale_val = 1 if stats.get("adaptive_downscale_active") else 0
            lines = [
                "# HELP cv_queue_active_inferences Currently executing inference slots.",
                "# TYPE cv_queue_active_inferences gauge",
                f"cv_queue_active_inferences {stats['active_inferences']}",
                "# HELP cv_queue_queued_inferences Requests currently waiting for an inference slot.",
                "# TYPE cv_queue_queued_inferences gauge",
                f"cv_queue_queued_inferences {stats['queued_inferences']}",
                "# HELP cv_queue_in_flight Total active plus queued inference requests.",
                "# TYPE cv_queue_in_flight gauge",
                f"cv_queue_in_flight {stats['total_in_flight']}",
                "# HELP cv_queue_max_depth Configured maximum queue depth before load shedding.",
                "# TYPE cv_queue_max_depth gauge",
                f"cv_queue_max_depth {stats['max_queue_depth']}",
                "# HELP cv_queue_concurrency_limit Configured concurrent inference slot limit.",
                "# TYPE cv_queue_concurrency_limit gauge",
                f"cv_queue_concurrency_limit {stats['concurrency_limit']}",
                "# HELP cv_queue_shed_total Cumulative requests rejected by load shedding or slot timeout.",
                "# TYPE cv_queue_shed_total counter",
                f"cv_queue_shed_total {stats['shed_count']}",
                "# HELP cv_queue_processed_total Cumulative inference requests completed.",
                "# TYPE cv_queue_processed_total counter",
                f"cv_queue_processed_total {stats['processed_count']}",
                "# HELP cv_adaptive_downscale_active Whether dynamic resolution downscaling is active.",
                "# TYPE cv_adaptive_downscale_active gauge",
                f"cv_adaptive_downscale_active {downscale_val}",
                "# HELP cv_model_loaded Whether a CV inference model is loaded (1) or in standby (0).",
                "# TYPE cv_model_loaded gauge",
                f"cv_model_loaded {model_loaded_val}",
                "",
            ]
            self._send_text(200, "\n".join(lines))
            return

        if self.path == "/info":
            intra_threads, inter_threads = resolve_ort_thread_counts()
            self._send_json(
                200,
                {
                    "service": "projectkv-cv-engine",
                    "version": "2.0.0",
                    "backend": "ort",
                    "providers": list(ort_providers),
                    "ort_intra_op_threads": intra_threads,
                    "ort_inter_op_threads": inter_threads,
                    "model_dir": MODEL_DIR,
                    "model_file": loaded_model_file or None,
                    "model_loaded": compiled_model is not None,
                    "resolution_mode": resolution_mode,
                    "input_shape": compiled_input_shape,
                    "queue_stats": queue_manager.stats(),
                    "camera_policy_file": camera_policy_path or None,
                    "camera_policy_status": camera_policy_status,
                    "camera_policy_error": camera_policy_error or None,
                    "policy_version": policy_version() or None,
                    "cameras_allowlisted": len((camera_policy or {}).get("cameras") or {}),
                },
            )
            return

        self._send_json(404, {"error": "not found"})

    def do_HEAD(self):
        try:
            if self.path in ("/healthz", "/info"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError) as exc:
            logger.warning("Client disconnected during HEAD request: %s", exc)

    def do_POST(self):
        if self.path not in ("/predict", "/analyze"):
            self._send_json(404, {"error": "not found"})
            return

        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            self._send_json(400, {"error": "empty request body"})
            return
        try:
            post_data = self.rfile.read(content_length)
        except (BrokenPipeError, ConnectionResetError) as exc:
            logger.warning("Client disconnected while reading request body: %s", exc)
            return

        start_t = time.perf_counter()
        camera_id = (self.headers.get("X-Camera-ID") or "").strip()
        is_corridor = is_corridor_request(camera_id, self.headers, CV_CORRIDOR_CAMERAS)

        allowed, camera_thresholds, policy_reason = evaluate_camera_policy(camera_id)
        if not allowed:
            logger.info(
                "policy: camera %s not served (reason=%s, policy=%s)",
                camera_id or "-",
                policy_reason,
                policy_version() or "none",
            )
            self._send_json(
                200,
                {
                    "schema_version": 2,
                    "status": "degraded",
                    "reason": policy_reason,
                    "camera_id": camera_id,
                    "policy_version": policy_version(),
                    "traffic_severity": "UNKNOWN",
                    "confidence": 0.0,
                    "vehicles_detected": 0,
                    "vehicle_counts": {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0},
                    "quality": {
                        "night": None,
                        "rain": None,
                        "blur": None,
                        "detector_coverage": 0.0,
                    },
                },
                extra_headers={"X-CV-Reject-Reason": policy_reason},
            )
            return

        capture_ts = parse_capture_timestamp(self.headers)
        if capture_ts is not None:
            age_seconds = time.time() - capture_ts
            if age_seconds > queue_manager.max_frame_staleness_seconds and not is_corridor:
                queue_manager.record_shed()
                logger.warning(
                    "Load shedding: dropped stale frame for camera %s (age=%.1fs > %.1fs)",
                    camera_id,
                    age_seconds,
                    queue_manager.max_frame_staleness_seconds,
                )
                self._send_json(
                    429,
                    {
                        "schema_version": 2,
                        "status": "shed",
                        "reason": "stale_frame_dropped",
                        "camera_id": camera_id,
                        "age_seconds": round(age_seconds, 2),
                    },
                    extra_headers={"X-CV-Reject-Reason": "stale_frame_dropped"},
                )
                return

        image_bytes, parsed_regions = _extract_image_and_regions(
            self.headers.get("Content-Type", ""), post_data
        )

        if PIL_AVAILABLE and camera_id:
            check_gray = _jpeg_to_gray64(image_bytes)
            if check_gray is not None and is_blackout_or_fog(
                check_gray, FRAME_DIFF_LUMA_THRESHOLD, FRAME_DIFF_CONTRAST_THRESHOLD
            ):
                logger.info(
                    "pre-filter: blackout/fog rejected frame for camera %s (luma=%.1f std=%.1f)",
                    camera_id,
                    float(check_gray.mean()),
                    float(check_gray.std()),
                )
                self._send_json(
                    200,
                    {
                        "schema_version": 2,
                        "status": "degraded",
                        "reason": "blackout_or_fog",
                        "camera_id": camera_id,
                        "traffic_severity": "UNKNOWN",
                        "confidence": 0.0,
                        "vehicles_detected": 0,
                        "vehicle_counts": {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0},
                        "quality": {
                            "night": float(check_gray.mean()) < NIGHT_LUMA_THRESHOLD,
                            "rain": None,
                            "blur": None,
                            "detector_coverage": 0.0,
                        },
                    },
                    extra_headers={"X-CV-Reject-Reason": "blackout_or_fog"},
                )
                return

        if camera_id and not is_corridor:
            skip, cached = frame_diff_gate.check(
                camera_id, image_bytes, regions=parsed_regions
            )
            # A cached verdict is only valid while the model that produced it is
            # still serving. In standby the honest answer is 503/no_model, not a
            # replay of a verdict from before the model went away.
            if skip and cached is not None and compiled_model is not None:
                logger.info(
                    "pre-filter: static scene skip for camera %s (reusing cached verdict)",
                    camera_id,
                )
                self._send_json(200, cached, extra_headers={"X-CV-Cache-Hit": "1"})
                return

        admitted, shed_reason = queue_manager.check_admissibility(is_corridor=is_corridor)
        if not admitted:
            logger.warning(
                "Load shedding: queue backpressure shed request for camera %s (queue_depth=%d)",
                camera_id,
                queue_manager.queue_depth,
            )
            self._send_json(
                429,
                {
                    "schema_version": 2,
                    "status": "shed",
                    "reason": shed_reason,
                    "camera_id": camera_id,
                    "queue_depth": queue_manager.queue_depth,
                },
                extra_headers={"X-CV-Reject-Reason": shed_reason},
            )
            return

        slot_acquired = queue_manager.acquire_slot(timeout=5.0)
        if not slot_acquired:
            logger.warning(
                "Load shedding: queue timeout acquiring inference slot for camera %s (queue_depth=%d)",
                camera_id,
                queue_manager.queue_depth,
            )
            self._send_json(
                503,
                {
                    "schema_version": 2,
                    "status": "shed",
                    "reason": "queue_timeout",
                    "camera_id": camera_id,
                    "queue_depth": queue_manager.queue_depth,
                },
                extra_headers={"X-CV-Reject-Reason": "queue_timeout"},
            )
            return

        try:
            self._process_predict(
                camera_id,
                is_corridor,
                post_data,
                start_t,
                image_bytes=image_bytes,
                regions=parsed_regions,
                thresholds=camera_thresholds,
            )
        finally:
            queue_manager.release_slot()

    def _process_predict(
        self,
        camera_id: str,
        is_corridor: bool,
        post_data: bytes,
        start_t: float,
        image_bytes: Optional[bytes] = None,
        regions: Optional[List[Dict[str, Any]]] = None,
        thresholds: Optional[Dict[str, int]] = None,
    ) -> None:
        if image_bytes is None or regions is None:
            parsed_bytes, parsed_regions = _extract_image_and_regions(
                self.headers.get("Content-Type", ""), post_data
            )
            if image_bytes is None:
                image_bytes = parsed_bytes
            if regions is None:
                regions = parsed_regions

        if compiled_model is not None and PIL_AVAILABLE:
            try:
                image = Image.open(BytesIO(image_bytes)).convert("RGB")
                quality = compute_quality(image)
                mode, model_shape = model_input_metadata(compiled_model)
                target_w, target_h = resolve_input_resolution(
                    self.headers.get("X-Target-Resolution"),
                    os.environ.get("CV_INPUT_RESOLUTION"),
                    model_shape,
                )
                actual_w, actual_h = resolve_feed_resolution(
                    target_w, target_h, mode, model_shape
                )

                if (
                    quality["blur"] is not None
                    and quality["blur"] >= BLUR_REJECT_THRESHOLD
                    and not quality["night"]
                ):
                    latency = (time.perf_counter() - start_t) * 1000
                    logger.info(
                        "pre-filter: flat/blurred frame rejected for camera %s (blur=%.3f)",
                        camera_id or "-",
                        quality["blur"],
                    )
                    self._send_json(
                        200,
                        {
                            "schema_version": 2,
                            "status": "degraded",
                            "reason": "low_quality_blur",
                            "camera_id": camera_id,
                            "model": model_tag_for(loaded_model_file, actual_w),
                            "input_resolution": [actual_w, actual_h],
                            "latency_ms": round(latency, 2),
                            "traffic_severity": "UNKNOWN",
                            "confidence": 0.0,
                            "vehicles_detected": 0,
                            "vehicle_counts": {
                                "motorcycle": 0,
                                "car": 0,
                                "bus": 0,
                                "truck": 0,
                            },
                            "quality": quality,
                        },
                        extra_headers={"X-CV-Reject-Reason": "low_quality_blur"},
                    )
                    return

                if regions:
                    image = apply_roi_mask(image, regions)
                if queue_manager.should_downscale() and mode == "dynamic":
                    target_w, target_h = 320, 320
                    actual_w, actual_h = 320, 320

                image_letterboxed, scale, pad_x, pad_y = letterbox(
                    image, target_size=(actual_w, actual_h)
                )
                input_tensor = (
                    np.expand_dims(
                        np.array(image_letterboxed).transpose((2, 0, 1)), axis=0
                    ).astype(np.float32)
                    / 255.0
                )

                infer_request = compiled_model.create_infer_request()
                results = infer_request.infer({0: input_tensor})
                output_data = None
                if isinstance(results, dict):
                    output_data = results.get(0)
                    if output_data is None:
                        vals = list(results.values())
                        output_data = vals[0] if vals else None
                elif hasattr(results, "__getitem__"):
                    try:
                        output_data = results[0]
                    except Exception:
                        output_data = None
                if output_data is None and results is not None:
                    output_data = results

                counts, scores, boxes = decode_detections(output_data)
                vehicles = sum(counts.values())
                mean_score = float(np.mean(scores)) if scores else 0.0
                severity, confidence = classify_traffic(
                    vehicles, mean_score, thresholds, severity_calibration()
                )
                quality["detector_coverage"] = compute_detector_coverage(
                    boxes, actual_w, actual_h, pad_x, pad_y
                )
                latency = (time.perf_counter() - start_t) * 1000

                payload = {
                    "schema_version": 2,
                    "status": "ok",
                    "policy_version": policy_version(),
                    "model": model_tag_for(loaded_model_file, actual_w),
                    "input_resolution": [actual_w, actual_h],
                    "latency_ms": round(latency, 2),
                    "traffic_severity": severity,
                    "confidence": confidence,
                    "vehicles_detected": vehicles,
                    "vehicle_counts": counts,
                    "quality": quality,
                }

                if camera_id and not is_corridor:
                    frame_diff_gate.record_verdict(camera_id, payload)

                logger.info(
                    "Predict completed: camera=%s status=200 latency_ms=%.1f queue_depth=%d "
                    "corridor=%s vehicles=%d severity=%s",
                    camera_id or "-",
                    latency,
                    queue_manager.queue_depth,
                    is_corridor,
                    vehicles,
                    severity,
                )
                self._send_json(200, payload)
                return
            except Exception as exc:
                logger.error("Inference execution error: %s", exc, exc_info=True)
                self._send_json(
                    500,
                    {
                        "schema_version": 2,
                        "status": "error",
                        "reason": "inference_failed",
                        "error": "inference failed",
                        "camera_id": camera_id,
                    },
                )
                return

        latency = (time.perf_counter() - start_t) * 1000
        self._send_json(
            503,
            {
                "schema_version": 2,
                "status": "standby",
                "source": "standby_dummy",
                "reason": "no_model",
                "confidence": 0.0,
                "latency_ms": round(latency, 2),
                "mode": "standby_ready",
                "note": "ORT CPU engine ready. Model weights mountable at runtime.",
            },
            extra_headers={"X-CV-Reject-Reason": "no_model"},
        )

    def log_message(self, format, *args):
        if len(args) > 0 and isinstance(args[0], str) and "/healthz" in args[0]:
            return
        super().log_message(format, *args)


def run():
    load_model()
    load_camera_policy()
    server_address = ("", PORT)
    httpd = CVServer(server_address, CVRequestHandler)
    logger.info("ProjectKV CV Engine (ORT CPU) running on port %d...", PORT)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down CV Engine...")
        httpd.server_close()


if __name__ == "__main__":
    run()
