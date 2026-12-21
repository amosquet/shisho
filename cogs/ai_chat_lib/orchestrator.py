"""Gemini multi-turn tool-execution loop, grounding fallback, and telemetry accounting."""

import asyncio
import json
import os
import sys
import time
from collections.abc import Awaitable, Callable

from google.genai import types

from tools import GOOGLE_SEARCH_TOOL, TOOL_HANDLERS, select_tools_for_query
from utils.discord_helpers import format_for_discord
from utils.llm import (
    format_grounding_citations,
    generate_content_with_retry,
    get_gemini_model,
    is_combination_unsupported,
    is_tool_combination_error,
    mark_combination_unsupported,
    query_targets_bot_tools,
    user_requested_sources,
)

MAX_TOOL_TURNS = 50


def _extract_latest_user_text(contents: list[types.Content] | str) -> str:
    if isinstance(contents, str):
        return contents
    for c in reversed(contents):
        if isinstance(c, types.Content) and c.role == "user" and c.parts:
            for p in c.parts:
                if getattr(p, "text", None):
                    return p.text
    return ""


def _accumulate_tokens(response) -> int:
    if not (hasattr(response, "usage_metadata") and response.usage_metadata):
        return 0
    um = response.usage_metadata
    turn_tokens = getattr(um, "total_token_count", None)
    if isinstance(turn_tokens, (int, float)):
        return int(turn_tokens)
    p = getattr(um, "prompt_token_count", 0)
    c = getattr(um, "candidates_token_count", 0)
    p_val = int(p) if isinstance(p, (int, float)) else 0
    c_val = int(c) if isinstance(c, (int, float)) else 0
    return p_val + c_val


def _extract_candidate_parts(response, valid_function_calls) -> list:
    if response.candidates and response.candidates[0].content:
        return response.candidates[0].content.parts
    return [
        types.Part(function_call=fc)
        if isinstance(fc, types.FunctionCall)
        else types.Part(
            function_call=types.FunctionCall(
                name=fc.name,
                args=fc.args if isinstance(fc.args, dict) else {},
            )
        )
        for fc in valid_function_calls
    ]


