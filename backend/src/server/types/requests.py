"""Request data definitions. Computational modules do not import these models."""

from typing import Annotated, Any

from pydantic import BaseModel, Field, StrictInt, StrictStr


class RunOptions(BaseModel):
    confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    frame_stride: int = Field(default=2, ge=1, le=12)


class StartRun(RunOptions):
    source_id: str = Field(min_length=32, max_length=32, pattern="^[a-f0-9]+$")


class StartTrackingGroup(RunOptions):
    source_ids: list[StrictStr] = Field(min_length=2, max_length=4)


class StartAnalysisBatch(RunOptions):
    source_ids: list[Annotated[StrictStr, Field(min_length=32, max_length=32, pattern="^[a-f0-9]+$")]] = Field(min_length=1)


class ReplacePipeline(BaseModel):
    configuration: dict[str, Any]
    revision: str = Field(min_length=64, max_length=64, pattern="^[a-f0-9]+$")


class AddCamera(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    device: StrictInt | StrictStr
