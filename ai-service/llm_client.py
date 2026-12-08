"""
Universal Multi-Model LLM Gateway supporting Bring-Your-Own-Key (BYOK).
Supports LiteLLM (when installed), OpenAI-compatible providers (Groq, NVIDIA NIM,
local Ollama, OpenAI, Gemini, Anthropic), and deterministic Mock emulator.
"""

import asyncio
import json
import logging
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

import httpx

try:
    import litellm
except ImportError:
    litellm = None

try:
    from openai import AsyncOpenAI
except ImportError:
    AsyncOpenAI = None

try:
    from ai_service.config import settings
except ImportError:
    class FallbackSettings:
        GROQ_API_KEY: Optional[str] = None
        NVIDIA_API_KEY: Optional[str] = None
        OPENAI_API_KEY: Optional[str] = None
        GEMINI_API_KEY: Optional[str] = None
        ANTHROPIC_API_KEY: Optional[str] = None
        REQUEST_TIMEOUT_SECONDS: float = 45.0
    settings = FallbackSettings()

from models.provider import ModelProvider, ProviderConfig, validate_seed

logger = logging.getLogger("ai_service.llm_client")


class ProviderConfigurationError(RuntimeError):
    """
    Raised when an LLM call is attempted with no explicitly declared provider.

    S10: silence here is what allowed a run declaring `provider=ollama` to dispatch
    reflection calls to an ambient OpenAI key. Failing loudly is the only safe default.
    """


def resolve_provider_config(state: Dict[str, Any]) -> Tuple[Optional[ProviderConfig], Optional[float]]:
    """
    Builds the provider configuration for an agent state.

    S8: EVERY LLM call site in the graph must use this, so that a run's declared
    provider/model/temperature are the ones actually dispatched. `reflect_node`
    previously called the gateway with no config at all, which fell through to
    `UniversalLLMClient.default_config` -- resolved from ambient environment
    variables at import time. A run manifest could therefore say
    `provider=ollama, temperature=0.0` while the reflection call went to a
    completely different hosted provider at a different temperature.

    Returns (config_or_None, requested_temperature_or_None). A None config means the
    caller supplied no provider and the gateway default legitimately applies.
    """
    requested_temperature = state.get("temperature")
    requested_seed = state.get("seed")
    requested_max_tokens = state.get("max_tokens")
    provider_name = state.get("provider")
    if not provider_name:
        return None, requested_temperature

    try:
        provider = ModelProvider(provider_name)
    except ValueError:
        return None, requested_temperature

    # S9: reject a seed the provider cannot honour rather than recording a dead one.
    validate_seed(provider, requested_seed)

    defaults = ProviderConfig.default_for(provider)
    config = ProviderConfig(
        provider=provider,
        model=state.get("model") or defaults.model,
        api_key=state.get("api_key") or defaults.api_key,
        temperature=(
            defaults.temperature if requested_temperature is None
            else float(requested_temperature)
        ),
        seed=requested_seed,
        # S12: effective token budget. None keeps the provider default (2048),
        # which the manifest records explicitly rather than leaving invisible.
        max_tokens=(
            defaults.max_tokens if requested_max_tokens is None
            else int(requested_max_tokens)
        ),
    )
    return config, requested_temperature


