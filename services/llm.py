"""呼叫 Gemini 產生 JSON。只能搭配付費層的金鑰：免費層會把內容用來改進 Google 的產品。"""
import asyncio
import json
import logging
import os
from dataclasses import dataclass

import aiohttp

logger = logging.getLogger(__name__)

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-3.8-flash"
# 每百萬 token 的美元價格（gemini-3.8-flash，2027 年 1 月起），用來估算花費；換成更貴的模型時要一起改
INPUT_PRICE = 1.50
OUTPUT_PRICE = 7.50
MAX_OUTPUT_TOKENS = 16_000
TIMEOUT = 180  # 秒
RETRY_DELAY = 3  # 秒


class LLMError(Exception):
    """產生失敗。訊息可以直接顯示給使用者；`cost` 是這次仍然花掉的美元。"""

    def __init__(self, message: str, cost: float = 0.0):
        super().__init__(message)
        self.cost = cost


@dataclass(frozen=True)
class LLMResult:
    data: object
    cost: float  # 估計的美元花費


def is_configured() -> bool:
    return bool(os.getenv("GEMINI_API_KEY"))


def _estimate_cost(body: dict) -> float:
    usage = body.get("usageMetadata") or {}
    output = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    return (usage.get("promptTokenCount", 0) * INPUT_PRICE + output * OUTPUT_PRICE) / 1_000_000


async def _post(url: str, headers: dict, payload: dict) -> tuple[int, dict]:
    timeout = aiohttp.ClientTimeout(total=TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as session, session.post(url, headers=headers, json=payload) as r:
        try:
            body = await r.json(content_type=None)
        except ValueError:
            body = {}
        return r.status, body if isinstance(body, dict) else {}


async def generate_json(system: str, prompt: str, schema: dict) -> LLMResult:
    """要求模型依 `schema` 回傳 JSON。失敗時丟出 LLMError。

    日誌只記錄狀態碼與錯誤代碼，不記錄提示詞或回應，因為裡面有成員的對話。
    """
    model = os.getenv("QUIZ_MODEL") or DEFAULT_MODEL
    headers = {"x-goog-api-key": os.getenv("GEMINI_API_KEY", "")}
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
            "thinkingConfig": {"thinkingLevel": "MEDIUM"},
            "responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}},
        },
        "store": False,  # 不要把對話留在 AI Studio 的日誌
    }

    for attempt in range(2):
        try:
            status, body = await _post(API_URL.format(model=model), headers, payload)
        except asyncio.TimeoutError:
            logger.error("Gemini 逾時")
            raise LLMError("AI 出題逾時，請稍後再試。") from None
        except aiohttp.ClientError as e:
            logger.error("Gemini 連線失敗：%s", type(e).__name__)
            status, body = 503, {}
        if status < 500 or attempt:
            break
        await asyncio.sleep(RETRY_DELAY)

    if status != 200:
        error = body.get("error")
        logger.error("Gemini 回傳 HTTP %s（%s）", status, error.get("status") if isinstance(error, dict) else "未知")
        if status in (402, 429):
            raise LLMError("AI 額度已用完或請求太頻繁，請稍後再試。")
        if status >= 500:
            raise LLMError("AI 服務暫時無法使用，請稍後再試。")
        raise LLMError("AI 服務設定有誤，請聯絡機器人管理員。")

    cost = _estimate_cost(body)
    candidate = (body.get("candidates") or [{}])[0]
    if candidate.get("finishReason") != "STOP":
        reason = candidate.get("finishReason") or (body.get("promptFeedback") or {}).get("blockReason")
        logger.error("Gemini 沒有完成輸出：%s", reason)
        raise LLMError("AI 無法用這段對話出題，請換個時間範圍再試。", cost)
    text = "".join(
        part.get("text", "") for part in candidate.get("content", {}).get("parts", []) if not part.get("thought")
    )
    try:
        return LLMResult(json.loads(text), cost)
    except ValueError:
        logger.error("Gemini 回傳的不是 JSON")
        raise LLMError("AI 回傳的格式有誤，請再試一次。", cost) from None
