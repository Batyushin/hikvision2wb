#!/usr/bin/env python3
import asyncio
import json
import logging
import os
import signal
from typing import List, Optional, Tuple

from mqtt_client import WbMqttClient
from device_worker import DEFAULT_SNAPSHOT_DIR, DEFAULT_SNAPSHOT_MAX_FILES, HikvisionDeviceWorker
from schema_builder import write_schema_file
from version import VERSION

CONFIG_PATH = os.environ.get("HIKVISION2WB_CONF", "/etc/hikvision2wb.conf")


def load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {"debug": False, "nvrs": [], "cameras": []}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(cfg: dict):
    tmp_path = CONFIG_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=4)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, CONFIG_PATH)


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


def normalize_config(cfg: dict) -> bool:
    """Приводит конфиг к актуальной структуре; возвращает True, если что-то изменилось."""
    modified = False
    # Верхнеуровневые настройки снимков: wb-mqtt-confed показывает поле,
    # только если ключ есть в данных конфига, поэтому дописываем дефолты.
    if "snapshot_dir" not in cfg:
        cfg["snapshot_dir"] = DEFAULT_SNAPSHOT_DIR
        modified = True
    if "snapshot_max_files" not in cfg:
        cfg["snapshot_max_files"] = DEFAULT_SNAPSHOT_MAX_FILES
        modified = True
    if "snapshot_on_event" not in cfg:
        cfg["snapshot_on_event"] = False
        modified = True
    if "snapshot_cooldown" not in cfg:
        cfg["snapshot_cooldown"] = 10
        modified = True
    if "nvr_channels" in cfg:
        # Устаревший/лишний ключ, которого нет в схеме; модуль его не использует.
        cfg.pop("nvr_channels")
        modified = True

    for nvr_cfg in cfg.get("nvrs", []):
        if "hold_time" in nvr_cfg:
            del nvr_cfg["hold_time"]
            modified = True
        for ch in nvr_cfg.get("channels", []):
            if "ctrl_anpr" not in ch:
                ch["ctrl_anpr"] = False
                modified = True
            if "ctrl_ptz" not in ch:
                ch["ctrl_ptz"] = False
                modified = True
            if "ctrl_ircut" not in ch:
                ch["ctrl_ircut"] = False
                modified = True
            if "ctrl_snapshot" not in ch:
                ch["ctrl_snapshot"] = False
                modified = True
    for cam_cfg in cfg.get("cameras", []):
        ctrls = cam_cfg.setdefault("controls", {})
        if "anpr" not in ctrls:
            ctrls["anpr"] = False
            modified = True
        if "ptz" not in ctrls:
            ctrls["ptz"] = False
            modified = True
        if "snapshot" not in ctrls:
            ctrls["snapshot"] = False
            modified = True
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
    log.info("hikvision2wb v%s (конфигурация: %s)", VERSION, CONFIG_PATH)

    write_schema_file()

    loop = asyncio.get_running_loop()
    mqtt_client = WbMqttClient()
    mqtt_client.connect(loop)

    cfg_modified = False
    if auto_number_duplicates(cfg.get("nvrs", []), "nvr", "Регистратор"):
        cfg_modified = True
    if auto_number_duplicates(cfg.get("cameras", []), "cam", "Камера"):
        cfg_modified = True
    if normalize_config(cfg):
        cfg_modified = True

    async def setup_nvr(nvr_cfg: dict) -> Tuple[Optional[HikvisionDeviceWorker], List[str], bool]:
        if not nvr_cfg.get("enabled", True):
            return None, [], False
        worker_cfg = dict(nvr_cfg)
        worker_cfg["mode"] = "nvr"
        worker_cfg["snapshot_dir"] = cfg.get("snapshot_dir", DEFAULT_SNAPSHOT_DIR)
        worker_cfg["snapshot_max_files"] = cfg.get("snapshot_max_files", DEFAULT_SNAPSHOT_MAX_FILES)
        worker_cfg["snapshot_on_event"] = cfg.get("snapshot_on_event", False)
        worker_cfg["snapshot_cooldown"] = cfg.get("snapshot_cooldown", 10)
        worker = HikvisionDeviceWorker(worker_cfg, mqtt_client)
        try:
            discovered = await worker.discover_and_setup()
        except Exception:
            await worker.stop()
            raise
        if discovered:
            nvr_cfg["channels"] = discovered
            return worker, list(worker.channel_devices.values()), True
        return worker, list(worker.channel_devices.values()), False

    async def setup_camera(cam_cfg: dict) -> Tuple[Optional[HikvisionDeviceWorker], List[str], bool]:
        if not cam_cfg.get("enabled", True):
            return None, [], False
        worker_cfg = dict(cam_cfg)
        worker_cfg["mode"] = "camera"
        worker_cfg["snapshot_dir"] = cfg.get("snapshot_dir", DEFAULT_SNAPSHOT_DIR)
        worker_cfg["snapshot_max_files"] = cfg.get("snapshot_max_files", DEFAULT_SNAPSHOT_MAX_FILES)
        worker_cfg["snapshot_on_event"] = cfg.get("snapshot_on_event", False)
        worker_cfg["snapshot_cooldown"] = cfg.get("snapshot_cooldown", 10)
        worker = HikvisionDeviceWorker(worker_cfg, mqtt_client)
        try:
            await worker.discover_and_setup()
        except Exception:
            await worker.stop()
            raise
        return worker, list(worker.channel_devices.values()), False

    setup_coros = [setup_nvr(c) for c in cfg.get("nvrs", [])]
    setup_coros += [setup_camera(c) for c in cfg.get("cameras", [])]
    results = await asyncio.gather(*setup_coros, return_exceptions=True)

    workers: List[HikvisionDeviceWorker] = []
    active_wb_devices: List[str] = []
    for result in results:
        if isinstance(result, BaseException):
            log.error("Ошибка инициализации устройства", exc_info=result)
            continue
        worker, dev_ids, changed = result
        if worker is None:
            continue
        workers.append(worker)
        active_wb_devices.extend(dev_ids)
        if changed:
            cfg_modified = True

    # Удаляем из MQTT карточки отключённых или удалённых регистраторов и камер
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
