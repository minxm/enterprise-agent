"""Connection labels are observability strings, not authorization decisions."""

from __future__ import annotations

import multiprocessing as mp

import pytest

from app.persistence import connection_identity as identity
from app.persistence.connection_identity import (
    POOL_AGENT,
    POOL_CHECKPOINT,
    POOL_MEMORY,
    ConnectionIdentity,
    normalize_build_version,
    require_application_name,
)


class _Rows:
    def __init__(self, value: str) -> None:
        self.value = value

    def execute(self, query, params=None):
        return self

    def fetchone(self):
        return {"application_name": self.value}


def _child(queue: mp.Queue) -> None:
    label = ConnectionIdentity("legacy", "")
    queue.put(label.instance_id)


def test_legacy_and_grant_labels_keep_the_validated_mode():
    legacy = ConnectionIdentity("legacy", "abc1234", "0123456789ab")
    grant = ConnectionIdentity(" grant ", "abc1234", "0123456789ab")
    assert legacy.application_name(POOL_AGENT) == (
        "ea.py;id=0123456789ab;auth=legacy;build=abc1234;pool=agent"
    )
    assert grant.application_name(POOL_CHECKPOINT) == (
        "ea.py;id=0123456789ab;auth=grant;build=abc1234;pool=checkpoint"
    )
    assert len(grant.application_name(POOL_CHECKPOINT).encode("ascii")) <= 63


def test_processes_receive_different_instance_ids():
    context = mp.get_context("spawn")
    queue: mp.Queue = context.Queue()
    processes = [context.Process(target=_child, args=(queue,)) for _ in range(2)]
    for process in processes:
        process.start()
    identifiers = [queue.get(timeout=30) for _ in processes]
    for process in processes:
        process.join(timeout=30)
        assert process.exitcode == 0
    assert identifiers[0] != identifiers[1]
    assert all(len(item) == 12 for item in identifiers)


def test_one_process_uses_one_instance_and_distinct_pool_names():
    label = ConnectionIdentity("legacy", "unknown")
    agent = label.application_name(POOL_AGENT)
    checkpoint = label.application_name(POOL_CHECKPOINT)
    assert agent.rsplit(";pool=", 1)[0] == checkpoint.rsplit(";pool=", 1)[0]
    assert agent.endswith(";pool=agent")
    assert checkpoint.endswith(";pool=checkpoint")
    assert label.application_name(POOL_AGENT) == agent


def test_missing_or_unusable_build_is_unknown_and_not_truncated():
    assert normalize_build_version("") == "unknown"
    assert normalize_build_version(None) == "unknown"
    assert normalize_build_version("  ") == "unknown"
    assert normalize_build_version("release/1.2.3-long") == "unknown"
    assert ConnectionIdentity("legacy", "release/1.2.3-long", "0123456789ab").build_version == "unknown"


def test_memory_pool_name_is_explicit_and_within_the_limit():
    label = ConnectionIdentity("legacy", "unknown", "0123456789ab")
    name = label.application_name(POOL_MEMORY)
    assert name == "ea.py;id=0123456789ab;auth=legacy;build=unknown;pool=memory"
    assert len(name.encode("ascii")) <= 63
    assert name != label.application_name(POOL_AGENT)
    assert name != label.application_name(POOL_CHECKPOINT)
    with pytest.raises(ValueError, match="连接池名称不合法"):
        label.application_name("business")


def test_illegal_mode_is_rejected_and_not_rewritten_as_grant():
    with pytest.raises(ValueError, match="必须明确配置 memory 授权模式"):
        ConnectionIdentity("silent", "abc1234")
    with pytest.raises(ValueError, match="必须明确配置 memory 授权模式"):
        ConnectionIdentity("", "abc1234")


def test_startup_mismatch_fails_instead_of_claiming_the_label():
    connection = _Rows("other")
    with pytest.raises(RuntimeError, match="不能把该连接池用于排空判断"):
        require_application_name(connection, "ea.py;id=0123456789ab;auth=legacy;build=unknown;pool=agent")
    require_application_name(
        _Rows("ea.py;id=0123456789ab;auth=legacy;build=unknown;pool=agent"),
        "ea.py;id=0123456789ab;auth=legacy;build=unknown;pool=agent",
    )


def test_process_identity_follows_validated_settings_and_does_not_relabel(monkeypatch):
    monkeypatch.setattr(identity, "_process_identity", None)

    class _Settings:
        memory_authorization_mode = "legacy"
        build_version = ""

    first = identity.process_connection_identity(_Settings())
    second = identity.process_connection_identity(_Settings())
    assert first.instance_id == second.instance_id
    assert first.authorization_mode == "legacy"
    assert first.build_version == "unknown"
    _Settings.memory_authorization_mode = "grant"
    with pytest.raises(RuntimeError, match="进程连接身份与当前配置不一致"):
        identity.process_connection_identity(_Settings())
