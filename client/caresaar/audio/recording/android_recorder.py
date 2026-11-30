"""Asynchronous Android microphone capture to a private WAV file."""

from pathlib import Path
from uuid import uuid4

from flet_audio_recorder import (  # type: ignore[import-untyped]
    AudioEncoder,
    AudioRecorder,
    AudioRecorderConfiguration,
)

from caresaar.audio.upload.uploader import LocalAudioValidation, validate_local_audio
from caresaar.core.error.errors import ClientError, ErrorKind


class AndroidWavRecorder:
    def __init__(self, service: AudioRecorder, storage_dir: Path) -> None:
        self._service = service
        self._storage_dir = storage_dir
        self._path: Path | None = None
        self._active = False

    async def request_permission(self) -> bool:
        return bool(await self._service.has_permission())

    async def start(self) -> None:
        await self.discard()
        self._storage_dir.mkdir(parents=True, exist_ok=True)
        self._path = self._storage_dir / f"consult_{uuid4().hex}.wav"
        self._active = True
        started = await self._service.start_recording(
            output_path=str(self._path),
            configuration=AudioRecorderConfiguration(
                encoder=AudioEncoder.WAV,
                sample_rate=16000,
                channels=1,
            ),
        )
        if not started:
            raise ClientError(ErrorKind.UNAVAILABLE, "Could not start the Android recorder.")

    async def stop(self) -> LocalAudioValidation:
        if not self._active or self._path is None:
            raise ClientError(ErrorKind.VALIDATION, "No active recording to stop.")
        await self._service.stop_recording()
        self._active = False
        return validate_local_audio(self._path)

    async def discard(self) -> None:
        if self._active:
            try:
                await self._service.cancel_recording()
            except (RuntimeError, TimeoutError):
                await self._service.stop_recording()
            self._active = False
        if self._path is not None:
            self._path.unlink(missing_ok=True)
            self._path = None
