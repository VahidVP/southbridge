from __future__ import annotations

from abc import ABC, abstractmethod

from ..protocol import Frame


class Plugin(ABC):
    name: str = "plugin"
    channels: tuple[int, ...] = ()

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.frames_handled = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled

    @abstractmethod
    def handle_frame(self, frame: Frame, addr=None) -> None:
        ...

    def handle_tunnel(self, kind: str, payload: bytes) -> None:
        pass

    def tick(self, now: float) -> None:
        pass
