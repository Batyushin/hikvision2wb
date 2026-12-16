import asyncio
import logging
import re
from typing import Dict, List, Set, Tuple
import httpx

from isapi_client import IsapiClient, strip_ns
from mqtt_client import WbMqttClient

log = logging.getLogger("hikvision2wb.worker")


def sanitize_id(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower())
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "cam"


class HikvisionDeviceWorker:
    def __init__(self, cfg: dict, mqtt_client: WbMqttClient, nvr_channels_cfg: dict = None):
        self.cfg = cfg
        self.mqtt = mqtt_client
        self.nvr_channels_cfg = nvr_channels_cfg or {}
        self.isapi = IsapiClient(
            host=cfg["host"],
            port=cfg.get("port", 80),
            username=cfg["username"],
            password=cfg["password"],
            use_https=cfg.get("use_https", False),
        )
        self.mode = cfg.get("mode", "camera")
        self.hold_time = int(cfg.get("hold_time", 5))

        self.channel_devices: Dict[int, str] = {}
        self.channel_online_state: Dict[int, bool] = {}
        self.channel_analytics_enabled: Dict[int, bool] = {}
        self.discovered_channels: List[dict] = []

        self.created_controls: Set[Tuple[str, str]] = set()
        self.reset_tasks: Dict[Tuple[str, str], asyncio.Task] = {}

    async def discover_and_setup(self) -> List[dict]:
        """Опрашивает устройство, создаёт включённые карточки в WB и возвращает список каналов (для NVR)."""
        base_id = f"hik_{sanitize_id(self.cfg['id'])}"
        base_title = self.cfg.get("title") or self.cfg["id"]

        if self.mode == "nvr":
            channels = await self.isapi.get_nvr_channels()
            if not channels:
                log.warning("[%s] Не удалось получить каналы NVR, пробуем канал 1", base_id)
                channels = [{"id": 1, "name": "Channel_1", "model": "", "online": True}]

            self.discovered_channels = channels

            for ch in channels:
                ch_id = int(ch["id"])
                ch_slug = sanitize_id(str(ch["name"]))
                wb_dev_id = f"{base_id}_ch{ch_id}_{ch_slug}"

                # Индивидуальные настройки канала из вкладки «2. Настройка каналов NVR»
                ch_user_cfg = self.nvr_channels_cfg.get(f"ch_{ch_id}", {})
                # По умолчанию включены только те каналы, где физически подключена камера
                is_enabled = ch_user_cfg.get("enabled", bool(ch.get("online", True)))

                if not is_enabled:
                    log.info("[%s] Канал %s (%s) отключён пользователем — скрываем из WB", base_id, ch_id, ch["name"])
                    self.mqtt.remove_device(wb_dev_id, ["online", "motion", "osd_text_1", "osd_text_2"])
                    continue

                custom_name = (ch_user_cfg.get("custom_title") or "").strip()
                wb_title = custom_name if custom_name else f"{base_title}: {ch['name']} (CH{ch_id})"

                self.channel_devices[ch_id] = wb_dev_id
                self.channel_online_state[ch_id] = bool(ch.get("online", True))

                ctrls_cfg = {
                    "analytics": ch_user_cfg.get("ctrl_analytics", True),
                    "osd_1": ch_user_cfg.get("ctrl_osd_1", True),
                    "osd_2": ch_user_cfg.get("ctrl_osd_2", False),
                    "io": False,
                    "ircut": False,
                }
                self.channel_analytics_enabled[ch_id] = ctrls_cfg["analytics"]

                await self._init_wb_unit(
                    wb_dev_id,
                    wb_title,
                    channel=ch_id,
                    ctrls_cfg=ctrls_cfg,
                    initial_online=self.channel_online_state[ch_id],
                )
            return channels

        else:
            ch_id = int(self.cfg.get("channel", 1))
            self.channel_devices[ch_id] = base_id
            self.channel_online_state[ch_id] = True

            raw_ctrls = self.cfg.get("controls", {})
            ctrls_cfg = {
                "analytics": raw_ctrls.get("analytics", True),
                "osd_1": raw_ctrls.get("osd_1", True),
                "osd_2": raw_ctrls.get("osd_2", False),
                "io": raw_ctrls.get("io", False),
                "ircut": raw_ctrls.get("ircut", False),
            }
            self.channel_analytics_enabled[ch_id] = ctrls_cfg["analytics"]

            await self._init_wb_unit(
                base_id,
                base_title,
                channel=ch_id,
                ctrls_cfg=ctrls_cfg,
                initial_online=True,
            )
            return []

    async def run_stream(self):
        if not self.channel_devices:
            log.info("[%s] Нет активных каналов для прослушивания потока", self.cfg["id"])
            return
        await self._stream_loop()

    async def stop(self):
        for task in self.reset_tasks.values():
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
            self.mqtt.remove_control(wb_dev_id, "motion")

        # Строки OSD (1 и 2)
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
            self.mqtt.remove_control(wb_dev_id, "relay_1")

        if ctrls_cfg.get("ircut", False):
            self.mqtt.create_control(
                wb_dev_id,
                "ir_mode",
                "Режим ИК (auto/day/night)",
                ctrl_type="text",
                readonly=False,
                order=order,
                initial_value="auto",
                on_command=lambda val, d=wb_dev_id, c=channel: asyncio.create_task(
                    self._handle_ircut_write(d, c, val)
                ),
            )
        else:
            self.mqtt.remove_control(wb_dev_id, "ir_mode")

    def _ensure_sensor(self, wb_dev_id: str, ctrl_id: str, title: str, order: int = 50):
        key = (wb_dev_id, ctrl_id)
        if key not in self.created_controls:
            self.mqtt.create_control(wb_dev_id, ctrl_id, title, "switch", readonly=True, order=order, initial_value="0")
            self.created_controls.add(key)

    def _trigger_sensor(self, wb_dev_id: str, ctrl_id: str, title: str):
        self._ensure_sensor(wb_dev_id, ctrl_id, title)
        self.mqtt.set_value(wb_dev_id, ctrl_id, "1")

        key = (wb_dev_id, ctrl_id)
        old_task = self.reset_tasks.get(key)
        if old_task and not old_task.done():
            old_task.cancel()

        self.reset_tasks[key] = asyncio.create_task(self._auto_reset(wb_dev_id, ctrl_id))

    async def _auto_reset(self, wb_dev_id: str, ctrl_id: str):
        try:
            await asyncio.sleep(self.hold_time)
            self.mqtt.set_value(wb_dev_id, ctrl_id, "0")
        except asyncio.CancelledError:
            pass

    async def _handle_osd_write(self, wb_dev_id: str, channel: int, line_num: int, ctrl_id: str, text: str):
        ok = await self.isapi.set_osd_text(channel, line_num, text)
        if ok:
            self.mqtt.set_value(wb_dev_id, ctrl_id, text)
            log.info("[%s] OSD строка %s обновлена: %r", wb_dev_id, line_num, text)

    async def _handle_io_write(self, wb_dev_id: str, out_id: int, ctrl_id: str, val: str):
        state = str(val).strip() in ("1", "true", "on")
        ok = await self.isapi.trigger_io_output(out_id, state)
        if ok:
            self.mqtt.set_value(wb_dev_id, ctrl_id, "1" if state else "0")

    async def _handle_ircut_write(self, wb_dev_id: str, channel: int, val: str):
        mode = str(val).strip().lower()
        if await self.isapi.set_ircut_mode(channel, mode):
            self.mqtt.set_value(wb_dev_id, "ir_mode", mode)

    def _set_all_online(self, is_online: bool):
        for ch_id, wb_dev_id in self.channel_devices.items():
            ch_ok = is_online and self.channel_online_state.get(ch_id, True)
            self.mqtt.set_value(wb_dev_id, "online", "1" if ch_ok else "0")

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

        ev_type = root.findtext("eventType", default="")
        ev_state = root.findtext("eventState", default="")

        if ev_type == "videoloss" and ev_state == "inactive":
            return
        if ev_state != "active":
            return

        ch_raw = root.findtext("channelID") or root.findtext("dynChannelID") or "1"
        try:
            ch_id = int(ch_raw)
        except ValueError:
            ch_id = 1

        if not self.channel_analytics_enabled.get(ch_id, False):
            return

        wb_dev_id = self.channel_devices.get(ch_id)
        if not wb_dev_id:
            return

        reg_id = root.findtext(".//regionID") or "1"
        targets = {t.text.lower() for t in root.findall(".//targetType") if t.text}

        if ev_type == "VMD":
            self._trigger_sensor(wb_dev_id, "motion", "Движение (VMD)")
            if "human" in targets:
                self._trigger_sensor(wb_dev_id, "motion_human", "Движение: Человек")
            if "vehicle" in targets:
                self._trigger_sensor(wb_dev_id, "motion_vehicle", "Движение: Автомобиль")

        elif ev_type == "linedetection":
            self._trigger_sensor(wb_dev_id, f"line_{reg_id}", f"Пересечение линии {reg_id}")
            if "human" in targets:
                self._trigger_sensor(wb_dev_id, f"line_{reg_id}_human", f"Линия {reg_id}: Человек")
            if "vehicle" in targets:
                self._trigger_sensor(wb_dev_id, f"line_{reg_id}_vehicle", f"Линия {reg_id}: Автомобиль")

        elif ev_type == "fielddetection":
            self._trigger_sensor(wb_dev_id, f"zone_{reg_id}", f"Вторжение в зону {reg_id}")
            if "human" in targets:
                self._trigger_sensor(wb_dev_id, f"zone_{reg_id}_human", f"Зона {reg_id}: Человек")
            if "vehicle" in targets:
                self._trigger_sensor(wb_dev_id, f"zone_{reg_id}_vehicle", f"Зона {reg_id}: Автомобиль")

        elif ev_type == "regionEntrance":
            self._trigger_sensor(wb_dev_id, f"region_in_{reg_id}", f"Вход в регион {reg_id}")
            if "human" in targets:
                self._trigger_sensor(wb_dev_id, f"region_in_{reg_id}_human", f"Вход в регион {reg_id}: Человек")
            if "vehicle" in targets:
                self._trigger_sensor(wb_dev_id, f"region_in_{reg_id}_vehicle", f"Вход в регион {reg_id}: Автомобиль")

        elif ev_type == "regionExiting":
            self._trigger_sensor(wb_dev_id, f"region_out_{reg_id}", f"Выход из региона {reg_id}")
            if "human" in targets:
                self._trigger_sensor(wb_dev_id, f"region_out_{reg_id}_human", f"Выход из региона {reg_id}: Человек")
            if "vehicle" in targets:
                self._trigger_sensor(wb_dev_id, f"region_out_{reg_id}_vehicle", f"Выход из региона {reg_id}: Автомобиль")

        elif ev_type == "tamperdetection":
            self._trigger_sensor(wb_dev_id, "tamper", "Саботаж / Закрытие объектива")

        elif ev_type == "IO":
            io_port = root.findtext("inputIOPortID") or "1"
            self._trigger_sensor(wb_dev_id, f"alarm_in_{io_port}", f"Тревожный вход {io_port}")
