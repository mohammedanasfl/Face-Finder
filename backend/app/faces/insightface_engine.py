"""The real face model: InsightFace "buffalo_l", run with ONNX Runtime on the CPU.

  * SCRFD finds faces and 5 landmarks (eyes, nose, mouth corners).
  * ArcFace lines each face up using the landmarks and produces 512 numbers.

The model's license allows non-commercial use only: fine for a portfolio project.
Download it once with `make models`.
"""

import warnings
from pathlib import Path

import numpy as np
import onnxruntime
from insightface.app import FaceAnalysis

from app.config import Settings
from app.faces.engine import DetectedFace, to_original_coordinates
from app.faces.images import DecodedImage

# InsightFace 0.7.3 calls a scikit-image method that is deprecated (see the
# scikit-image pin in pyproject.toml). The warning is about their code, not ours.
warnings.filterwarnings("ignore", category=FutureWarning, module="insightface")


class InsightFaceEngine:
    def __init__(self, settings: Settings) -> None:
        model_dir = (
            Path(settings.face_model_root).expanduser() / "models" / settings.face_model_name
        )
        if not model_dir.is_dir():
            # InsightFace would quietly download ~280 MB here. We'd rather fail
            # clearly and let you download it on purpose.
            raise RuntimeError(
                f"Face model not found in {model_dir}. Run `make models` to download it."
            )

        options = onnxruntime.SessionOptions()
        if settings.onnx_threads:
            options.intra_op_num_threads = settings.onnx_threads

        self.min_score = settings.face_min_score
        self.min_size = settings.face_min_size_px
        self.app = FaceAnalysis(
            name=settings.face_model_name,
            root=settings.face_model_root,
            allowed_modules=["detection", "recognition"],  # skip age/gender/landmark extras
            providers=["CPUExecutionProvider"],
            sess_options=options,
        )
        size = settings.face_detection_size
        self.app.prepare(ctx_id=-1, det_thresh=self.min_score, det_size=(size, size))

    def detect(self, image: DecodedImage) -> list[DetectedFace]:
        bgr = np.ascontiguousarray(image.pixels[:, :, ::-1])  # InsightFace expects BGR order
        faces = []
        for face in self.app.get(bgr):
            x1, y1, x2, y2 = to_original_coordinates(tuple(face.bbox), image)
            if min(x2 - x1, y2 - y1) < self.min_size or x2 <= x1 or y2 <= y1:
                continue
            faces.append(
                DetectedFace(
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    score=float(face.det_score),
                    embedding=face.normed_embedding.astype(np.float32),
                )
            )
        return faces
