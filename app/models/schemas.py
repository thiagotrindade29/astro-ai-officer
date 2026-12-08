from typing import Literal

from pydantic import BaseModel, Field, model_validator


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


class TaskEditRequest(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, min_length=3, max_length=5000)

    @model_validator(mode="after")
    def strip_and_require_one(self):
        for name in ("title", "description"):
            value = getattr(self, name)
            if value is not None:
                value = value.strip()
                if len(value) < 3:
                    raise ValueError(f"{name} must have at least 3 characters")
                setattr(self, name, value)
        if self.title is None and self.description is None:
            raise ValueError("Send title and/or description")
        return self


class TaskReviewRequest(BaseModel):
    action: Literal["approve", "reopen"]
    note: str | None = Field(default=None, max_length=500)


class TaskCancelRequest(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class TaskResponse(BaseModel):
    id: int
    title: str
    description: str
    status: str
    created_at: str
    updated_at: str