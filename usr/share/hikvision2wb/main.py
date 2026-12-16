#!/usr/bin/env python3
import asyncio
import json
import logging
import os
import signal

from mqtt_client import WbMqttClient
from device_worker import HikvisionDeviceWorker
from schema_builder import write_schema_file

CONFIG_PATH = os.environ.get("HIKVISION2WB_CONF", "/etc/hikvision2wb.conf")


def load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {"debug": False, "nvrs": [], "cameras": []}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(cfg: dict):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=4)


def auto_number_duplicates(items: list, default_id_prefix: str, default_title_prefix: str) -> bool:
    """
    Автоматически заполняет пустые или дублирующиеся id и title по порядку:
    cam_1 / Камера 1, cam_2 / Камера 2 и т.д., сохраняя ручные названия пользователя.
    """
    modified = False
    used_ids = set()
    for idx, item in enumerate(items, start=1):
        cur_id = (item.get("id") or "").strip()
        cur_title = (item.get("title") or "").strip()

        if not cur_id or cur_id in used_ids:
            new_idx = idx
            while f"{default_id_prefix}_{new_idx}" in used_ids:
                new_idx += 1
            item["id"] = f"{default_id_prefix}_{new_idx}"
            modified = True
        else:
            new_idx = idx

        if not cur_title:
            item["title"] = f"{default_title_prefix} {new_idx}"
            modified = True

        used_ids.add(item["id"])
    return modified


async def main():
    cfg = load_config()
    level = logging.DEBUG if cfg.get("debug") else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    log = logging.getLogger("hikvision2wb")

    write_schema_file()

    loop = asyncio.get_running_loop()
    mqtt_client = WbMqttClient()
    mqtt_client.connect(loop)

    workers = []
    active_wb_devices = []
    cfg_modified = False

    if auto_number_duplicates(cfg.get("nvrs", []), "nvr", "Регистратор"):
        cfg_modified = True
    if auto_number_duplicates(cfg.get("cameras", []), "cam", "Камера"):
        cfg_modified = True

    # 1. Инициализируем регистраторы NVR
    for nvr_cfg in cfg.get("nvrs", []):
        if "hold_time" in nvr_cfg:
            del nvr_cfg["hold_time"]
            cfg_modified = True
        for ch in nvr_cfg.get("channels", []):
            if "ctrl_anpr" not in ch:
                ch["ctrl_anpr"] = False
                cfg_modified = True
            if "ctrl_ptz" not in ch:
                ch["ctrl_ptz"] = False
                cfg_modified = True

        if not nvr_cfg.get("enabled", True):
            continue

        worker_cfg = dict(nvr_cfg)
        worker_cfg["mode"] = "nvr"
        worker = HikvisionDeviceWorker(worker_cfg, mqtt_client)
        discovered_channels = await worker.discover_and_setup()
        active_wb_devices.extend(worker.channel_devices.values())

        if discovered_channels:
            nvr_cfg["channels"] = discovered_channels
            cfg_modified = True

        workers.append(worker)

    # 2. Инициализируем одиночные камеры
    for cam_cfg in cfg.get("cameras", []):
        ctrls = cam_cfg.setdefault("controls", {})
        if "anpr" not in ctrls:
            ctrls["anpr"] = False
            cfg_modified = True
        if "ptz" not in ctrls:
            ctrls["ptz"] = False
            cfg_modified = True
        if not cam_cfg.get("enabled", True):
            continue
        worker_cfg = dict(cam_cfg)
        worker_cfg["mode"] = "camera"
        worker = HikvisionDeviceWorker(worker_cfg, mqtt_client)
        await worker.discover_and_setup()
        active_wb_devices.extend(worker.channel_devices.values())
        workers.append(worker)

    # 3. Удаляем из MQTT карточки отключённых или удалённых регистраторов и камер
    mqtt_client.purge_stale_devices(active_wb_devices)

    if cfg_modified:
        save_config(cfg)
        log.info("Конфигурация %s обновлена", CONFIG_PATH)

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
