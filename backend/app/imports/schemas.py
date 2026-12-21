"""What the Drive import endpoints accept and return."""

import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.imports.models import ImportStatus

_FOLDER_URL = re.compile(r"/folders/([A-Za-z0-9_-]+)")
_FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]{10,200}$")


class DriveImportCreate(BaseModel):
    # Accepts either a folder link (https://drive.google.com/drive/folders/<id>?usp=...)
    # or just the id. The folder must be shared as "Anyone with the link".
    folder: str = Field(min_length=1, max_length=500)

    @field_validator("folder")
    @classmethod
    def extract_folder_id(cls, value: str) -> str:
        value = value.strip()
        match = _FOLDER_URL.search(value)
        folder_id = match.group(1) if match else value
        if not _FOLDER_ID.match(folder_id):
            raise ValueError("not a Google Drive folder link or folder id")
        return folder_id


class ImportJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: uuid.UUID
    drive_folder_id: str
    status: ImportStatus
    total_files: int | None
    imported_files: int
    last_error: str | None
    created_at: datetime
