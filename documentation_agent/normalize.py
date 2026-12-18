"""Normalize a small Arabic vocabulary without losing the source offsets."""

_FOLD = str.maketrans("أإآةى", "اااهي")


def is_arabic_mark(char: str) -> bool:
    return char == "ـ" or "\u064b" <= char <= "\u065f" or char == "\u0670"


def normalize(text: str) -> tuple[str, tuple[int, ...]]:
    """Return normalized text and the original offset of each retained character."""
    chars: list[str] = []
    offsets: list[int] = []
    for index, char in enumerate(text):
        if is_arabic_mark(char):
            continue
        if char.isspace():
            if not chars or chars[-1] == " ":
                continue
            char = " "
        chars.append(char.translate(_FOLD))
        offsets.append(index)
    if chars and chars[-1] == " ":
        chars.pop()
        offsets.pop()
    return "".join(chars), tuple(offsets)
