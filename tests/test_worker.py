import asyncio
import os

from device_worker import HikvisionDeviceWorker


class FakeMqtt:
    def __init__(self):
        self.values = {}

    def create_device(self, dev_id, title):
        pass

    def create_control(self, *args, **kwargs):
        pass

    def remove_control(self, dev_id, ctrl_id):
        pass

    def remove_controls_by_prefixes(self, dev_id, prefixes, keep_ids=None):
        pass

    def set_value(self, dev_id, ctrl_id, value):
        self.values[(dev_id, ctrl_id)] = value


class FakeIsapi:
    def __init__(self, reachable=True, channels=None):
        self.reachable = reachable
        self.channels = channels if channels is not None else []

    async def get_nvr_channels(self):
        return self.channels if self.reachable else None

    async def check_reachable(self):
        return self.reachable

    async def get_osd_lines(self, channel):
        return []

    async def get_io_outputs(self):
        return None

    async def get_anpr_plates(self, channel, after_pic_name):
        return None

    async def get_snapshot(self, channel):
        return None

    async def close(self):
        pass


def make_worker(isapi=None, cfg=None):
    cfg = cfg or {"id": "cam_1", "host": "1.2.3.4", "username": "admin", "password": "p"}
    w = HikvisionDeviceWorker(cfg, FakeMqtt())
    w.isapi = isapi if isapi is not None else FakeIsapi()
    w.channel_devices = {1: "hik_cam_1"}
    w.channel_hold_times = {1: 5}
    w.channel_analytics_enabled = {1: True}
    w.channel_anpr_enabled = {1: False}
    return w


def process(worker, xml):
    async def go():
        worker._process_event_xml(xml)
        tasks = list(worker.reset_tasks.values())
        worker.reset_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(go())


def test_vmd_human():
    w = make_worker()
    xml = (
        b'<EventNotificationAlert><eventType>VMD</eventType>'
        b'<eventState>active</eventState><channelID>1</channelID>'
        b'<targetType>human</targetType></EventNotificationAlert>'
    )
    process(w, xml)
    assert w.mqtt.values[("hik_cam_1", "motion")] == "1"
    assert w.mqtt.values[("hik_cam_1", "motion_human")] == "1"
    assert ("hik_cam_1", "motion_vehicle") not in w.mqtt.values


def test_line_detection_vehicle():
    w = make_worker()
    xml = (
        b'<EventNotificationAlert><eventType>linedetection</eventType>'
        b'<eventState>active</eventState><channelID>1</channelID>'
        b'<regionID>2</regionID><targetType>vehicle</targetType></EventNotificationAlert>'
    )
    process(w, xml)
    assert w.mqtt.values[("hik_cam_1", "line_2")] == "1"
    assert w.mqtt.values[("hik_cam_1", "line_2_vehicle")] == "1"


def test_field_zone_tamper_io():
    w = make_worker()
    process(
        w,
        b'<EventNotificationAlert><eventType>fielddetection</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID><regionID>1</regionID></EventNotificationAlert>',
    )
    process(
        w,
        b'<EventNotificationAlert><eventType>tamperdetection</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID></EventNotificationAlert>',
    )
    process(
        w,
        b'<EventNotificationAlert><eventType>IO</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID><inputIOPortID>3</inputIOPortID></EventNotificationAlert>',
    )
    assert w.mqtt.values[("hik_cam_1", "zone_1")] == "1"
    assert w.mqtt.values[("hik_cam_1", "tamper")] == "1"
    assert w.mqtt.values[("hik_cam_1", "alarm_in_3")] == "1"


def test_region_entrance_exit():
    w = make_worker()
    process(
        w,
        b'<EventNotificationAlert><eventType>regionEntrance</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID><regionID>1</regionID></EventNotificationAlert>',
    )
    process(
        w,
        b'<EventNotificationAlert><eventType>regionExiting</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID><regionID>1</regionID></EventNotificationAlert>',
    )
    assert w.mqtt.values[("hik_cam_1", "region_in_1")] == "1"
    assert w.mqtt.values[("hik_cam_1", "region_out_1")] == "1"


