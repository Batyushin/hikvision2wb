import json
import logging
import os
from typing import Dict, List

from version import VERSION

log = logging.getLogger("hikvision2wb.schema")

SCHEMA_PATHS = [
    "/usr/share/wb-mqtt-confed/schemas/hikvision2wb.schema.json",
    "/etc/wb-mqtt-confed/schemas/hikvision2wb.schema.json",
]


def build_schema(discovered_nvrs: Dict[str, List[dict]] = None) -> dict:
    """
    Статическая JSON-схема для wb-mqtt-confed с автонумерацией NVR и одиночных камер.
    """
    return {
        "type": "object",
        "title": "Интеграция Hikvision / HiWatch (hikvision2wb)",
        "description": "Интеграция IP-камер и видеорегистраторов Hikvision / HiWatch в виртуальные устройства Wiren Board. Автор: Дмитрий Батюшин (@red_ik) — github.com/Batyushin/hikvision2wb · v" + VERSION,
        "configFile": {
            "path": "/etc/hikvision2wb.conf",
            "service": "hikvision2wb",
        },
        "properties": {
            "nvrs": {
                "type": "array",
                "title": "1. Видеорегистраторы (NVR)",
                "description": "Добавьте регистратор, укажите IP, логин и пароль и нажмите «Записать» — сервис автоматически определит число каналов регистратора и заполнит вкладки ниже.",
                "format": "tabs",
                "propertyOrder": 1,
                "items": {
                    "type": "object",
                    "title": "Регистратор",
                    "headerTemplate": "{{ i1 }}. {{ self.title }} {{ self.id }}",
                    "options": {"layout": "grid", "disable_properties": True},
                    "properties": {
                        "enabled": {
                            "type": "boolean",
                            "title": "Включён",
                            "default": True,
                            "propertyOrder": 1,
                            "options": {"grid_columns": 3},
                        },
                        "id": {
                            "type": "string",
                            "title": "ID (пусто = nvr_1, nvr_2...)",
                            "default": "",
                            "pattern": "^[a-zA-Z0-9_]*$",
                            "propertyOrder": 2,
                            "options": {"grid_columns": 4},
                        },
                        "title": {
                            "type": "string",
                            "title": "Название (пусто = Регистратор 1...)",
                            "default": "",
                            "propertyOrder": 3,
                            "options": {"grid_columns": 5},
                        },
                        "host": {
                            "type": "string",
                            "title": "IP-адрес регистратора",
                            "default": "192.168.88.50",
                            "propertyOrder": 4,
                            "options": {"grid_columns": 5},
                        },
                        "port": {
                            "type": "integer",
                            "title": "HTTP порт",
                            "default": 80,
                            "propertyOrder": 5,
                            "options": {"grid_columns": 3},
                        },
                        "use_https": {
                            "type": "boolean",
                            "title": "HTTPS",
                            "default": False,
                            "propertyOrder": 6,
                            "options": {"grid_columns": 4},
                        },
                        "username": {
                            "type": "string",
                            "title": "Логин",
                            "default": "admin",
                            "propertyOrder": 7,
                            "options": {"grid_columns": 6},
                        },
                        "password": {
                            "type": "string",
                            "title": "Пароль",
                            "format": "password",
                            "default": "",
                            "propertyOrder": 8,
                            "options": {"grid_columns": 6},
                        },
                        "channels": {
                            "type": "array",
                            "title": "Каналы регистратора (заполняются автоматически при первом сохранении)",
                            "description": "Выберите вкладку канала (CH1, CH2...) для индивидуальной настройки имени, времени удержания датчика движения и отображения OSD.",
                            "format": "tabs-top",
                            "propertyOrder": 9,
                            "options": {"grid_columns": 12},
                            "items": {
                                "type": "object",
                                "title": "Канал",
                                "headerTemplate": "CH{{ self.channel }}",
                                "options": {"layout": "grid", "disable_properties": True},
                                "properties": {
                                    "enabled": {
                                        "type": "boolean",
                                        "title": "Показывать в WB",
                                        "default": True,
                                        "propertyOrder": 1,
                                        "options": {"grid_columns": 3},
                                    },
                                    "channel": {
                                        "type": "integer",
                                        "title": "№ канала",
                                        "default": 1,
                                        "minimum": 1,
                                        "maximum": 64,
                                        "propertyOrder": 2,
                                        "options": {"grid_columns": 2},
                                    },
                                    "name": {
                                        "type": "string",
                                        "title": "Имя камеры в интерфейсе Wiren Board",
                                        "default": "Камера",
                                        "propertyOrder": 3,
                                        "options": {"grid_columns": 7},
                                    },
                                    "hold_time": {
                                        "type": "integer",
                                        "title": "Удержание датчиков (сек)",
                                        "default": 5,
                                        "minimum": 1,
                                        "maximum": 300,
                                        "propertyOrder": 4,
                                        "options": {"grid_columns": 4},
                                    },
                                    "ctrl_analytics": {
                                        "type": "boolean",
                                        "title": "Движение / Линии / Зоны",
                                        "default": True,
                                        "propertyOrder": 5,
                                        "options": {"grid_columns": 4},
                                    },
                                    "ctrl_anpr": {
                                        "type": "boolean",
                                        "title": "Автономера (ANPR)",
                                        "default": False,
                                        "propertyOrder": 6,
                                        "options": {"grid_columns": 4},
                                    },
                                    "ctrl_ptz": {
                                        "type": "boolean",
                                        "title": "Управление PTZ-пресетами",
                                        "default": False,
                                        "propertyOrder": 7,
                                        "options": {"grid_columns": 4},
                                    },
                                    "ctrl_osd_1": {
                                        "type": "boolean",
                                        "title": "OSD строка 1",
                                        "default": True,
                                        "propertyOrder": 8,
                                        "options": {"grid_columns": 4},
                                    },
                                    "ctrl_osd_2": {
                                        "type": "boolean",
                                        "title": "OSD строка 2",
                                        "default": False,
                                        "propertyOrder": 9,
                                        "options": {"grid_columns": 4},
                                    },
                                    "ctrl_ircut": {
                                        "type": "boolean",
                                        "title": "Режим ИК (день/ночь/авто)",
                                        "default": False,
                                        "propertyOrder": 10,
                                        "options": {"grid_columns": 4},
                                    },
                                    "ctrl_snapshot": {
                                        "type": "boolean",
                                        "title": "Снимок (сохранять кадр)",
                                        "default": False,
                                        "propertyOrder": 11,
                                        "options": {"grid_columns": 4},
                                    },
                                },
                                "required": ["channel", "name"],
                            },
                        },
                    },
                    "required": ["host", "username", "password"],
                },
            },
            "cameras": {
                "type": "array",
                "title": "2. Одиночные IP-камеры",
                "description": "Подключение отдельных камер напрямую (без регистратора). При добавлении новой камеры ID и имя нумеруются автоматически (cam_1 / Камера 1, cam_2 / Камера 2...).",
                "format": "tabs",
                "propertyOrder": 2,
                "items": {
                    "type": "object",
                    "title": "Камера",
                    "headerTemplate": "{{ i1 }}. {{ self.title }} {{ self.id }}",
                    "options": {"layout": "grid", "disable_properties": True},
                    "properties": {
                        "enabled": {
                            "type": "boolean",
                            "title": "Включена",
                            "default": True,
                            "propertyOrder": 1,
                            "options": {"grid_columns": 3},
                        },
                        "id": {
                            "type": "string",
                            "title": "ID (пусто = cam_1, cam_2...)",
                            "default": "",
                            "pattern": "^[a-zA-Z0-9_]*$",
                            "propertyOrder": 2,
                            "options": {"grid_columns": 4},
                        },
                        "title": {
                            "type": "string",
                            "title": "Название (пусто = Камера 1, Камера 2...)",
                            "default": "",
                            "propertyOrder": 3,
                            "options": {"grid_columns": 5},
                        },
                        "host": {
                            "type": "string",
                            "title": "IP-адрес камеры",
                            "default": "192.168.88.51",
                            "propertyOrder": 4,
                            "options": {"grid_columns": 4},
                        },
                        "port": {
                            "type": "integer",
                            "title": "HTTP порт",
                            "default": 80,
                            "propertyOrder": 5,
                            "options": {"grid_columns": 2},
                        },
                        "use_https": {
                            "type": "boolean",
                            "title": "HTTPS",
                            "default": False,
                            "propertyOrder": 6,
                            "options": {"grid_columns": 3},
                        },
                        "hold_time": {
                            "type": "integer",
                            "title": "Удержание датчиков (сек)",
                            "default": 5,
                            "minimum": 1,
                            "maximum": 300,
                            "propertyOrder": 7,
                            "options": {"grid_columns": 3},
                        },
                        "username": {
                            "type": "string",
                            "title": "Логин",
                            "default": "admin",
                            "propertyOrder": 8,
                            "options": {"grid_columns": 6},
                        },
                        "password": {
                            "type": "string",
                            "title": "Пароль",
                            "format": "password",
                            "default": "",
                            "propertyOrder": 9,
                            "options": {"grid_columns": 6},
                        },
                        "controls": {
                            "type": "object",
                            "title": "Какие элементы показывать в Wiren Board",
                            "propertyOrder": 10,
                            "options": {"disable_properties": True, "grid_columns": 12, "layout": "grid"},
                            "properties": {
                                "analytics": {
                                    "type": "boolean",
                                    "title": "Движение / Линии / Зоны",
                                    "default": True,
                                    "propertyOrder": 1,
                                    "options": {"grid_columns": 4},
                                },
                                "anpr": {
                                    "type": "boolean",
                                    "title": "Автономера (ANPR)",
                                    "default": False,
                                    "propertyOrder": 2,
                                    "options": {"grid_columns": 4},
                                },
                                "ptz": {
                                    "type": "boolean",
                                    "title": "Управление PTZ-пресетами",
                                    "default": False,
                                    "propertyOrder": 3,
                                    "options": {"grid_columns": 4},
                                },
                                "osd_1": {
                                    "type": "boolean",
                                    "title": "OSD строка 1",
                                    "default": True,
                                    "propertyOrder": 4,
                                    "options": {"grid_columns": 4},
                                },
                                "osd_2": {
                                    "type": "boolean",
                                    "title": "OSD строка 2",
                                    "default": False,
                                    "propertyOrder": 5,
                                    "options": {"grid_columns": 4},
                                },
                                "io": {
                                    "type": "boolean",
                                    "title": "Тревожные выходы (реле)",
                                    "default": False,
                                    "propertyOrder": 6,
                                    "options": {"grid_columns": 4},
                                },
                                "ircut": {
                                    "type": "boolean",
                                    "title": "Режим День / Ночь / Авто",
                                    "default": False,
                                    "propertyOrder": 7,
                                    "options": {"grid_columns": 4},
                                },
                                "snapshot": {
                                    "type": "boolean",
                                    "title": "Снимок (сохранять кадр)",
                                    "default": False,
                                    "propertyOrder": 8,
                                    "options": {"grid_columns": 4},
                                },
                            },
                        },
                    },
                    "required": ["host", "username", "password"],
                },
            },
            "debug": {
                "type": "boolean",
                "title": "Подробное логирование (Debug)",
                "default": False,
                "propertyOrder": 3,
            },
            "snapshot_dir": {
                "type": "string",
                "title": "Папка для сохранения снимков",
                "default": "/mnt/data/hikvision2wb/snapshots",
                "propertyOrder": 4,
            },
            "snapshot_max_files": {
                "type": "integer",
                "title": "Максимум снимков (0 = без лимита)",
                "description": "Старые снимки удаляются автоматически при превышении лимита.",
                "default": 500,
                "minimum": 0,
                "propertyOrder": 5,
            },
            "snapshot_on_event": {
                "type": "boolean",
                "title": "Автоснимок при сработке события",
                "description": "Сохранять кадр автоматически при движении, ANPR и других событиях аналитики.",
                "default": False,
                "propertyOrder": 6,
            },
            "snapshot_cooldown": {
                "type": "integer",
                "title": "Пауза между автоснимками (сек)",
                "default": 10,
                "minimum": 1,
                "maximum": 3600,
                "propertyOrder": 7,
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
