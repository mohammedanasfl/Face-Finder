"""Download the InsightFace face model once:  make models

The files (~280 MB) go to ~/.insightface/models/buffalo_l (FACE_MODEL_ROOT).
The model is licensed for non-commercial use only.
"""

from pathlib import Path

from insightface.utils.storage import ensure_available

from app.config import get_settings

settings = get_settings()
model_dir = ensure_available("models", settings.face_model_name, root=settings.face_model_root)
files = sorted(path.name for path in Path(model_dir).glob("*.onnx"))
print(f"Face model ready in {model_dir}: {', '.join(files)}")
