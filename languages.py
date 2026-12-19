"""Source languages supported by the local ASR and translation models."""

LANGS = {
    "fr": {"name": "法语", "short": "法", "end": (".", "!", "?", "…"), "comma": (",", ";")},
    "en": {"name": "英语", "short": "英", "end": (".", "!", "?", "…"), "comma": (",", ";")},
    "es": {"name": "西班牙语", "short": "西", "end": (".", "!", "?", "…"), "comma": (",", ";")},
    "pt": {"name": "葡萄牙语", "short": "葡", "end": (".", "!", "?", "…"), "comma": (",", ";")},
    "it": {"name": "意大利语", "short": "意", "end": (".", "!", "?", "…"), "comma": (",", ";")},
    "ru": {"name": "俄语", "short": "俄", "end": (".", "!", "?", "…"), "comma": (",", ";")},
    "ja": {"name": "日语", "short": "日", "end": (".", "!", "?", "…", "。", "！", "？"), "comma": (",", ";", "，", "、")},
    "ko": {"name": "韩语", "short": "韩", "end": (".", "!", "?", "…", "。", "！", "？"), "comma": (",", ";", "，")},
}
DEFAULT_LANG = "fr"


def valid_lang(code):
    return isinstance(code, str) and code in LANGS


def lang_name(code):
    return LANGS[code]["name"] if valid_lang(code) else LANGS[DEFAULT_LANG]["name"]


def end_punct(code):
    return LANGS[code]["end"] if valid_lang(code) else LANGS[DEFAULT_LANG]["end"]


def comma_punct(code):
    return LANGS[code]["comma"] if valid_lang(code) else LANGS[DEFAULT_LANG]["comma"]
