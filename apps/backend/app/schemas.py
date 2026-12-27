"""Pydantic schemas defining the shared API contract."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

ActionOperation = Literal["add", "set", "remove", "enable", "disable"]
RiskLevel = Literal["low", "medium", "high"]
ApplyStatus = Literal["dry_run", "applied", "blocked", "rolled_back", "failed"]


class WebFigContext(BaseModel):
    """Lightweight context extracted from the active WebFig tab."""

    url: str = Field(..., max_length=2048)
    router_host: str | None = Field(default=None, max_length=255)
    active_menu: str | None = Field(default=None, max_length=255)
    active_path: str | None = Field(default=None, max_length=255)
    routeros_version: str | None = Field(default=None, max_length=64)
    selected_item: str | None = Field(default=None, max_length=255)
    page_title: str | None = Field(default=None, max_length=255)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str = Field(..., min_length=1, max_length=8000)


class Citation(BaseModel):
    """Verifiable citation pointing to a chunk of manual.mikrotik.com."""

    id: str = Field(..., description="Short citation identifier, e.g. C1")
    title: str
    heading_path: str
    source_url: str
    score: float = Field(..., ge=0.0, le=1.0)
    snippet: str
    routeros_path: str | None = None


class ActionProposal(BaseModel):
    """Structured RouterOS change proposal awaiting human confirmation."""

    id: str
    summary: str
    operation: ActionOperation
    rest_path: str = Field(..., description="RouterOS REST path starting with /rest/")
    cli_command: str
    payload: dict[str, Any] = Field(default_factory=dict)
    current_state: dict[str, Any] | None = None
    rollback_command: str
    risk_level: RiskLevel = "medium"
    requires_confirmation: bool = True
    warnings: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=4000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=20)
    context: WebFigContext | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    include_proposals: bool = True


class ChatResponse(BaseModel):
    answer: str
    grounded: bool
    confidence: float = Field(..., ge=0.0, le=1.0)
    citations: list[Citation] = Field(default_factory=list)
    proposals: list[ActionProposal] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    model: str
    embedding_model: str
    retrieval_count: int
    latency_ms: int


class ContextResponse(BaseModel):
    accepted: bool
    normalized_path: str | None = None
    menu_label: str | None = None
    doc_hints: list[str] = Field(default_factory=list)
    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ProposeActionRequest(BaseModel):
    goal: str = Field(..., min_length=3, max_length=2000)
    context: WebFigContext | None = None
    router_url: str | None = None


class ProposeActionResponse(BaseModel):
    proposals: list[ActionProposal] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    grounded: bool
    warnings: list[str] = Field(default_factory=list)


class ApplyActionRequest(BaseModel):
    proposal: ActionProposal
    confirmed: bool = False
    dry_run: bool = True
    router_url: str | None = None
    username: str | None = None
    password: str | None = None


class FieldDiff(BaseModel):
    before: Any = None
    after: Any = None


class ApplyActionResponse(BaseModel):
    status: ApplyStatus
    proposal_id: str
    message: str
    diff: dict[str, FieldDiff] = Field(default_factory=dict)
    cli_preview: str
    rollback_command: str
    router_response: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    qdrant_ok: bool
    qdrant_points: int
    ollama_ok: bool
    llm_model: str
    embedding_model: str
