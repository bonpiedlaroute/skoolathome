"""Calls to the local model, through the OpenAI-compatible API (Ollama today)."""

from __future__ import annotations

from typing import TypeVar

from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from skoolathome.agent import config

Schema = TypeVar("Schema", bound=BaseModel)


class ModelError(Exception):
    """The model did not answer, or not in the imposed format."""


def server_error(error) -> ModelError:
    """An error answered by the model's server (Ollama's 500…): a failed attempt, like a timeout,
    never the end of the evening. Said in French: « token » here is a word of the model's output,
    nothing to do with a login."""
    message = str(getattr(error, "message", "") or error)
    if "repeat limit" in message:
        return ModelError("le modèle s'est mis à répéter le même mot en boucle : Ollama a coupé sa réponse")
    if "runner has unexpectedly stopped" in message or "DeviceLost" in message:
        return ModelError("le moteur du modèle s'est arrêté net (souvent la carte graphique qui a planté)")
    status = getattr(error, "status_code", "")
    return ModelError(f"le serveur du modèle a répondu une erreur {status} : {message[:200]}")


def chat_model(role: str, conf: config.Config | None = None) -> ChatOpenAI:
    conf = conf or config.load()
    model = conf.model(role)
    options: dict = {}
    if model.reasoning_effort:
        options["reasoning_effort"] = model.reasoning_effort
    return ChatOpenAI(
        model=model.model,
        base_url=model.url(conf.engine),
        api_key="local",  # required by the client, ignored by Ollama
        temperature=model.temperature,
        max_tokens=model.max_tokens,
        timeout=conf.engine.timeout_seconds,
        max_retries=0,  # a failure is handled by the graph (regeneration), not retried blindly
        **options,
    )


class Models:
    """What the graph asks of the model: free text, or an object in an imposed format."""

    def __init__(self, conf: config.Config | None = None) -> None:
        self.conf = conf or config.load()

    def text(self, role: str, messages: list[dict], callbacks: list) -> str:
        from openai import APIConnectionError, APIStatusError

        try:
            reply = chat_model(role, self.conf).invoke(messages, config={"callbacks": callbacks})
        except APIConnectionError as error:  # includes the timeout
            raise ModelError(f"pas de réponse du modèle : {error}") from error
        except APIStatusError as error:
            raise server_error(error) from error
        return str(reply.content).strip()

    def structured(self, role: str, messages: list[dict], schema: type[Schema], callbacks: list) -> Schema:
        """The JSON schema of `schema` goes to Ollama as its `format`: the output can only be valid JSON
        of that shape. Pydantic then checks the rest."""
        from openai import APIConnectionError, APIStatusError, LengthFinishReasonError

        if self.conf.model(role).num_gpu is not None and self.conf.engine.name == "ollama":
            return self._native(role, messages, schema)

        model = chat_model(role, self.conf).with_structured_output(schema, method="json_schema", include_raw=True)
        try:
            result = model.invoke(messages, config={"callbacks": callbacks})
        except LengthFinishReasonError as error:
            raise ModelError("sortie coupée : trop longue pour max_tokens") from error
        except APIConnectionError as error:  # includes the timeout: the graph regenerates, then abstains
            raise ModelError(f"pas de réponse du modèle : {error}") from error
        except APIStatusError as error:  # e.g. Ollama's 500 when the output loops: the same
            raise server_error(error) from error
        if result.get("parsed") is None:
            raw = result.get("raw")
            content = raw.content if isinstance(raw, AIMessage) else raw
            raise ModelError(f"sortie hors format : {result.get('parsing_error')} — {str(content)[:300]}")
        return result["parsed"]

    def _native(self, role: str, messages: list[dict], schema: type[Schema]) -> Schema:
        """Through Ollama's own API: only it takes `num_gpu`. For a model kept off the graphics card
        (the night judge): on this laptop's Intel graphics, the driver resets any computation longer
        than 7.5 seconds (« GPU HANG » in the kernel log), which a big model reaches."""
        import httpx

        model = self.conf.model(role)
        options: dict = {"temperature": model.temperature, "num_gpu": model.num_gpu}
        if model.context:
            options["num_ctx"] = model.context
        if model.max_tokens:
            options["num_predict"] = model.max_tokens
        body: dict = {"model": model.model, "messages": messages, "stream": False, "options": options,
                      "format": schema.model_json_schema(), "keep_alive": "2m"}
        if model.reasoning_effort == "none":
            body["think"] = False
        try:
            response = httpx.post(f"{self.conf.engine.native_url}/api/chat", json=body,
                                  timeout=self.conf.engine.timeout_seconds)
        except httpx.HTTPError as error:
            raise ModelError(f"pas de réponse du modèle : {error}") from error
        if response.status_code >= 400:
            raise server_error(_NativeError(response))
        reply = response.json()
        if reply.get("done_reason") == "length":
            raise ModelError("sortie coupée : trop longue pour max_tokens")
        content = (reply.get("message") or {}).get("content", "")
        try:
            return schema.model_validate_json(content)
        except ValueError as error:
            raise ModelError(f"sortie hors format : {str(error)[:200]} — {content[:300]}") from error


class _NativeError(Exception):
    """An error answered by Ollama's own API, read like the OpenAI client's."""

    def __init__(self, response) -> None:
        try:
            detail = response.json().get("error", response.text)
        except ValueError:
            detail = response.text
        super().__init__(detail)
        self.message = str(detail)
        self.status_code = response.status_code
