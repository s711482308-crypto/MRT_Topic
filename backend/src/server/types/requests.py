"""Request data definitions. Computational modules do not import these models."""

from pydantic import BaseModel, Field, StrictInt, StrictStr


class StartRun(BaseModel):
    source_id: str = Field(min_length=32, max_length=32, pattern="^[a-f0-9]+$")
    confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    frame_stride: int = Field(default=2, ge=1, le=12)


class AddCamera(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    device: StrictInt | StrictStr
