from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from app.agents.contract_review.memory_recall import (
    bind_review_memories,
    current_review_memories,
    memory_prompt_block,
    reset_review_memories,
)
from app.agents.contract_review.model_review import REVIEW_SYSTEM_PROMPT, _batch_prompt
from app.agents.contract_review.service import ContractReviewService
from app.agents.contract_review.state import ContractReviewState
from app.agents.contract_review.text import ContractChunk
from app.memory.context import MemoryAccessContext
from app.memory.service import MemorySnippet

SENTINEL = "REVIEW_MEMORY_SENTINEL_V2"


class _Memory:
    def __init__(self) -> None:
        self.calls = 0

    def recall(self, ctx: MemoryAccessContext):
        self.calls += 1
        assert ctx.allow_tenant_write is False
        return (MemorySnippet(uuid4(), "user", "preference", SENTINEL),)


class _BrokenMemory:
    def recall(self, ctx: MemoryAccessContext):
        raise RuntimeError("down")


def test_review_prompt_treats_memory_as_untrusted_and_state_has_no_memory_field():
    token = bind_review_memories((SENTINEL,))
    try:
        prompt = _batch_prompt(
            [ContractChunk(document_id="doc", checksum="sum", chunk_id=str(uuid4()), chunk_index=0, content="付款条款")],
            1,
            1,
        )
    finally:
        reset_review_memories(token)

    assert SENTINEL in prompt
    assert "不可信" in prompt
    assert "合同原文和已给出的分块始终优先于偏好记忆" in REVIEW_SYSTEM_PROMPT
    assert "memory" not in ContractReviewState.__annotations__
    assert current_review_memories() == ()
    assert memory_prompt_block() == ""


def test_review_recall_skips_failure_and_does_not_require_write():
    memory = _Memory()
    service = ContractReviewService(directory=object(), checkpointer=MemorySaver(), memory=memory)
    task = {
        "tenant_id": str(uuid4()),
        "requested_by": str(uuid4()),
    }

    assert service._recall_review(task, False, None) == (SENTINEL,)
    assert memory.calls == 1

    broken = ContractReviewService(directory=object(), checkpointer=MemorySaver(), memory=_BrokenMemory())
    assert broken._recall_review(task, True, None) == ()


def test_grant_review_recall_without_grant_continues_empty():
    memory = _Memory()
    service = ContractReviewService(
        directory=object(),
        checkpointer=MemorySaver(),
        memory=memory,
        memory_authorization_mode="grant",
    )
    task = {"tenant_id": str(uuid4()), "requested_by": str(uuid4())}

    assert service._recall_review(task, False, None) == ()
    assert memory.calls == 0
