from __future__ import annotations

_LINE_TERMINATORS = "\r\n\u2028\u2029"
# Masked newlines stay whitespace for tokenization, but never become ASI breaks.
_MASKED_LINE_BREAK = "\x0b"
_CONTROL_WORDS = {"if", "for", "while", "switch", "catch", "with"}
_REGEX_PREFIX_WORDS = {
    "return",
    "case",
    "throw",
    "typeof",
    "instanceof",
    "in",
    "of",
    "yield",
    "await",
    "else",
    "do",
    "delete",
    "default",
    "void",
    "new",
    "extends",
    "implements",
}
_VALUE_TOKENS = {"<value>", "<literal>", ")", "]", "object}", "++", "--"}
_OPERATOR_TOKENS = {
    "=",
    "(",
    "[",
    "{",
    ",",
    "!",
    "?",
    ":",
    ";",
    "&",
    "|",
    "+",
    "-",
    "*",
    "%",
    "^",
    "~",
    "<",
    ">",
    "/",
    "=>",
    "&&",
    "||",
    "??",
}


def _blank(masked: list[str], start: int, end: int) -> None:
    for index in range(start, end):
        masked[index] = _MASKED_LINE_BREAK if masked[index] in _LINE_TERMINATORS else " "


def _mask_quoted(text: str, masked: list[str], start: int, blank: bool) -> int:
    quote = text[start]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            if index + 1 >= len(text):
                raise ValueError("unterminated string")
            if text[index + 1] == "\r" and index + 2 < len(text) and text[index + 2] == "\n":
                index += 3
            else:
                index += 2
            continue
        if char == quote:
            if blank:
                _blank(masked, start + 1, index)
            return index + 1
        if char in "\r\n":
            raise ValueError("unterminated string")
        index += 1
    raise ValueError("unterminated string")


def _mask_regex(text: str, masked: list[str], start: int, blank: bool) -> int:
    index = start + 1
    in_class = False
    while index < len(text):
        char = text[index]
        if char == "\\":
            if index + 1 >= len(text) or text[index + 1] in _LINE_TERMINATORS:
                raise ValueError("unterminated regular expression")
            index += 2
            continue
        if char in _LINE_TERMINATORS:
            raise ValueError("unterminated regular expression")
        if char == "[" and not in_class:
            in_class = True
        elif char == "]" and in_class:
            in_class = False
        elif char == "/" and not in_class:
            index += 1
            while index < len(text) and text[index].isalpha():
                index += 1
            if blank:
                _blank(masked, start, index)
            return index
        index += 1
    raise ValueError("unterminated regular expression")


def _regex_allowed(state: dict, text: str, index: int) -> bool:
    token = state["last_token"]
    if token is None or token in {"control)", "statement}"}:
        return True
    if token in {"block}", "object}", "expression}"}:
        return False
    if token in _REGEX_PREFIX_WORDS:
        return True
    if token in _VALUE_TOKENS:
        return False
    return token in _OPERATOR_TOKENS


def _is_label_colon(text: str, brace_index: int) -> bool:
    index = brace_index - 1
    while index >= 0 and text[index].isspace():
        index -= 1
    if index < 0 or text[index] != ":":
        return False
    index -= 1
    while index >= 0 and text[index].isspace():
        index -= 1
    word_end = index + 1
    while index >= 0 and (text[index].isalnum() or text[index] in "_$"):
        index -= 1
    if word_end <= index + 1:
        return False
    while index >= 0 and text[index].isspace():
        index -= 1
    return index < 0 or text[index] in ";}"


def _brace_kind(
    last_token: str | None,
    text: str = "",
    brace_index: int = -1,
    function_expression: bool = False,
) -> str:
    if last_token == ":" and _is_label_colon(text, brace_index):
        return "statement"
    if last_token in {"=", "(", "[", ",", "return", "=>", "?", ":", "default", "throw", "case", "&&", "||", "??", "extends", "implements"}:
        return "object"
    if function_expression and last_token in {")", "object}", "expression}"}:
        return "expression"
    return "statement"