def test_anpr_event_publishes_plate():
    w = make_worker()
    w.channel_anpr_enabled[1] = True
    xml = (
        b'<EventNotificationAlert><eventType>ANPR</eventType>'
        b'<eventState>active</eventState><channelID>1</channelID>'
        b'<licensePlate>\xd0\x90123\xd0\x92\xd0\xa177</licensePlate>'
        b'<direction>forward</direction></EventNotificationAlert>'
    )
    process(w, xml)
    assert w.mqtt.values[("hik_cam_1", "plate_number")] == "А123ВС77"
    assert w.mqtt.values[("hik_cam_1", "plate_direction")] == "Въезд"
    assert w.mqtt.values[("hik_cam_1", "plate_detected")] == "1"


def test_inactive_event_ignored():
    w = make_worker()
    xml = (
        b'<EventNotificationAlert><eventType>VMD</eventType>'
        b'<eventState>inactive</eventState><channelID>1</channelID></EventNotificationAlert>'
    )
    process(w, xml)
    assert ("hik_cam_1", "motion") not in w.mqtt.values


def test_videoloss_inactive_ignored():
    w = make_worker()
    xml = (
        b'<EventNotificationAlert><eventType>videoloss</eventType>'
        b'<eventState>inactive</eventState><channelID>1</channelID></EventNotificationAlert>'
    )
    process(w, xml)
    assert ("hik_cam_1", "motion") not in w.mqtt.values


def test_discover_nvr_unreachable_no_config():
    cfg = {"id": "nvr_1", "mode": "nvr", "host": "1.2.3.4", "username": "admin", "password": "p"}
    w = HikvisionDeviceWorker(cfg, FakeMqtt())
    w.isapi = FakeIsapi(reachable=False)
    result = asyncio.run(w.discover_and_setup())
    assert result == []
    assert w.channel_devices == {}


def test_discover_nvr_first_setup():
    cfg = {"id": "nvr_1", "mode": "nvr", "host": "1.2.3.4", "username": "admin", "password": "p"}
    w = HikvisionDeviceWorker(cfg, FakeMqtt())
    w.isapi = FakeIsapi(
        reachable=True,
        channels=[
            {"id": 1, "name": "Channel_1", "model": "", "online": True},
            {"id": 2, "name": "Channel_2", "model": "", "online": False},
        ],
    )
    result = asyncio.run(w.discover_and_setup())
    assert len(result) == 2
    assert [c["channel"] for c in result] == [1, 2]
    assert 1 in w.channel_devices
    assert 2 not in w.channel_devices  # offline channel is disabled


def test_discover_nvr_adds_new_channel_on_reconcile():
    cfg = {
        "id": "nvr_1",
        "mode": "nvr",
        "host": "1.2.3.4",
        "username": "admin",
        "password": "p",
        "channels": [{"channel": 1, "enabled": True, "name": "Камера", "hold_time": 5}],
    }
    w = HikvisionDeviceWorker(cfg, FakeMqtt())
    w.isapi = FakeIsapi(
        reachable=True,
        channels=[
            {"id": 1, "name": "Camera_1", "model": "", "online": True},
            {"id": 2, "name": "Camera_2", "model": "", "online": True},
        ],
    )
    result = asyncio.run(w.discover_and_setup())
    assert [c["channel"] for c in result] == [1, 2]
    assert 1 in w.channel_devices
    assert 2 in w.channel_devices


def test_discover_camera_reachable():
    cfg = {
        "id": "cam_1",
        "mode": "camera",
        "host": "1.2.3.4",
        "username": "admin",
        "password": "p",
        "controls": {},
    }
    w = HikvisionDeviceWorker(cfg, FakeMqtt())
    w.isapi = FakeIsapi(reachable=True)
    result = asyncio.run(w.discover_and_setup())
    assert result == []
    assert w.channel_devices == {1: "hik_cam_1"}
    assert w.channel_online_state[1] is True


def test_snapshot_write_saves_file(tmp_path):
    class SnapshotIsapi(FakeIsapi):
        async def get_snapshot(self, channel):
            return b"\xff\xd8\xff" + b"fakejpeg"

    w = make_worker()
    w.isapi = SnapshotIsapi()
    w.cfg["snapshot_dir"] = str(tmp_path)

    async def go():
        await w._handle_snapshot_write("hik_cam_1", 1, "1")

    asyncio.run(go())

    assert w.mqtt.values[("hik_cam_1", "snapshot")] == "0"
    path = w.mqtt.values[("hik_cam_1", "snapshot_path")]
    assert path and path.startswith(str(tmp_path))
    assert open(path, "rb").read() == b"\xff\xd8\xff" + b"fakejpeg"
    assert w.mqtt.values[("hik_cam_1", "snapshot_status")] == "Снимок сохранён"


