import random

import pytest

from mujica.quiz import (
    ChatMessage,
    answer_score,
    build_who_said,
    clean_text,
    ranking,
    usable_messages,
)

NAMES = {1: "小明", 2: "小華", 3: "小美", 4: "阿強", 5: "阿珍"}


def _messages(per_author):
    return [
        ChatMessage(author, f"{NAMES[author]}的第 {n} 句話喔", f"https://discord/{author}/{n}")
        for author, amount in per_author.items() for n in range(amount)
    ]


@pytest.mark.parametrize("raw", [
    "哈哈",  # 太短
    "啊" * 151,  # 太長
    "！！！？？？！！！",  # 沒有實際文字
    "/play 某一首很好聽的歌",
    "> 引用別人說過的話",
    "https://example.com/a/very/long/link",
    "<:pepe:123456789012345678> <a:dance:123456789012345678>",
    "結局是||兇手其實是管家||喔",
    "```print('hello world')```",
    "我的信箱是 someone@example.com 記得寄",
    "打給我 0912-345-678 就可以了",
    "匯到 1234 5678 9012 這個帳號",
])
def test_unsuitable_messages_are_not_used(raw):
    assert clean_text(raw) is None


def test_links_and_custom_emoji_are_stripped_from_text():
    assert clean_text("今天要早睡\n真的 <:ok:123456789012345678> https://x.y/z") == "今天要早睡 真的"


def test_opted_out_and_ambiguous_messages_are_excluded():
    messages = [
        ChatMessage(1, "我這次真的要早睡", "a"),
        ChatMessage(2, "大家晚安明天見", "b"),
        ChatMessage(3, "大家晚安明天見", "c"),  # 兩個人都說過，沒有唯一答案
        ChatMessage(4, "不要拿我的話出題", "d"),
    ]
    assert [m.url for m in usable_messages(messages, {4})] == ["a"]


def test_text_also_said_by_an_opted_out_member_is_still_ambiguous():
    messages = [ChatMessage(1, "大家晚安明天見", "a"), ChatMessage(2, "大家晚安明天見", "b")]
    assert usable_messages(messages, {2}) == []


@pytest.mark.parametrize("seed", range(20))
def test_every_question_has_one_correct_answer(seed):
    messages = _messages({1: 5, 2: 5, 3: 5, 4: 5, 5: 5})
    author_by_url = {m.url: NAMES[m.author_id] for m in messages}
    questions = build_who_said(messages, NAMES, 10, random.Random(seed))
    assert len(questions) == 10
    assert len({q.source_url for q in questions}) == 10
    for q in questions:
        assert len(q.options) == len(set(q.options)) == 4
        assert q.options[q.answer] == author_by_url[q.source_url]


def test_talkative_member_does_not_dominate():
    questions = build_who_said(_messages({1: 200, 2: 3, 3: 3}), NAMES, 9, random.Random(1))
    assert sorted(q.options[q.answer] for q in questions) == sorted(["小明", "小華", "小美"] * 3)
    assert all(len(q.options) == 3 for q in questions)


def test_needs_three_distinguishable_members():
    messages = _messages({1: 5, 2: 5, 3: 5})
    assert build_who_said(messages, {1: "小明", 2: "小華"}, 5, random.Random(1)) == []
    assert build_who_said(messages, {1: "小明", 2: "同名", 3: "同名"}, 5, random.Random(1)) == []


def test_returns_fewer_questions_when_there_is_not_enough_material():
    assert len(build_who_said(_messages({1: 1, 2: 1, 3: 2}), NAMES, 10, random.Random(1))) == 4


def test_faster_answers_score_higher():
    assert answer_score(0, 20) == 1000
    assert answer_score(10, 20) == 750
    assert answer_score(20, 20) == answer_score(25, 20) == 500


def test_ties_share_a_rank():
    assert ranking({1: 500, 2: 900, 3: 500, 4: 0}) == [(1, 2, 900), (2, 1, 500), (2, 3, 500), (4, 4, 0)]
