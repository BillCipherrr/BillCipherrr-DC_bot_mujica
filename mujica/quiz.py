"""問答遊戲的規則：挑訊息、出題、計分（不依賴 discord）。"""
import random
import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

MIN_TEXT = 6
MAX_TEXT = 150
MIN_AUTHORS = 3
MAX_OPTIONS = 4
MAX_SCORE = 1000

_CUSTOM_EMOJI = re.compile(r"<a?:\w+:\d+>")
_URL = re.compile(r"https?://\S+")
# 可能含有個資（信箱、電話、帳號等長數字）的訊息整則不用，比遮罩更不容易漏
_PRIVATE = re.compile(r"\S+@\S+\.\w+|\d(?:[\s().-]*\d){6,}")
# 指令、引用別人的話
_SKIPPED_PREFIXES = ("/", "!", "?", "$", "-", ".", ">")


@dataclass(frozen=True)
class ChatMessage:
    author_id: int
    text: str
    url: str


@dataclass(frozen=True)
class Question:
    text: str
    options: tuple[str, ...]
    answer: int  # options 的索引
    source_url: str


def clean_text(raw: str) -> str | None:
    """整理成可以出題的一行文字；不適合出題時回傳 None。"""
    text = raw.strip()
    # 防雷標籤與程式碼區塊不適合直接貼出來
    if text.startswith(_SKIPPED_PREFIXES) or "||" in text or "```" in text:
        return None
    # 先去掉表情符號與網址，它們的編號才不會被當成電話
    text = " ".join(_URL.sub(" ", _CUSTOM_EMOJI.sub(" ", text)).split())
    if _PRIVATE.search(text):
        return None
    if not MIN_TEXT <= len(text) <= MAX_TEXT or sum(ch.isalnum() for ch in text) < MIN_TEXT:
        return None
    return text


def usable_messages(messages: Sequence[ChatMessage], opted_out: Collection[int]) -> list[ChatMessage]:
    """留下可以出題的訊息；不只一個人說過的話沒有唯一答案，也會排除。"""
    cleaned = []
    speakers: dict[str, set[int]] = {}
    for message in messages:
        text = clean_text(message.text)
        if text is None:
            continue
        speakers.setdefault(text.casefold(), set()).add(message.author_id)
        if message.author_id not in opted_out:
            cleaned.append(ChatMessage(message.author_id, text, message.url))
    return [m for m in cleaned if len(speakers[m.text.casefold()]) == 1]


def build_who_said(
    messages: Sequence[ChatMessage], names: Mapping[int, str], count: int, rng: random.Random
) -> list[Question]:
    """出「這句話是誰說的」。`names` 是可以當選項的成員；人數不足時回傳空清單。"""
    name_counts = Counter(names.values())
    # 同名的人無法從選項分辨，都不使用
    names = {user_id: name for user_id, name in names.items() if name_counts[name] == 1}

    by_author: dict[int, list[ChatMessage]] = {}
    seen = set()
    for message in messages:
        key = message.text.casefold()
        if message.author_id in names and key not in seen:
            seen.add(key)
            by_author.setdefault(message.author_id, []).append(message)
    if len(by_author) < MIN_AUTHORS:
        return []
    for pool in by_author.values():
        rng.shuffle(pool)

    # 每一輪每人最多出一題，話多的人才不會佔滿整場
    picked: list[ChatMessage] = []
    while len(picked) < count and any(by_author.values()):
        authors = [author for author, pool in by_author.items() if pool]
        rng.shuffle(authors)
        picked += [by_author[author].pop() for author in authors[:count - len(picked)]]
    rng.shuffle(picked)

    questions = []
    for message in picked:
        others = [author for author in by_author if author != message.author_id]
        options = [message.author_id, *rng.sample(others, min(MAX_OPTIONS - 1, len(others)))]
        rng.shuffle(options)
        questions.append(Question(
            text=message.text,
            options=tuple(names[author] for author in options),
            answer=options.index(message.author_id),
            source_url=message.url,
        ))
    return questions


def answer_score(elapsed: float, limit: float) -> int:
    """答對的得分：立刻作答 1000 分，拖到最後一刻 500 分。"""
    ratio = min(max(elapsed / limit, 0.0), 1.0)
    return round(MAX_SCORE * (1 - ratio / 2))


def ranking(scores: Mapping[int, int]) -> list[tuple[int, int, int]]:
    """依分數排序，回傳 (名次, 使用者 ID, 分數)；同分同名次。"""
    ordered = sorted(scores.items(), key=lambda item: -item[1])
    result: list[tuple[int, int, int]] = []
    for position, (user_id, score) in enumerate(ordered, start=1):
        rank = result[-1][0] if result and result[-1][2] == score else position
        result.append((rank, user_id, score))
    return result
