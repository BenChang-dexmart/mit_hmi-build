"""Interface language. Source strings are Traditional Chinese; T() looks up Simplified Chinese and English.

Parameter, monitor and diagnosis texts come from the DRIVERLIST files, which ship in Traditional Chinese only
for these drives: like A_HMI, they stay as they are when no file in the chosen language exists."""

from .strings import TABLE

LANGS = {"zh_TW": "中文(繁)", "zh_CN": "中文(简)", "en": "English"}
_lang = "zh_TW"


def set_lang(lang: str) -> None:
    global _lang
    _lang = lang if isinstance(lang, str) and lang in LANGS else "zh_TW"


def lang() -> str:
    return _lang


def T(text: str, **kwargs) -> str:
    """Translate a Traditional Chinese source string, then format it with kwargs."""
    if _lang != "zh_TW":
        row = TABLE.get(text)
        if row is not None:
            text = row[0 if _lang == "zh_CN" else 1]
    return text.format(**kwargs) if kwargs else text
