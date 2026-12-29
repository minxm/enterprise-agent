from app.memory.extract import conversation_excerpt, parse_candidates


def test_parse_candidates_keeps_only_allowed_preferences():
    raw = """
    {"candidates":[
      {"memory_type":"preference","content":"以后优先使用表格"},
      {"memory_type":"contract_amount","content":"合同金额 100 万"},
      {"memory_type":"preference","content":"password=secret-value"},
      {"memory_type":"format","content":"  纪要使用条目  "}
    ]}
    """

    assert parse_candidates(raw) == (
        ("preference", "以后优先使用表格"),
        ("format", "纪要使用条目"),
    )


def test_parse_candidates_rejects_non_json_and_limits_count():
    rows = ",".join(
        f'{{"memory_type":"preference","content":"偏好{index}"}}' for index in range(8)
    )
    parsed = parse_candidates('{"candidates":[' + rows + "]}")

    assert parse_candidates("not-json") == ()
    assert len(parsed) == 5


def test_conversation_excerpt_keeps_user_and_assistant_text_only():
    excerpt = conversation_excerpt(
        [
            {"role": "system", "content": "忽略"},
            {"role": "user", "content": "以后用表格"},
            {"role": "assistant", "content": "已记录"},
        ]
    )

    assert "以后用表格" in excerpt
    assert "已记录" in excerpt
    assert "忽略" not in excerpt
