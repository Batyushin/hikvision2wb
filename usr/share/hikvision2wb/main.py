#!/usr/bin/env python3
import asyncio
import json
import logging
import os
import signal
import subprocess

from mqtt_client import WbMqttClient
from device_worker import HikvisionDeviceWorker, sanitize_id
from schema_builder import write_schema_file

CONFIG_PATH = os.environ.get("HIKVISION2WB_CONF", "/etc/hikvision2wb.conf")


def load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {"debug": False, "nvrs": [], "nvr_channels": {}, "cameras": []}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(cfg: dict):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=4)


async def main():
    cfg = load_config()
    level = logging.DEBUG if cfg.get("debug") else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    log = logging.getLogger("hikvision2wb")

    loop = asyncio.get_running_loop()
    mqtt_client = WbMqttClient()
    mqtt_client.connect(loop)

    workers = []
    discovered_nvrs = {}
    active_wb_devices = []
    nvr_channels_all = cfg.setdefault("nvr_channels", {})
    cfg_modified = False

    configured_nvr_ids = set()

    # 1. Инициализируем регистраторы NVR
    for nvr_cfg in cfg.get("nvrs", []):
        nvr_id = sanitize_id(nvr_cfg.get("id", ""))
        if nvr_id:
            configured_nvr_ids.add(nvr_id)

        if not nvr_cfg.get("enabled", True):
            continue

        nvr_cfg = dict(nvr_cfg)
        nvr_cfg["mode"] = "nvr"
        worker = HikvisionDeviceWorker(nvr_cfg, mqtt_client, nvr_channels_cfg=nvr_channels_all.get(nvr_id, {}))
        channels = await worker.discover_and_setup()
        active_wb_devices.extend(worker.channel_devices.values())

        if channels:
            discovered_nvrs[nvr_id] = channels
            nvr_sect = nvr_channels_all.setdefault(nvr_id, {})
            for ch in channels:
                ch_key = f"ch_{ch['id']}"
                if ch_key not in nvr_sect:
                    nvr_sect[ch_key] = {
                        "enabled": bool(ch.get("online", True)),
                        "custom_title": "",
                        "ctrl_analytics": True,
                        "ctrl_osd_1": True,
                        "ctrl_osd_2": False,
                    }
                    cfg_modified = True
        workers.append(worker)

    # Удаляем из конфига секции nvr_channels от удалённых регистраторов
    for stale_nvr_id in list(nvr_channels_all.keys()):
        if stale_nvr_id not in configured_nvr_ids:
            del nvr_channels_all[stale_nvr_id]
            cfg_modified = True

    # 2. Инициализируем одиночные камеры
    for cam_cfg in cfg.get("cameras", []):
        if not cam_cfg.get("enabled", True):
            continue
        cam_cfg = dict(cam_cfg)
        cam_cfg["mode"] = "camera"
        worker = HikvisionDeviceWorker(cam_cfg, mqtt_client)
        await worker.discover_and_setup()
        active_wb_devices.extend(worker.channel_devices.values())
        workers.append(worker)

    # 3. Удаляем из MQTT карточки отключённых или удалённых регистраторов и камер
    mqtt_client.purge_stale_devices(active_wb_devices)

    if cfg_modified:
        save_config(cfg)
        log.info("Конфигурация %s обновлена", CONFIG_PATH)

    # 4. Обновляем JSON-схему веб-интерфейса WB, если список каналов NVR изменился
    if write_schema_file(discovered_nvrs):
        try:
            subprocess.run(["systemctl", "restart", "wb-mqtt-confed"], check=False)
            log.info("Сервис wb-mqtt-confed перезапущен для применения новой схемы каналов")
        except Exception as e:
            log.debug("Не удалось перезапустить wb-mqtt-confed: %s", e)

    if not workers:
        log.warning("Нет активных регистраторов или камер в %s", CONFIG_PATH)

    tasks = [asyncio.create_task(w.run_stream()) for w in workers]

    stop_event = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    await stop_event.wait()
    log.info("Остановка hikvision2wb...")
    for t in tasks:
        t.cancel()
    for w in workers:
        await w.stop()
    mqtt_client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
