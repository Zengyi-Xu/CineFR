"""Load the editable local pre-prompt cards stored under ``stories/``."""
import json
import re
import unicodedata
from pathlib import Path

BASE = Path(__file__).resolve().parent
STORY_DIR = BASE / "stories"
PROMPT_LIMIT = 2200


def _cards():
    if not STORY_DIR.is_dir():
        return
    for path in sorted(STORY_DIR.glob("*.json")):
        try:
            card = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(card, dict) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", str(card.get("id", ""))):
            continue
        yield card


def _name(card):
    if card.get("label"):
        return str(card["label"])
    titles = card.get("titles") or {}
    original = str(titles.get("original") or card.get("id") or "").strip()
    zh = str(titles.get("zh_mainland") or "").strip()
    return f"{original} · {zh}" if original and zh else original or str(card.get("id", ""))


def card_language(card):
    return str(card.get("language") or "").strip().lower() if isinstance(card, dict) else ""


def list_cards():
    """List cards for the extension's selector without exposing prompt contents."""
    return [{"id": card["id"], "name": _name(card), "lang": card_language(card)} for card in _cards()]


def load_card(card_id):
    if not isinstance(card_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", card_id):
        return None
    return next((card for card in _cards() if card.get("id") == card_id), None)


def prompt_text(card):
    """Build the short context block used for translation/review prompts."""
    if not isinstance(card, dict):
        return ""
    lines = []
    brief = str(card.get("brief_zh") or card.get("brief_fr") or "").strip()
    if brief:
        lines.append(brief)
    name_map = card.get("name_map") or {}
    if name_map:
        lines.append("固定译名（同一原文名一律使用右侧译法，不要换字或自行改译）：")
        lines.append("；".join(f"{fr} → {zh}" for fr, zh in name_map.items()))
    pairs = []
    for group in ("world_terms", "characters"):
        for item in card.get(group) or []:
            src = str(item.get("fr") or item.get("source") or item.get("original") or "").strip()
            zh = str(item.get("zh") or "").strip()
            if src and zh:
                pairs.append(f"{src} → {zh}")
    if pairs and not name_map:
        lines.append("专名与术语：" + "；".join(pairs))
    return "\n".join(lines)[:PROMPT_LIMIT].strip()


def prompt_for_language(card, lang):
    """Only apply a card's terminology when its source language matches the audio."""
    card_lang = card_language(card)
    if not card_lang or card_lang == lang:
        return prompt_text(card)
    return ""


def _compact(text):
    folded = unicodedata.normalize("NFKD", str(text or "").casefold())
    return "".join(ch for ch in folded if not unicodedata.combining(ch) and ch.isalnum())


def _title_candidates(card):
    raw = []
    label = str(card.get("label") or "")
    for part in label.split("·"):
        part = part.strip()
        if part:
            raw.append(part)
            stripped = re.sub(r"（[^）]*）", "", part).strip()
            if stripped and stripped != part:
                raw.append(stripped)
    titles = card.get("titles") or {}
    if isinstance(titles, dict):
        for key, value in titles.items():
            if "author" in key.lower() or "adaptation" in key.lower():
                continue
            values = value if isinstance(value, list) else [value]
            for item in values:
                if isinstance(item, str) and item.strip():
                    for piece in re.split(r"[/／、]", item):
                        piece = re.sub(r"^[IVX]+\.\s*", "", piece.strip())
                        piece = re.sub(r"（[^）]*）", "", piece).strip()
                        if piece:
                            raw.append(piece)
    cid = str(card.get("id") or "").replace("_", " ").strip()
    if len(cid) >= 4:
        raw.append(cid)
    out, seen = [], set()
    for item in raw:
        comp = _compact(item)
        if len(comp) >= 2 and comp not in seen:
            seen.add(comp)
            out.append(comp)
    return out


def match_existing(meta, lang):
    """Pick an existing story card by source-language match and work title aliases."""
    title_c = _compact(meta.get("title", ""))
    desc_c = _compact(meta.get("desc", ""))
    if not title_c and not desc_c:
        return None
    best, best_score = None, 0
    for card in _cards():
        card_lang = card_language(card)
        if card_lang and card_lang != lang:
            continue
        score = 0
        for cand in _title_candidates(card):
            min_len = 2 if any("一" <= ch <= "鿿" for ch in cand) else 4
            if len(cand) < min_len:
                continue
            if cand and cand in title_c:
                score = max(score, len(cand) * 10 + 20)
            elif len(cand) >= max(4, min_len) and cand in desc_c:
                score = max(score, len(cand) * 3)
        if score > best_score:
            best, best_score = card, score
    return best if best_score >= 30 else None
