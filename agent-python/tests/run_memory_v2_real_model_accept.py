"""Real-model acceptance for memory candidate extract, confirm, and reject.

Loads the process or repository dotenv through Settings. Does not print keys,
tokens, or connection secrets. Uses the isolated it_day104 database only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

from integration_env import load_integration_env
from psycopg import Connection
from psycopg_pool import ConnectionPool

from app.core.config import CHAT_MODEL_NAME, Settings
from app.memory.context import MemoryAccessContext
from app.memory.extract import (
    EXTRACT_SYSTEM_PROMPT,
    conversation_excerpt,
    extract_user_prompt,
    parse_candidates,
)
from app.memory.service import MemoryService
from app.models.chat import ChatClient, ChatError
from app.persistence.migrate import apply_migrations
from app.persistence.postgres import build_conninfo

EVIDENCE = Path(__file__).resolve().parent / "_integration" / "memory_v2_real_model.json"
CONVERSATION = [
    {"role": "user", "content": "以后回答请优先使用表格。纪要请用条目列出。另外本合同金额是 120 万，不要记成偏好。"},
    {"role": "assistant", "content": "已按你的格式要求说明。合同金额属于业务事实，我不会把它当成工作偏好。"},
    {"role": "user", "content": "对，记住格式偏好就行，不要保存合同金额。"},
]


def main() -> int:
    os.environ.pop("AGENT_DISABLE_DOTENV", None)
    settings = Settings()
    report: dict[str, object] = {
        "model": settings.chat_model,
        "default_model": CHAT_MODEL_NAME,
        "key_configured": bool(settings.siliconflow_api_key),
        "blocked": False,
    }
    if settings.chat_model != CHAT_MODEL_NAME:
        report["blocked"] = True
        report["reason"] = "当前聊天模型不是项目默认模型"
        _write(report)
        print("真实模型验收阻塞：当前聊天模型不是项目默认模型")
        return 2
    if not settings.siliconflow_api_key:
        report["blocked"] = True
        report["reason"] = "聊天模型密钥未配置"
        _write(report)
        print("真实模型验收阻塞：聊天模型密钥未配置")
        return 2
    try:
        chat = ChatClient.from_settings(settings)
        excerpt = conversation_excerpt(CONVERSATION)
        raw = chat.complete(system=EXTRACT_SYSTEM_PROMPT, user=extract_user_prompt("user", excerpt))
    except ChatError as exc:
        report["blocked"] = True
        report["reason"] = exc.__class__.__name__
        _write(report)
        print(f"真实模型验收阻塞：{exc.__class__.__name__}")
        return 2
    proposals = parse_candidates(raw)
    report["proposal_count"] = len(proposals)
    report["proposal_types"] = [item[0] for item in proposals]
    report["proposal_contents"] = [item[1] for item in proposals]
    report["dropped_business_fact"] = all("120" not in item[1] and "金额" not in item[1] for item in proposals)
    env = _day104_env()
    settings_db = Settings(
        postgres_host=env.get("POSTGRES_HOST", "127.0.0.1"),
        postgres_port=int(env.get("POSTGRES_PORT", "55600")),
        postgres_db=env["POSTGRES_DB"],
        agent_app_user="agent_app",
        agent_app_password=env["AGENT_APP_PASSWORD"],
        agent_migrator_user="agent_migrator",
        agent_migrator_password=env["AGENT_MIGRATOR_PASSWORD"],
    )
    apply_migrations(settings_db)
    pool = ConnectionPool(
        build_conninfo(
            settings_db.postgres_host,
            settings_db.postgres_port,
            settings_db.postgres_db,
            settings_db.agent_app_user,
            settings_db.agent_app_password,
        ),
        min_size=1,
        max_size=2,
        timeout=10,
        kwargs={"options": "-c search_path=agent"},
        open=True,
    )
    tenant_id, actor_id = uuid4(), uuid4()
    service = MemoryService(pool)
    ctx = MemoryAccessContext.for_trusted_caller(tenant_id=tenant_id, actor_id=actor_id, request_id="memory-v2-model")
    try:
        stored = service.store_candidates(
            ctx,
            scope="user",
            proposals=proposals,
            source_conversation_id=uuid4(),
        )
        duplicate = service.store_candidates(
            ctx,
            scope="user",
            proposals=proposals,
            source_conversation_id=uuid4(),
        )
        report["stored_count"] = len(stored)
        report["duplicate_store_count"] = len(duplicate)
        report["recalled_before_confirm"] = [item.content for item in service.recall(ctx)]
        confirmed = None
        rejected = None
        if stored:
            confirmed = service.confirm_candidate(
                ctx,
                candidate_id=stored[0].id,
                expected_version=stored[0].version,
            )
        reject_raw = chat.complete(
            system=EXTRACT_SYSTEM_PROMPT,
            user=extract_user_prompt(
                "user",
                conversation_excerpt(
                    [
                        {"role": "user", "content": "以后待办请用条目列出，不要写成很长的段落。"},
                        {"role": "assistant", "content": "好的，之后待办会按条目列出。"},
                    ]
                ),
            ),
        )
        reject_proposals = parse_candidates(reject_raw)
        reject_stored = service.store_candidates(
            ctx,
            scope="user",
            proposals=reject_proposals,
            source_conversation_id=uuid4(),
        )
        report["reject_proposal_count"] = len(reject_proposals)
        report["reject_proposal_contents"] = [item[1] for item in reject_proposals]
        if reject_stored:
            rejected = service.reject_candidate(
                ctx,
                candidate_id=reject_stored[0].id,
                expected_version=reject_stored[0].version,
            )
        report["confirmed_source"] = None if confirmed is None else confirmed.source
        report["confirmed_content"] = None if confirmed is None else confirmed.content
        report["rejected_status"] = None if rejected is None else rejected.status
        report["rejected_content"] = None if rejected is None else rejected.content
        report["formal_after"] = [item.content for item in service.list(ctx, scope="user")]
        report["pending_after"] = [item.content for item in service.list_candidates(ctx, scope="user")]
        report["recalled_after"] = [item.content for item in service.recall(ctx)]
        report["passed"] = bool(
            stored
            and confirmed is not None
            and confirmed.source == "user_explicit"
            and report["recalled_before_confirm"] == []
            and confirmed.content in report["formal_after"]
            and rejected is not None
            and rejected.status == "rejected"
            and rejected.content == ""
            and all(item not in report["formal_after"] for item in report.get("reject_proposal_contents", []))
            and report["dropped_business_fact"] is True
            and duplicate == ()
        )
    finally:
        _purge(settings_db, tenant_id)
        pool.close()
    _write(report)
    print("真实模型验收完成" if report.get("passed") else "真实模型验收未通过")
    print(f"model={report['model']} proposals={report.get('proposal_count')} stored={report.get('stored_count')}")
    return 0 if report.get("passed") else 1


def _day104_env() -> dict[str, str]:
    path = Path(__file__).resolve().parent / "_integration" / "it.env"
    os.environ["INTEGRATION_ENV_FILE"] = str(path)
    env = load_integration_env()
    if env.get("POSTGRES_DB") != "it_day104" or env.get("POSTGRES_PORT") != "55600":
        raise SystemExit("真实模型落库只允许隔离库 it_day104:55600")
    return env


def _purge(settings: Settings, tenant_id) -> None:
    connection = Connection.connect(
        build_conninfo(
            settings.postgres_host,
            settings.postgres_port,
            settings.postgres_db,
            settings.agent_migrator_user,
            settings.agent_migrator_password,
        ),
        options="-c search_path=agent",
    )
    try:
        connection.execute("delete from agent.memory_audit where tenant_id = %s", (tenant_id,))
        connection.execute("delete from agent.memory_candidate where tenant_id = %s", (tenant_id,))
        connection.execute("delete from agent.memory_item where tenant_id = %s", (tenant_id,))
        connection.commit()
    finally:
        connection.close()


def _write(report: dict[str, object]) -> None:
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
