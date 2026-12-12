"""Response and request models, mirroring openapi.yaml. They grow with each endpoint."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

ChangeType = Literal["first_version", "column_added", "column_removed", "column_renamed", "type_widened", "other"]


class Health(BaseModel):
    status: Literal["ok"]


class VersionSummary(BaseModel):
    version: int
    change_type: ChangeType
    created_at: datetime


class VersionList(BaseModel):
    dataset: str
    versions: list[VersionSummary]
