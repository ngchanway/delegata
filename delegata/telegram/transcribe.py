"""Local English transcription via whisper.cpp. No cloud speech service."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from ..paths import PATHS
from .config import TelegramSettings, load_settings


class TranscribeError(RuntimeError):
    """The voice note could not be transcribed on this machine."""


def default_model_path() -> Path:
    return PATHS.home / "models" / "ggml-base.en.bin"


def resolve_whisper_bin(settings: TelegramSettings) -> Path:
    if settings.whisper_bin:
        path = Path(settings.whisper_bin).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return path
        raise TranscribeError(
            f"whisper.cpp binary is not executable: {path}. "
            "Build whisper-cli from ggml-org/whisper.cpp and set whisper_bin."
        )
    found = shutil.which("whisper-cli")
    if found:
        return Path(found)
    raise TranscribeError(
        "whisper.cpp is not installed. Build whisper-cli from "
        "https://github.com/ggml-org/whisper.cpp and put it on PATH, "
        "or set whisper_bin in telegram.yaml. Voice notes stay on this "
        "machine; Delegata does not call a cloud speech service."
    )


def resolve_model(settings: TelegramSettings) -> Path:
    raw = settings.whisper_model.strip()
    path = Path(raw).expanduser() if raw else default_model_path()
    if path.is_file():
        return path
    raise TranscribeError(
        "English whisper.cpp model not found at "
        f"{path}. Download ggml-base.en.bin from "
        "https://huggingface.co/ggerganov/whisper.cpp and save it there, "
        "or pass --whisper-model. The model file stays on this machine."
    )


def transcribe_file(audio: Path, settings: TelegramSettings | None = None) -> str:
    """Transcribe one audio file in English with whisper-cli."""
    settings = settings or load_settings()
    if settings.language != "en":
        raise TranscribeError("Only English voice notes are supported.")
    binary = resolve_whisper_bin(settings)
    model = resolve_model(settings)
    text = _run_whisper(binary, model, audio)
    if text is None and shutil.which("ffmpeg"):
        wav = audio.with_suffix(".wav")
        try:
            converted = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(audio),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(wav),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=180,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TranscribeError(
                f"ffmpeg failed to run: {type(exc).__name__}"
            ) from exc
        if converted.returncode == 0 and wav.is_file():
            text = _run_whisper(binary, model, wav)
    if not text:
        raise TranscribeError(
            "Could not transcribe that voice note. English only, "
            "using local whisper.cpp."
        )
    return text


def _run_whisper(binary: Path, model: Path, audio: Path) -> str | None:
    # -l en forces English. -nt / -np keep the transcript free of timestamps
    # and progress logs. The argument list is never passed through a shell.
    command = [
        str(binary),
        "-m",
        str(model),
        "-f",
        str(audio),
        "-l",
        "en",
        "-nt",
        "-np",
    ]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TranscribeError(
            f"whisper.cpp failed to run: {type(exc).__name__}"
        ) from exc
    if completed.returncode != 0:
        return None
    text = (completed.stdout or "").strip()
    return text or None
