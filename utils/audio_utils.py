import subprocess
import logging
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

def mulaw_to_ogg(input_bytes: bytes, output_path: Path) -> Optional[Path]:
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-f", "mulaw", "-ar", "8000", "-ac", "1",
             "-i", "pipe:0", "-c:a", "libvorbis", "-q:a", "4", str(output_path)],
            input=input_bytes, capture_output=True,
        )
        if result.returncode == 0:
            return output_path
    except FileNotFoundError:
        log.error("ffmpeg not found")
    return None
