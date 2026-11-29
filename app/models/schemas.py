from typing import Literal

from pydantic import BaseModel, Field


class TaskRequest(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=3, max_length=5000)


class AgentRunRequest(BaseModel):
    task: str = Field(min_length=10, max_length=10000)


class TaskStatusUpdateRequest(BaseModel):
    status: Literal[
        "pending",
        "in_progress",
        "completed",
        "failed"
    ]


class TaskResponse(BaseModel):
    id: int
    title: str
    description: str
    status: str
    created_at: str
    updated_at: str