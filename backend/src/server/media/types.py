"""Signaling data accepted at the media transport boundary."""

from typing import Literal

from pydantic import BaseModel, Field


class MediaOffer(BaseModel):
    sdp: str = Field(min_length=1, max_length=1_000_000)
    type: Literal["offer"]
