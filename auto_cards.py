"""Idle-time local harness: local polish model tool loop generates work/topic cards."""
import hashlib
import html
import json
import os
from html.parser import HTMLParser
from pathlib import Path
import re
import threading
import time
import urllib.request
from urllib.parse import urlencode, urlparse, parse_qs

import ollama_mt
from languages import lang_name

BASE = Path(__file__).resolve().parent
CACHE_DIR = Path(os.environ.get("CINEFR_AUTO_CARD_DIR", str(BASE / "cache" / "auto_cards")))
KIND_ZH = {"novel": "小说", "movie": "电影", "news": "新闻"}
MAX_SEARCH_CALLS = 3
MAX_FETCH_CALLS = 3
MAX_ROUNDS = 10
COMPACT_RATIO = 0.5

SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_web",
        "description": "搜索公开网页，返回标题、链接和摘要。查询只用作品名、作者、人物或新闻主题关键词，不要传整句字幕。",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "搜索关键词"}},
            "required": ["query"],
        },
    },
}

FETCH_TOOL = {
    "type": "function",
    "function": {
        "name": "fetch_page",
        "description": "读取 search_web 返回的某个网页正文（截取前16000字符纯文本），用于获取原文人物/核心名词的准确拼写与对应译名。",
        "parameters": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "search_web 结果中的链接"}},
            "required": ["url"],
        },
    },
}

SUBMIT_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_card",
        "description": "提交最终资料卡或标记为非作品/新闻页面。",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["movie", "novel", "news", "other"]},
                "title": {"type": "string", "description": "作品原名或新闻主题原名"},
                "zh_title": {"type": "string", "description": "作品或主题的简体中文通用名称"},
                "brief": {"type": "string", "description": "40-120字简体中文背景简介"},
                "terms": {
                    "type": "array",
                    "description": "源语言原文（人物短名、地名、核心物品/动植物/概念名词）到简体中文通行译名的对照，8-35项",
                    "items": {
                        "type": "object",
                        "properties": {"src": {"type": "string"}, "zh": {"type": "string"}},
                        "required": ["src", "zh"],
                    },
                },
            },
            "required": ["kind"],
        },
    },
}

SYSTEM_PROMPT = """你是字幕术语资料员，用工具为翻译润色模型准备「固定译名与背景资料卡」。
规则：
1. 根据页面标题与简介判断类别：movie（电影/影视剧）、novel（小说/文学作品/有声书）、news（专业新闻/时事报道/政经访谈专题），或 other（游戏、日常娱乐、无具体作品或新闻主题的泛内容）。若属于 other 或无法确定具体对象，立即调用 submit_card({"kind":"other"})，不要搜索。
2. 属于前三类时，用 search_web 搜索 1 到 3 次查清原文名称、作者/导演/机构、主要人物与核心意象的标准中文译名。搜索词只用作品名、作者、人名、主题关键词，绝不把整句字幕放进搜索词。建议一次用源语言搜（例如法语作品搜「作品原名 personnages symboles」），一次用中文搜（例如「作品中文名 人物 核心意象 译名」）；若搜索结果摘要里源语言原文词不够多，可用 fetch_page 读取 1 到 2 个来源可信的百科或剧情解析页正文。
3. 最后调用 submit_card 提交完整资料卡：kind、title（作品原名或新闻主题原名）、zh_title（中文通用名称）、brief（40-120字简体中文背景简介，不剧透结局反转）、terms（尽量 8 到 35 项，不要只交 2、3 项）。terms 每项为 {"src": "源语言原文写法", "zh": "简体中文通行译名"}：src 必须逐字摘自你搜到的网页标题/摘要、fetch_page 正文、页面标题/简介或本地字幕片段里真实出现过的源语言文字（系统会严格核对，编造、改拼写或中文名都会被剔除）。terms 不要只放人物名！作品里反复出现的核心物品、动植物、自然意象、概念名词（例如小说的 Baobab→猴面包树、mouton→绵羊、rose→玫瑰、renard→狐狸，新闻里的机构/法案/政党简称）同样重要，优先把「本地字幕源文片段」里出现的具体源文名词收进 terms。不要收 roman、conte、philosophique、voyage 这类泛体裁/抽象普通词，同一个 URL 不要重复 fetch_page。人名 src 不要加 Monsieur、Madame、Mr.、Mrs. 等称谓前缀，直接给名字或姓氏本身（例如写 Meursault 而不是 Madame Meursault），同一人物只保留一条最常用的短形式；zh 用通行简体中文译名，要准确对应词义（如 Baobab 是猴面包树，不要当地名音译），不要给生僻异译。不要放纯数字年份，少放演员表或导演名单里的人名。"""


