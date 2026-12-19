from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class InfoRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    expand_playlist: bool = False


class BatchInfoRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=100)


class FormatOption(BaseModel):
    height: Optional[int] = None
    label: str
    quality_badge: str = ""
    fps: Optional[float] = None
    filesize_approx: Optional[int] = None
    codec_hint: str = ""
    is_best: bool = False


class AudioBitrateOption(BaseModel):
    bitrate: int
    label: str
    description: str
    filesize_approx: Optional[int] = None


class PlaylistEntry(BaseModel):
    index: int
    id: str
    title: str
    url: str
    duration: Optional[float] = None
    duration_string: str = ""
    thumbnail: Optional[str] = None
    channel: str = ""


class VideoInfoResponse(BaseModel):
    type: Literal["video", "playlist"]
    id: str
    title: str
    url: str
    channel: str = ""
    duration: Optional[float] = None
    duration_string: str = ""
    view_count: Optional[int] = None
    upload_date: Optional[str] = None
    thumbnail: Optional[str] = None
    has_playlist_param: bool = False
    playlist_url: Optional[str] = None
    video_formats: list[FormatOption] = Field(default_factory=list)
    audio_bitrates: list[AudioBitrateOption] = Field(default_factory=list)
    playlist_count: int = 0
    entries: list[PlaylistEntry] = Field(default_factory=list)


class DownloadItemRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    title: Optional[str] = None
    thumbnail: Optional[str] = None
    duration_string: Optional[str] = None
    format_type: Literal["mp4", "mp3"] = "mp4"
    resolution: Optional[int] = None
    audio_bitrate: int = 192


class BatchDownloadRequest(BaseModel):
    items: list[DownloadItemRequest] = Field(..., min_length=1, max_length=200)
    batch_name: Optional[str] = None


class BatchErrorItem(BaseModel):
    url: str
    error: str


class BatchInfoResponse(BaseModel):
    videos: list[VideoInfoResponse]
    errors: list[BatchErrorItem]
