import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from mujica.quiz import (
    MAX_TRANSCRIPT_CHARS,
    ChatMessage,
    answer_score,
    build_transcript,
    check_questions,
    clean_text,
    frequent_authors,
    ranking,
)

NAMES = {11: "小明", 22: "小華"}
WHEN = datetime(2026, 12, 23, 13, 5, tzinfo=timezone.utc)


def _chat(message_id, author, text, reply_to=None):
    return ChatMessage(message_id, author, text, WHEN, f"https://discord.com/channels/1/2/{message_id}", reply_to)


def _transcript():
    return build_transcript([
        _chat(101, 11, "我決定週末去爬合歡山"),
        _chat(102, 22, "結果 <@11> 睡過頭，沒去成，哈哈", reply_to=101),
    ], NAMES)


def _item(**overrides):
    return {
        "question": "USER1 週末的爬山計畫後來怎麼了？",
        "correct_option": "睡過頭沒去成",
        "wrong_options": ["下大雨取消", "成功登頂", "改去看電影"],
        "explanation": "USER2 說 USER1 沒去成。",
        "source_id": 2,
        "source_quote": "睡過頭，沒去成",
    } | overrides


def _check(*items, count=10, seed=1):
    return check_questions({"questions": list(items)}, _transcript(), count, random.Random(seed))


@pytest.mark.parametrize("raw", [
    "！！！？？",  # 沒有實際文字
    "/play 某一首很好聽的歌",
    "> 引用別人說過的話",
    "https://example.com/a/very/long/link",
    "<:pepe:123456789012345678>",
    "<@123456789012345678>",
    "結局是||兇手其實是管家||喔",
    "```print('hello world')```",
    "我的信箱是 someone@example.com 記得寄",
    "打給我 0912-345-678 就可以了",
    "匯到 1234 5678 9012 這個帳號",
])
def test_unsuitable_messages_are_not_sent(raw):
    assert clean_text(raw) is None


def test_ids_inside_links_emoji_and_mentions_are_not_mistaken_for_phone_numbers():
    raw = "今天要早睡\n<@123456789012345678> <:ok:123456789012345678> <#123456789012345678> https://x.y/123456789"
    assert clean_text(raw) == "今天要早睡 <@123456789012345678>"
    assert clean_text("...好吧就這樣") == "...好吧就這樣"


def test_prompt_uses_aliases_instead_of_names_and_ids():
    prompt = _transcript().prompt(5)
    assert "#1 [2026-12-23 21:05] USER1: 我決定週末去爬合歡山" in prompt
    assert "#2 [2026-12-23 21:05] USER2（回覆 #1）: 結果 USER1 睡過頭" in prompt
    assert not any(secret in prompt for secret in ("小明", "小華", "<@", "discord.com"))


def test_members_left_out_are_neither_sent_nor_identified():
    transcript = build_transcript([
        _chat(1, 33, "我不想被拿來出題"), _chat(2, 11, "<@33> 你要一起來嗎"),
    ], NAMES)
    assert [m.text for m in transcript.messages] == ["某人 你要一起來嗎"]


def test_opted_out_members_are_not_counted_as_authors():
    messages = [_chat(1, 11, "a"), _chat(2, 22, "b"), _chat(3, 22, "c"), _chat(4, 33, "d")]
    assert frequent_authors(messages, {33}, 10) == [22, 11]
    assert frequent_authors(messages, set(), 1) == [22]


def test_typed_alias_is_not_replaced_with_someone_elses_name():
    transcript = build_transcript([_chat(1, 11, "帳號叫 USER2 的那個人")], NAMES)
    assert "小華" not in transcript.with_names(transcript.messages[0].text)


def test_truncation_never_leaves_a_broken_mention():
    text = "啊" * 297 + "<@11> 後面還有很多字"
    assert build_transcript([_chat(1, 11, text)], NAMES).messages[0].text == "啊" * 297


def test_long_history_keeps_the_newest_messages_in_order():
    transcript = build_transcript([_chat(n, 11, "字" * 300) for n in range(1, 301)], NAMES)
    ids = [m.id for m in transcript.messages]
    assert ids == sorted(ids) and ids[-1] == 300
    assert sum(len(m.text) for m in transcript.messages) <= MAX_TRANSCRIPT_CHARS


def test_long_history_is_spread_over_the_whole_period():
    """最近的訊息再多，也不能把一年前的對話擠掉。"""
    old = [replace(_chat(n, 11, "字" * 300), created_at=WHEN - timedelta(days=366 - n)) for n in range(1, 366)]
    recent = [_chat(n, 11, "字" * 300) for n in range(1000, 1400)]
    transcript = build_transcript(old + recent, NAMES)
    ids = [m.id for m in transcript.messages]
    assert ids == sorted(ids) and ids[-1] == 1399
    assert ids[0] <= 19 and sum(n < 1000 for n in ids) > len(ids) / 2
    assert sum(len(m.text) for m in transcript.messages) <= MAX_TRANSCRIPT_CHARS


@pytest.mark.parametrize("seed", range(10))
def test_valid_question_gets_names_and_source(seed):
    question, = _check(_item(), seed=seed)
    assert question.text == "小明 週末的爬山計畫後來怎麼了？"
    assert question.options[question.answer] == "睡過頭沒去成"
    assert sorted(question.options) == sorted(["睡過頭沒去成", "下大雨取消", "成功登頂", "改去看電影"])
    assert question.explanation == "小華 說 小明 沒去成。"
    assert (question.source_author, question.source_text) == ("小華", "結果 小明 睡過頭，沒去成，哈哈")
    assert question.source_url.endswith("/102")


@pytest.mark.parametrize("overrides", [
    {"source_id": 0},
    {"source_id": 3},
    {"source_id": "2"},
    {"source_id": 1},  # 原文不在這一則
    {"source_quote": "他後來有去成"},  # 編造的引用
    {"source_quote": "，"},
    {"question": "USER9 週末去哪？"},  # 不存在的成員
    {"question": "是不是睡過頭沒去成？"},  # 洩漏答案
    {"question": ""},
    {"wrong_options": ["睡過頭 沒去成！", "成功登頂", "改去看電影"]},  # 和答案重複
    {"wrong_options": ["下大雨取消", "成功登頂"]},
    {"wrong_options": ["", "成功登頂", "改去看電影"]},
    {"wrong_options": ["很" * 80, "成功登頂", "改去看電影"]},
    {"explanation": "詳見 https://evil.example"},
    {"explanation": None},
])
def test_unverifiable_questions_are_dropped(overrides):
    assert _check(_item(**overrides)) == []


def test_same_source_is_used_once_and_count_is_respected():
    first = _item()
    second = _item(question="USER1 原本要去哪裡？", correct_option="合歡山", source_id=1, source_quote="爬合歡山")
    assert len(_check(first, _item(question="另一種問法？"), second)) == 2
    assert len(_check(first, second, count=1)) == 1


@pytest.mark.parametrize("payload", [None, [], {}, {"questions": None}, {"questions": ["x", None]}])
def test_malformed_output_yields_no_questions(payload):
    assert check_questions(payload, _transcript(), 5, random.Random(1)) == []


def test_faster_answers_score_higher():
    assert answer_score(0, 20) == 1000
    assert answer_score(10, 20) == 750
    assert answer_score(20, 20) == answer_score(25, 20) == 500


def test_ties_share_a_rank():
    assert ranking({1: 500, 2: 900, 3: 500, 4: 0}) == [(1, 2, 900), (2, 1, 500), (2, 3, 500), (4, 4, 0)]