class NotIdleError(Exception):
    pass


def _plain(markup):
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", markup or "")
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip()


def _parse_bing(raw):
    results = []
    for block in re.findall(r'<li[^>]*class="[^"]*b_algo[^"]*"[^>]*>(.*?)</li>', raw, re.S):
        m = re.search(r'<h2[^>]*>.*?<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?</h2>', block, re.S)
        if not m:
            continue
        url, title = html.unescape(m.group(1)), _plain(m.group(2))
        pm = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        snippet = _plain(pm.group(1))[:360] if pm else ""
        if title and (title, url) not in [(r["title"], r["url"]) for r in results]:
            results.append({"title": title, "url": url[:300], "snippet": snippet})
        if len(results) >= 6:
            break
    return results


def _parse_ddg(raw):
    links = re.findall(r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S)
    snippets = re.findall(r'<a[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>', raw, re.S)
    results = []
    for i, (href, title_html) in enumerate(links):
        href = html.unescape(href)
        if "uddg=" in href:
            qs = parse_qs(urlparse(href if "://" in href else "https:" + href).query)
            href = qs.get("uddg", [href])[0]
        title = _plain(title_html)
        snippet = _plain(snippets[i])[:360] if i < len(snippets) else ""
        if title:
            results.append({"title": title, "url": href[:300], "snippet": snippet})
        if len(results) >= 6:
            break
    return results


def _fetch(url, accept_lang="zh-CN,zh;q=0.9"):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": accept_lang,
    })
    with urllib.request.urlopen(req, timeout=8) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read(400000).decode(charset, errors="replace")


def search_web(query, lang="fr", max_results=6):
    query = re.sub(r"\s+", " ", str(query or "")).strip()[:160]
    if not query:
        return {"query": query, "results": []}
    out, first_err = [], ""
    try:
        url = "https://html.duckduckgo.com/html/?" + urlencode({"q": query})
        out = _parse_ddg(_fetch(url))[:max_results]
    except Exception as exc:
        first_err = str(exc)[:80]
    if len(out) < 2:
        markets = {"fr": "fr-FR", "en": "en-US", "es": "es-ES", "pt": "pt-PT",
                   "it": "it-IT", "ru": "ru-RU", "ja": "ja-JP", "ko": "ko-KR"}
        mkt = "zh-CN" if re.search(r"[一-鿿]", query) else markets.get(lang, "en-US")
        try:
            url = "https://www.bing.com/search?" + urlencode({"q": query, "mkt": mkt, "setlang": "zh-hans", "count": 8})
            bing = _parse_bing(_fetch(url, f"zh-CN,zh;q=0.9,{lang};q=0.6"))
            have = {(r["title"], r["url"]) for r in out}
            out.extend(r for r in bing if (r["title"], r["url"]) not in have)
            out = out[:max_results]
        except Exception as exc:
            if not out and not first_err:
                first_err = str(exc)[:80]
    result = {"query": query, "results": out}
    if not out and first_err:
        result["error"] = first_err
    return result


def _safe_result_url(url, allowed_urls):
    import ipaddress
    url = str(url or "").strip()
    if not url or url not in allowed_urls:
        return False
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.lower().strip(".")
    if host == "localhost" or host.endswith((".local", ".internal", ".lan")):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        return True