async def generate_ai_response(
    client,
    contents: list[types.Content] | str,
    *,
    get_system_instruction: Callable[[str], str | None],
    execute_tool_fn: Callable[..., Awaitable[str]],
    user_id: str = "",
    context: dict | None = None,
) -> str:
    """Run Gemini generation with optional search grounding, tool calls, and telemetry."""
    start_time = time.monotonic()
    total_tokens = 0
    tool_calls_count = 0

    if isinstance(contents, str):
        contents_list = [
            types.Content(role="user", parts=[types.Part.from_text(text=contents)])
        ]
    else:
        contents_list = list(contents)

    user_prompt_text = _extract_latest_user_text(contents)
    wants_sources = user_requested_sources(user_prompt_text)

    model_name = get_gemini_model()
    enable_grounding = os.getenv("ENABLE_SEARCH_GROUNDING", "true").lower() != "false"
    if enable_grounding:
        if is_combination_unsupported(model_name):
            enable_grounding = False
        elif query_targets_bot_tools(user_prompt_text) and not wants_sources:
            enable_grounding = False

    has_attachments = bool(
        context
        and (
            context.get("attachments")
            or context.get("current_attachments")
            or context.get("reply_attachments")
        )
    )
    has_history_tool_calls = any(
        any(
            getattr(p, "function_call", None) is not None
            or getattr(p, "function_response", None) is not None
            for p in c.parts
        )
        for c in contents_list
        if isinstance(c, types.Content) and c.parts
    )
    active_tools = select_tools_for_query(
        text=user_prompt_text,
        has_attachments=has_attachments,
        has_history_tool_calls=has_history_tool_calls,
        enable_grounding=enable_grounding,
    )
    tool_config = (
        types.ToolConfig(include_server_side_tool_invocations=True)
        if enable_grounding
        else None
    )

    sys_prompt = get_system_instruction(user_id)
    config = types.GenerateContentConfig(
        system_instruction=sys_prompt if sys_prompt else None,
        tools=active_tools,
        tool_config=tool_config,
    )

    executed_tool_calls_history: list[tuple[str, str]] = []
    response_text = ""
    last_response = None
    grounding_metadata = None

    for _ in range(MAX_TOOL_TURNS):
        try:
            response = await generate_content_with_retry(
                client,
                model=model_name,
                contents=contents_list,
                config=config,
            )
        except Exception as e:
            if enable_grounding and is_tool_combination_error(e):
                print(
                    f"[AIChat] Tool combination unsupported for model '{model_name}': {e}. Falling back to single-tool mode.",
                    file=sys.stderr,
                    flush=True,
                )
                mark_combination_unsupported(model_name)
                enable_grounding = False
                if query_targets_bot_tools(user_prompt_text):
                    active_tools = select_tools_for_query(
                        text=user_prompt_text,
                        has_attachments=has_attachments,
                        has_history_tool_calls=has_history_tool_calls,
                        enable_grounding=False,
                    )
                else:
                    active_tools = [GOOGLE_SEARCH_TOOL]

                config = types.GenerateContentConfig(
                    system_instruction=sys_prompt if sys_prompt else None,
                    tools=active_tools,
                )
                response = await generate_content_with_retry(
                    client,
                    model=model_name,
                    contents=contents_list,
                    config=config,
                )
            else:
                raise
        last_response = response

        if response.candidates and response.candidates[0].grounding_metadata:
            grounding_metadata = response.candidates[0].grounding_metadata

        total_tokens += _accumulate_tokens(response)

        function_calls = response.function_calls
        if not function_calls:
            raw_text = response.text or ""
            cited_text = format_grounding_citations(
                raw_text, grounding_metadata, include_sources=wants_sources
            )
            response_text = format_for_discord(cited_text)
            break

        valid_function_calls = [
            fc for fc in function_calls if fc.name in TOOL_HANDLERS
        ]
        contents_list.append(
            types.Content(
                role="model",
                parts=_extract_candidate_parts(response, valid_function_calls),
            )
        )

        if not valid_function_calls:
            # Server-side tool invocations (e.g. google_search) are already in candidate parts.
            continue

        # Loop detection: abort if identical (tool, args) calls repeat excessively.
        current_turn_sigs: list[tuple[str, str]] = []
        for fc in valid_function_calls:
            try:
                args_str = json.dumps(
                    fc.args if isinstance(fc.args, dict) else {}, sort_keys=True
                )
            except Exception:
                args_str = str(fc.args)
            current_turn_sigs.append((fc.name, args_str))

        if any(
            executed_tool_calls_history.count(sig) >= 2 for sig in current_turn_sigs
        ):
            print(
                f"[AIChat] Repeated identical tool call loop detected ({current_turn_sigs}). Terminating tool loop to prevent runaway token usage.",
                file=sys.stderr,
                flush=True,
            )
            break
        executed_tool_calls_history.extend(current_turn_sigs)

        tool_calls_count += len(valid_function_calls)

        async def _run_single_tool(fc):
            args = fc.args if isinstance(fc.args, dict) else {}
            result_str = await execute_tool_fn(fc.name, args, user_id, context=context)
            return types.Part.from_function_response(
                name=fc.name,
                response={"result": result_str},
            )

        tool_response_parts = await asyncio.gather(
            *[_run_single_tool(fc) for fc in valid_function_calls]
        )
        contents_list.append(
            types.Content(role="user", parts=list(tool_response_parts))
        )

    if not response_text and last_response is not None:
        raw_text = last_response.text or ""
        if (
            not grounding_metadata
            and last_response.candidates
            and last_response.candidates[0].grounding_metadata
        ):
            grounding_metadata = last_response.candidates[0].grounding_metadata
        cited_text = format_grounding_citations(
            raw_text, grounding_metadata, include_sources=wants_sources
        )
        response_text = format_for_discord(cited_text)

    duration_s = time.monotonic() - start_time
    if context is not None:
        search_queries = (
            list(grounding_metadata.web_search_queries)
            if grounding_metadata
            and getattr(grounding_metadata, "web_search_queries", None)
            else []
        )
        context["telemetry"] = {
            "duration_s": duration_s,
            "total_tokens": total_tokens,
            "tool_calls": tool_calls_count,
            "grounded": bool(
                grounding_metadata
                and getattr(grounding_metadata, "grounding_chunks", None)
            ),
            "search_queries": search_queries,
        }

    return response_text
