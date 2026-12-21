"""Exact request and response schemas for evaluation APIs."""

from pydantic import BaseModel, Field


class EvaluationConversationRequest(BaseModel):
    awb: str = Field(min_length=1)
    tms_api_key: str = Field(min_length=1)


class EvaluationMessageRequest(BaseModel):
    text: str


class EvaluationMessageResponse(BaseModel):
    text: str
