import json
import logging
import os
from typing import Dict, List

log = logging.getLogger("hikvision2wb.schema")

SCHEMA_PATHS = [
    "/usr/share/wb-mqtt-confed/schemas/hikvision2wb.schema.json",
    "/etc/wb-mqtt-confed/schemas/hikvision2wb.schema.json",
]


def build_schema(discovered_nvrs: Dict[str, List[dict]]) -> dict:
    """
    Генерирует JSON-схему для wb-mqtt-confed.
    Для каждого настроенного NVR создаёт секцию с чекбоксами по каждому найденному каналу.
    """
    nvr_channel_properties = {}
    order = 1

    for nvr_id, channels in discovered_nvrs.items():
        ch_props = {}
        for ch in channels:
            cid = str(ch["id"])
            model_hint = f" [{ch['model']}]" if ch.get("model") else ""
            status_hint = "" if ch.get("online", True) else " (камера не подключена)"
            ch_title = f"Канал {cid}: {ch['name']}{model_hint}{status_hint}"

            ch_props[f"ch_{cid}"] = {
                "type": "object",
                "title": ch_title,
                "propertyOrder": int(cid),
                "options": {
                    "collapsed": not ch.get("online", True),
                    "disable_properties": True,
                },
                "required": ["enabled", "custom_title", "ctrl_analytics", "ctrl_osd_1", "ctrl_osd_2"],
                "properties": {
                    "enabled": {
                        "type": "boolean",
                        "title": "Показывать камеру в Wiren Board",
                        "default": bool(ch.get("online", True)),
                        "propertyOrder": 1,
                    },
                    "custom_title": {
                        "type": "string",
                        "title": "Имя в интерфейсе WB (если пусто — возьмётся с регистратора)",
                        "default": "",
                        "propertyOrder": 2,
                    },
                    "ctrl_analytics": {
                        "type": "boolean",
                        "title": "Датчики движения, линий и зон (VMD / Smart)",
                        "default": True,
                        "propertyOrder": 3,
                    },
                    "ctrl_osd_1": {
                        "type": "boolean",
                        "title": "OSD строка 1 (вывод текста поверх видео)",
                        "default": True,
                        "propertyOrder": 4,
                    },
                    "ctrl_osd_2": {
                        "type": "boolean",
                        "title": "OSD строка 2 (дополнительная строка текста)",
                        "default": False,
                        "propertyOrder": 5,
                    },
                },
            }

        nvr_channel_properties[nvr_id] = {
            "type": "object",
            "title": f"Каналы регистратора ({nvr_id})",
            "propertyOrder": order,
            "options": {"disable_properties": True},
            "required": list(ch_props.keys()),
            "properties": ch_props,
        }
        order += 1

    if not nvr_channel_properties:
        nvr_channel_properties["_hint"] = {
            "type": "string",
            "title": "Каналы ещё не загружены",
            "default": "1) Добавьте регистратор на вкладке «1. Регистраторы (NVR)» и нажмите «Записать». 2) Подождите 3 секунды и обновите страницу браузера (F5 / Cmd+R).",
            "options": {"inputAttributes": {"readonly": True}},
        }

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
                "title": "1. Регистраторы (NVR)",
                "description": "Добавьте регистратор, укажите IP, логин и пароль и нажмите «Записать». Через 3 секунды обновите страницу браузера (F5 / Cmd+R) — каналы появятся в блоке ниже.",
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
                    },
                    "required": ["id", "host", "username", "password"],
                },
            },
            "nvr_channels": {
                "type": "object",
                "title": "2. Настройка каналов NVR",
                "description": "Выберите галочками, какие камеры регистратора и какие элементы управления отображать в Wiren Board. Например, для камер Ezviz отключите OSD-строки.",
                "propertyOrder": 2,
                "options": {"disable_properties": True},
                "required": list(nvr_channel_properties.keys()),
                "properties": nvr_channel_properties,
            },
            "cameras": {
                "type": "array",
                "title": "3. Одиночные IP-камеры",
                "description": "Подключение отдельных камер напрямую (без регистратора). Позволяет также управлять реле камеры и ИК-подсветкой.",
                "format": "tabs",
                "propertyOrder": 3,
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
                            "required": ["analytics", "osd_1", "osd_2", "io", "ircut"],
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
                "propertyOrder": 4,
            },
        },
    }


def write_schema_file(discovered_nvrs: Dict[str, List[dict]]) -> bool:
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
                log.info("Схема wb-mqtt-confed обновлена: %s", path)
                written = True
    return written