def _function_is_expression(state: dict) -> bool:
    token = state.get("word_prefix_token")
    word = state.get("word_prefix_word", "")
    if word == "async":
        token = state.get("async_prefix_token", token)
    return token in {"=", "(", "[", ",", "return", "=>", "?", ":", "&&", "||", "??"} or word in {"return", "throw", "case"}


def _expression_state(depth: int) -> dict:
    return {
        "last_token": None,
        "current_word": "",
        "last_word": "",
        "after_space": False,
        "blank_literals": False,
        "template_depth": depth,
        "word_prefix_token": None,
        "word_prefix_word": "",
        "async_prefix_token": None,
        "async_prefix_word": "",
        "function_expression": False,
    }


def _jsx_start(text: str, index: int, state: dict) -> bool:
    if index + 1 >= len(text):
        return False
    following = text[index + 1]
    if following == "/" or not (following == ">" or following.isalpha()):
        return False
    name_end = index + 1
    while name_end < len(text) and (text[name_end].isalnum() or text[name_end] in "_$.:-"):
        name_end += 1
    if name_end < len(text) and text[name_end] == ",":
        return False
    token = state["last_token"]
    return token is None or token in _OPERATOR_TOKENS or token in _REGEX_PREFIX_WORDS or token in {";", "block}", "control)"}


def _jsx_tag(
    text: str, masked: list[str], index: int, depth: int
) -> tuple[int, str, bool, bool]:
    index += 1
    closing = False
    if index < len(text) and text[index] == "/":
        closing = True
        index += 1
    while index < len(text) and text[index].isspace():
        index += 1
    name_start = index
    while index < len(text) and (text[index].isalnum() or text[index] in "_$.:-"):
        index += 1
    name = text[name_start:index]
    while index < len(text):
        char = text[index]
        if char in "'\"":
            index = _mask_quoted(text, masked, index, False)
            continue
        if char == "{":
            index = _mask_code(
                text,
                masked,
                index + 1,
                _expression_state(depth + 1),
                stop_at_template_brace=True,
            )
            continue
        if char == ">":
            previous = index - 1
            while previous >= 0 and text[previous].isspace():
                previous -= 1
            self_closing = not closing and previous >= 0 and text[previous] == "/"
            return index + 1, name, closing, self_closing
        if char == "<":
            raise ValueError("invalid JSX tag")
        index += 1
    raise ValueError("unterminated JSX tag")


def _mask_jsx(text: str, masked: list[str], start: int, depth: int) -> int:
    frames: list[tuple[str, object]] = [("jsx", ([], depth))]
    index = start
    while frames:
        kind, payload = frames[-1]
        if kind == "expression":
            state = payload
            state["stop_reason"] = None
            index = _mask_code(
                text,
                masked,
                index,
                state,
                stop_at_template_brace=True,
                stop_at_jsx=True,
            )
            reason = state["stop_reason"]
            if reason == "jsx":
                frames.append(("jsx", ([], state["template_depth"])))
                continue
            if reason == "expression_end":
                frames.pop()
                continue
            raise ValueError("unterminated JSX expression")

        tags, frame_depth = payload
        if index >= len(text):
            raise ValueError("unterminated JSX")
        char = text[index]
        if char == "{":
            frames.append(("expression", _expression_state(frame_depth + 1)))
            index += 1
            continue
        if char == "<" and index + 1 < len(text):
            following = text[index + 1]
            if following == "/":
                end, name, _, _ = _jsx_tag(text, masked, index, frame_depth)
                if not tags or tags[-1] != name:
                    raise ValueError("mismatched JSX closing tag")
                tags.pop()
                index = end
                if not tags:
                    frames.pop()
                    if not frames:
                        return index
                continue
            if following == ">" or following.isalpha():
                end, name, _, self_closing = _jsx_tag(text, masked, index, frame_depth)
                if self_closing:
                    index = end
                    if not tags:
                        frames.pop()
                        if not frames:
                            return index
                    continue
                tags.append(name)
                index = end
                continue
        index += 1
    raise ValueError("unterminated JSX")