def test_snapshot_write_failure(tmp_path):
    w = make_worker()  # FakeIsapi.get_snapshot returns None
    w.cfg["snapshot_dir"] = str(tmp_path)

    async def go():
        await w._handle_snapshot_write("hik_cam_1", 1, "1")

    asyncio.run(go())

    assert w.mqtt.values[("hik_cam_1", "snapshot_status")] == "Ошибка: не удалось получить снимок"


def test_motion_alias_and_person_target():
    w = make_worker()
    xml = (
        b'<EventNotificationAlert><eventType>motionDetection</eventType>'
        b'<eventState>active</eventState><channelID>1</channelID>'
        b'<targetType>person</targetType></EventNotificationAlert>'
    )
    process(w, xml)
    assert w.mqtt.values[("hik_cam_1", "motion")] == "1"
    assert w.mqtt.values[("hik_cam_1", "motion_human")] == "1"


def test_animal_target():
    w = make_worker()
    xml = (
        b'<EventNotificationAlert><eventType>VMD</eventType>'
        b'<eventState>active</eventState><channelID>1</channelID>'
        b'<targetType>zoology</targetType></EventNotificationAlert>'
    )
    process(w, xml)
    assert w.mqtt.values[("hik_cam_1", "motion")] == "1"
    assert w.mqtt.values[("hik_cam_1", "motion_animal")] == "1"
    assert ("hik_cam_1", "motion_human") not in w.mqtt.values


def test_duration_event_wraps_real_event():
    w = make_worker()
    xml = (
        b'<EventNotificationAlert><eventType>duration</eventType>'
        b'<eventState>active</eventState><channelID>1</channelID><regionID>1</regionID>'
        b'<DurationList><Duration><relationEvent>fielddetection</relationEvent></Duration></DurationList>'
        b'</EventNotificationAlert>'
    )
    process(w, xml)
    assert w.mqtt.values[("hik_cam_1", "zone_1")] == "1"


def test_new_event_types():
    w = make_worker()
    process(
        w,
        b'<EventNotificationAlert><eventType>faceDetection</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID></EventNotificationAlert>',
    )
    process(
        w,
        b'<EventNotificationAlert><eventType>audioException</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID></EventNotificationAlert>',
    )
    process(
        w,
        b'<EventNotificationAlert><eventType>sceneChangeDetection</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID></EventNotificationAlert>',
    )
    process(
        w,
        b'<EventNotificationAlert><eventType>defocus</eventType><eventState>active</eventState>'
        b'<channelID>1</channelID></EventNotificationAlert>',
    )
    assert w.mqtt.values[("hik_cam_1", "face_detected")] == "1"
    assert w.mqtt.values[("hik_cam_1", "audio_alarm")] == "1"
    assert w.mqtt.values[("hik_cam_1", "scene_change")] == "1"
    assert w.mqtt.values[("hik_cam_1", "defocus")] == "1"


def test_snapshot_retention(tmp_path):
    w = make_worker()
    w.cfg["snapshot_dir"] = str(tmp_path)
    w.cfg["snapshot_max_files"] = 2
    for i in range(3):
        path = w._save_snapshot_file("hik_cam_1", f"img{i}".encode())
        assert path is not None
    files = [f for f in os.listdir(tmp_path) if f.endswith(".jpg")]
    assert len(files) == 2


def test_auto_snapshot_on_event(tmp_path):
    class SnapshotIsapi(FakeIsapi):
        async def get_snapshot(self, channel):
            return b"\xff\xd8\xff" + b"auto"

    w = make_worker()
    w.isapi = SnapshotIsapi()
    w.cfg["snapshot_dir"] = str(tmp_path)
    w.snapshot_on_event = True
    w.snapshot_cooldown = 0

    async def go():
        w._process_event_xml(
            b'<EventNotificationAlert><eventType>VMD</eventType><eventState>active</eventState>'
            b'<channelID>1</channelID></EventNotificationAlert>'
        )
        for t in list(w.reset_tasks.values()):
            t.cancel()
        if w._snapshot_tasks:
            await asyncio.gather(*list(w._snapshot_tasks), return_exceptions=True)

    asyncio.run(go())
    path = w.mqtt.values[("hik_cam_1", "snapshot_path")]
    assert path and path.startswith(str(tmp_path))
    assert w.mqtt.values[("hik_cam_1", "snapshot_status")] == "Снимок сохранён"
