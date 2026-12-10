from __future__ import annotations

from southbridged.plugins.volume import VolumePlugin
from southbridged.protocol import Channel, Frame, MsgType


class FakeEndpoint:
    def __init__(self) -> None:
        self.master = 0.68
        self.mute = False

    def GetMasterVolumeLevelScalar(self) -> float:
        return self.master

    def GetMute(self) -> int:
        return int(self.mute)

    def SetMasterVolumeLevelScalar(self, value: float, _ex) -> None:
        self.master = value

    def SetMute(self, value: int, _ex) -> None:
        self.mute = bool(value)


class FakeSessionVolume:
    def __init__(self) -> None:
        self.vol = 1.0
        self.mute = False

    def GetMasterVolume(self) -> float:
        return self.vol

    def GetMute(self) -> int:
        return int(self.mute)

    def SetMasterVolume(self, value: float, _ex) -> None:
        self.vol = value

    def SetMute(self, value: int, _ex) -> None:
        self.mute = bool(value)


def _plugin(monkeypatch) -> tuple[VolumePlugin, FakeEndpoint, FakeSessionVolume]:
    plugin = VolumePlugin(enabled=True)
    endpoint = FakeEndpoint()
    session = FakeSessionVolume()
    monkeypatch.setattr(plugin, "_endpoint_volume", lambda: endpoint)
    monkeypatch.setattr(plugin, "_sessions", lambda: [(7, "chrome.exe", session)])
    return plugin, endpoint, session


def _frame(payload: bytes) -> Frame:
    return Frame(msg_type=int(MsgType.VOLUME_SET), channel=int(Channel.CONTROL), payload=payload)


def test_app_mute_leaves_master_alone(monkeypatch) -> None:
    plugin, endpoint, session = _plugin(monkeypatch)
    plugin.handle_frame(_frame(b'{"pid": 7, "mute": true}'))
    assert session.mute is True
    assert endpoint.mute is False


def test_app_unmute_leaves_master_alone(monkeypatch) -> None:
    plugin, endpoint, session = _plugin(monkeypatch)
    endpoint.mute = True
    session.mute = True
    plugin.handle_frame(_frame(b'{"pid": 7, "mute": false}'))
    assert session.mute is False
    assert endpoint.mute is True


def test_master_mute_skips_sessions(monkeypatch) -> None:
    plugin, endpoint, session = _plugin(monkeypatch)
    plugin.handle_frame(_frame(b'{"mute": true}'))
    assert endpoint.mute is True
    assert session.mute is False


def test_master_volume(monkeypatch) -> None:
    plugin, endpoint, session = _plugin(monkeypatch)
    plugin.handle_frame(_frame(b'{"master": 0.33}'))
    assert abs(endpoint.master - 0.33) < 1e-6
    assert session.vol == 1.0


def test_app_volume_leaves_master_alone(monkeypatch) -> None:
    plugin, endpoint, session = _plugin(monkeypatch)
    plugin.handle_frame(_frame(b'{"pid": 7, "vol": 0.42}'))
    assert abs(session.vol - 0.42) < 1e-6
    assert abs(endpoint.master - 0.68) < 1e-6


def test_bad_payload_is_ignored(monkeypatch) -> None:
    plugin, endpoint, _session = _plugin(monkeypatch)
    plugin.handle_frame(_frame(b"not json"))
    assert endpoint.mute is False
    assert abs(endpoint.master - 0.68) < 1e-6