class _MainTextParser(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_stack = []
        self.div_depth = 0
        self.target_depth = None
        self.target_done = False
        self.all_parts = []
        self.target_parts = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.skip_stack:
            self.skip_stack.append(tag)
            return
        if tag in self.SKIP:
            self.skip_stack.append(tag)
            return
        if tag == "div":
            self.div_depth += 1
            cls = dict(attrs).get("class") or ""
            if self.target_depth is None and not self.target_done and "mw-parser-output" in cls.split():
                self.target_depth = self.div_depth

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.skip_stack:
            self.skip_stack.pop()
            return
        if tag == "div":
            if self.target_depth is not None and self.div_depth == self.target_depth and not self.target_done:
                self.target_done = True
            self.div_depth = max(0, self.div_depth - 1)

    def handle_data(self, data):
        if self.skip_stack or not data.strip():
            return
        self.all_parts.append(data.strip())
        if self.target_depth is not None and not self.target_done:
            self.target_parts.append(data.strip())


def _extract_text(raw, limit=8000):
    p = _MainTextParser()
    try:
        p.feed(raw or "")
        p.close()
    except Exception:
        pass
    target = re.sub(r"\s+", " ", " ".join(p.target_parts)).strip()
    fallback = re.sub(r"\s+", " ", " ".join(p.all_parts)).strip()
    return (target or fallback)[:limit]


def fetch_page(url, lang="fr", allowed_urls=()):
    url = str(url or "").strip()[:500]
    if not _safe_result_url(url, allowed_urls):
        return {"url": url, "error": "只能抓取本次 search_web 返回的公网网页链接"}
    try:
        accept = f"{lang};q=0.9,zh-CN;q=0.8,en;q=0.6" if lang != "zh" else "zh-CN,zh;q=0.9"
        raw = _fetch(url, accept)
        text = _extract_text(raw, limit=16000)
        if len(text) < 80:
            text = _plain(raw)[:16000]
        if not text:
            return {"url": url, "error": "页面正文为空（可能为纯 JS 页面）"}
        return {"url": url, "text": text}
    except Exception as exc:
        return {"url": url, "error": f"抓取失败：{str(exc)[:120]}"}


def clean_title(title):
    t = re.sub(r"[_\-\s]*哔哩哔哩.*$", "", str(title or "").strip())
    t = re.sub(r"^【[^】]{1,40}】\s*", "", t)
    t = re.sub(r"第\s*[0-9一二三四五六七八九十百]+\s*[集章回话]", " ", t)
    t = re.sub(r"\b(?:P|EP|e)\d{1,3}\b", " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" -_|·")
    return t[:120]


def page_key(meta, lang):
    cleaned = clean_title(meta.get("title", ""))
    if not cleaned:
        cleaned = re.sub(r"[^\w]+", " ", urlparse(meta.get("url", "")).path).strip()[:80] or "page"
    digest = hashlib.sha256(f"{lang}:{cleaned.lower()}".encode("utf-8")).hexdigest()[:12]
    return f"auto_{digest}", cleaned


def _cache_path(card_id):
    return CACHE_DIR / f"{card_id}.json"


def load_cached(card_id, lang):
    if not re.fullmatch(r"auto_[0-9a-f]{12}", str(card_id or "")):
        return None
    try:
        card = json.loads(_cache_path(card_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(card, dict) and card.get("language") == lang and isinstance(card.get("name_map"), dict):
        return card
    return None


def _norm_evidence(text):
    return " ".join(str(text or "").casefold().split())


def _normalize(raw, lang, meta, evidence="", return_detail=False):
    def fail(reason):
        return (None, reason) if return_detail else None
    if not isinstance(raw, dict):
        return fail("提交格式不是 JSON 对象")
    kind = str(raw.get("kind") or "").strip()
    if kind == "other":
        return ("other", "") if return_detail else "other"
    if kind not in KIND_ZH:
        return fail("kind 必须是 movie、novel、news 或 other")
    title = str(raw.get("title") or clean_title(meta.get("title")) or "").strip()[:100]
    zh_title = str(raw.get("zh_title") or "").strip()[:100]
    brief = str(raw.get("brief") or raw.get("brief_zh") or "").strip()[:360]
    items = [{"src": k, "zh": v} for k, v in (raw.get("name_map") or {}).items()] if isinstance(raw.get("name_map"), dict) else (raw.get("terms") if isinstance(raw.get("terms"), list) else [])
    ev = _norm_evidence(evidence) if evidence else ""
    rejected, pairs = [], []
    for item in items:
        if not isinstance(item, dict):
            continue
        src = str(item.get("src") or "").strip()
        zh = str(item.get("zh") or "").replace("《", "").replace("》", "").strip()
        if not src or src.isdigit() or len(src) > 40 or "\n" in src or "→" in src or "→" in zh or "；" in zh:
            continue
        if not zh or len(zh) > 40 or not re.search(r"[一-鿿]", zh):
            continue
        if lang != "ja" and re.search(r"[一-鿿]", src):
            continue
        if _norm_evidence(src) == _norm_evidence(zh):
            continue
        if ev and _norm_evidence(src) not in ev:
            rejected.append(src)
            continue
        pairs.append(f"{src} → {zh}")
    pairs = list(dict.fromkeys(pairs))[:40]
    if not title:
        return fail("title 为空")
    if len(pairs) < 3 and len(brief) < 20:
        extra = f"（未在证据中出现的 src 已被剔除：{', '.join(rejected[:8])}）" if rejected else ""
        return fail("有效术语对照不足 3 组" + extra + "；请从搜索结果原文中复制真实出现过的源语言名称作为 src")
    card_id, _ = page_key(meta, lang)
    name_map = {}
    for p in pairs:
        src, _, zh = p.partition(" → ")
        name_map.setdefault(src, zh)
    label = f"{zh_title}（{title}）" if zh_title and zh_title != title else title
    card = {
        "schema": "cinefr.story.v1",
        "id": card_id,
        "auto": True,
        "kind": kind,
        "label": label,
        "language": lang,
        "brief_zh": brief,
        "name_map": name_map,
        "source_url": str(meta.get("url") or "")[:300],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    return (card, "") if return_detail else card


def _extract_json(text):
    text = str(text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidate = m.group(1) if m else (text if text.startswith("{") else "")
    if not candidate:
        m2 = re.search(r"\{.*\}", text, re.S)
        candidate = m2.group(0) if m2 else ""
    if not candidate:
        return None
    try:
        return json.loads(candidate)
    except ValueError:
        return None


def save_card(card):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _cache_path(card["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return card


def _compact_messages(messages, lang):
    convo = "\n\n".join(f"[{m.get('role')}] {m.get('content') or ''}" for m in messages[1:])[:24000]
    compact_prompt = (
        "请把以下工具对话压缩成一份精炼的检索笔记，供后续继续生成资料卡使用。要求：\n"
        "1. 保留已判断的类别 kind、作品/主题原名 title、中文名 zh_title、brief 简介要点；\n"
        "2. 已收集到的源语言 src → 中文 zh 对照尽量原样多保留（一行一条，src 拼写必须与原文逐字一致，不要翻译或改写 src）；\n"
        "3. 列出已经搜过/抓过的关键词与 URL（防止重复检索），以及目前还缺什么信息；\n"
        "4. 只写笔记本身，不要解释，不要输出工具调用。\n\n对话记录：\n" + convo
    )
    data = ollama_mt._request(ollama_mt.POLISH_PORT, "/api/chat", {
        "model": ollama_mt.POLISH_MODEL,
        "messages": [{"role": "user", "content": compact_prompt}],
        "think": False, "stream": False, "keep_alive": "5m",
        "options": {"temperature": 0.1, "num_predict": 1200, "num_ctx": ollama_mt.POLISH_CTX, "presence_penalty": 0},
    }, timeout=90)
    summary = str((data.get("message") or {}).get("content") or "").strip()
    if not summary:
        summary = convo[-4000:]
    messages[:] = [
        messages[0],
        {"role": "user", "content": "以下是此前检索与抓取内容的压缩摘要（原文证据已在系统侧完整留存用于核对，src 拼写以摘要中的原文写法为准）：\n"
                                  + summary +
                                  "\n请基于这些摘要继续：信息足够时立即调用 submit_card 提交完整资料卡；只在确有必要时补充新的关键词或新 URL，不要重复已查过的内容。"},
    ]


def generate_for_page(meta, lang, hint_texts=(), idle_check=None, search_fn=None):
    """Run a bounded local tool-calling loop on ollama_mt.POLISH_MODEL. Never sends hint_texts to search."""
    ollama_mt.ensure_polish_server()
    search_fn = search_fn or (lambda q: search_web(q, lang=lang))
    card_id, cleaned = page_key(meta, lang)
    meta_json = json.dumps({
        "源语言代码": lang,
        "源语言": lang_name(lang),
        "作品/页面归一标题": cleaned,
        "页面原标题": str(meta.get("title") or "")[:300],
        "页面URL": str(meta.get("url") or "")[:300],
        "页面简介": str(meta.get("desc") or "")[:1200],
        "本地字幕源文片段（禁止放入搜索词，但其中的具体源文名词优先收录进 terms）": [str(x)[:140] for x in list(hint_texts)[-6:]],
    }, ensure_ascii=False)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": meta_json}]
    tools = [SEARCH_TOOL, SUBMIT_TOOL, FETCH_TOOL]
    searches = 0
    fetches = 0
    fetched_urls = set()
    allowed_urls = set()
    evidence_parts = [str(meta.get("title") or ""), str(meta.get("desc") or ""), *[str(x) for x in hint_texts]]

    def looks_like_transcript(query):
        q_words = query.casefold().split()
        if len(q_words) < 5:
            return False
        q_str = " " + " ".join(q_words) + " "
        for h in hint_texts:
            h_words = str(h).casefold().split()
            if len(h_words) < 5:
                continue
            for i in range(max(1, len(h_words) - 4)):
                seg = " " + " ".join(h_words[i:i + 5]) + " "
                if seg in q_str:
                    return True
        return False

    last_prompt_tokens = 0
    peak_prompt_tokens = 0
    for _ in range(MAX_ROUNDS):
        if idle_check is not None and not idle_check():
            raise NotIdleError()
        est_tokens = max(last_prompt_tokens, int(sum(len(str(m.get("content") or "")) for m in messages) * 0.45))
        if est_tokens > ollama_mt.POLISH_CTX * COMPACT_RATIO and len(messages) > 2:
            _compact_messages(messages, lang)
            last_prompt_tokens = 0
        data = ollama_mt._request(ollama_mt.POLISH_PORT, "/api/chat", {
            "model": ollama_mt.POLISH_MODEL,
            "messages": messages,
            "tools": tools,
            "think": False,
            "stream": False,
            "keep_alive": "5m",
            "options": {"temperature": 0.1, "num_predict": 1100, "num_ctx": ollama_mt.POLISH_CTX, "presence_penalty": 0},
        }, timeout=90)
        last_prompt_tokens = int(data.get("prompt_eval_count") or 0)
        peak_prompt_tokens = max(peak_prompt_tokens, last_prompt_tokens)
        msg = data.get("message") or {}
        messages.append(msg)
        calls = msg.get("tool_calls") or []
        if not calls:
            parsed, reason = _normalize(_extract_json(msg.get("content")), lang, meta, " ".join(evidence_parts), return_detail=True)
            if parsed == "other":
                return {"status": "other"}
            if parsed:
                out = {"status": "ready", "card": save_card(parsed)}
                if peak_prompt_tokens:
                    out["peak_prompt_tokens"] = peak_prompt_tokens
                return out
            messages.append({"role": "user", "content": "请调用工具 submit_card 提交结果。原因：" + (reason or "未提交有效 JSON")})
            continue
        for tc in calls:
            fn = tc.get("function") or {}
            name = fn.get("name")
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            args = args if isinstance(args, dict) else {}
            tc_id = tc.get("id") or ""
            if name == "search_web":
                query = str(args.get("query") or "")[:160]
                budget_exceeded = searches >= MAX_SEARCH_CALLS
                if budget_exceeded:
                    out = {"results": [], "error": "搜索次数已达上限，禁止继续搜索，请立即调用 submit_card"}
                elif looks_like_transcript(query):
                    out = {"results": [], "error": "搜索词不能包含整句字幕，请改用作品名、作者或人物关键词"}
                else:
                    searches += 1
                    out = search_fn(query)
                    for r in out.get("results", []):
                        allowed_urls.add(str(r.get("url") or "").strip())
                        evidence_parts.append(str(r.get("title") or "") + " " + str(r.get("snippet") or ""))
                messages.append({"role": "tool", "tool_call_id": tc_id,
                                 "content": json.dumps(out, ensure_ascii=False)[:2800]})
                if budget_exceeded:
                    messages.append({"role": "user", "content": "搜索预算已用完。现在请直接调用 submit_card 提交最终资料卡：src 从上面已有的搜索标题/摘要、fetch_page 正文、页面标题或本地字幕源文片段中原样挑选（优先人物短名与核心物品/动植物名词，不要泛泛体裁词），尽量给出 8 项以上，brief 写 40-120 字背景简介。"})
            elif name == "fetch_page":
                url = str(args.get("url") or "").strip()
                fetch_exceeded = fetches >= MAX_FETCH_CALLS
                if url in fetched_urls:
                    out = {"error": "该链接已抓取过，正文已在上方工具消息里，禁止重复抓取；请直接根据已有内容调用 submit_card"}
                elif fetch_exceeded:
                    out = {"error": "抓取网页次数已达上限，请立即调用 submit_card 提交资料卡"}
                else:
                    out = fetch_page(url, lang=lang, allowed_urls=allowed_urls)
                    if out.get("text"):
                        fetches += 1
                        fetched_urls.add(url)
                        evidence_parts.append(out["text"])
                messages.append({"role": "tool", "tool_call_id": tc_id,
                                 "content": json.dumps(out, ensure_ascii=False)[:22000]})
            elif name == "submit_card":
                parsed, reason = _normalize(args, lang, meta, " ".join(evidence_parts), return_detail=True)
                if parsed == "other":
                    return {"status": "other"}
                if parsed:
                    out = {"status": "ready", "card": save_card(parsed)}
                    if peak_prompt_tokens:
                        out["peak_prompt_tokens"] = peak_prompt_tokens
                    return out
                messages.append({"role": "tool", "tool_call_id": tc_id,
                                 "content": json.dumps({"ok": False, "error": reason}, ensure_ascii=False)})
            else:
                messages.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps({"error": "未知工具"})})
    return {"status": "failed", "error": "达到最大工具轮数仍未提交有效资料卡"}
