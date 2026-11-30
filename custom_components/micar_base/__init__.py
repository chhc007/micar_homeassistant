"""micar_base 集成入口：状态查询 + 远程控制（无 license、无统计）。"""
from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import (
    DOMAIN, SERVICE_REFRESH, CONF_SCAN_INTERVAL, CONF_PASS_TOKEN, CONF_CUSER_ID, CONF_USER_ID,
    CONF_MOBILE_ID, CONF_DEVICE_ID, CONF_VID, CONF_CAR_MODEL,
    CONF_CAR_PLATE, CONF_CAR_NAME, FREE_IIDS,
    APP_DEVICE_ID,
)
from .api import MicarAPI
from .coordinator import MicarDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["climate", "device_tracker", "sensor", "lock", "switch", "select", "button"]
SERVICE_REFRESH_SCHEMA = vol.Schema(
    {vol.Required(ATTR_DEVICE_ID): vol.All(cv.ensure_list, [cv.string])}
)


async def _async_refresh_device_status(call: ServiceCall) -> None:
    """立即刷新所选 micar_base 车辆设备的状态。"""
    hass = call.hass
    registry = dr.async_get(hass)
    coordinators: dict[str, MicarDataUpdateCoordinator] = {}
    for device_id in call.data[ATTR_DEVICE_ID]:
        device = registry.async_get(device_id)
        if device is None:
            raise HomeAssistantError(f"未找到设备 {device_id}")
        for entry_id in device.config_entries:
            coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
            if coordinator is not None:
                coordinators[entry_id] = coordinator
    if not coordinators:
        raise HomeAssistantError("所选设备不属于 micar_base 或集成尚未加载")
    for coordinator in coordinators.values():
        await coordinator.async_refresh()
        if not coordinator.last_update_success:
            raise HomeAssistantError(f"刷新车辆状态失败：{coordinator.device_name}")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """建立 API 客户端 + 协调器（Base 版——无 license）。"""
    api = MicarAPI()
    data = entry.data
    api.cookies["cUserId"] = data.get(CONF_CUSER_ID, "")
    api.cookies["userId"] = data.get(CONF_USER_ID, "")
    # 设备 ID：主账号模式为用户填写的手机小米汽车 App deviceId；
    # 共享账号模式为登录时自动生成的 App 风格 deviceId（续期绑定、API mobileId 均用此值）
    api.device_id = data.get(CONF_DEVICE_ID, "")
    if not api.device_id:
        # 旧版配置（v0.2.4 之前）无 deviceId 字段：兜底用原常量并提醒重新配置
        _LOGGER.warning(
            "micar_base 旧版配置缺少设备 ID（deviceId），已临时使用默认值。"
            "请删除该集成后重新添加，并按需选择主账号/共享账号模式（见 README 教程）"
        )
        api.device_id = APP_DEVICE_ID
    api.mobile_id = data.get(CONF_MOBILE_ID) or api.device_id
    api.vid = data.get(CONF_VID, "")
    # 首次同步 token（passToken → 280 token + ph/slh + mobileId）
    try:
        tokens = await hass.async_add_executor_job(
            api.refresh_token, data.get(CONF_PASS_TOKEN, ""), data.get(CONF_USER_ID, ""))
        api.cookies.update(tokens)
        api.cookies["mobileId"] = api.mobile_id
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("micar_base 启动续期失败: %s", err)

    car_model = data.get(CONF_CAR_MODEL, "")
    iids = list(FREE_IIDS)

    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL, data.get(CONF_SCAN_INTERVAL))
    coordinator = MicarDataUpdateCoordinator(
        hass, api, iids, data.get(CONF_PASS_TOKEN, ""), car_model=car_model,
        car_plate=data.get(CONF_CAR_PLATE, ""), car_name=data.get(CONF_CAR_NAME, ""),
        scan_interval=scan_interval)
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    if not hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        hass.services.async_register(
            DOMAIN, SERVICE_REFRESH, _async_refresh_device_status,
            schema=SERVICE_REFRESH_SCHEMA)
    entry.async_on_unload(entry.add_update_listener(async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """选项更新后立即应用轮询间隔，无需重载集成。"""
    coordinator: MicarDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.set_scan_interval(
        entry.options.get(CONF_SCAN_INTERVAL, entry.data.get(CONF_SCAN_INTERVAL)))


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """卸载平台。"""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, SERVICE_REFRESH)
    return unload_ok