def _try_mask_jsx(text: str, masked: list[str], index: int, state: dict) -> int | None:
    if not _jsx_start(text, index, state):
        return None
    try:
        return _mask_jsx(text, masked, index, state.get("template_depth", 0))
    except ValueError:
        name_start = index + 1
        name_end = name_start
        while name_end < len(text) and (text[name_end].isalnum() or text[name_end] in "_$.:-"):
            name_end += 1
        name = text[name_start:name_end]
        if len(name) == 1 and name.isupper():
            return None
        raise


def _mask_code(
    text: str,
    masked: list[str],
    start: int,
    state: dict,
    stop_at_template_brace: bool = False,
    stop_at_template: bool = False,
    stop_at_jsx: bool = False,
) -> int:
    stack = state.setdefault("delimiter_stack", [])
    matching = {"(": ")", "[": "]", "{": "}"}
    closing = {value: key for key, value in matching.items()}
    blank = state.get("blank_literals", True)
    index = start
    while index < len(text):
        char = text[index]
        if stop_at_template and char == "`":
            state["stop_reason"] = "template"
            return index
        if stop_at_template_brace and char == "}" and not stack:
            state["stop_reason"] = "expression_end"
            return index + 1
        if stop_at_jsx and char == "<" and _jsx_start(text, index, state):
            state["stop_reason"] = "jsx"
            return index
        if char.isspace():
            if state["current_word"]:
                state["last_word"] = state["current_word"]
                state["current_word"] = ""
            if char in _LINE_TERMINATORS:
                state["line_break"] = True
            state["after_space"] = True
            index += 1
            continue
        if text.startswith("//", index):
            end = index + 2
            while end < len(text) and text[end] not in _LINE_TERMINATORS:
                end += 1
            if state["current_word"]:
                state["last_word"] = state["current_word"]
                state["current_word"] = ""
            if any(char in _LINE_TERMINATORS for char in text[index:end]):
                state["line_break"] = True
            state["after_space"] = True
            if blank:
                _blank(masked, index, end)
            index = end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                raise ValueError("unterminated block comment")
            end += 2
            if state["current_word"]:
                state["last_word"] = state["current_word"]
                state["current_word"] = ""
            if any(char in _LINE_TERMINATORS for char in text[index:end]):
                state["line_break"] = True
            state["after_space"] = True
            if blank:
                _blank(masked, index, end)
            index = end
            continue
        if char in "'\"":
            index = _mask_quoted(text, masked, index, blank)
            state["last_token"] = "<literal>"
            state["current_word"] = ""
            state["last_word"] = ""
            state["after_space"] = False
            continue
        if char == "`":
            end = _mask_template(text, masked, index, state.get("template_depth", 0))
            if blank:
                _blank(masked, index + 1, end - 1)
            index = end
            state["last_token"] = "<literal>"
            state["current_word"] = ""
            state["last_word"] = ""
            state["after_space"] = False
            continue
        if char == "/":
            if _regex_allowed(state, text, index):
                index = _mask_regex(text, masked, index, blank)
                state["last_token"] = "<literal>"
                state["current_word"] = ""
                state["last_word"] = ""
                state["after_space"] = False
                continue
        if char == "<":
            end = _try_mask_jsx(text, masked, index, state)
            if end is not None:
                if blank:
                    _blank(masked, index, end)
                index = end
                state["last_token"] = "<literal>"
                state["current_word"] = ""
                state["last_word"] = ""
                state["after_space"] = False
                continue
        if char in "+-" and index + 1 < len(text) and text[index + 1] == char:
            state["last_token"] = char * 2
            state["current_word"] = ""
            state["last_word"] = ""
            state["after_space"] = False
            index += 2
            continue
        if char == "=" and index + 1 < len(text) and text[index + 1] == ">":
            state["last_token"] = "=>"
            state["current_word"] = ""
            state["last_word"] = ""
            state["after_space"] = False
            index += 2
            continue
        if char in "&|?" and index + 1 < len(text) and text[index + 1] == char:
            state["last_token"] = char * 2
            state["current_word"] = ""
            state["last_word"] = ""
            state["after_space"] = False
            index += 2
            continue
        if char in matching:
            previous_word = state["current_word"] or state["last_word"]
            control = char == "(" and (
                previous_word in _CONTROL_WORDS
                or (previous_word == "await" and state.get("before_last_word") == "for")
            )
            function_expression = state.get("function_expression", False) if char == "{" else False
            brace_kind = (
                _brace_kind(state["last_token"], text, index, function_expression)
                if char == "{"
                else ""
            )
            if function_expression and state["last_token"] in {")", "object}", "expression}"}:
                state["function_expression"] = False
            stack.append((char, control, brace_kind))
            state["last_token"] = char
            state["current_word"] = ""
            state["last_word"] = ""
            state["after_space"] = False
            index += 1
            continue
        if char in closing:
            if not stack or stack[-1][0] != closing[char]:
                raise ValueError("unbalanced delimiters")
            _, control, brace_kind = stack.pop()
            if char == "}":
                state["last_token"] = brace_kind + "}"
                state["last_brace_end"] = index + 1
            elif char == ")":
                state["last_token"] = "control)" if control else ")"
            else:
                state["last_token"] = char
            state["current_word"] = ""
            state["last_word"] = ""
            state["after_space"] = False
            index += 1
            continue
        if char.isalnum() or char in "_$":
            if state.get("after_space"):
                state["before_last_word"] = state["last_word"]
                state["word_prefix_token"] = state["last_token"]
                state["word_prefix_word"] = state["last_word"]
                state["current_word"] = ""
            state["after_space"] = False
            state["current_word"] += char
            state["last_word"] = state["current_word"]
            word = state["current_word"]
            if word == "async":
                state["async_prefix_token"] = state.get("word_prefix_token")
                state["async_prefix_word"] = state.get("word_prefix_word", "")
            elif word == "function":
                state["function_expression"] = _function_is_expression(state)
            state["last_token"] = word if word in _REGEX_PREFIX_WORDS or word in _CONTROL_WORDS else "<value>"
            index += 1
            continue
        state["last_token"] = char
        state["current_word"] = ""
        state["last_word"] = ""
        state["after_space"] = False
        index += 1
    if stop_at_template_brace:
        raise ValueError("unterminated template expression")
    state["stop_reason"] = "eof"
    return index