class UniversalLLMClient:
    """
    Unified Async Client that routes requests to the configured provider
    using LiteLLM or OpenAI-compatible async clients.
    """

    def __init__(self, default_config: Optional[ProviderConfig] = None):
        # None means 'no implicit provider'. Callers must pass an explicit config.
        self.default_config = default_config

    # S10: `_resolve_default_config` used to scan ambient environment variables
    # (GROQ_API_KEY, then NVIDIA, GEMINI, OPENAI...) and silently pick a provider.
    # An unconfigured call could therefore dispatch to a paid hosted provider that
    # no run manifest ever declared. Ambient credentials are still honoured for an
    # EXPLICITLY declared provider (see `_get_client_and_model`); what is removed is
    # silent provider SELECTION.

    def _get_client_and_model(
        self, override_config: Optional[ProviderConfig] = None
    ) -> Tuple[Optional[Any], str, ModelProvider]:
        cfg = override_config or self.default_config
        provider = cfg.provider

        if provider == ModelProvider.MOCK:
            return None, cfg.model, ModelProvider.MOCK

        default_cfg = ProviderConfig.default_for(provider)
        api_key = (
            (cfg.api_key or "").strip()
            or getattr(settings, f"{provider.value.upper()}_API_KEY", None)
            or default_cfg.api_key
        )
        base_url = cfg.base_url or default_cfg.base_url
        model = cfg.model or default_cfg.model

        if not api_key:
            return None, model, provider

        if AsyncOpenAI is not None:
            timeout_sec = float(getattr(settings, "REQUEST_TIMEOUT_SECONDS", 90.0))
            if provider == ModelProvider.OLLAMA:
                timeout_sec = max(timeout_sec, 120.0)
            client = AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout_sec,
                max_retries=1,
                http_client=httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=10.0)),
            )
            return client, model, provider

        return None, model, provider

    @staticmethod
    def _uses_modern_openai_params(provider: ModelProvider, model: str) -> bool:
        """True for OpenAI reasoning/GPT-5+ models requiring max_completion_tokens and default temperature."""
        m = (model or "").lower()
        return provider == ModelProvider.OPENAI and m.startswith(("o1", "o3", "o4", "gpt-5", "gpt-6"))

    @classmethod
    def _token_limit_kwargs(cls, provider: ModelProvider, model: str, token_limit: Optional[int]) -> Dict[str, Any]:
        """Use max_completion_tokens for newer OpenAI reasoning/GPT-5+ models, max_tokens otherwise."""
        if token_limit is None:
            return {}
        if cls._uses_modern_openai_params(provider, model):
            return {"max_completion_tokens": token_limit}
        return {"max_tokens": token_limit}

    @classmethod
    def _temperature_kwargs(cls, provider: ModelProvider, model: str, temperature: Optional[float]) -> Dict[str, Any]:
        """Omit custom temperature for OpenAI reasoning/GPT-5+ models that only support default (1)."""
        if temperature is None:
            return {}
        if cls._uses_modern_openai_params(provider, model) and float(temperature) != 1.0:
            return {}
        return {"temperature": temperature}

    async def generate(
        self,
        messages: List[Dict[str, str]],
        config: Optional[ProviderConfig] = None,
        json_mode: bool = False,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        seed: Optional[int] = None,
    ) -> Tuple[str, int]:
        """
        Asynchronously dispatch a chat completion request to the resolved model.
        Returns: (response_text, tokens_used)
        """
        cfg = config or self.default_config
        if cfg is None:
            raise ProviderConfigurationError(
                "No provider configuration supplied. Pass an explicit ProviderConfig "
                "(e.g. via ai_service.llm_client.resolve_provider_config(state)) or "
                "construct the client with an explicit default_config. Implicit "
                "selection from environment variables has been removed (S10)."
            )
        provider = cfg.provider
        effective_seed = cfg.seed if seed is None else seed
        validate_seed(provider, effective_seed)

        if provider == ModelProvider.MOCK:
            return self._generate_mock_response(messages, json_mode)

        # 1. Native Google Gemini REST integration (direct to Google, bypassing OpenAI proxy issues)
        if provider == ModelProvider.GEMINI:
            return await self._generate_gemini_native(
                messages=messages,
                cfg=cfg,
                json_mode=json_mode,
                temperature=temperature,
                max_tokens=max_tokens,
            )

        # 1b. Native Anthropic Messages API integration
        if provider == ModelProvider.ANTHROPIC:
            return await self._generate_anthropic_native(
                messages=messages,
                cfg=cfg,
                json_mode=json_mode,
                temperature=temperature,
                max_tokens=max_tokens,
            )

        # 2. Try litellm if installed
        if litellm is not None:
            try:
                litellm_model = cfg.model
                if provider == ModelProvider.GROQ and not litellm_model.startswith("groq/"):
                    litellm_model = f"groq/{litellm_model}"
                elif provider == ModelProvider.OLLAMA and not litellm_model.startswith("ollama/"):
                    litellm_model = f"ollama/{litellm_model}"

                resolved_key = (
                    (cfg.api_key or "").strip()
                    or getattr(settings, f"{provider.value.upper()}_API_KEY", None)
                    or ProviderConfig.default_for(provider).api_key
                )

                token_kwargs = self._token_limit_kwargs(provider, litellm_model, max_tokens or cfg.max_tokens)
                temp_kwargs = self._temperature_kwargs(provider, litellm_model, temperature if temperature is not None else cfg.temperature)
                response = await litellm.acompletion(
                    model=litellm_model,
                    messages=messages,
                    api_key=resolved_key,
                    base_url=cfg.base_url,
                    **temp_kwargs,
                    **token_kwargs,
                    response_format={"type": "json_object"} if json_mode else None,
                )
                content = response.choices[0].message.content or ""
                tokens = response.usage.total_tokens if hasattr(response, "usage") and response.usage else len(content.split()) * 2
                return content, tokens
            except Exception as e:
                logger.warning(f"LiteLLM call failed for {provider.value}: {e}. Trying AsyncOpenAI fallback.")

        # 3. OpenAI-compatible Async client fallback (Groq, Ollama, OpenAI)
        client, model, _ = self._get_client_and_model(cfg)
        if client is None and provider != ModelProvider.MOCK:
            raise RuntimeError(
                f"No API key configured for provider '{provider.value}'. "
                f"Click 'BYOK Key' in the console to enter your API key or set {provider.value.upper()}_API_KEY in the backend environment."
            )

        if client is not None:
            try:
                kwargs: Dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    **self._temperature_kwargs(provider, model, temperature if temperature is not None else cfg.temperature),
                    **self._token_limit_kwargs(provider, model, max_tokens or cfg.max_tokens),
                }
                if json_mode:
                    kwargs["response_format"] = {"type": "json_object"}
                if effective_seed is not None:
                    kwargs["seed"] = int(effective_seed)

                response = await client.chat.completions.create(**kwargs)
                choice = response.choices[0]
                content = choice.message.content or ""
                tokens = response.usage.total_tokens if response.usage else len(content.split()) * 2
                return content, tokens
            except Exception as e:
                err_msg = str(e)
                # Retry if OpenAI-compatible model rejects max_tokens in favor of max_completion_tokens
                if "max_completion_tokens" in err_msg and "max_tokens" in kwargs:
                    try:
                        retry_kwargs = dict(kwargs)
                        retry_kwargs["max_completion_tokens"] = retry_kwargs.pop("max_tokens")
                        response = await client.chat.completions.create(**retry_kwargs)
                        choice = response.choices[0]
                        content = choice.message.content or ""
                        tokens = response.usage.total_tokens if response.usage else len(content.split()) * 2
                        return content, tokens
                    except Exception as retry_e:
                        err_msg = str(retry_e)

                # If custom BYOK key failed with 401, retry with backend environment key if configured
                if ("401" in err_msg or "invalid_api_key" in err_msg) and cfg.api_key:
                    env_key = getattr(settings, f"{provider.value.upper()}_API_KEY", None)
                    if env_key and env_key.strip() and env_key.strip() != (cfg.api_key or "").strip():
                        try:
                            logger.info(f"Custom BYOK key failed for {provider.value}; retrying with backend environment key...")
                            timeout_sec = float(getattr(settings, "REQUEST_TIMEOUT_SECONDS", 90.0))
                            if provider == ModelProvider.OLLAMA:
                                timeout_sec = max(timeout_sec, 120.0)
                            env_client = AsyncOpenAI(
                                api_key=env_key.strip(),
                                base_url=cfg.base_url or ProviderConfig.default_for(provider).base_url,
                                timeout=timeout_sec,
                                max_retries=1,
                                http_client=httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=10.0)),
                            )
                            response = await env_client.chat.completions.create(**kwargs)
                            choice = response.choices[0]
                            content = choice.message.content or ""
                            tokens = response.usage.total_tokens if response.usage else len(content.split()) * 2
                            return content, tokens
                        except Exception as env_e:
                            err_msg = str(env_e)

                # If Groq fails with 404/restricted on requested model, retry with active openai/gpt-oss-120b
                if provider == ModelProvider.GROQ and model != "openai/gpt-oss-120b" and (
                    "404" in err_msg or "does not exist" in err_msg or "access" in err_msg or "model_not_found" in err_msg or "decommissioned" in err_msg
                ):
                    try:
                        logger.info("Groq model restricted or not found, retrying with openai/gpt-oss-120b...")
                        fallback_kwargs = dict(kwargs)
                        fallback_kwargs["model"] = "openai/gpt-oss-120b"
                        response = await client.chat.completions.create(**fallback_kwargs)
                        choice = response.choices[0]
                        content = choice.message.content or ""
                        tokens = response.usage.total_tokens if response.usage else len(content.split()) * 2
                        return content, tokens
                    except Exception as fallback_e:
                        err_msg = str(fallback_e)

                if provider != ModelProvider.MOCK:
                    clean_msg = self._format_openai_compat_error(provider, model, err_msg)
                    logger.error(f"Provider '{provider.value}' execution failed ({model}): {clean_msg}")
                    raise RuntimeError(clean_msg)

                logger.warning(f"AsyncOpenAI call failed for {provider.value} ({model}): {err_msg}. Falling back to deterministic response.")
                raw_ans, tokens = self._generate_mock_response(messages, json_mode)
                return raw_ans, tokens

        return self._generate_mock_response(messages, json_mode)

    async def generate_stream(
        self,
        messages: List[Dict[str, str]],
        config: Optional[ProviderConfig] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        seed: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        """
        Asynchronously stream chat completion tokens from LiteLLM, AsyncOpenAI, or Mock generator.
        Yields raw token string chunks in real time as they arrive over the wire.
        """
        cfg = config or self.default_config
        if cfg is None:
            raise ProviderConfigurationError(
                "No provider configuration supplied. Pass an explicit ProviderConfig."
            )
        provider = cfg.provider
        effective_seed = cfg.seed if seed is None else seed
        validate_seed(provider, effective_seed)

        if provider == ModelProvider.MOCK:
            content, _ = self._generate_mock_response(messages, json_mode=False)
            words = content.split(" ")
            for i, word in enumerate(words):
                chunk = word + (" " if i < len(words) - 1 else "")
                yield chunk
                await asyncio.sleep(0.005)
            return

        # 1. Native Google Gemini REST integration
        if provider == ModelProvider.GEMINI:
            try:
                async for chunk in self._generate_gemini_native_stream(
                    messages=messages,
                    cfg=cfg,
                    temperature=temperature,
                    max_tokens=max_tokens,
                ):
                    yield chunk
                return
            except Exception as ge:
                logger.warning(f"Gemini native streaming failed: {ge}. Trying litellm/OpenAI fallback.")

        # 1b. Native Anthropic Messages API streaming integration
        if provider == ModelProvider.ANTHROPIC:
            async for chunk in self._generate_anthropic_native_stream(
                messages=messages,
                cfg=cfg,
                temperature=temperature,
                max_tokens=max_tokens,
            ):
                yield chunk
            return

        # 2. Try litellm with stream=True
        if provider not in (ModelProvider.OLLAMA, ModelProvider.MOCK) and config is not None and (config.api_key is not None and not config.api_key.strip()):
            raise ProviderConfigurationError(
                f"No API key configured for provider '{provider.value}'."
            )
        resolved_key = (
            (cfg.api_key or "").strip()
            or getattr(settings, f"{provider.value.upper()}_API_KEY", None)
        )
        if provider not in (ModelProvider.OLLAMA, ModelProvider.MOCK) and not resolved_key:
            raise ProviderConfigurationError(
                f"No API key configured for provider '{provider.value}'."
            )

        if litellm is not None:
            try:
                litellm_model = cfg.model
                if provider == ModelProvider.GROQ and not litellm_model.startswith("groq/"):
                    litellm_model = f"groq/{litellm_model}"
                elif provider == ModelProvider.OLLAMA and not litellm_model.startswith("ollama/"):
                    litellm_model = f"ollama/{litellm_model}"

                token_kwargs = self._token_limit_kwargs(provider, litellm_model, max_tokens or cfg.max_tokens)
                temp_kwargs = self._temperature_kwargs(provider, litellm_model, temperature if temperature is not None else cfg.temperature)
                response = await litellm.acompletion(
                    model=litellm_model,
                    messages=messages,
                    api_key=resolved_key,
                    base_url=cfg.base_url,
                    **temp_kwargs,
                    **token_kwargs,
                    stream=True,
                )
                async for chunk in response:
                    delta = ""
                    if hasattr(chunk, "choices") and chunk.choices:
                        delta = getattr(chunk.choices[0].delta, "content", "") or ""
                    if delta:
                        yield delta
                return
            except Exception as e:
                logger.warning(f"LiteLLM streaming failed for {provider.value}: {e}. Trying AsyncOpenAI streaming fallback.")

        # 3. OpenAI-compatible Async client streaming fallback
        client, model, _ = self._get_client_and_model(cfg)
        if client is not None:
            try:
                kwargs: Dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    **self._temperature_kwargs(provider, model, temperature if temperature is not None else cfg.temperature),
                    **self._token_limit_kwargs(provider, model, max_tokens or cfg.max_tokens),
                    "stream": True,
                }
                if effective_seed is not None:
                    kwargs["seed"] = int(effective_seed)

                response = await client.chat.completions.create(**kwargs)
                async for chunk in response:
                    delta = ""
                    if chunk.choices and hasattr(chunk.choices[0], "delta"):
                        delta = getattr(chunk.choices[0].delta, "content", "") or ""
                    if delta:
                        yield delta
                return
            except Exception as e:
                err_msg = str(e)
                if "max_completion_tokens" in err_msg and "max_tokens" in kwargs:
                    try:
                        retry_kwargs = dict(kwargs)
                        retry_kwargs["max_completion_tokens"] = retry_kwargs.pop("max_tokens")
                        response = await client.chat.completions.create(**retry_kwargs)
                        async for chunk in response:
                            delta = ""
                            if chunk.choices and hasattr(chunk.choices[0], "delta"):
                                delta = getattr(chunk.choices[0].delta, "content", "") or ""
                            if delta:
                                yield delta
                        return
                    except Exception as retry_e:
                        err_msg = str(retry_e)
                clean_msg = self._format_openai_compat_error(provider, model, err_msg)
                logger.error(f"AsyncOpenAI streaming failed: {clean_msg}")
                raise RuntimeError(clean_msg) from e
        elif provider != ModelProvider.MOCK:
            raise ProviderConfigurationError(
                f"No API key configured for provider '{provider.value}'. "
                f"Supply one via BYOK in the request payload or configure "
                f"{provider.value.upper()}_API_KEY in the backend environment."
            )

    def _format_openai_compat_error(self, provider: ModelProvider, model: str, err_msg: str) -> str:
        """Formats OpenAI-compatible HTTP/SDK errors consistently for generate and generate_stream."""
        clean_msg = err_msg
        if "401" in err_msg or "invalid_api_key" in err_msg.lower() or "incorrect api key" in err_msg.lower():
            clean_msg = "Invalid API key. Please check the key in BYOK."
        elif "429" in err_msg or "rate_limit" in err_msg.lower() or "quota" in err_msg.lower():
            clean_msg = "Rate limit or billing quota reached. Please check your provider account or wait a moment."
        elif "404" in err_msg or "model_not_found" in err_msg.lower() or "does not exist" in err_msg.lower():
            clean_msg = f"Model '{model}' not accessible on this account tier."
        elif "policy" in err_msg.lower() or "not allowed by policy" in err_msg.lower():
            clean_msg = (
                f"⚡ Model '{model}' is currently restricted or blocked by network policy "
                "(high-demand preview models like gemini-3.8-flash are frequently restricted). "
                "→ Switch to gemini-3.5-flash-lite for a stable, fast response."
            )
        elif "timed out" in err_msg.lower() or "timeout" in err_msg.lower():
            clean_msg = (
                f"⚡ Model '{model}' timed out — it is likely under very high demand. "
                "→ Switch to gemini-3.5-flash-lite for a stable, fast response."
            )
        elif "503" in err_msg or "high traffic" in err_msg.lower() or "high demand" in err_msg.lower() or "overloaded" in err_msg.lower():
            clean_msg = (
                f"⚡ Model '{model}' is experiencing very high demand right now (HTTP 503). "
                "→ Switch to gemini-3.5-flash-lite for a stable, fast response."
            )
        return f"Provider '{provider.value}' execution failed ({model}): {clean_msg}"

    def _build_anthropic_request(
        self,
        messages: List[Dict[str, str]],
        cfg: ProviderConfig,
        json_mode: bool = False,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        stream: bool = False,
    ) -> Tuple[Dict[str, str], Dict[str, Any]]:
        """Resolves Anthropic API key, headers, and Messages API payload."""
        api_key = (cfg.api_key or "").strip() or getattr(settings, "ANTHROPIC_API_KEY", None)
        if not api_key:
            raise ProviderConfigurationError(
                "No ANTHROPIC API key configured. "
                "Provide an API key via BYOK or set ANTHROPIC_API_KEY in the backend environment."
            )

        model = cfg.model or ProviderConfig.default_for(ModelProvider.ANTHROPIC).model
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        system_parts: List[str] = []
        convo_messages: List[Dict[str, str]] = []
        for m in messages:
            role = m.get("role", "user")
            text = m.get("content", "")
            if role == "system":
                if text:
                    system_parts.append(text)
            else:
                anthropic_role = "assistant" if role in ("assistant", "model") else "user"
                convo_messages.append({"role": anthropic_role, "content": text})

        if json_mode:
            system_parts.append("Respond ONLY with a valid JSON object matching the requested keys, with no markdown fences.")

        if not convo_messages:
            convo_messages.append({"role": "user", "content": "Hello"})

        payload: Dict[str, Any] = {
            "model": model,
            "messages": convo_messages,
            "max_tokens": int(max_tokens or cfg.max_tokens or 1024),
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        effective_temp = cfg.temperature if temperature is None else float(temperature)
        if effective_temp is not None and not model.startswith("claude-sonnet-5-5"):
            payload["temperature"] = min(1.0, max(0.0, float(effective_temp)))
        if stream:
            payload["stream"] = True

        return headers, payload

    def _format_anthropic_http_error(self, status_code: int, err_text: str) -> str:
        """Formats Anthropic Messages API error responses into concise actionable diagnostics."""
        try:
            err_json = json.loads(err_text)
            err_msg = err_json.get("error", {}).get("message", err_text)
        except Exception:
            err_msg = err_text[:160]

        if status_code == 401 or "authentication_error" in err_text or "invalid x-api-key" in err_msg.lower():
            return "Invalid Anthropic API key. Please verify your Claude key (sk-ant-...) in BYOK."
        if status_code == 403:
            return f"Access denied by Anthropic API ({err_msg[:120]})."
        if status_code == 404:
            return f"Claude model not accessible on this account ({err_msg[:120]})."
        if status_code == 429:
            return "Anthropic rate limit or credit balance reached. Check your console.anthropic.com billing/limits."
        return err_msg

    async def _generate_anthropic_native_stream(
        self,
        messages: List[Dict[str, str]],
        cfg: ProviderConfig,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        """Direct Anthropic Messages API SSE streaming integration."""
        headers, payload = self._build_anthropic_request(
            messages=messages,
            cfg=cfg,
            json_mode=False,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        base_url = (cfg.base_url or ProviderConfig.default_for(ModelProvider.ANTHROPIC).base_url or "https://api.anthropic.com/v1").rstrip("/")
        url = f"{base_url}/messages"
        timeout_sec = float(getattr(settings, "REQUEST_TIMEOUT_SECONDS", 45.0))

        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=5.0)) as client:
            async with client.stream("POST", url, json=payload, headers=headers) as res:
                if res.status_code != 200:
                    error_bytes = await res.aread()
                    err_text = error_bytes.decode("utf-8", errors="replace")
                    clean_msg = self._format_anthropic_http_error(res.status_code, err_text)
                    logger.error(f"Anthropic streaming API error ({res.status_code}): {clean_msg}")
                    raise RuntimeError(f"Anthropic provider execution failed ({res.status_code}): {clean_msg}")

                async for line in res.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    raw_data = line[6:].strip()
                    if not raw_data or raw_data == "[DONE]":
                        continue
                    try:
                        parsed = json.loads(raw_data)
                        if parsed.get("type") == "content_block_delta":
                            text_chunk = parsed.get("delta", {}).get("text", "")
                            if text_chunk:
                                yield text_chunk
                    except Exception:
                        continue

    async def _generate_anthropic_native(
        self,
        messages: List[Dict[str, str]],
        cfg: ProviderConfig,
        json_mode: bool = False,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Tuple[str, int]:
        """Direct Anthropic Messages API REST integration."""
        headers, payload = self._build_anthropic_request(
            messages=messages,
            cfg=cfg,
            json_mode=json_mode,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
        )
        base_url = (cfg.base_url or ProviderConfig.default_for(ModelProvider.ANTHROPIC).base_url or "https://api.anthropic.com/v1").rstrip("/")
        url = f"{base_url}/messages"
        timeout_sec = float(getattr(settings, "REQUEST_TIMEOUT_SECONDS", 45.0))

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=5.0)) as client:
                res = await client.post(url, json=payload, headers=headers)
                if res.status_code == 200:
                    data = res.json()
                    blocks = data.get("content", [])
                    text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
                    if json_mode and text.startswith("```"):
                        text = text.strip("`").lstrip()
                        if text.lower().startswith("json"):
                            text = text[4:].lstrip()
                    usage = data.get("usage", {})
                    tokens = int(usage.get("input_tokens", 0) or 0) + int(usage.get("output_tokens", 0) or 0)
                    if tokens <= 0:
                        tokens = len(text.split()) * 2
                    return text, tokens

                clean_msg = self._format_anthropic_http_error(res.status_code, res.text)
                logger.error(f"Anthropic native API error ({res.status_code}): {clean_msg}")
                raise RuntimeError(f"Anthropic provider execution failed ({res.status_code}): {clean_msg}")
        except Exception as e:
            if isinstance(e, (RuntimeError, ProviderConfigurationError)):
                raise
            logger.error(f"Anthropic native API connection error: {e}")
            raise RuntimeError(f"Anthropic provider execution failed: {e}") from e

    def _build_gemini_request(
        self,
        messages: List[Dict[str, str]],
        cfg: ProviderConfig,
        json_mode: bool = False,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
        """Resolves Gemini API key, model, headers, and REST payload cleanly."""
        api_key = (cfg.api_key or "").strip() or getattr(settings, "GEMINI_API_KEY", None)
        if not api_key:
            raise ProviderConfigurationError(
                "No GEMINI API key configured. "
                "Provide an API key via BYOK or set GEMINI_API_KEY in the backend environment."
            )

        model = (cfg.model or ProviderConfig.default_for(ModelProvider.GEMINI).model).replace("models/", "")
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }

        contents = []
        system_instruction = None
        for m in messages:
            role = m.get("role", "user")
            text = m.get("content", "")
            if role == "system":
                system_instruction = {"parts": [{"text": text}]}
            else:
                gemini_role = "user" if role == "user" else "model"
                contents.append({"role": gemini_role, "parts": [{"text": text}]})

        if not contents:
            contents.append({"role": "user", "parts": [{"text": "Hello"}]})

        payload: Dict[str, Any] = {"contents": contents}
        if system_instruction:
            payload["systemInstruction"] = system_instruction

        gen_config: Dict[str, Any] = {}
        if json_mode:
            gen_config["responseMimeType"] = "application/json"
        if temperature is not None:
            gen_config["temperature"] = float(temperature)
        if max_tokens:
            gen_config["maxOutputTokens"] = int(max_tokens)
        if gen_config:
            payload["generationConfig"] = gen_config

        return model, headers, payload

    def _format_gemini_http_error(self, status_code: int, err_text: str, model: str = "") -> str:
        """Formats Gemini REST error responses into concise actionable diagnostics."""
        try:
            err_json = json.loads(err_text)
            err_msg = err_json.get("error", {}).get("message", err_text)
        except Exception:
            err_msg = err_text[:160]

        model_label = model or "the selected model"
        clean_msg = err_msg
        if status_code == 400 and ("API key not valid" in err_msg or "INVALID_ARGUMENT" in err_msg):
            clean_msg = "API key not valid. Please verify your Google AI Studio key in BYOK."
        elif status_code == 403:
            if "not allowed by policy" in err_msg or "policy" in err_msg.lower():
                clean_msg = (
                    f"⚡ '{model_label}' is currently blocked by network policy "
                    "(high-demand preview models are frequently restricted). "
                    "→ Switch to gemini-3.5-flash-lite for a stable, fast response."
                )
            else:
                clean_msg = f"Access denied by Gemini API ({err_msg[:120]})."
        elif status_code == 429:
            clean_msg = (
                "Rate limit / quota exceeded (or selected Paid model requires Cloud billing). "
                "Wait a moment or select a Free API Tier model like gemini-3.5-flash-lite."
            )
        elif status_code == 503:
            clean_msg = (
                f"⚡ '{model_label}' is experiencing very high demand right now (HTTP 503). "
                "→ Switch to gemini-3.5-flash-lite for a stable, fast response."
            )
        return clean_msg

    def _gemini_candidate_models(self, primary_model: str) -> List[str]:
        candidates = [primary_model]
        # Only fall back across Flash aliases; never silently downgrade Pro or Gemini 4 models.
        lower = (primary_model or "").lower()
        if "pro" not in lower and not lower.startswith("gemini-4"):
            for fallback in ("gemini-3.5-flash-lite", "gemini-flash-latest"):
                if fallback not in candidates:
                    candidates.append(fallback)
        return candidates

    async def _generate_gemini_native_stream(
        self,
        messages: List[Dict[str, str]],
        cfg: ProviderConfig,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncGenerator[str, None]:
        """
        Direct, native Google Gemini REST SSE streaming integration.
        Streams text chunks live using the :streamGenerateContent?alt=sse endpoint.
        """
        model, headers, payload = self._build_gemini_request(
            messages=messages,
            cfg=cfg,
            json_mode=False,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        candidate_models = self._gemini_candidate_models(model)

        timeout_sec = float(getattr(settings, "REQUEST_TIMEOUT_SECONDS", 15.0))
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=5.0)) as client:
            for idx, active_model in enumerate(candidate_models):
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{active_model}:streamGenerateContent?alt=sse"
                async with client.stream("POST", url, json=payload, headers=headers) as res:
                    if res.status_code != 200:
                        error_bytes = await res.aread()
                        err_text = error_bytes.decode("utf-8", errors="replace")
                        if res.status_code == 404 and idx + 1 < len(candidate_models):
                            logger.info(f"Gemini streaming model '{active_model}' not found, retrying with {candidate_models[idx + 1]}...")
                            continue
                        clean_msg = self._format_gemini_http_error(res.status_code, err_text, active_model)
                        logger.error(f"Google Gemini streaming API error ({res.status_code}): {clean_msg}")
                        raise RuntimeError(f"Google Gemini provider execution failed ({res.status_code}): {clean_msg}")

                    async for line in res.aiter_lines():
                        if line.startswith("data: "):
                            raw_data = line[6:].strip()
                            if not raw_data:
                                continue
                            try:
                                parsed = json.loads(raw_data)
                                for cand in parsed.get("candidates", []):
                                    for part in cand.get("content", {}).get("parts", []):
                                        text_chunk = part.get("text", "")
                                        if text_chunk:
                                            yield text_chunk
                            except Exception:
                                continue
                    return

    async def _generate_gemini_native(
        self,
        messages: List[Dict[str, str]],
        cfg: ProviderConfig,
        json_mode: bool = False,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Tuple[str, int]:
        """
        Direct, native Google Gemini REST API integration.
        Bypasses OpenAI-compatible proxy routing issues.
        """
        model, headers, payload = self._build_gemini_request(
            messages=messages,
            cfg=cfg,
            json_mode=json_mode,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        candidate_models = self._gemini_candidate_models(model)

        timeout_sec = float(getattr(settings, "REQUEST_TIMEOUT_SECONDS", 15.0))
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=5.0)) as client:
                res = None
                for idx, active_model in enumerate(candidate_models):
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{active_model}:generateContent"
                    res = await client.post(url, json=payload, headers=headers)
                    if res.status_code == 200:
                        data = res.json()
                        candidates = data.get("candidates", [])
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            text = "".join(p.get("text", "") for p in parts)
                            tokens = data.get("usageMetadata", {}).get("totalTokenCount", len(text.split()) * 2)
                            return text, tokens
                        break

                    if res.status_code == 404 and idx + 1 < len(candidate_models):
                        logger.info(
                            f"Gemini model '{active_model}' not found, retrying with {candidate_models[idx + 1]}..."
                        )
                        continue
                    break

                clean_msg = self._format_gemini_http_error(res.status_code, res.text, active_model)
                logger.error(f"Google Gemini native API error ({res.status_code}): {clean_msg}")
                raise RuntimeError(f"Google Gemini provider execution failed ({res.status_code}): {clean_msg}")
        except Exception as e:
            if isinstance(e, (RuntimeError, ProviderConfigurationError)):
                raise
            err_msg = str(e)
            logger.error(f"Google Gemini call failed: {err_msg}")
            if "timed out" in err_msg.lower() or "timeout" in err_msg.lower():
                # cfg.model is the originally requested model (may differ from active_model in fallback chain)
                requested = getattr(cfg, "model", "the selected model")
                clean_msg = (
                    f"⚡ '{requested}' timed out — it is likely under very high demand. "
                    "→ Switch to gemini-3.5-flash-lite for a stable, fast response."
                )
            else:
                clean_msg = err_msg[:200]
            raise RuntimeError(f"Google Gemini provider execution failed: {clean_msg}")

    def _generate_mock_response(
        self, messages: List[Dict[str, str]], json_mode: bool
    ) -> Tuple[str, int]:
        """
        Deterministic, rule-based response generator for offline and unit test execution.
        """
        user_msg = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        sys_msg = next((m["content"] for m in messages if m.get("role") == "system"), "")

        if json_mode or "Extract a structured experience tuple" in sys_msg or "Extract a structured experience tuple" in user_msg:
            mock_reflection = {
                "trigger_condition": "Multi-step analytical query with conflicting factual claims",
                "strategy_lesson": "Decompose into sub-claims, verify primary sources sequentially, and state operational boundary conditions.",
                "pitfall": "Do not accept preliminary or non-peer-reviewed benchmarks as authoritative without corroboration.",
                "confidence": 0.88,
            }
            return json.dumps(mock_reflection), 150

        has_negative_constraint = "CRITICAL NEGATIVE CONSTRAINT" in sys_msg or "AVOID:" in sys_msg

        if "hotpotqa" in user_msg.lower() or "who was" in user_msg.lower() or "which" in user_msg.lower():
            ans = "Based on verified multi-hop analysis, the relevant primary entity is confirmed with supporting citations."
            if has_negative_constraint:
                ans += " Flawed distractor paths were deliberately avoided per negative constraints."
            return ans, 120

        if "is_even" in user_msg.lower():
            if "return false" in user_msg.lower():
                return "```python\ndef is_even(n):\n    return False\n```", 90
            elif "return true" in user_msg.lower():
                return "```python\ndef is_even(n):\n    return True\n```", 90
            else:
                return "```python\ndef is_even(n):\n    return n % 2 == 0\n```", 90

        if "fibonacci" in user_msg.lower():
            return (
                "```python\n"
                "def fibonacci(n):\n"
                "    if n <= 0:\n"
                "        return 0\n"
                "    elif n == 1:\n"
                "        return 1\n"
                "    a, b = 0, 1\n"
                "    for _ in range(2, n + 1):\n"
                "        a, b = b, a + b\n"
                "    return b\n"
                "```",
                85,
            )

        if "is_palindrome" in user_msg.lower():
            return "```python\ndef is_palindrome(s):\n    cleaned = ''.join(c.lower() for c in str(s) if c.isalnum())\n    return cleaned == cleaned[::-1]\n```", 90

        if "binary_search" in user_msg.lower():
            return (
                "```python\n"
                "def binary_search(arr, target):\n"
                "    left, right = 0, len(arr) - 1\n"
                "    while left <= right:\n"
                "        mid = (left + right) // 2\n"
                "        if arr[mid] == target:\n"
                "            return mid\n"
                "        elif arr[mid] < target:\n"
                "            left = mid + 1\n"
                "        else:\n"
                "            right = mid - 1\n"
                "    return -1\n"
                "```",
                110,
            )

        if "two_sum" in user_msg.lower():
            return (
                "```python\n"
                "def two_sum(nums, target):\n"
                "    lookup = {}\n"
                "    for i, num in enumerate(nums):\n"
                "        diff = target - num\n"
                "        if diff in lookup:\n"
                "            return [lookup[diff], i]\n"
                "        lookup[num] = i\n"
                "    return []\n"
                "```",
                100,
            )

        if "merge_intervals" in user_msg.lower():
            return (
                "```python\n"
                "def merge_intervals(intervals):\n"
                "    if not intervals:\n"
                "        return []\n"
                "    sorted_intervals = sorted(intervals, key=lambda x: x[0])\n"
                "    merged = [sorted_intervals[0]]\n"
                "    for current in sorted_intervals[1:]:\n"
                "        prev = merged[-1]\n"
                "        if current[0] <= prev[1]:\n"
                "            merged[-1] = [prev[0], max(prev[1], current[1])]\n"
                "        else:\n"
                "            merged.append(current)\n"
                "    return merged\n"
                "```",
                120,
            )

        if "merge_sensor_readings" in user_msg.lower():
            if has_negative_constraint or "pd.concat" in user_msg.lower() or "[previous attempt" in user_msg.lower():
                return (
                    "```python\n"
                    "import pandas as pd\n\n"
                    "def merge_sensor_readings(existing_df, new_readings_list):\n"
                    "    if not new_readings_list:\n"
                    "        return existing_df.copy()\n"
                    "    new_df = pd.DataFrame(new_readings_list)\n"
                    "    return pd.concat([existing_df, new_df], ignore_index=True)\n"
                    "```",
                    110,
                )
            elif "df.append" in user_msg.lower() or "append(row" in user_msg.lower():
                return (
                    "```python\n"
                    "import pandas as pd\n\n"
                    "def merge_sensor_readings(existing_df, new_readings_list):\n"
                    "    res = existing_df.copy()\n"
                    "    for row in new_readings_list:\n"
                    "        res = res.append(row, ignore_index=True)\n"
                    "    return res\n"
                    "```",
                    100,
                )
            else:
                return (
                    "```python\n"
                    "import pandas as pd\n\n"
                    "def merge_sensor_readings(existing_df, new_readings_list):\n"
                    "    if not new_readings_list:\n"
                    "        return existing_df.copy()\n"
                    "    new_df = pd.DataFrame(new_readings_list)\n"
                    "    return pd.concat([existing_df, new_df], ignore_index=True)\n"
                    "```",
                    110,
                )

        if "find_threshold_breaches" in user_msg.lower():
            if has_negative_constraint or "series.items" in user_msg.lower() or "[previous attempt" in user_msg.lower():
                return (
                    "```python\n"
                    "import pandas as pd\n\n"
                    "def find_threshold_breaches(metric_series, threshold):\n"
                    "    breaches = []\n"
                    "    for idx, val in metric_series.items():\n"
                    "        if val >= threshold:\n"
                    "            breaches.append((idx, val))\n"
                    "    return breaches\n"
                    "```",
                    95,
                )
            elif "iteritems" in user_msg.lower():
                return (
                    "```python\n"
                    "import pandas as pd\n\n"
                    "def find_threshold_breaches(metric_series, threshold):\n"
                    "    breaches = []\n"
                    "    for idx, val in metric_series.iteritems():\n"
                    "        if val >= threshold:\n"
                    "            breaches.append((idx, val))\n"
                    "    return breaches\n"
                    "```",
                    90,
                )
            else:
                return (
                    "```python\n"
                    "import pandas as pd\n\n"
                    "def find_threshold_breaches(metric_series, threshold):\n"
                    "    breaches = []\n"
                    "    for idx, val in metric_series.items():\n"
                    "        if val >= threshold:\n"
                    "            breaches.append((idx, val))\n"
                    "    return breaches\n"
                    "```",
                    95,
                )

        if "prime number" in user_msg.lower():
            return "Final Answer: 17 is a prime number because it is divisible only by 1 and itself.", 80

        if "all humans are mortal" in user_msg.lower():
            return "Final Answer: Socrates is mortal because all humans are mortal and Socrates is a human.", 75

        if "503" in user_msg.lower():
            return "Final Answer: Root Cause: Gateway connection pool exhaustion under high concurrent load.", 85

        if "weather in tokyo" in user_msg.lower():
            return "Final Answer: The current weather in Tokyo is sunny, 22°C with 45% humidity.", 70

        if "find customer by id" in user_msg.lower():
            return "Final Answer: Customer record found: ID=CUST-1042, Status=ACTIVE, Tier=PLATINUM.", 75

        tokens = len(user_msg.split()) + 80
        ans = (
            f"Synthesizing optimal solution for: '{user_msg[:60]}...'. "
            "Execution completed adhering to verified operational strategies."
        )
        return ans, tokens


# Global singleton client instance
llm_gateway = UniversalLLMClient()
