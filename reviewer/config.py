"""Environment-backed configuration with bounds checked before any network calls."""

import os
from typing import Annotated, Literal

from pydantic import BaseModel, Field, SecretStr


class Settings(BaseModel):
    llm_api_key: SecretStr | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-5.4-mini"
    llm_reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] | None = None
    llm_context_tokens: Annotated[int, Field(ge=16000)] = 24000
    llm_output_tokens: Annotated[int, Field(ge=1000, le=8000)] = 3000
    llm_input_usd_per_million: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    llm_output_usd_per_million: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    http_attempts: Annotated[int, Field(ge=1, le=8)] = 4
    llm_validation_attempts: Annotated[int, Field(ge=1, le=5)] = 3
    http_timeout_seconds: Annotated[float, Field(gt=0, le=300)] = 60
    github_token: SecretStr | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        values = {
            name: os.environ[name.upper()]
            for name in cls.model_fields if name.upper() in os.environ
        }
        if "llm_api_key" not in values and os.environ.get("OPENAI_API_KEY"):
            values["llm_api_key"] = os.environ["OPENAI_API_KEY"]
        if "llm_api_key" not in values and os.environ.get("GEMINI_API_KEY"):
            values["llm_api_key"] = os.environ["GEMINI_API_KEY"]
        return cls.model_validate(values)