def _mask_template(text: str, masked: list[str], start: int, depth: int) -> int:
    frames: list[tuple[str, object]] = [("template", depth)]
    index = start + 1
    while frames:
        kind, payload = frames[-1]
        if kind == "template":
            if index >= len(text):
                raise ValueError("unterminated template")
            char = text[index]
            if char == "\\":
                if index + 1 >= len(text):
                    raise ValueError("unterminated template")
                index += 2
                continue
            if char == "`":
                frames.pop()
                index += 1
                if not frames:
                    return index
                continue
            if char == "$" and index + 1 < len(text) and text[index + 1] == "{":
                frames.append(("expression", _expression_state(payload + 1)))
                index += 2
                continue
            index += 1
            continue

        state = payload
        state["stop_reason"] = None
        index = _mask_code(
            text,
            masked,
            index,
            state,
            stop_at_template_brace=True,
            stop_at_template=True,
        )
        reason = state["stop_reason"]
        if reason == "template":
            frames.append(("template", state["template_depth"]))
            index += 1
            continue
        if reason == "expression_end":
            frames.pop()
            continue
        raise ValueError("unterminated template expression")
    raise ValueError("unterminated template")


def mask_js(text: str) -> str:
    masked = list(text)
    state = {
        "last_token": None,
        "current_word": "",
        "last_word": "",
        "after_space": False,
        "blank_literals": True,
        "template_depth": 0,
        "word_prefix_token": None,
        "word_prefix_word": "",
        "async_prefix_token": None,
        "async_prefix_word": "",
        "function_expression": False,
    }
    start = 0
    if text.startswith("#!"):
        end = 0
        while end < len(text) and text[end] not in _LINE_TERMINATORS:
            end += 1
        _blank(masked, 0, end)
        start = end
    _mask_code(text, masked, start, state)
    return "".join(masked)
