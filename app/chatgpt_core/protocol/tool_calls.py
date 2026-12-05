from __future__ import annotations

import json
import re
from typing import Any
import uuid

_TOOL_CALL_BLOCK_RE = re.compile(
    r'(?is)<tool_call\b[^>]*>(.*?)</tool_call>|'
    r'<function_call\b[^>]*>(.*?)</function_call>|'
    r'<invoke\b[^>]*>(.*?)</invoke>'
)
_TOOL_MARKUP_RE = re.compile(
    r'(?is)<tool_calls\b[^>]*>.*?</tool_calls>|'
    r'<tool_call\b[^>]*>.*?</tool_call>|'
    r'<function_call\b[^>]*>.*?</function_call>|'
    r'<invoke\b[^>]*>.*?</invoke>'
)
_TOOL_OPEN_RE = re.compile(
    r'(?is)<tool_calls\b|<tool_call\b|<function_call\b|<invoke\b'
)
_TOOL_CALL_OPEN_RE = re.compile(r'(?is)<tool_call\b[^>]*>')
_TOOL_CALL_CLOSE_RE = re.compile(r'(?is)</tool_call>')
_TOOL_NAME_RE = re.compile(r'(?is)<tool_name\b[^>]*>(.*?)</tool_name>')
_TOOL_PARAMS_OPEN_RE = re.compile(r'(?is)<parameters\b[^>]*>')
_TOOL_PARAMS_CLOSE_RE = re.compile(r'(?is)</parameters>')

OPENAI_TOOL_RULE = (
    'When you decide to call a tool, output ONLY this XML and nothing else '
    '(no prose, no markdown fences, no thinking text):\n'
    '<tool_calls><tool_call><tool_name>NAME</tool_name>'
    '<parameters>{"arg":"value"}</parameters></tool_call></tool_calls>\n'
    '- <parameters> MUST be a single JSON object string whose keys exactly '
    'match the declared parameter schema.\n'
    '- You may emit multiple <tool_call> blocks inside one <tool_calls> '
    'when parallel calls make sense.\n'
    '- Do not narrate that you are calling a tool. Do not wrap the XML in '
    'code fences.\n'
    '- Only call a tool when the user request actually needs it; otherwise '
    'reply with normal text.\n'
    '- After receiving a "Tool result ..." message in the conversation, '
    'continue the answer using that result.'
)


def _xml_value(text: str, tag: str) -> str:
    match = re.search(rf'(?is)<{tag}\b[^>]*>(.*?)</{tag}>', text)
    if not match:
        return ''
    value = match.group(1).strip()
    cdata = re.fullmatch(r'(?is)<!\[CDATA\[(.*?)]]>', value)
    return (cdata.group(1) if cdata else value).strip()


