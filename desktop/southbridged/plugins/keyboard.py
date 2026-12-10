from __future__ import annotations

import logging

from ..platform_io.keys import diff_typed, type_unicode
from ..protocol import Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.keyboard")


class KeyboardPlugin(Plugin):
    """Types the phone's text box onto the PC.

    The payload is the field's full text; only the difference from what was
    typed last travels to Windows, and `diff_typed` decides between backspaces
    and Unicode input, so any language the phone keyboard produces (Persian,
    English, emoji) lands in the focused control regardless of the PC layout.
    """

    name = "keyboard"
    msg_types = (int(MsgType.KEYSTROKES),)

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._last = ""
        self.typed_chars = 0

    def start(self) -> None:
        self._last = ""

    def handle_frame(self, frame: Frame, addr=None) -> None:
        text = frame.payload.decode("utf-8", "replace")
        backspaces, units = diff_typed(self._last, text)
        if backspaces or units:
            type_unicode(backspaces, units)
            self.typed_chars += len(units)
            log.info("typed back=%d chars=%d (field now %d)", backspaces, len(units), len(text))
        self._last = text
