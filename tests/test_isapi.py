import asyncio

from isapi_client import IsapiClient, strip_ns


def test_strip_ns_removes_namespace():
    xml = b'<root xmlns="http://example.com"><a><b>v</b></a></root>'
    root = strip_ns(xml)
    assert root.tag == "root"
    assert root.findtext("a/b") == "v"


def test_get_device_info_parses_fields(monkeypatch):
    client = IsapiClient("1.2.3.4", 80, "u", "p")
    xml = (
        b'<DeviceInfo xmlns="http://example.com">'
        b"<model>DS-7608</model>"
        b"<firmwareVersion>4.0</firmwareVersion>"
        b"<serialNumber>SN1</serialNumber>"
        b"<ipChannelNum>8</ipChannelNum>"
        b"</DeviceInfo>"
    )

    async def fake_get_xml(path):
        return strip_ns(xml)

    monkeypatch.setattr(client, "get_xml", fake_get_xml)
    info = asyncio.run(client.get_device_info())
    assert info["model"] == "DS-7608"
    assert info["ip_channels"] == "8"


def test_get_nvr_channels_unreachable_returns_none(monkeypatch):
    client = IsapiClient("1.2.3.4", 80, "u", "p")

    async def fake_info():
        return {}

    monkeypatch.setattr(client, "get_device_info", fake_info)
    assert asyncio.run(client.get_nvr_channels()) is None


def test_get_nvr_channels_reachable(monkeypatch):
    client = IsapiClient("1.2.3.4", 80, "u", "p")

    async def fake_info():
        return {"ip_channels": "2", "analog_channels": "0"}

    async def fake_xml(path):
        return None

    async def fake_status():
        return {1: True, 2: False}

    monkeypatch.setattr(client, "get_device_info", fake_info)
    monkeypatch.setattr(client, "get_xml", fake_xml)
    monkeypatch.setattr(client, "get_nvr_channels_status", fake_status)

    channels = asyncio.run(client.get_nvr_channels())
    assert len(channels) == 2
    assert channels[0]["id"] == 1
    assert channels[0]["online"] is True
    assert channels[1]["id"] == 2
    assert channels[1]["online"] is False
