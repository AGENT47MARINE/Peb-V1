from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

_LOCAL_DSN = "postgresql://pebblin:pebblin@127.0.0.1:5433"
MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_PHOTO_PIXELS = 40_000_000


class Settings(BaseSettings):
    """Read from `PEBBLIN_*` environment variables, then `.env`. Every field has a default."""

    model_config = SettingsConfigDict(env_prefix="PEBBLIN_", env_file=".env", extra="ignore")

    database_url: str = f"{_LOCAL_DSN}/pebblin"
    test_database_url: str = f"{_LOCAL_DSN}/pebblin_test"
    data_dir: Path = Path("C:/dev/pebblin-data")
    ollama_url: str = "http://localhost:11434"
    # Placeholders from spec §8 until the Task 5 benchmark picks the models.
    model_agent: str = "qwen3:8b"
    model_editor: str = "mistral-nemo:12b"
    model_vlm: str = "qwen3-vl:4b"
    h3_resolution: int = 7
    dev_mode: bool = False
    drop_hour: int = 21
    drop_prep_hours: int = 2
    synthetic_mode: Literal["demo", "realistic"] = "demo"
    city_center: tuple[float, float] = (12.9716, 77.5946)  # (lat, lon), Bengaluru
    city_radius_km: float = 15
    premiere_line_seconds: float = 3.5
    invite_seconds: int = 60
    p50_turn_seconds: float = 6.0
    max_photo_bytes: int = MAX_PHOTO_BYTES  # per uploaded photo
    max_photo_pixels: int = MAX_PHOTO_PIXELS  # width times height
