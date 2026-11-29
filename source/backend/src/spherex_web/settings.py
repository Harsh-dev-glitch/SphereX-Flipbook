"""Project-local settings and validated web inputs."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Literal

import astropy.units as u
from astropy.coordinates import Angle, SkyCoord
from pydantic import BaseModel, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
CONFIG_PATH = BACKEND / "web-config.json"
CONFIG = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
CACHE_ROOT = Path(os.getenv("SPHEREX_CACHE_DIRECTORY", BACKEND / "data" / "web-cache")).expanduser().resolve()
CHANNELS_PATH = BACKEND / "channels.json"
PRESETS_PATH = BACKEND / "targets.json"


class SearchRequest(BaseModel):
    ra: float | str
    dec: float | str
    fov_arcmin: float = Field(default=6, ge=1, le=30)
    detector: int = Field(default=2, ge=1, le=6)
    channel: int = Field(default=9, ge=1, le=17)
    release: str = "current"
    deep: bool = False
    mode: Literal["channel", "detector_stack"] = "channel"
    max_frames: int = Field(default=12, ge=2, le=24)
    stack_days: int = Field(default=30, ge=1, le=180)
    subtract_zodi: bool = True
    mask_bad: bool = True
    refresh: bool = False

    @field_validator("release")
    @classmethod
    def valid_release(cls, value: str) -> str:
        if value not in CONFIG["releases"]:
            raise ValueError("Unknown release; choose a configured SPHEREx release.")
        return value

    @field_validator("ra", "dec", mode="before")
    @classmethod
    def reject_boolean(cls, value):
        if isinstance(value, bool):
            raise ValueError("A coordinate cannot be a boolean.")
        return value

    @model_validator(mode="after")
    def validate_coordinates(self):
        ra, dec = parse_coordinates(self.ra, self.dec)
        self.ra, self.dec = ra, dec
        return self

    @property
    def coordinates(self) -> SkyCoord:
        return SkyCoord(float(self.ra) * u.deg, float(self.dec) * u.deg, frame="icrs")

    @property
    def collections(self) -> list[str]:
        values = list(CONFIG["releases"][self.release]["collections"])
        if self.deep:
            values += [value + "_deep" for value in values]
        return values

    def scientific_key(self) -> dict:
        values = self.model_dump()
        values.pop("refresh")
        return values


def parse_coordinates(ra: float | str, dec: float | str) -> tuple[float, float]:
    """Bare numbers are degrees; explicit sexagesimal RA is in hours."""
    def angular(value, is_ra):
        if isinstance(value, bool):
            raise ValueError("Coordinates must be numeric or angular strings.")
        text = str(value).strip()
        if not text:
            raise ValueError("Enter both Right Ascension and declination.")
        try:
            return float(text)
        except ValueError:
            unit = u.hourangle if is_ra and (":" in text or "h" in text.lower() or " " in text) and "d" not in text.lower() else u.deg
            return float(Angle(text, unit=unit).to_value(u.deg))
    try:
        ra_deg, dec_deg = angular(ra, True), angular(dec, False)
        if not math.isfinite(ra_deg) or not math.isfinite(dec_deg):
            raise ValueError("Coordinates must be finite.")
        if not 0 <= ra_deg < 360:
            raise ValueError("RA must be at least 0 and less than 360 degrees.")
        if not -90 <= dec_deg <= 90:
            raise ValueError("Dec must be between −90 and +90 degrees.")
        return ra_deg, dec_deg
    except (TypeError, ValueError, u.UnitsError) as exc:
        raise ValueError(str(exc)) from exc


def channels() -> list[dict]:
    return json.loads(CHANNELS_PATH.read_text(encoding="utf-8"))["channels"]


def selected_channel(detector: int, channel: int) -> dict:
    return channels()[(detector - 1) * 17 + channel - 1]
