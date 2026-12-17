from device_worker import format_default_channel_name, sanitize_id
from main import auto_number_duplicates, normalize_config


def test_sanitize_id_basic():
    assert sanitize_id("Camera 1!") == "camera_1"
    assert sanitize_id("  A B  ") == "a_b"
    assert sanitize_id("A__B") == "a_b"


def test_sanitize_id_empty_falls_back_to_cam():
    assert sanitize_id("") == "cam"
    assert sanitize_id("___") == "cam"


def test_format_default_channel_name():
    assert format_default_channel_name("Channel_3", 3) == "Канал 3"
    assert format_default_channel_name("Channel-2", 2) == "Канал 2"
    assert format_default_channel_name("Двор", 1) == "Двор"
    assert format_default_channel_name("", 5) == "Канал 5"


def test_auto_number_empty():
    items = []
    assert auto_number_duplicates(items, "cam", "Камера") is False
    assert items == []


def test_auto_number_fills_ids_and_titles():
    items = [{}, {}]
    assert auto_number_duplicates(items, "cam", "Камера") is True
    assert items[0]["id"] == "cam_1"
    assert items[0]["title"] == "Камера 1"
    assert items[1]["id"] == "cam_2"
    assert items[1]["title"] == "Камера 2"


def test_auto_number_keeps_custom_and_renumbers_dup():
    items = [{"id": "gate"}, {"id": "gate"}, {"id": "door", "title": "Дверь"}]
    assert auto_number_duplicates(items, "cam", "Камера") is True
    assert items[0]["id"] == "gate"
    assert items[1]["id"] == "cam_2"
    assert items[1]["title"] == "Камера 2"
    assert items[2]["id"] == "door"
    assert items[2]["title"] == "Дверь"


def test_normalize_config_noop():
    cfg = {
        "debug": False,
        "nvrs": [],
        "cameras": [],
        "snapshot_dir": "/tmp/snapshots",
        "snapshot_max_files": 500,
        "snapshot_on_event": False,
        "snapshot_cooldown": 10,
    }
    assert normalize_config(cfg) is False


def test_normalize_config_adds_snapshot_defaults():
    cfg = {"nvrs": [], "cameras": []}
    assert normalize_config(cfg) is True
    assert cfg["snapshot_dir"] == "/mnt/data/hikvision2wb/snapshots"
    assert cfg["snapshot_max_files"] == 500
    assert cfg["snapshot_on_event"] is False
    assert cfg["snapshot_cooldown"] == 10


def test_normalize_config_removes_nvr_channels():
    cfg = {"nvrs": [], "cameras": [], "nvr_channels": {"1": {}}}
    assert normalize_config(cfg) is True
    assert "nvr_channels" not in cfg


def test_normalize_config_adds_nvr_channel_defaults():
    cfg = {"nvrs": [{"channels": [{"channel": 1}]}]}
    assert normalize_config(cfg) is True
    ch = cfg["nvrs"][0]["channels"][0]
    assert ch["ctrl_anpr"] is False
    assert ch["ctrl_ptz"] is False
    assert ch["ctrl_ircut"] is False


def test_normalize_config_adds_camera_controls():
    cfg = {"cameras": [{"controls": {}}]}
    assert normalize_config(cfg) is True
    assert cfg["cameras"][0]["controls"]["anpr"] is False
    assert cfg["cameras"][0]["controls"]["ptz"] is False
