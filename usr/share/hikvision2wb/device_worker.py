import asyncio
import logging
import os
import re
import time
from collections import OrderedDict
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple
import httpx

from isapi_client import IsapiClient, strip_ns
from mqtt_client import WbMqttClient

log = logging.getLogger("hikvision2wb.worker")
ANPR_INITIAL_PIC_NAME = "202001301301320000"
DEFAULT_SNAPSHOT_DIR = "/mnt/data/hikvision2wb/snapshots"
DEFAULT_SNAPSHOT_MAX_FILES = 500

# Алиасы eventType из ISAPI-документации Hikvision: разные прошивки отдают одно
# и то же событие под разными именами. Приводим их к каноническим значениям.
EVENT_TYPE_ALIASES = {
    "motiondetection": "vmd",
    "shelteralarm": "tamper",
    "tamperdetection": "tamper",
    "facedetection": "face",
    "facecapture": "face",
    "facesnap": "face",
    "defocusdetection": "defocus",
    "audioexception": "audio",
    "audiodetection": "audio",
    "scenechangedetection": "scenechange",
    "vehicledetection": "anpr",
}


def canonical_event_type(raw: str) -> str:
    """Приводит eventType к каноническому имени с учётом алиасов прошивок."""
    key = (raw or "").strip().lower()
    return EVENT_TYPE_ALIASES.get(key, key)


ANALYTICS_EVENT_TYPES = frozenset({
    "vmd", "linedetection", "fielddetection", "regionentrance", "regionexiting",
    "tamper", "face", "audio", "scenechange", "defocus", "io",
})


def sanitize_id(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower())
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "cam"


def format_default_channel_name(raw_name: str, cid: int) -> str:
    clean = raw_name.strip()
    m = re.match(r"^Channel[_\s-]*(\d+)$", clean, flags=re.IGNORECASE)
    if m:
        return f"Канал {m.group(1)}"
    return clean or f"Канал {cid}"


