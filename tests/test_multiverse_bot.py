from multiverse_bot.worker import clean_prompt, should_answer_in_group


def test_private_chat_always_answers():
    assert should_answer_in_group("hello", chat_type="private", bot_username="chatgpt_bot", is_reply_to_bot=False)


def test_group_requires_mention_or_reply():
    assert not should_answer_in_group("hello everyone", chat_type="group", bot_username="chatgpt_bot", is_reply_to_bot=False)
    assert should_answer_in_group("@chatgpt_bot hello", chat_type="group", bot_username="chatgpt_bot", is_reply_to_bot=False)
    assert should_answer_in_group("hello", chat_type="supergroup", bot_username="chatgpt_bot", is_reply_to_bot=True)


def test_mention_is_case_insensitive_and_exact():
    assert should_answer_in_group("@CHATGPT_BOT hello", chat_type="group", bot_username="chatgpt_bot", is_reply_to_bot=False)
    assert not should_answer_in_group("@chatgpt_bot_extra hello", chat_type="group", bot_username="chatgpt_bot", is_reply_to_bot=False)


def test_clean_prompt_removes_bot_mention():
    assert clean_prompt("@chatgpt_bot привет", "chatgpt_bot") == "привет"
