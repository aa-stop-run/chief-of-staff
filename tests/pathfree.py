"""Machine paths out of a text: a test that looks for a forbidden word must not find it in the folder the repo happens to be in."""
from pathlib import Path, PurePath


def without_paths(text: str, *paths) -> str:
    """`text` with each absolute path replaced by «<path>», written with `/` or `\\`; the longest first, as one may be inside another."""
    pure = [p if isinstance(p, PurePath) else Path(p) for p in paths]
    forms = {form for p in pure if p.is_absolute() for form in (p.as_posix(), str(p))}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "<path>")
    return text