class HikvisionDeviceWorker:
    def __init__(self, cfg: dict, mqtt_client: WbMqttClient):
        self.cfg = cfg
        self.mqtt = mqtt_client
        self.isapi = IsapiClient(
            host=cfg["host"],
            port=cfg.get("port", 80),
            username=cfg["username"],
            password=cfg["password"],
            use_https=cfg.get("use_https", False),
        )
        self.mode = cfg.get("mode", "camera")
        self.default_hold_time = int(cfg.get("hold_time", 5))

        self.channel_devices: Dict[int, str] = {}
        self.channel_online_state: Dict[int, bool] = {}
        self._stream_online = False
        self.anpr_poll_channels: Set[int] = set()
        self.anpr_cursors: Dict[int, str] = {}
        self.anpr_seen: Dict[int, OrderedDict] = {}
        self.channel_analytics_enabled: Dict[int, bool] = {}
        self.channel_anpr_enabled: Dict[int, bool] = {}
        self.channel_hold_times: Dict[int, int] = {}

        self.created_controls: Set[Tuple[str, str]] = set()
        self.reset_tasks: Dict[Tuple[str, str], asyncio.Task] = {}
        self.snapshot_on_event = bool(cfg.get("snapshot_on_event", False))
        self.snapshot_cooldown = int(cfg.get("snapshot_cooldown", 10))
        self._last_snapshot_ts: Dict[int, float] = {}
        self._snapshot_tasks: Set[asyncio.Task] = set()

    async def discover_and_setup(self) -> List[dict]:
        base_id = f"hik_{sanitize_id(self.cfg['id'])}"
        base_title = self.cfg.get("title") or self.cfg["id"]

        if self.mode == "nvr":
            live_channels = await self.isapi.get_nvr_channels()
            nvr_reachable = live_channels is not None
            live_map = {int(c["id"]): c for c in live_channels} if live_channels else {}

            configured_list = list(self.cfg.get("channels") or [])
            channels_changed = False

            if not nvr_reachable:
                if not configured_list:
                    log.warning(
                        "[%s] Регистратор недоступен — каналы не определены. "
                        "Сохраните конфигурацию повторно, когда он будет онлайн.",
                        base_id,
                    )
                    return []
                log.warning(
                    "[%s] Регистратор недоступен — использую ранее сохранённые каналы (офлайн).",
                    base_id,
                )

            # Добавляем в конфиг новые каналы, появившиеся на регистраторе,
            # и заполняем список каналов при первом запуске.
            if nvr_reachable:
                known_ids = {int(item.get("channel", 1)) for item in configured_list}
                for cid in sorted(live_map):
                    if cid in known_ids:
                        continue
                    ch = live_map[cid]
                    item = {
                        "channel": cid,
                        "enabled": bool(ch.get("online", True)),
                        "name": format_default_channel_name(str(ch.get("name")), cid),
                        "hold_time": 5,
                        "ctrl_analytics": True,
                        "ctrl_anpr": False,
                        "ctrl_ptz": False,
                        "ctrl_osd_1": True,
                        "ctrl_osd_2": False,
                        "ctrl_ircut": False,
                        "ctrl_snapshot": False,
                    }
                    configured_list.append(item)
                    channels_changed = True
                    known_ids.add(cid)
                    log.info("[%s] Обнаружен новый канал %s: %s", base_id, cid, item["name"])

            for item in configured_list:
                ch_id = int(item.get("channel", 1))
                is_enabled = item.get("enabled", True)
                raw_name = (item.get("name") or f"Канал {ch_id}").strip()

                wb_dev_id = f"{base_id}_ch{ch_id}"
                if not is_enabled:
                    log.info("[%s] Канал %s (%s) отключён — пропускаем", base_id, ch_id, raw_name)
                    continue

                wb_title = f"{base_title}: {raw_name} (Канал {ch_id})"
                live_info = live_map.get(ch_id, {})
                ch_online = bool(live_info.get("online", False)) if nvr_reachable else False

                self.channel_devices[ch_id] = wb_dev_id
                self.channel_online_state[ch_id] = ch_online
                self.channel_hold_times[ch_id] = int(item.get("hold_time", 5))

                ctrls_cfg = {
                    "analytics": item.get("ctrl_analytics", True),
                    "anpr": item.get("ctrl_anpr", False),
                    "ptz": item.get("ctrl_ptz", False),
                    "osd_1": item.get("ctrl_osd_1", True),
                    "osd_2": item.get("ctrl_osd_2", False),
                    "io": False,
                    "ircut": item.get("ctrl_ircut", False),
                    "snapshot": item.get("ctrl_snapshot", False),
                }
                self.channel_analytics_enabled[ch_id] = ctrls_cfg["analytics"]
                self.channel_anpr_enabled[ch_id] = ctrls_cfg["anpr"]

                await self._init_wb_unit(
                    wb_dev_id,
                    wb_title,
                    channel=ch_id,
                    ctrls_cfg=ctrls_cfg,
                    initial_online=ch_online,
                )

            return configured_list if channels_changed else []

        else:
            ch_id = int(self.cfg.get("channel", 1))
            initial_online = await self.isapi.check_reachable()
            if not initial_online:
                log.warning("[%s] Камера недоступна при запуске — помечаем офлайн", base_id)
            self.channel_devices[ch_id] = base_id
            self.channel_online_state[ch_id] = initial_online
            self.channel_hold_times[ch_id] = self.default_hold_time

            raw_ctrls = self.cfg.get("controls", {})
            ctrls_cfg = {
                "analytics": raw_ctrls.get("analytics", True),
                "anpr": raw_ctrls.get("anpr", False),
                "ptz": raw_ctrls.get("ptz", False),
                "osd_1": raw_ctrls.get("osd_1", True),
                "osd_2": raw_ctrls.get("osd_2", False),
                "io": raw_ctrls.get("io", False),
                "ircut": raw_ctrls.get("ircut", False),
                "snapshot": raw_ctrls.get("snapshot", False),
            }
            self.channel_analytics_enabled[ch_id] = ctrls_cfg["analytics"]
            self.channel_anpr_enabled[ch_id] = ctrls_cfg["anpr"]

            await self._init_wb_unit(
                base_id,
                base_title,
                channel=ch_id,
                ctrls_cfg=ctrls_cfg,
                initial_online=initial_online,
            )
            return []

    async def run_stream(self):
        if not self.channel_devices:
            log.info("[%s] Нет активных каналов для прослушивания потока", self.cfg["id"])
            return
        background_tasks = []
        if self.mode == "nvr":
            background_tasks.append(asyncio.create_task(self._nvr_channel_status_loop()))
        if self.anpr_poll_channels:
            background_tasks.append(asyncio.create_task(self._anpr_poll_loop()))
        try:
            await self._stream_loop()
        finally:
            for task in background_tasks:
                task.cancel()
            if background_tasks:
                await asyncio.gather(*background_tasks, return_exceptions=True)

    async def stop(self):
        for task in self.reset_tasks.values():
            task.cancel()
        for task in list(self._snapshot_tasks):
            task.cancel()
        await self.isapi.close()

    async def _init_wb_unit(
        self, wb_dev_id: str, wb_title: str, channel: int, ctrls_cfg: dict, initial_online: bool = False
    ):
        self.mqtt.create_device(wb_dev_id, wb_title)
        self.mqtt.create_control(
            wb_dev_id, "online", "Связь", "switch", readonly=True, order=1, initial_value="1" if initial_online else "0"
        )

        order = 10
        if ctrls_cfg.get("analytics", True):
            self._ensure_sensor(wb_dev_id, "motion", "Движение (VMD)", order)
            order += 1
        else:
            self.mqtt.remove_controls_by_prefixes(
                wb_dev_id,
                ("motion", "line_", "zone_", "region_in_", "region_out_", "tamper", "alarm_in_",
                 "face_detected", "audio_alarm", "scene_change", "defocus"),
            )

        if ctrls_cfg.get("anpr", False):
            self._ensure_sensor(wb_dev_id, "plate_detected", "Фиксация автономера", order)
            order += 1
            self.mqtt.create_control(
                wb_dev_id, "plate_number", "Номер автомобиля", "text", readonly=True, order=order, initial_value=""
            )
            order += 1
            self.mqtt.create_control(
                wb_dev_id, "plate_direction", "Направление авто", "text", readonly=True, order=order, initial_value=""
            )
            order += 1
            anpr_text_controls = (
                ("plate_capture_time", "Время распознавания"),
                ("plate_country", "Страна номера"),
                ("plate_lane", "Полоса"),
                ("plate_pic_name", "Имя снимка ANPR"),
                ("plate_match_result", "Результат сопоставления"),
            )
            for ctrl_id, title in anpr_text_controls:
                self.mqtt.create_control(
                    wb_dev_id,
                    ctrl_id,
                    title,
                    ctrl_type="text",
                    readonly=True,
                    order=order,
                    initial_value="",
                )
                order += 1
            await self._initialize_anpr_poll(channel)
        else:
            self.mqtt.remove_control(wb_dev_id, "plate_detected")
            self.mqtt.remove_control(wb_dev_id, "plate_number")
            self.mqtt.remove_control(wb_dev_id, "plate_direction")
            for ctrl_id in (
                "plate_capture_time",
                "plate_country",
                "plate_lane",
                "plate_pic_name",
                "plate_match_result",
            ):
                self.mqtt.remove_control(wb_dev_id, ctrl_id)

        need_osd_1 = ctrls_cfg.get("osd_1", True)
        need_osd_2 = ctrls_cfg.get("osd_2", False)

        existing_map = {}
        if need_osd_1 or need_osd_2:
            existing_osd = await self.isapi.get_osd_lines(channel)
            existing_map = {item["id"]: item["text"] for item in existing_osd}

        for line_num, enabled_flag in ((1, need_osd_1), (2, need_osd_2)):
            ctrl_id = f"osd_text_{line_num}"
            if enabled_flag:
                init_val = existing_map.get(line_num, "")
                self.mqtt.create_control(
                    wb_dev_id,
                    ctrl_id,
                    f"OSD текст (строка {line_num})",
                    ctrl_type="text",
                    readonly=False,
                    order=order,
                    initial_value=init_val,
                    on_command=lambda val, d=wb_dev_id, c=channel, l=line_num, cid=ctrl_id: asyncio.create_task(
                        self._handle_osd_write(d, c, l, cid, val)
                    ),
                )
                order += 1
            else:
                self.mqtt.remove_control(wb_dev_id, ctrl_id)

        if ctrls_cfg.get("io", False):
            outputs = await self.isapi.get_io_outputs()
            if outputs is not None:
                active_relays = {f"relay_{out_id}" for out_id in outputs}
                self.mqtt.remove_controls_by_prefixes(wb_dev_id, ("relay_",), keep_ids=active_relays)
                for out_id in outputs:
                    ctrl_id = f"relay_{out_id}"
                    self.mqtt.create_control(
                        wb_dev_id,
                        ctrl_id,
                        f"Тревожный выход {out_id}",
                        ctrl_type="switch",
                        readonly=False,
                        order=order,
                        initial_value="0",
                        on_command=lambda val, d=wb_dev_id, oid=out_id, cid=ctrl_id: asyncio.create_task(
                            self._handle_io_write(d, oid, cid, val)
                        ),
                    )
                    order += 1
        else:
            self.mqtt.remove_controls_by_prefixes(wb_dev_id, ("relay_",))

        if ctrls_cfg.get("ircut", False):
            self.mqtt.create_control(
                wb_dev_id,
                "ir_mode",
                "Режим ИК (авто / день / ночь)",
                ctrl_type="text",
                readonly=False,
                order=order,
                initial_value="auto",
                on_command=lambda val, d=wb_dev_id, c=channel: asyncio.create_task(
                    self._handle_ircut_write(d, c, val)
                ),
            )
            order += 1
            self.mqtt.create_control(
                wb_dev_id,
                "ir_status",
                "Статус ИК-команды",
                ctrl_type="text",
                readonly=True,
                order=order,
                initial_value="Готов",
            )
        else:
            self.mqtt.remove_control(wb_dev_id, "ir_mode")
            self.mqtt.remove_control(wb_dev_id, "ir_status")

        if ctrls_cfg.get("ptz", False):
            self.mqtt.create_control(
                wb_dev_id,
                "ptz_preset",
                "Вызвать PTZ-пресет (запишите номер)",
                ctrl_type="text",
                readonly=False,
                order=order,
                initial_value="0",
                on_command=lambda val, d=wb_dev_id, c=channel: asyncio.create_task(
                    self._handle_ptz_preset_write(d, c, val)
                ),
            )
            order += 1
            self.mqtt.create_control(
                wb_dev_id,
                "ptz_status",
                "Статус PTZ-команды",
                ctrl_type="text",
                readonly=True,
                order=order,
                initial_value="Готов",
            )
        else:
            self.mqtt.remove_control(wb_dev_id, "ptz_preset")
            self.mqtt.remove_control(wb_dev_id, "ptz_status")

        if ctrls_cfg.get("snapshot", False) or self.snapshot_on_event:
            self.mqtt.create_control(
                wb_dev_id,
                "snapshot",
                "Сделать снимок",
                ctrl_type="switch",
                readonly=False,
                order=order,
                initial_value="0",
                on_command=lambda val, d=wb_dev_id, c=channel: asyncio.create_task(
                    self._handle_snapshot_write(d, c, val)
                ),
            )
            order += 1
            self.mqtt.create_control(
                wb_dev_id, "snapshot_path", "Путь к снимку", "text", readonly=True, order=order, initial_value=""
            )
            order += 1
            self.mqtt.create_control(
                wb_dev_id, "snapshot_status", "Статус снимка", "text", readonly=True, order=order, initial_value="Готов"
            )
        else:
            self.mqtt.remove_control(wb_dev_id, "snapshot")
            self.mqtt.remove_control(wb_dev_id, "snapshot_path")
            self.mqtt.remove_control(wb_dev_id, "snapshot_status")

    def _ensure_sensor(self, wb_dev_id: str, ctrl_id: str, title: str, order: int = 50):
        key = (wb_dev_id, ctrl_id)
        if key not in self.created_controls:
            self.mqtt.create_control(wb_dev_id, ctrl_id, title, "switch", readonly=True, order=order, initial_value="0")
            self.created_controls.add(key)

    def _trigger_sensor(self, wb_dev_id: str, ctrl_id: str, title: str, hold_sec: int):
        self._ensure_sensor(wb_dev_id, ctrl_id, title)
        self.mqtt.set_value(wb_dev_id, ctrl_id, "1")

        key = (wb_dev_id, ctrl_id)
        old_task = self.reset_tasks.get(key)
        if old_task and not old_task.done():
            old_task.cancel()

        self.reset_tasks[key] = asyncio.create_task(self._auto_reset(wb_dev_id, ctrl_id, hold_sec))

    async def _auto_reset(self, wb_dev_id: str, ctrl_id: str, hold_sec: int):
        try:
            await asyncio.sleep(hold_sec)
            self.mqtt.set_value(wb_dev_id, ctrl_id, "0")
        except asyncio.CancelledError:
            pass

    async def _handle_osd_write(self, wb_dev_id: str, channel: int, line_num: int, ctrl_id: str, text: str):
        ok = await self.isapi.set_osd_text(channel, line_num, text)
        if ok:
            self.mqtt.set_value(wb_dev_id, ctrl_id, text)
            log.info("[%s] OSD строка %s обновлена: %r", wb_dev_id, line_num, text)
        else:
            log.warning("[%s] OSD строка %s: не удалось обновить текст", wb_dev_id, line_num)

    async def _handle_io_write(self, wb_dev_id: str, out_id: int, ctrl_id: str, val: str):
        state = str(val).strip() in ("1", "true", "on")
        ok = await self.isapi.trigger_io_output(out_id, state)
        if ok:
            self.mqtt.set_value(wb_dev_id, ctrl_id, "1" if state else "0")
        else:
            self.mqtt.set_value(wb_dev_id, ctrl_id, "0" if state else "1")
            log.warning("[%s] Реле %s: не удалось переключить", wb_dev_id, out_id)

    async def _handle_ircut_write(self, wb_dev_id: str, channel: int, val: str):
        mode = str(val).strip().lower()
        if mode not in ("auto", "day", "night"):
            self.mqtt.set_value(wb_dev_id, "ir_status", f"Недопустимый режим: {val!r}")
            return
        if await self.isapi.set_ircut_mode(channel, mode):
            self.mqtt.set_value(wb_dev_id, "ir_mode", mode)
            self.mqtt.set_value(wb_dev_id, "ir_status", f"Режим {mode} применён")
        else:
            self.mqtt.set_value(wb_dev_id, "ir_status", f"Ошибка применения режима {mode}")
            log.warning("[%s] ИК: не удалось применить режим %s", wb_dev_id, mode)

    async def _handle_ptz_preset_write(self, wb_dev_id: str, channel: int, val: str):
        try:
            preset_id = int(str(val).strip())
            if preset_id < 1:
                raise ValueError
        except (TypeError, ValueError):
            self.mqtt.set_value(wb_dev_id, "ptz_status", "Укажите положительный номер пресета")
            self.mqtt.set_value(wb_dev_id, "ptz_preset", "0")
            return

        self.mqtt.set_value(wb_dev_id, "ptz_status", f"Отправка пресета {preset_id}…")
        ok, response_detail = await self.isapi.goto_ptz_preset(channel, preset_id)
        self.mqtt.set_value(wb_dev_id, "ptz_preset", "0")
        if ok:
            self.mqtt.set_value(
                wb_dev_id,
                "ptz_status",
                f"Канал {channel}, пресет {preset_id}: запрос принят ({response_detail})",
            )
            log.info("[%s] PTZ: канал %s, пресет %s: %s", wb_dev_id, channel, preset_id, response_detail)
        else:
            self.mqtt.set_value(
                wb_dev_id,
                "ptz_status",
                f"Канал {channel}, пресет {preset_id}: ошибка ({response_detail})",
            )
            log.warning("[%s] PTZ: канал %s, пресет %s: %s", wb_dev_id, channel, preset_id, response_detail)

    async def _handle_snapshot_write(self, wb_dev_id: str, channel: int, val: str):
        if str(val).strip() not in ("1", "true", "on"):
            return
        await self._capture_snapshot(wb_dev_id, channel, manual=True)

    async def _capture_snapshot(self, wb_dev_id: str, channel: int, manual: bool):
        if manual:
            self.mqtt.set_value(wb_dev_id, "snapshot", "0")
        self.mqtt.set_value(wb_dev_id, "snapshot_status", "Сохранение снимка…")
        data = await self.isapi.get_snapshot(channel)
        if not data:
            self.mqtt.set_value(wb_dev_id, "snapshot_status", "Ошибка: не удалось получить снимок")
            log.warning("[%s] Снимок: не удалось получить кадр с канала %s", wb_dev_id, channel)
            return
        path = await asyncio.to_thread(self._save_snapshot_file, wb_dev_id, data)
        if path:
            self.mqtt.set_value(wb_dev_id, "snapshot_path", path)
            self.mqtt.set_value(wb_dev_id, "snapshot_status", "Снимок сохранён")
            log.info("[%s] Снимок сохранён: %s", wb_dev_id, path)
        else:
            self.mqtt.set_value(wb_dev_id, "snapshot_status", "Ошибка сохранения файла")

    def _maybe_auto_snapshot(self, ch_id: int, wb_dev_id: str):
        if not self.snapshot_on_event:
            return
        now = time.monotonic()
        if now - self._last_snapshot_ts.get(ch_id, 0) < self.snapshot_cooldown:
            return
        self._last_snapshot_ts[ch_id] = now
        task = asyncio.create_task(self._capture_snapshot(wb_dev_id, ch_id, manual=False))
        self._snapshot_tasks.add(task)
        task.add_done_callback(self._snapshot_tasks.discard)

    def _save_snapshot_file(self, wb_dev_id: str, data: bytes) -> Optional[str]:
        snap_dir = self.cfg.get("snapshot_dir", DEFAULT_SNAPSHOT_DIR)
        try:
            os.makedirs(snap_dir, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            path = os.path.join(snap_dir, f"{sanitize_id(wb_dev_id)}_{timestamp}.jpg")
            with open(path, "wb") as f:
                f.write(data)
            self._enforce_snapshot_retention(snap_dir)
            return path
        except Exception as e:
            log.error("[%s] Не удалось сохранить снимок: %s", wb_dev_id, e)
            return None

    def _enforce_snapshot_retention(self, snap_dir: str):
        """Удаляет самые старые снимки сверх лимита snapshot_max_files."""
        max_files = int(self.cfg.get("snapshot_max_files", DEFAULT_SNAPSHOT_MAX_FILES))
        if max_files <= 0:
            return
        try:
            files = sorted(
                (os.path.join(snap_dir, name) for name in os.listdir(snap_dir) if name.lower().endswith(".jpg")),
                key=os.path.getmtime,
            )
            for path in files[:-max_files]:
                os.remove(path)
                log.debug("Удалён старый снимок: %s", path)
        except Exception as e:
            log.debug("Не удалось почистить старые снимки: %s", e)

    async def _initialize_anpr_poll(self, channel: int):
        records = await self.isapi.get_anpr_plates(channel, ANPR_INITIAL_PIC_NAME)
        if records is None:
            log.debug("[%s] ANPR list API недоступен на канале %s; используем alertStream", self.cfg["id"], channel)
            return

        pic_names = [self._record_text(record, "picName") for record in records]
        pic_names = [pic_name for pic_name in pic_names if pic_name]
        cursor = max(pic_names, key=self._pic_name_key) if pic_names else ANPR_INITIAL_PIC_NAME
        self.anpr_poll_channels.add(channel)
        self.anpr_cursors[channel] = cursor
        log.info("[%s] ANPR list API включён для канала %s", self.cfg["id"], channel)

    async def _anpr_poll_loop(self):
        while True:
            for channel in sorted(self.anpr_poll_channels):
                wb_dev_id = self.channel_devices.get(channel)
                if not wb_dev_id:
                    continue

                cursor = self.anpr_cursors.get(channel, ANPR_INITIAL_PIC_NAME)
                records = await self.isapi.get_anpr_plates(channel, cursor)
                if records is None:
                    continue

                records.sort(key=lambda record: self._pic_name_key(self._record_text(record, "picName")))
                newest_pic_name = cursor
                for record in records:
                    pic_name = self._record_text(record, "picName")
                    if not pic_name or self._pic_name_key(pic_name) <= self._pic_name_key(cursor):
                        continue
                    self._publish_anpr_record(
                        wb_dev_id,
                        channel,
                        record,
                        self.channel_hold_times.get(channel, self.default_hold_time),
                    )
                    if self._pic_name_key(pic_name) > self._pic_name_key(newest_pic_name):
                        newest_pic_name = pic_name

                self.anpr_cursors[channel] = newest_pic_name

            await asyncio.sleep(3)

    @staticmethod
    def _record_text(record: dict, *names: str) -> str:
        wanted = {name.lower() for name in names}
        for key, value in record.items():
            if key.lower() in wanted and value is not None:
                text = str(value).strip()
                if text:
                    return text
        return ""

    @staticmethod
    def _pic_name_key(pic_name: str):
        value = str(pic_name).strip()
        if value.isdigit():
            return (1, int(value))
        return (0, value)

    def _mark_anpr_seen(self, channel: int, plate: str, pic_name: str, capture_time: str) -> bool:
        # alertStream and the traffic-list API may describe the same capture
        # with different fields. Keep both identifiers as aliases so one
        # source does not pulse the sensor again after the other source.
        signatures = []
        if pic_name:
            signatures.append(f"pic:{pic_name}")
        if plate and capture_time:
            signatures.append(f"time:{plate}|{capture_time}")
        if not signatures:
            return False

        seen = self.anpr_seen.setdefault(channel, OrderedDict())
        duplicate = any(signature in seen for signature in signatures)
        for signature in signatures:
            seen[signature] = None
            seen.move_to_end(signature)
        while len(seen) > 512:
            seen.popitem(last=False)
        return duplicate

    def _publish_anpr_record(self, wb_dev_id: str, channel: int, record: dict, hold_sec: int):
        plate = self._record_text(record, "plateNumber", "licensePlate", "originalLicensePlate")
        if not plate or plate.lower() in ("unknown", "none", "noplate"):
            return

        raw_direction = self._record_text(record, "direction").lower()
        direction_map = {"forward": "Въезд", "reverse": "Выезд", "approach": "Приближение", "away": "Удаление"}
        direction = direction_map.get(raw_direction, raw_direction)
        capture_time = self._record_text(record, "captureTime", "dateTime")
        pic_name = self._record_text(record, "picName", "pictureName")

        self.mqtt.set_value(wb_dev_id, "plate_number", plate)
        self.mqtt.set_value(wb_dev_id, "plate_direction", direction)
        self.mqtt.set_value(wb_dev_id, "plate_capture_time", capture_time)
        self.mqtt.set_value(wb_dev_id, "plate_country", self._record_text(record, "country", "plateCountry"))
        self.mqtt.set_value(wb_dev_id, "plate_lane", self._record_text(record, "laneNo", "laneNumber", "line"))
        self.mqtt.set_value(wb_dev_id, "plate_pic_name", pic_name)
        self.mqtt.set_value(wb_dev_id, "plate_match_result", self._record_text(record, "matchingResult"))

        if not self._mark_anpr_seen(channel, plate, pic_name, capture_time):
            self._trigger_sensor(wb_dev_id, "plate_detected", "Фиксация автономера", hold_sec)

    def _set_all_online(self, is_online: bool):
        self._stream_online = is_online
        for ch_id, wb_dev_id in self.channel_devices.items():
            ch_ok = is_online and self.channel_online_state.get(ch_id, True)
            self.mqtt.set_value(wb_dev_id, "online", "1" if ch_ok else "0")

    async def _nvr_channel_status_loop(self):
        while True:
            await asyncio.sleep(30)
            try:
                statuses = await self.isapi.get_nvr_channels_status()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug("[%s] Не удалось обновить статусы каналов NVR: %s", self.cfg["id"], e)
                continue

            for ch_id, is_online in statuses.items():
                wb_dev_id = self.channel_devices.get(ch_id)
                if not wb_dev_id:
                    continue
                self.channel_online_state[ch_id] = is_online
                visible_online = self._stream_online and is_online
                self.mqtt.set_value(wb_dev_id, "online", "1" if visible_online else "0")

    async def _stream_loop(self):
        url = f"{self.isapi.base_url}/ISAPI/Event/notification/alertStream"
        while True:
            try:
                async with httpx.AsyncClient(auth=self.isapi.auth, verify=False, timeout=None) as client:
                    async with client.stream("GET", url) as resp:
                        if resp.status_code != 200:
                            log.warning("[%s] alertStream HTTP %s, повтор через 10 сек", self.cfg["id"], resp.status_code)
                            self._set_all_online(False)
                            await asyncio.sleep(10)
                            continue

                        log.info("[%s] Подключено к alertStream", self.cfg["id"])
                        self._set_all_online(True)

                        boundary = b"--boundary"
                        ct = resp.headers.get("Content-Type", "")
                        if "boundary=" in ct:
                            b_str = ct.split("boundary=")[-1].strip().strip('"')
                            boundary = (b_str if b_str.startswith("--") else f"--{b_str}").encode("utf-8")

                        buffer = b""
                        async for chunk in resp.aiter_bytes():
                            buffer += chunk
                            while boundary in buffer:
                                part, buffer = buffer.split(boundary, 1)
                                if b"xml" in part[:200].lower():
                                    h_end = part.find(b"\r\n\r\n")
                                    if h_end == -1:
                                        h_end = part.find(b"\n\n")
                                    if h_end != -1:
                                        self._process_event_xml(part[h_end:].strip())
            except asyncio.CancelledError:
                self._set_all_online(False)
                break
            except Exception as e:
                log.warning("[%s] Обрыв потока (%s), переподключение через 5 сек", self.cfg["id"], e)
                self._set_all_online(False)
                await asyncio.sleep(5)

    def _process_event_xml(self, xml_raw: bytes):
        try:
            root = strip_ns(xml_raw)
        except Exception:
            return

        ev_state = root.findtext("eventState", default="")
        ev_type = canonical_event_type(root.findtext("eventType", default=""))

        # duration-событие оборачивает реальное событие в relationEvent.
        if ev_type == "duration":
            ev_type = canonical_event_type(root.findtext(".//DurationList/Duration/relationEvent", default=""))

        if ev_type == "videoloss" and ev_state == "inactive":
            return
        if ev_state != "active":
            return

        ch_raw = root.findtext("channelID") or root.findtext("dynChannelID") or "1"
        try:
            ch_id = int(ch_raw)
        except ValueError:
            ch_id = 1

        wb_dev_id = self.channel_devices.get(ch_id)
        if not wb_dev_id:
            return

        hold_sec = self.channel_hold_times.get(ch_id, self.default_hold_time)

        # Обработка распознавания автономеров (ANPR / vehicleDetection)
        if ev_type == "anpr" and self.channel_anpr_enabled.get(ch_id, False):
            plate = self._event_text(root, ".//licensePlate", ".//originalLicensePlate", ".//plateNumber")
            if plate and plate.lower() not in ("unknown", "none", "noplate"):
                record = {
                    "plateNumber": plate,
                    "direction": self._event_text(root, ".//direction"),
                    "captureTime": self._event_text(root, ".//captureTime", ".//dateTime"),
                    "country": self._event_text(root, ".//country", ".//plateCountry"),
                    "laneNo": self._event_text(root, ".//laneNo", ".//laneNumber", ".//line"),
                    "picName": self._event_text(root, ".//picName", ".//pictureName"),
                    "matchingResult": self._event_text(root, ".//matchingResult"),
                }
                self._publish_anpr_record(wb_dev_id, ch_id, record, hold_sec)
                log.info("[%s] Распознан автономер: %s", wb_dev_id, plate)
                self._maybe_auto_snapshot(ch_id, wb_dev_id)
            return

        if not self.channel_analytics_enabled.get(ch_id, False):
            return

        reg_id = root.findtext(".//regionID") or "1"
        targets = self._target_kinds(root)

        if self.snapshot_on_event and ev_type in ANALYTICS_EVENT_TYPES:
            self._maybe_auto_snapshot(ch_id, wb_dev_id)

        if ev_type == "vmd":
            self._trigger_classified(wb_dev_id, "motion", "Движение (VMD)", targets, hold_sec)

        elif ev_type == "linedetection":
            self._trigger_classified(wb_dev_id, f"line_{reg_id}", f"Пересечение линии {reg_id}", targets, hold_sec)

        elif ev_type == "fielddetection":
            self._trigger_classified(wb_dev_id, f"zone_{reg_id}", f"Вторжение в зону {reg_id}", targets, hold_sec)

        elif ev_type == "regionentrance":
            self._trigger_classified(wb_dev_id, f"region_in_{reg_id}", f"Вход в регион {reg_id}", targets, hold_sec)

        elif ev_type == "regionexiting":
            self._trigger_classified(wb_dev_id, f"region_out_{reg_id}", f"Выход из региона {reg_id}", targets, hold_sec)

        elif ev_type == "tamper":
            self._trigger_sensor(wb_dev_id, "tamper", "Саботаж / Закрытие объектива", hold_sec)

        elif ev_type == "face":
            self._trigger_sensor(wb_dev_id, "face_detected", "Обнаружение лица", hold_sec)

        elif ev_type == "audio":
            self._trigger_sensor(wb_dev_id, "audio_alarm", "Аудио-детекция (звук)", hold_sec)

        elif ev_type == "scenechange":
            self._trigger_sensor(wb_dev_id, "scene_change", "Смена сцены", hold_sec)

        elif ev_type == "defocus":
            self._trigger_sensor(wb_dev_id, "defocus", "Расфокусировка", hold_sec)

        elif ev_type == "io":
            io_port = root.findtext("inputIOPortID") or "1"
            self._trigger_sensor(wb_dev_id, f"alarm_in_{io_port}", f"Тревожный вход {io_port}", hold_sec)

    def _target_kinds(self, root) -> Set[str]:
        """Извлекает и нормализует классификацию целей (человек/авто/животное)."""
        kinds = set()
        for path in (".//targetType", ".//objectType", ".//detectionTarget"):
            for node in root.findall(path):
                if node.text:
                    kinds.add(node.text.strip().lower())
        mapped = set()
        for kind in kinds:
            if kind in ("human", "person", "people", "pedestrian"):
                mapped.add("human")
            elif kind in ("vehicle", "car", "motor", "motorcycle"):
                mapped.add("vehicle")
            elif kind in ("animal", "zoology", "beast"):
                mapped.add("animal")
        return mapped

    def _trigger_classified(self, wb_dev_id: str, ctrl_id: str, title: str, targets: Set[str], hold_sec: int):
        self._trigger_sensor(wb_dev_id, ctrl_id, title, hold_sec)
        for kind, label in (("human", "Человек"), ("vehicle", "Автомобиль"), ("animal", "Животное")):
            if kind in targets:
                self._trigger_sensor(wb_dev_id, f"{ctrl_id}_{kind}", f"{title}: {label}", hold_sec)

    @staticmethod
    def _event_text(root, *paths: str) -> str:
        for path in paths:
            value = root.findtext(path)
            if value and value.strip():
                return value.strip()
        return ""
