from typing import Literal

from pydantic import BaseModel, Field, model_validator


def _clean_model(value):
    if value is None:
        return None
    value = value.strip()
    return value or None


class TaskRequest(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=3, max_length=5000)
    model: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def clean_model(self):
        self.model = _clean_model(self.model)
        return self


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
    # Sent with "" or null: back to the default OLLAMA_MODEL.
    model: str | None = Field(default=None, max_length=100)

    @property
    def changes_model(self):
        return "model" in self.model_fields_set

    @model_validator(mode="after")
    def strip_and_require_one(self):
        if self.changes_model:  # assigning marks the field as sent: only when it was
            self.model = _clean_model(self.model)
        for name in ("title", "description"):
            value = getattr(self, name)
            if value is not None:
                value = value.strip()
                if len(value) < 3:
                    raise ValueError(f"{name} must have at least 3 characters")
                setattr(self, name, value)
        if self.title is None and self.description is None and not self.changes_model:
            raise ValueError("Send title, description and/or model")
        return self


class TaskDuplicateRequest(BaseModel):
    # Left out: the copy keeps the original's model. "" or null: the default model.
    model: str | None = Field(default=None, max_length=100)

    @property
    def changes_model(self):
        return "model" in self.model_fields_set

    @model_validator(mode="after")
    def clean(self):
        if self.changes_model:
            self.model = _clean_model(self.model)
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