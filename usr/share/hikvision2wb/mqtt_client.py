import asyncio
import json
import logging
from typing import Callable, Dict, Optional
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

    def remove_device(self, dev_id: str, known_controls: list):
        for ctrl_id in known_controls:
            self.remove_control(dev_id, ctrl_id)
        base = f"/devices/{dev_id}"
        for suffix in ("", "/meta", "/meta/name", "/meta/driver"):
            self._client.publish(f"{base}{suffix}", "", retain=True)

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
