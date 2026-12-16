#!/bin/bash
set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "1. Установка Python-окружения в /mnt/data/opt и зависимостей..."
mkdir -p /mnt/data/opt
if [ ! -d "/mnt/data/opt/hikvision2wb-venv" ]; then
    python3 -m venv /mnt/data/opt/hikvision2wb-venv
fi
ln -sfn /mnt/data/opt/hikvision2wb-venv /opt/hikvision2wb-venv

/opt/hikvision2wb-venv/bin/pip install --upgrade pip -q
/opt/hikvision2wb-venv/bin/pip install -r "$REPO_DIR/requirements.txt" -q

echo "2. Копирование файлов сервиса и схемы wb-mqtt-confed..."
mkdir -p /usr/share/hikvision2wb
cp -f "$REPO_DIR/usr/share/hikvision2wb/"*.py /usr/share/hikvision2wb/
chmod +x /usr/share/hikvision2wb/main.py

SCHEMA_DIR="/usr/share/wb-mqtt-confed/schemas"
if [ ! -d "$SCHEMA_DIR" ]; then
    SCHEMA_DIR="/etc/wb-mqtt-confed/schemas"
fi
mkdir -p "$SCHEMA_DIR"
cp -f "$REPO_DIR/etc/wb-mqtt-confed/schemas/hikvision2wb.schema.json" "$SCHEMA_DIR/"

cp -f "$REPO_DIR/usr/lib/systemd/system/hikvision2wb.service" /usr/lib/systemd/system/

if [ ! -f "/etc/hikvision2wb.conf" ]; then
    cp "$REPO_DIR/etc/hikvision2wb.conf" /etc/hikvision2wb.conf
fi

echo "3. Перезапуск служб..."
systemctl daemon-reload
systemctl restart wb-mqtt-confed
systemctl enable --now hikvision2wb.service
systemctl restart hikvision2wb.service

echo "Готово! Статус службы:"
systemctl is-active hikvision2wb.service
