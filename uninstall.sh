#!/bin/bash
set -euo pipefail

if [[ ${EUID:-$(id -u)} -ne 0 ]]; then
    echo "Запустите uninstall.sh от root (например: sudo ./uninstall.sh)." >&2
    exit 1
fi

SERVICE_FILE="/usr/lib/systemd/system/hikvision2wb.service"
VENV_DIR="/mnt/data/opt/hikvision2wb-venv"
VENV_LINK="/opt/hikvision2wb-venv"

echo "Остановка и удаление службы hikvision2wb..."
systemctl disable --now hikvision2wb.service >/dev/null 2>&1 || true
rm -f "$SERVICE_FILE"
rm -rf /usr/share/hikvision2wb
rm -f /usr/share/wb-mqtt-confed/schemas/hikvision2wb.schema.json
rm -f /etc/wb-mqtt-confed/schemas/hikvision2wb.schema.json

if [[ -L "$VENV_LINK" ]] && [[ $(readlink -f "$VENV_LINK") == "$VENV_DIR" ]]; then
    rm -f "$VENV_LINK"
fi
rm -rf "$VENV_DIR"
systemctl daemon-reload

echo "Удаление retained MQTT-топиков устройств hikvision2wb..."
if command -v mosquitto_sub >/dev/null 2>&1 && command -v mosquitto_pub >/dev/null 2>&1; then
    devices=$(mosquitto_sub -h 127.0.0.1 -p 1883 -t "/devices/+/meta/driver" -v --retained-only -W 1 2>/dev/null || true)
    while IFS= read -r line; do
        topic="${line%% *}"
        driver="${line#* }"
        [[ "$topic" != "$line" && "$driver" == "hikvision2wb" ]] || continue

        dev_id="${topic#/devices/}"
        dev_id="${dev_id%/meta/driver}"
        [[ "$dev_id" =~ ^[A-Za-z0-9_]+$ ]] || continue

        retained_topics=$(mosquitto_sub -h 127.0.0.1 -p 1883 -t "/devices/${dev_id}/#" -v --retained-only -W 1 2>/dev/null || true)
        while IFS= read -r retained_line; do
            retained_topic="${retained_line%% *}"
            [[ "$retained_topic" == "/devices/${dev_id}/"* ]] || continue
            if ! mosquitto_pub -h 127.0.0.1 -p 1883 -t "$retained_topic" -r -n; then
                echo "Не удалось очистить MQTT-топик $retained_topic" >&2
            fi
        done <<< "$retained_topics"
    done <<< "$devices"
else
    echo "mosquitto_sub/mosquitto_pub не найдены; MQTT-устройства нужно удалить вручную." >&2
fi

echo "Готово. Конфигурация /etc/hikvision2wb.conf сохранена."
