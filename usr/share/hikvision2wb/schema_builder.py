import json
import logging
import os
from typing import Dict, List

log = logging.getLogger("hikvision2wb.schema")

SCHEMA_PATHS = [
    "/usr/share/wb-mqtt-confed/schemas/hikvision2wb.schema.json",
    "/etc/wb-mqtt-confed/schemas/hikvision2wb.schema.json",
]


def build_schema(discovered_nvrs: Dict[str, List[dict]] = None) -> dict:
    """
    Статическая железобетонная JSON-схема для wb-mqtt-confed.
    Каналы NVR хранятся прямо в массиве channels внутри каждого регистратора —
    wb-mqtt-confed гарантированно отображает их без перезагрузки схемы и кэша.
    """
    return {
        "type": "object",
        "title": "Интеграция Hikvision / HiWatch (hikvision2wb)",
        "description": "Интеграция IP-камер и видеорегистраторов Hikvision / HiWatch в виртуальные устройства Wiren Board. Автор: Дмитрий Батюшин (@red_ik) — github.com/Batyushin/hikvision2wb",
        "configFile": {
            "path": "/etc/hikvision2wb.conf",
            "service": "hikvision2wb",
        },
        "properties": {
            "nvrs": {
                "type": "array",
                "title": "1. Видеорегистраторы (NVR)",
                "description": "Добавьте регистратор, укажите IP, логин и пароль и нажмите «Записать» — сервис автоматически опросит регистратор и заполнит таблицу каналов ниже.",
                "format": "tabs",
                "propertyOrder": 1,
                "items": {
                    "type": "object",
                    "title": "Регистратор",
                    "headerTemplate": "{{ i1 }}. {{ self.title }} ({{ self.id }})",
                    "properties": {
                        "enabled": {
                            "type": "boolean",
                            "title": "Включён",
                            "default": True,
                            "propertyOrder": 1,
                        },
                        "id": {
                            "type": "string",
                            "title": "Системный ID (латиницей, например nvr)",
                            "default": "nvr",
                            "pattern": "^[a-zA-Z0-9_]+$",
                            "propertyOrder": 2,
                        },
                        "title": {
                            "type": "string",
                            "title": "Название регистратора",
                            "default": "Регистратор",
                            "propertyOrder": 3,
                        },
                        "host": {
                            "type": "string",
                            "title": "IP-адрес регистратора",
                            "default": "192.168.88.50",
                            "propertyOrder": 4,
                        },
                        "port": {
                            "type": "integer",
                            "title": "HTTP порт",
                            "default": 80,
                            "propertyOrder": 5,
                        },
                        "use_https": {
                            "type": "boolean",
                            "title": "Использовать HTTPS",
                            "default": False,
                            "propertyOrder": 6,
                        },
                        "username": {
                            "type": "string",
                            "title": "Логин",
                            "default": "admin",
                            "propertyOrder": 7,
                        },
                        "password": {
                            "type": "string",
                            "title": "Пароль",
                            "format": "password",
                            "default": "",
                            "propertyOrder": 8,
                        },
                        "hold_time": {
                            "type": "integer",
                            "title": "Время удержания датчиков движения (сек)",
                            "default": 5,
                            "minimum": 1,
                            "maximum": 300,
                            "propertyOrder": 9,
                        },
                        "channels": {
                            "type": "array",
                            "title": "Каналы регистратора (заполняются автоматически при первом сохранении)",
                            "description": "Снимите галочку «Вкл» для пустых каналов или «OSD 1» для камер Ezviz, чтобы не захламлять интерфейс.",
                            "format": "table",
                            "propertyOrder": 10,
                            "items": {
                                "type": "object",
                                "title": "Канал",
                                "properties": {
                                    "channel": {
                                        "type": "integer",
                                        "title": "№",
                                        "default": 1,
                                        "minimum": 1,
                                        "maximum": 64,
                                        "propertyOrder": 1,
                                        "options": {"inputAttributes": {"style": "width: 55px;"}},
                                    },
                                    "enabled": {
                                        "type": "boolean",
                                        "title": "Вкл",
                                        "default": True,
                                        "propertyOrder": 2,
                                    },
                                    "name": {
                                        "type": "string",
                                        "title": "Имя камеры в WB",
                                        "default": "Камера",
                                        "propertyOrder": 3,
                                    },
                                    "ctrl_analytics": {
                                        "type": "boolean",
                                        "title": "Движение / Smart",
                                        "default": True,
                                        "propertyOrder": 4,
                                    },
                                    "ctrl_osd_1": {
                                        "type": "boolean",
                                        "title": "OSD 1",
                                        "default": True,
                                        "propertyOrder": 5,
                                    },
                                    "ctrl_osd_2": {
                                        "type": "boolean",
                                        "title": "OSD 2",
                                        "default": False,
                                        "propertyOrder": 6,
                                    },
                                },
                                "required": ["channel", "name"],
                            },
                        },
                    },
                    "required": ["id", "host", "username", "password"],
                },
            },
            "cameras": {
                "type": "array",
                "title": "2. Одиночные IP-камеры",
                "description": "Подключение отдельных камер напрямую (без регистратора). Позволяет также управлять реле камеры и ИК-подсветкой.",
                "format": "tabs",
                "propertyOrder": 2,
                "items": {
                    "type": "object",
                    "title": "Камера",
                    "headerTemplate": "{{ i1 }}. {{ self.title }} ({{ self.id }})",
                    "properties": {
                        "enabled": {
                            "type": "boolean",
                            "title": "Включена",
                            "default": True,
                            "propertyOrder": 1,
                        },
                        "id": {
                            "type": "string",
                            "title": "Системный ID (латиницей, например cam_gate)",
                            "default": "cam_1",
                            "pattern": "^[a-zA-Z0-9_]+$",
                            "propertyOrder": 2,
                        },
                        "title": {
                            "type": "string",
                            "title": "Название в интерфейсе WB",
                            "default": "Камера у ворот",
                            "propertyOrder": 3,
                        },
                        "host": {
                            "type": "string",
                            "title": "IP-адрес камеры",
                            "default": "192.168.88.51",
                            "propertyOrder": 4,
                        },
                        "port": {
                            "type": "integer",
                            "title": "HTTP порт",
                            "default": 80,
                            "propertyOrder": 5,
                        },
                        "use_https": {
                            "type": "boolean",
                            "title": "Использовать HTTPS",
                            "default": False,
                            "propertyOrder": 6,
                        },
                        "username": {
                            "type": "string",
                            "title": "Логин",
                            "default": "admin",
                            "propertyOrder": 7,
                        },
                        "password": {
                            "type": "string",
                            "title": "Пароль",
                            "format": "password",
                            "default": "",
                            "propertyOrder": 8,
                        },
                        "hold_time": {
                            "type": "integer",
                            "title": "Время удержания датчиков движения (сек)",
                            "default": 5,
                            "minimum": 1,
                            "maximum": 300,
                            "propertyOrder": 9,
                        },
                        "controls": {
                            "type": "object",
                            "title": "Какие элементы показывать в Wiren Board",
                            "propertyOrder": 10,
                            "options": {"disable_properties": True},
                            "properties": {
                                "analytics": {
                                    "type": "boolean",
                                    "title": "Датчики движения, линий и зон (VMD / Smart)",
                                    "default": True,
                                    "propertyOrder": 1,
                                },
                                "osd_1": {
                                    "type": "boolean",
                                    "title": "OSD строка 1 (текст на видео)",
                                    "default": True,
                                    "propertyOrder": 2,
                                },
                                "osd_2": {
                                    "type": "boolean",
                                    "title": "OSD строка 2 (доп. строка текста)",
                                    "default": False,
                                    "propertyOrder": 3,
                                },
                                "io": {
                                    "type": "boolean",
                                    "title": "Тревожные выходы (реле на камере)",
                                    "default": False,
                                    "propertyOrder": 4,
                                },
                                "ircut": {
                                    "type": "boolean",
                                    "title": "Переключение режима День / Ночь / Авто",
                                    "default": False,
                                    "propertyOrder": 5,
                                },
                            },
                        },
                    },
                    "required": ["id", "host", "username", "password"],
                },
            },
            "debug": {
                "type": "boolean",
                "title": "Подробное логирование (Debug)",
                "default": False,
                "propertyOrder": 3,
            },
        },
    }


def write_schema_file(discovered_nvrs: Dict[str, List[dict]] = None) -> bool:
    schema = build_schema(discovered_nvrs)
    content = json.dumps(schema, ensure_ascii=False, indent=2)
    written = False
    for path in SCHEMA_PATHS:
        parent = os.path.dirname(path)
        if os.path.isdir(parent):
            old_content = ""
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    old_content = f.read()
            if old_content != content:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)
                written = True
    return written