def _parse_tool_params(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {
            match.group(1): (
                _xml_value(f'<x>{match.group(2)}</x>', 'x')
                or match.group(2).strip()
            )
            for match in re.finditer(
                r'(?is)<([\w.-]+)\b[^>]*>(.*?)</\1>',
                raw,
            )
        }


def _parse_tool_calls_xml(text: str) -> list[tuple[str, dict[str, Any]]]:
    cleaned = re.sub(r'(?is)```.*?```', '', text or '').strip()
    result = []
    for match in _TOOL_CALL_BLOCK_RE.findall(cleaned):
        block = next((part for part in match if part), '')
        name = (
            _xml_value(block, 'tool_name')
            or _xml_value(block, 'name')
            or _xml_value(block, 'function')
        )
        params = (
            _xml_value(block, 'parameters')
            or _xml_value(block, 'input')
            or _xml_value(block, 'arguments')
            or '{}'
        )
        if name:
            result.append((name, _parse_tool_params(params)))
    return result


def _strip_tool_markup(text: str) -> str:
    return _TOOL_MARKUP_RE.sub('', text or '').strip()


def _streamable_text(text: str) -> str:
    match = _TOOL_OPEN_RE.search(text or '')
    return text[:match.start()].rstrip() if match else text


def build_tool_system_prompt(
    tools: object,
    choice: dict[str, Any] | None = None,
) -> str:
    if not isinstance(tools, list) or not tools:
        return ''
    mode = (choice or {}).get('mode') or 'auto'
    if mode == 'none':
        return ''
    blocks = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = (
            tool.get('function')
            if isinstance(tool.get('function'), dict)
            else {}
        )
        name = str(tool.get('name') or function.get('name') or '').strip()
        if not name:
            continue
        description = str(
            tool.get('description') or function.get('description') or ''
        ).strip()
        schema = (
            tool.get('parameters')
            or function.get('parameters')
            or {}
        )
        blocks.append(
            f'Tool: {name}\nDescription: {description}\n'
            'Parameters JSON Schema: '
            + json.dumps(schema, ensure_ascii=False)
        )
    if not blocks:
        return ''
    extras = []
    if mode == 'required':
        extras.append(
            'TOOL CHOICE: REQUIRED — you MUST call exactly one tool from '
            'the list above. Replying with plain text is NOT allowed.'
        )
    elif mode == 'forced':
        forced = (choice or {}).get('forced_name', '')
        if forced:
            extras.append(
                f"TOOL CHOICE: FORCED — you MUST call the tool '{forced}' "
                'and ONLY this tool. Replying with plain text or calling '
                'any other tool is NOT allowed.'
            )
    if (choice or {}).get('parallel', True) is False:
        extras.append(
            'Do NOT emit more than one <tool_call>; pick the single best one.'
        )
    suffix = ('\n' + '\n'.join(extras)) if extras else ''
    return (
        'Available tools:\n'
        + '\n\n'.join(blocks)
        + '\n\n'
        + OPENAI_TOOL_RULE
        + suffix
    )


def _resolve_tool_choice(body: dict[str, Any]) -> dict[str, Any]:
    raw = body.get('tool_choice')
    parallel = body.get('parallel_tool_calls')
    parallel_bool = True if parallel is None else bool(parallel)
    if raw == 'required':
        return {'mode': 'required', 'forced_name': '', 'parallel': parallel_bool}
    if raw == 'none':
        return {'mode': 'none', 'forced_name': '', 'parallel': parallel_bool}
    if isinstance(raw, dict):
        function = (
            raw.get('function') if isinstance(raw.get('function'), dict) else {}
        )
        name = str(function.get('name') or raw.get('name') or '').strip()
        if name:
            return {
                'mode': 'forced',
                'forced_name': name,
                'parallel': parallel_bool,
            }
    return {'mode': 'auto', 'forced_name': '', 'parallel': parallel_bool}


def _apply_choice_filter(
    calls: list[dict[str, Any]],
    choice: dict[str, Any],
) -> list[dict[str, Any]]:
    mode = choice.get('mode') or 'auto'
    if mode == 'none':
        return []
    if mode == 'forced' and choice.get('forced_name'):
        forced = choice['forced_name']
        calls = [
            call for call in calls
            if call['function']['name'] == forced
        ]
    if not choice.get('parallel', True) and len(calls) > 1:
        calls = calls[:1]
    return calls


def _required_violation(
    choice: dict[str, Any],
    calls: list[dict[str, Any]],
) -> bool:
    return choice.get('mode') in {'required', 'forced'} and not calls


def _required_retry_messages(
    messages: list[dict[str, Any]],
    assistant_text: str,
    choice: dict[str, Any],
) -> list[dict[str, Any]]:
    forced = choice.get('forced_name', '')
    if choice.get('mode') == 'forced' and forced:
        nudge = (
            f"You did not call any tool. You MUST call the tool '{forced}' "
            'now using the XML protocol. Output ONLY '
            '<tool_calls>...</tool_calls>. No prose, no markdown.'
        )
    else:
        nudge = (
            'You did not call any tool. You MUST call exactly one tool now '
            'using the XML protocol. Output ONLY '
            '<tool_calls>...</tool_calls>. No prose, no markdown.'
        )
    retry = list(messages)
    if assistant_text.strip():
        retry.append({'role': 'assistant', 'content': assistant_text})
    retry.append({'role': 'user', 'content': nudge})
    return retry


def _convert_history_for_tools(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    output = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get('role')
        if role == 'tool':
            call_id = str(
                message.get('tool_call_id') or message.get('id') or ''
            )
            content = message.get('content')
            if not isinstance(content, str):
                content = (
                    json.dumps(content, ensure_ascii=False)
                    if content is not None
                    else ''
                )
            output.append({
                'role': 'user',
                'content': f'Tool result {call_id}: {content}'.strip(),
            })
            continue
        if role == 'assistant' and message.get('tool_calls'):
            text_parts = []
            content = message.get('content')
            if isinstance(content, str) and content.strip():
                text_parts.append(content)
            inner = []
            for call in message.get('tool_calls') or []:
                if not isinstance(call, dict):
                    continue
                function = (
                    call.get('function')
                    if isinstance(call.get('function'), dict)
                    else {}
                )
                name = str(function.get('name') or '').strip()
                arguments = function.get('arguments')
                if not isinstance(arguments, str):
                    arguments = json.dumps(
                        arguments or {},
                        ensure_ascii=False,
                    )
                inner.append(
                    f'<tool_call><tool_name>{name}</tool_name>'
                    f'<parameters>{arguments}</parameters></tool_call>'
                )
            if inner:
                text_parts.append(f'<tool_calls>{"".join(inner)}</tool_calls>')
            output.append({
                'role': 'assistant',
                'content': '\n'.join(text_parts),
            })
            continue
        output.append(message)
    return output


def _tool_calls_from_text(text: str) -> list[dict[str, Any]]:
    return [
        {
            'id': f'call_{uuid.uuid4().hex[:24]}',
            'type': 'function',
            'function': {
                'name': name,
                'arguments': json.dumps(args or {}, ensure_ascii=False),
            },
        }
        for name, args in _parse_tool_calls_xml(text)
    ]


def _safe_text_emit(text: str) -> str:
    match = re.search(r'<\w*$', text)
    return text[:match.start()] if match else text


def _args_semantically_equal(a: str, b: str) -> bool:
    if a == b:
        return True
    try:
        return json.loads(a or '{}') == json.loads(b or '{}')
    except (json.JSONDecodeError, TypeError):
        return False


def _scan_partial_tool_calls(text: str) -> list[dict[str, Any]]:
    cleaned = re.sub(r'(?is)```.*?```', '', text or '')
    results = []
    position = 0
    while True:
        match = _TOOL_CALL_OPEN_RE.search(cleaned, position)
        if not match:
            break
        body_start = match.end()
        close = _TOOL_CALL_CLOSE_RE.search(cleaned, body_start)
        body_end = close.start() if close else len(cleaned)
        body = cleaned[body_start:body_end]
        name_match = _TOOL_NAME_RE.search(body)
        name = name_match.group(1).strip() if name_match else None
        params_open = _TOOL_PARAMS_OPEN_RE.search(body)
        if params_open:
            args_start = params_open.end()
            params_close = _TOOL_PARAMS_CLOSE_RE.search(body, args_start)
            if params_close:
                args_text = body[args_start:params_close.start()]
                args_complete = True
            else:
                args_text = body[args_start:]
                args_complete = False
        else:
            args_text = ''
            args_complete = False
        results.append({
            'name': name,
            'args_text': args_text,
            'args_complete': args_complete,
            'call_complete': close is not None,
        })
        if close is None:
            break
        position = close.end()
    return results
