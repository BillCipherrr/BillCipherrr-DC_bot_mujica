"""異常通知：透過 Discord webhook 告訴管理者（未設定 ALERT_WEBHOOK_URL 時只寫日誌）。"""
import logging
import os

import aiohttp

from mujica.urls import truncate

logger = logging.getLogger(__name__)


async def send_alert(message: str) -> bool:
    """送出通知並回傳是否成功。通知失敗絕不能影響機器人本身，所以不會丟出例外。"""
    logger.warning("[ALERT] %s", message)
    url = os.getenv("ALERT_WEBHOOK_URL")
    if not url:
        return False
    payload = {"content": truncate(f"⚠️ Mujica：{message}", 2000), "allowed_mentions": {"parse": []}}
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session, session.post(url, json=payload) as response:
            if response.status < 300:
                return True
            logger.error("通知送出失敗：HTTP %s", response.status)
    except Exception as e:  # noqa: BLE001  # 不記錄 traceback，原因見下
        # 只記錄例外類型：訊息可能包含 webhook 網址，而網址本身就是密碼
        logger.error("通知送出失敗：%s", type(e).__name__)
    return False
