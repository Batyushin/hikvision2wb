import asyncio
import json
import logging
import subprocess
from typing import Callable, Dict, List, Optional
import paho.mqtt.client as mqtt

log = logging.getLogger("hikvision2wb.mqtt")


class WbMqttClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 1883):
        self.host = host
        self.port = port
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="hikvision2wb")
        self._handlers: Dict[str, Callable[[str], None]] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message

    def connect(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop
        self._client.connect(self.host, self.port, keepalive=60)
        self._client.loop_start()

    def disconnect(self):
        self._client.loop_stop()
        self._client.disconnect()

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        log.info("Подключено к MQTT брокеру %s:%s", self.host, self.port)
        for topic in self._handlers:
            client.subscribe(topic)

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        payload = msg.payload.decode("utf-8", errors="replace")
        handler = self._handlers.get(topic)
        if handler and self._loop:
            self._loop.call_soon_threadsafe(handler, payload)

    def create_device(self, dev_id: str, title: str):
        base = f"/devices/{dev_id}"
        self._client.publish(
            f"{base}/meta",
            json.dumps({"driver": "hikvision2wb", "title": {"en": title, "ru": title}}, ensure_ascii=False),
            retain=True,
        )
        self._client.publish(f"{base}/meta/name", title, retain=True)
        self._client.publish(f"{base}/meta/driver", "hikvision2wb", retain=True)

    def remove_control(self, dev_id: str, ctrl_id: str):
        base = f"/devices/{dev_id}/controls/{ctrl_id}"
        for suffix in ("", "/meta", "/meta/type", "/meta/readonly", "/meta/order", "/on"):
            self._client.publish(f"{base}{suffix}", "", retain=True)

    def purge_stale_devices(self, active_dev_ids: List[str]):
        """Удаляет все retained-топики устройств драйвера hikvision2wb, которых больше нет в active_dev_ids."""
        try:
            res = subprocess.run(
                ["mosquitto_sub", "-h", self.host, "-p", str(self.port), "-t", "/devices/+/meta/driver", "-v", "--retained-only", "-W", "1"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            stale_devs = []
            for line in res.stdout.splitlines():
                parts = line.strip().split(" ", 1)
                if len(parts) == 2 and parts[1] == "hikvision2wb":
                    # topic: /devices/<dev_id>/meta/driver
                    topic_parts = parts[0].split("/")
                    if len(topic_parts) >= 3:
                        dev_id = topic_parts[2]
                        if dev_id not in active_dev_ids:
                            stale_devs.append(dev_id)

            for dev_id in stale_devs:
                log.info("Удаление устаревшего устройства из MQTT: %s", dev_id)
                t_res = subprocess.run(
                    ["mosquitto_sub", "-h", self.host, "-p", str(self.port), "-t", f"/devices/{dev_id}/#", "-v", "--retained-only", "-W", "1"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                for t_line in t_res.stdout.splitlines():
                    topic = t_line.split(" ", 1)[0].strip()
                    if topic:
                        self._client.publish(topic, "", retain=True)
        except Exception as e:
            log.debug("Ошибка при очистке устаревших устройств MQTT: %s", e)

    def create_control(
        self,
        dev_id: str,
        ctrl_id: str,
        title: str,
        ctrl_type: str = "switch",
        readonly: bool = True,
        order: int = 1,
        initial_value: Optional[str] = None,
        on_command: Optional[Callable[[str], None]] = None,
    ):
        base = f"/devices/{dev_id}/controls/{ctrl_id}"
        meta = {
            "type": ctrl_type,
            "readonly": readonly,
            "order": order,
            "title": {"en": title, "ru": title},
        }
        self._client.publish(f"{base}/meta", json.dumps(meta, ensure_ascii=False), retain=True)
        self._client.publish(f"{base}/meta/type", ctrl_type, retain=True)
        self._client.publish(f"{base}/meta/readonly", "1" if readonly else "0", retain=True)
        self._client.publish(f"{base}/meta/order", str(order), retain=True)

        if initial_value is not None:
            self._client.publish(base, str(initial_value), retain=True)

        if not readonly and on_command is not None:
            cmd_topic = f"{base}/on"
            self._handlers[cmd_topic] = on_command
            self._client.subscribe(cmd_topic)

    def set_value(self, dev_id: str, ctrl_id: str, value: str):
        self._client.publish(f"/devices/{dev_id}/controls/{ctrl_id}", str(value), retain=True)
