import logging
import re
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional, Tuple
import httpx

log = logging.getLogger("hikvision2wb.isapi")


def strip_ns(xml_bytes: bytes) -> ET.Element:
    root = ET.fromstring(xml_bytes)
    for elem in root.iter():
        if "}" in elem.tag:
            elem.tag = elem.tag.split("}", 1)[1]
    return root


class IsapiClient:
    def __init__(self, host: str, port: int, username: str, password: str, use_https: bool = False):
        proto = "https" if use_https else "http"
        self.base_url = f"{proto}://{host}:{port}"
        self.auth = httpx.DigestAuth(username, password)
        self._client = httpx.AsyncClient(auth=self.auth, verify=False, timeout=8.0)

    async def close(self):
        await self._client.aclose()

    async def get_xml(self, path: str) -> Optional[ET.Element]:
        try:
            resp = await self._client.get(f"{self.base_url}{path}")
            if resp.status_code == 200:
                return strip_ns(resp.content)
            log.debug("GET %s -> HTTP %s", path, resp.status_code)
        except Exception as e:
            log.debug("GET %s error: %s", path, e)
        return None

    async def get_raw(self, path: str) -> Optional[str]:
        try:
            resp = await self._client.get(f"{self.base_url}{path}")
            if resp.status_code == 200:
                return resp.text
        except Exception as e:
            log.debug("GET raw %s error: %s", path, e)
        return None

    async def put_xml(self, path: str, xml_body: str) -> bool:
        try:
            headers = {"Content-Type": 'application/xml; charset="UTF-8"'}
            resp = await self._client.put(
                f"{self.base_url}{path}",
                content=xml_body.encode("utf-8"),
                headers=headers,
            )
            if resp.status_code == 200:
                return True
            log.warning("PUT %s -> HTTP %s: %s", path, resp.status_code, resp.text[:200])
        except Exception as e:
            log.error("PUT %s error: %s", path, e)
        return False

    async def get_device_info(self) -> Dict[str, str]:
        root = await self.get_xml("/ISAPI/System/deviceInfo")
        if root is None:
            return {}
        return {
            "model": root.findtext("model", default="Hikvision"),
            "firmware": root.findtext("firmwareVersion", default=""),
            "serial": root.findtext("serialNumber", default=""),
            "type": root.findtext("deviceType", default="IPCamera"),
            "ip_channels": root.findtext("ipChannelNum", default="0"),
            "analog_channels": root.findtext("analogChannelNum", default="0"),
        }

    async def get_nvr_channels_status(self) -> Dict[int, bool]:
        root = await self.get_xml("/ISAPI/ContentMgmt/InputProxy/channels/status")
        if root is None:
            return {}
        statuses: Dict[int, bool] = {}
        for item in root.findall("InputProxyChannelStatus"):
            ch_id = item.findtext("id")
            if ch_id and ch_id.isdigit():
                statuses[int(ch_id)] = item.findtext("online", default="false").lower() == "true"
        return statuses

    async def check_reachable(self) -> bool:
        """Возвращает True, если устройство отвечает на /ISAPI/System/deviceInfo."""
        return bool(await self.get_device_info())

    async def get_nvr_channels(self) -> Optional[List[Dict[str, object]]]:
        info = await self.get_device_info()
        if not info:
            # Устройство недоступно — не подставляем фиктивные каналы.
            return None
        try:
            total_ip = int(info.get("ip_channels", 0))
        except ValueError:
            total_ip = 0

        root = await self.get_xml("/ISAPI/ContentMgmt/InputProxy/channels")
        statuses = await self.get_nvr_channels_status()

        configured: Dict[int, Dict[str, str]] = {}
        if root is not None:
            for ch in root.findall("InputProxyChannel"):
                ch_id_str = ch.findtext("id")
                if not ch_id_str or not ch_id_str.isdigit():
                    continue
                cid = int(ch_id_str)
                ch_name = (ch.findtext("name") or "").strip() or f"Channel_{cid}"
                src = ch.find("sourceInputPortDescriptor")
                model = src.findtext("model", default="") if src is not None else ""
                configured[cid] = {"name": ch_name, "model": model}

        max_ch = max([total_ip] + list(configured.keys()) + [1])
        channels = []
        for cid in range(1, max_ch + 1):
            meta = configured.get(cid, {})
            channels.append({
                "id": cid,
                "name": meta.get("name") or f"Channel_{cid}",
                "model": meta.get("model", ""),
                "online": statuses.get(cid, cid in configured),
            })
        return channels

    async def get_osd_lines(self, channel: int) -> List[Dict[str, str]]:
        root = await self.get_xml(f"/ISAPI/System/Video/inputs/channels/{channel}/overlays/text")
        if root is None:
            return []
        lines = []
        for item in root.findall("TextOverlay"):
            line_id = item.findtext("id")
            if line_id:
                lines.append({
                    "id": int(line_id),
                    "enabled": item.findtext("enabled", default="false") == "true",
                    "text": item.findtext("displayText", default=""),
                })
        return lines

    async def set_osd_text(self, channel: int, line_id: int, text: str) -> bool:
        path = f"/ISAPI/System/Video/inputs/channels/{channel}/overlays/text"
        raw_xml = await self.get_raw(path)
        if not raw_xml:
            log.warning("Не удалось прочитать текущий OSD с канала %s", channel)
            return False

        ns_match = re.search(r'xmlns="([^"]+)"', raw_xml)
        ns = ns_match.group(1) if ns_match else "http://www.hikvision.com/ver20/XMLSchema"
        ET.register_namespace("", ns)

        root = ET.fromstring(raw_xml.encode("utf-8"))
        q_overlay = f"{{{ns}}}TextOverlay"
        q_id = f"{{{ns}}}id"
        q_enabled = f"{{{ns}}}enabled"
        q_text = f"{{{ns}}}displayText"
        q_px = f"{{{ns}}}positionX"
        q_py = f"{{{ns}}}positionY"

        target_node = None
        for node in root.findall(q_overlay):
            if node.findtext(q_id) == str(line_id):
                target_node = node
                break

        if target_node is None:
            target_node = ET.SubElement(root, q_overlay)
            ET.SubElement(target_node, q_id).text = str(line_id)
            en_el = ET.SubElement(target_node, q_enabled)
            px_el = ET.SubElement(target_node, q_px)
            py_el = ET.SubElement(target_node, q_py)
            txt_el = ET.SubElement(target_node, q_text)
            px_el.text = "50"
            py_el.text = str(48 + (line_id - 1) * 40)
        else:
            en_el = target_node.find(q_enabled)
            if en_el is None:
                en_el = ET.SubElement(target_node, q_enabled)
            txt_el = target_node.find(q_text)
            if txt_el is None:
                txt_el = ET.SubElement(target_node, q_text)

        en_el.text = "true" if text else "false"
        txt_el.text = text

        updated_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
        return await self.put_xml(path, updated_xml)

    async def get_io_outputs(self) -> Optional[List[int]]:
        root = await self.get_xml("/ISAPI/System/IO/outputs")
        if root is None:
            return None
        ids = []
        for port in root.findall("IOOutputPort"):
            pid = port.findtext("id")
            if pid and pid.isdigit():
                ids.append(int(pid))
        return ids

    async def get_anpr_plates(self, channel: int, after_pic_name: str) -> Optional[List[Dict[str, str]]]:
        path = f"/ISAPI/Traffic/channels/{channel}/vehicleDetect/plates"
        body = f"<AfterTime><picTime>{after_pic_name}</picTime></AfterTime>"
        try:
            resp = await self._client.post(
                f"{self.base_url}{path}",
                content=body.encode("utf-8"),
                headers={"Content-Type": 'application/xml; charset="UTF-8"'},
                timeout=5.0,
            )
            if not 200 <= resp.status_code < 300:
                log.debug("POST %s -> HTTP %s", path, resp.status_code)
                return None

            root = strip_ns(resp.content)
            plates_root = root if root.tag == "Plates" else root.find(".//Plates")
            if plates_root is None:
                log.debug("POST %s returned XML without a Plates element", path)
                return None

            plates = []
            for plate in plates_root.findall("Plate"):
                fields: Dict[str, str] = {}
                for elem in plate.iter():
                    if elem is plate or len(elem) > 0 or elem.text is None:
                        continue
                    value = elem.text.strip()
                    if value:
                        fields[elem.tag] = value
                if fields:
                    plates.append(fields)
            return plates
        except Exception as e:
            log.debug("POST %s error: %s", path, e)
            return None

    async def trigger_io_output(self, output_id: int, state: bool) -> bool:
        val = "high" if state else "low"
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<IOPortData version="2.0" xmlns="http://www.hikvision.com/ver20/XMLSchema">'
            f"<outputState>{val}</outputState>"
            "</IOPortData>"
        )
        return await self.put_xml(f"/ISAPI/System/IO/outputs/{output_id}/trigger", xml_body)

    async def set_ircut_mode(self, channel: int, mode: str) -> bool:
        if mode not in ("auto", "day", "night"):
            return False
        xml_body = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<IrcutFilter version="2.0" xmlns="http://www.hikvision.com/ver20/XMLSchema">'
            f"<IrcutFilterType>{mode}</IrcutFilterType>"
            "</IrcutFilter>"
        )
        return await self.put_xml(f"/ISAPI/Image/channels/{channel}/ircutFilter", xml_body)

    async def goto_ptz_preset(self, channel: int, preset_id: int) -> Tuple[bool, str]:
        if channel < 1 or preset_id < 1:
            return False, "Некорректный канал или номер пресета"
        path = f"/ISAPI/PTZCtrl/channels/{channel}/presets/{preset_id}/goto"
        try:
            # Hikvision's PTZ goto endpoint, as used by Node-RED, is an empty-body PUT.
            resp = await self._client.put(f"{self.base_url}{path}", content=b"")
            detail = f"HTTP {resp.status_code}"
            if not 200 <= resp.status_code < 300:
                response_text = " ".join(resp.text.split())[:200]
                if response_text:
                    detail = f"{detail}: {response_text}"
                log.warning("PUT %s -> %s", path, detail)
                return False, detail

            # Some Hikvision firmwares return an ISAPI error inside a 2xx response.
            try:
                root = strip_ns(resp.content)
            except ET.ParseError:
                root = None
            if root is not None and root.tag == "ResponseStatus":
                status_code = (root.findtext("statusCode") or "").strip()
                status_string = (root.findtext("statusString") or "").strip()
                sub_status = (root.findtext("subStatusCode") or "").strip()
                parts = [
                    part
                    for part in (status_string, sub_status, f"код {status_code}" if status_code else "")
                    if part
                ]
                if parts:
                    detail = f"{detail}: {' / '.join(parts)}"
                failed_status = (status_code and status_code != "1") or (
                    sub_status and sub_status.lower() not in ("ok", "success")
                )
                if failed_status:
                    log.warning("PUT %s -> ISAPI %s", path, detail)
                    return False, detail

            log.info("PUT %s -> %s", path, detail)
            return True, detail
        except Exception as e:
            log.error("PUT %s error: %s", path, e)
            return False, str(e)

    async def get_snapshot(self, channel: int) -> Optional[bytes]:
        """Возвращает JPEG-кадр канала (снимок) или None при ошибке.

        Разные прошивки используют разный формат номера потока в пути
        (1, 101, 102...). Перебираем несколько вариантов и возвращаем первый
        успешный кадр.
        """
        candidates = (
            f"/ISAPI/Streaming/channels/{channel}/picture",
            f"/ISAPI/Streaming/channels/{channel}01/picture",
            f"/ISAPI/Streaming/channels/{channel}02/picture",
            f"/ISAPI/ContentMgmt/StreamingProxy/channels/{channel}01/picture",
        )
        last_status = None
        for path in candidates:
            try:
                resp = await self._client.get(f"{self.base_url}{path}", timeout=15.0)
                if resp.status_code == 200 and resp.content:
                    return resp.content
                last_status = resp.status_code
                log.debug("GET %s -> HTTP %s", path, resp.status_code)
            except Exception as e:
                log.debug("GET %s error: %s", path, e)
        if last_status is not None:
            log.warning("Снимок: все пути вернули ошибку (последний HTTP %s)", last_status)
        else:
            log.warning("Снимок: ни один путь не ответил (ошибки соединения)")
        return None
