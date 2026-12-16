#!/usr/bin/env python3
import asyncio
import json
import logging
import os
import signal

from mqtt_client import WbMqttClient
from device_worker import HikvisionDeviceWorker

CONFIG_PATH = os.environ.get("HIKVISION2WB_CONF", "/etc/hikvision2wb.conf")


def load_config() -> dict:
    if not os.path.exists(CONFIG_PATH):
        return {"debug": False, "devices": []}
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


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
    for dev_cfg in cfg.get("devices", []):
        if not dev_cfg.get("enabled", True):
            continue
        workers.append(HikvisionDeviceWorker(dev_cfg, mqtt_client))

    if not workers:
        log.warning("Нет активных устройств в %s. Ожидание...", CONFIG_PATH)

    tasks = [asyncio.create_task(w.start()) for w in workers]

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
