"""Locate balanced character spans without interpreting message fields."""

from cerberus_engine.parsing.errors import fail


MODULE = "parser.readers.text_boundaries"
PAIRS = {"(": ")", "[": "]", "{": "}"}
CLOSERS = frozenset(PAIRS.values())


def _validate(text, start, max_depth, quote_chars, check_cancel, *, allow_end=False):
    if (not isinstance(text, str) or type(start) is not int or start < 0 or
            start > len(text) or (not allow_end and start == len(text)) or
            type(max_depth) is not int or not 1 <= max_depth <= 4096 or
            not isinstance(quote_chars, str) or any(char not in "\"'" for char in quote_chars) or
            (check_cancel is not None and not callable(check_cancel))):
        raise fail("READER_INVALID_OPTIONS", "Balanced span options are invalid.", MODULE)


def balanced_span(text, start, *, max_depth=128, quote_chars="\"'", check_cancel=None):
    """Return a start-inclusive, end-exclusive character range."""
    _validate(text, start, max_depth, quote_chars, check_cancel)
    check_cancel = check_cancel or (lambda: None)
    check_cancel()
    if text[start] not in PAIRS:
        raise fail("PARSE_BALANCED_START", "The selected character is not an opening bracket.", MODULE,
                   locator={"kind": "text_char", "char_offset": start})
    stack = []
    quote = None
    escaped = False
    for index in range(start, len(text)):
        check_cancel()
        char = text[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in quote_chars:
            quote = char
        elif char in PAIRS:
            stack.append(PAIRS[char])
            if len(stack) > max_depth:
                raise fail("PARSE_DEPTH_LIMIT", "The bracket depth limit was exceeded.", MODULE,
                           locator={"kind": "text_char", "char_start": start, "char_offset": index})
        elif char in CLOSERS:
            if not stack or char != stack[-1]:
                raise fail("PARSE_MISMATCHED_BRACKET", "A closing bracket does not match its opener.", MODULE,
                           locator={"kind": "text_char", "char_start": start, "char_offset": index},
                           details={"expected": stack[-1] if stack else None, "actual": char})
            stack.pop()
            if not stack:
                return start, index + 1
    code = "PARSE_UNCLOSED_QUOTE" if quote is not None else "PARSE_UNCLOSED_STRUCTURE"
    raise fail(code, "The selected structure is incomplete.", MODULE,
               locator={"kind": "text_char", "char_start": start, "char_offset": len(text)})


def iter_balanced_spans(text, *, opener="{", start=0, max_depth=128, quote_chars="\"'", check_cancel=None):
    """Yield outer selected spans, ignoring quoted opening characters."""
    _validate(text, start, max_depth, quote_chars, check_cancel, allow_end=True)
    if not isinstance(opener, str) or opener not in PAIRS:
        raise fail("READER_INVALID_OPTIONS", "The selected opening bracket is invalid.", MODULE)
    check_cancel = check_cancel or (lambda: None)
    quote = None
    escaped = False
    index = start
    while index < len(text):
        check_cancel()
        char = text[index]
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
        elif char in quote_chars:
            quote = char
        elif char == opener:
            selected = balanced_span(text, index, max_depth=max_depth,
                                     quote_chars=quote_chars, check_cancel=check_cancel)
            yield selected
            index = selected[1]
            continue
        index += 1
    if quote is not None:
        raise fail("PARSE_UNCLOSED_QUOTE", "A quoted prefix is incomplete.", MODULE,
                   locator={"kind": "text_char", "char_offset": len(text)})
