"""Interface language. Source strings are Traditional Chinese; T() looks up English.

Parameter, monitor and diagnosis texts come from the DRIVERLIST files. A model with an _EN file shows
its texts in English; others stay in Traditional Chinese, like A_HMI. The joint-module firmware all has one."""

from .strings import TABLE

LANGS = {"zh_TW": "中文(繁)", "en": "English"}  # Simplified Chinese was dropped 2026-11-17 (user)
_lang = "zh_TW"


def set_lang(lang: str) -> None:
    global _lang
    _lang = lang if isinstance(lang, str) and lang in LANGS else "zh_TW"
    from dexmart import driverlist  # DRIVERLIST names and descriptions follow the interface (numbers stay CH)

    driverlist.set_language({"zh_TW": "CH", "en": "EN"}[_lang])


def lang() -> str:
    return _lang


def T(text: str, **kwargs) -> str:
    """Translate a Traditional Chinese source string, then format it with kwargs."""
    if _lang != "zh_TW":
        text = TABLE.get(text, text)
    return text.format(**kwargs) if kwargs else text
