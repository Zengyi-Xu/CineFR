"""Use our local speech samples to exercise fragmented AAC and time alignment."""
from pathlib import Path
import io
import json
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import av
import numpy as np
import web_bridge as bridge


def fixture(name="test_dialogue.wav"):
    source_path = Path(name)
    if not source_path.is_absolute():
        source_path = Path(__file__).with_name(name)
    data = io.BytesIO()
    with av.open(data, "w", format="mp4", options={
            "movflags":"empty_moov+default_base_moof+frag_keyframe",
            "frag_duration":"4000000"}) as out:
        enc = out.add_stream("aac", rate=48000)
        enc.codec_context.layout = "stereo"
        with av.open(str(source_path)) as source:
            for frame in source.decode(audio=0):
                out.mux(enc.encode(frame))
            out.mux(enc.encode(None))
    src = data.getvalue()
    starts = []
    pos = 0
    while pos < len(src):
        if src[pos+4:pos+8] in (b"moof", b"mfra"):
            starts.append(pos)
        pos += int.from_bytes(src[pos:pos+4], "big")
    return src[:starts[0]], [src[a:b] for a,b in zip(starts,starts[1:])]


class Tests(unittest.TestCase):
    def test_pts_and_seek(self):
        init, chunks = fixture()
        s = bridge.Session()
        for chunk in reversed(chunks):
            t, audio = bridge.decode(init+chunk, 32.5)
            s.queue[t] = audio,0
        self.assertAlmostEqual(min(s.queue)/16000,32.5,places=2)
        self.assertGreater(len(s.queue),2)
        s.current = 41
        a,x = s.take()
        self.assertGreater(a,32.5)
        self.assertGreater(len(x),16000)
        self.assertLessEqual(a,41)
        self.assertTrue(s.queue)

    def test_skip_protected(self):
        init,chunks = fixture()
        with self.assertRaises(ValueError):
            bridge.decode(init+b"pssh"+chunks[0],0)

    def test_progress(self):
        s = bridge.Session(current=8,done=[(14,18),(6,14),(0,4)])
        self.assertEqual(s.snapshot(0)["ready"],10)
        s.current = 4.5
        self.assertEqual(s.snapshot(0)["ready"],0)

    def test_story_selection_updates_session(self):
        sid = "00000000-0000-0000-0000-000000000123"
        with bridge.cv:
            bridge.sessions.pop(sid, None)
        try:
            reply = bridge.request("/poll", {"sid": sid, "time": 0, "count": 0, "story": "tobie_lolness"})
            self.assertEqual(reply["story"], "tobie_lolness")
            with bridge.cv:
                self.assertIn("Tobie", bridge.sessions[sid].story_text)
                self.assertIn("l'Arbre", bridge.sessions[sid].story_text)
            reply = bridge.request("/poll", {"sid": sid, "time": 0, "count": 0, "story": "outside.json"})
            self.assertEqual(reply["story"], "")
            with bridge.cv:
                self.assertEqual(bridge.sessions[sid].story_text, "")
        finally:
            with bridge.cv:
                bridge.sessions.pop(sid, None)

    def test_word_grouping_keeps_mid_sentence_words_together(self):
        words = [" Mais", " il", " était", " séparé", " d'elle", " par", " le", " plus",
                 " haut", " des", " remparts.", " La", " honte."]
        spans = [(0.0,.3),(.3,.55),(.55,.9),(.9,1.35),(1.35,1.7),(1.7,1.95),(1.95,2.15),
                 (2.15,2.4),(2.4,2.65),(2.65,2.9),(3.5,4.0),(4.05,4.3),(4.3,4.8)]
        words = [SimpleNamespace(word=w,start=a,end=b) for w,(a,b) in zip(words,spans)]
        seg = SimpleNamespace(no_speech_prob=0,avg_logprob=0,words=words)
        class Whisper:
            def transcribe(self,*args,**kwargs):
                return [seg], None
        fake = SimpleNamespace(actual="CUDA", gate=SimpleNamespace(accepts=lambda x:True),
                               speech=SimpleNamespace(model=Whisper()))
        captured = {}
        class Whisper:
            def transcribe(self,*args,**kwargs):
                captured.update(kwargs)
                return [seg], None
        fake.speech = SimpleNamespace(model=Whisper())
        rows = list(bridge.parts(fake, np.ones(16000*5,dtype="f"), []))
        self.assertEqual([r[2] for r in rows],
                         [" Mais il était séparé d'elle par le plus haut des remparts.", " La honte."])
        self.assertTrue(captured["vad_filter"])
        self.assertEqual(captured["language"], "fr")

    def test_parts_japanese_punctuation_and_language(self):
        words = [SimpleNamespace(word=w,start=a,end=b) for w,(a,b) in zip(
            ["今日", "は", "寒い", "です", "。", "明日", "は", "暖かい", "です", "！"],
            [(0.0,.3),(.3,.5),(.5,.8),(.8,1.1),(1.1,1.3),(2.0,2.4),(2.4,2.6),(2.6,3.0),(3.0,3.3),(3.3,3.5)])]
        seg = SimpleNamespace(no_speech_prob=0,avg_logprob=0,words=words)
        captured = {}
        class Whisper:
            def transcribe(self,*args,**kwargs):
                captured.update(kwargs)
                return [seg], None
        fake = SimpleNamespace(actual="CUDA", gate=None, speech=SimpleNamespace(model=Whisper()))
        rows = list(bridge.parts(fake, np.ones(16000*4,dtype="f"), [], lang="ja"))
        self.assertEqual(captured["language"], "ja")
        self.assertEqual(len(rows), 2)
        self.assertIn("です。", rows[0][2])
        self.assertIn("！", rows[1][2])

    def test_non_latin_keys_survive(self):
        from french import key
        self.assertTrue(key("Я был здесь"))
        self.assertTrue(key("今日はいい天気です"))
        self.assertTrue(key("오늘 날씨가 좋습니다"))

    def test_infer_emits_rows_without_speakers(self):
        audio = np.concatenate([np.ones(bridge.RATE, dtype="f"), -np.ones(bridge.RATE, dtype="f")])
        old_engine, old_parts = bridge.engine, bridge.parts
        try:
            bridge.engine = SimpleNamespace(gate=None, translate=lambda fr, context, story, lang="fr", history_pairs=None: "译文" + fr[-1])
            bridge.parts = lambda *args: iter([(0., 1., "Bonjour"), (1., 2., "Au revoir")])
            s = bridge.Session()
            bridge.infer(s, 100., audio)
            self.assertEqual(s.rows, [(100., 101., "Bonjour", "译文r"), (101., 102., "Au revoir", "译文r")])
            self.assertFalse(hasattr(bridge, "get_diarizer"))
        finally:
            bridge.engine, bridge.parts = old_engine, old_parts

    def test_infer_survives_single_translation_failure_and_keeps_source(self):
        audio = np.ones(bridge.RATE * 4, dtype="f")
        old_engine, old_parts = bridge.engine, bridge.parts
        try:
            def translate(fr, context, story, lang="fr", history_pairs=None):
                if fr == "deux":
                    raise RuntimeError("HTTP 400")
                return "中" + fr
            bridge.engine = SimpleNamespace(gate=None, translate=translate)
            bridge.parts = lambda *args: iter([(0., 1., "un"), (1., 2., "deux"), (2., 3., "trois")])
            s = bridge.Session()
            bridge.infer(s, 50., audio)
            self.assertEqual(s.rows, [(50., 51., "un", "中un"), (51., 52., "deux", ""), (52., 53., "trois", "中trois")])
            self.assertEqual(s.done, [(50., 54.)])
            self.assertIn("翻译失败", s.error)

            bridge.engine = SimpleNamespace(gate=None, translate=lambda fr, context, story, lang="fr", history_pairs=None: "好")
            bridge.parts = lambda *args: iter([(0., 1., "un"), (1., 2., "deux"), (2., 3., "trois")])
            s2 = bridge.Session()
            s2.error = "旧错误"
            bridge.infer(s2, 60., audio)
            self.assertEqual(s2.error, "")
            self.assertEqual(len(s2.rows), 3)
        finally:
            bridge.engine, bridge.parts = old_engine, old_parts

    def test_infer_russian_keeps_cyrillic_lines(self):
        audio = np.ones(bridge.RATE * 2, dtype="f")
        old_engine, old_parts = bridge.engine, bridge.parts
        try:
            bridge.engine = SimpleNamespace(gate=None, translate=lambda fr, context, story, lang="fr", history_pairs=None: "译文:" + fr)
            bridge.parts = lambda *args: iter([(0., 1.5, "Я пришёл")])
            s = bridge.Session(lang="ru")
            bridge.infer(s, 10., audio)
            self.assertEqual(s.rows, [(10., 11.5, "Я пришёл", "译文:Я пришёл")])
        finally:
            bridge.engine, bridge.parts = old_engine, old_parts

    def test_session_lang_and_story_language_matching(self):
        sid = "00000000-0000-0000-0000-000000000321"
        with bridge.cv:
            bridge.sessions.pop(sid, None)
        try:
            with self.assertRaises(ValueError):
                bridge.request("/poll", {"sid": sid, "time": 0, "count": 0, "lang": "xx"})
            reply = bridge.request("/poll", {"sid": sid, "time": 0, "count": 0, "lang": "fr", "story": "anne_of_green_gables"})
            self.assertEqual(reply["lang"], "fr")
            with bridge.cv:
                s = bridge.sessions[sid]
                self.assertIn("Anne", s.story_text)
                s.rows.append((1., 2., "Bonjour", "你好"))
                bridge.request("/poll", {"sid": sid, "time": 0, "count": 0, "lang": "ru"})
                self.assertEqual(s.rows, [])
                self.assertEqual(s.lang, "ru")
                self.assertEqual(s.story_text, "")
                bridge.request("/poll", {"sid": sid, "time": 0, "count": 0, "lang": "fr"})
                self.assertIn("Anne", s.story_text)
        finally:
            with bridge.cv:
                bridge.sessions.pop(sid, None)

    def test_match_existing_cards_by_title(self):
        import story_cards, auto_cards
        card = story_cards.match_existing(
            {"title": "【法文原版有声书】L'étranger局外人 加缪 作者原声朗读_哔哩哔哩_bilibili", "desc": ""}, "fr")
        self.assertIsNotNone(card)
        self.assertEqual(card["id"], "letranger")
        self.assertIsNone(story_cards.match_existing(
            {"title": "Albert Camus La Peste 鼠疫 法文有声书"}, "fr"))
        self.assertIsNone(story_cards.match_existing(
            {"title": "L'Étranger 局外人 朗读"}, "en"))
        k1, _ = auto_cards.page_key({"title": "【法文原版有声书】L'étranger 第1集 P1_哔哩哔哩_bilibili"}, "fr")
        k2, _ = auto_cards.page_key({"title": "【法文原版有声书】L'étranger 第2集 P2_哔哩哔哩_bilibili"}, "fr")
        self.assertEqual(k1, k2)

    def test_auto_tick_matches_local_and_manual_precedence(self):
        sid = "00000000-0000-0000-0000-000000000777"
        with bridge.cv:
            bridge.sessions.pop(sid, None)
        try:
            bridge.request("/poll", {"sid": sid, "time": 10, "count": 0, "lang": "fr"})
            bridge.request("/meta", {
                "sid": sid, "time": 10, "title": "【法文原版有声书】L'étranger局外人 加缪 朗读",
                "url": "https://www.bilibili.com/video/BV1EW411B7zm", "desc": "加缪作品朗读", "lang": "fr", "autoCard": True})
            bridge.auto_tick()
            s = bridge.sessions[sid]
            self.assertEqual(s.auto_state, "matched")
            self.assertIn("默尔索", s.auto_text)
            reply = bridge.request("/poll", {"sid": sid, "time": 10, "count": 0})
            self.assertTrue(reply["auto_active"])
            self.assertIn("已自动匹配资料卡", reply["auto_label"])

            old_engine, old_parts = bridge.engine, bridge.parts
            seen_story = []
            try:
                bridge.engine = SimpleNamespace(gate=None, translate=lambda fr, ctx, story, lang="fr", history_pairs=None: seen_story.append(story) or "译文")
                bridge.parts = lambda *args: iter([(0., 1., "Bonjour")])
                bridge.infer(s, 20., np.ones(bridge.RATE * 2, dtype="f"))
                self.assertEqual(seen_story, [s.auto_text])

                bridge.request("/poll", {"sid": sid, "time": 10, "count": 0, "story": "tobie_lolness"})
                s.rows.clear()
                bridge.infer(s, 20., np.ones(bridge.RATE * 2, dtype="f"))
                self.assertEqual(seen_story[-1], s.story_text)
                self.assertTrue(s.story_text)
                reply = bridge.request("/poll", {"sid": sid, "time": 10, "count": 0})
                self.assertEqual(reply["auto_label"], "")
            finally:
                bridge.engine, bridge.parts = old_engine, old_parts

            bridge.request("/poll", {"sid": sid, "time": 10, "count": 0, "story": "", "autoCard": False})
            self.assertFalse(s.auto_card)
            self.assertEqual(s.auto_text, "")
        finally:
            with bridge.cv:
                bridge.sessions.pop(sid, None)

    def test_generate_for_page_tool_loop_and_grounding(self):
        import auto_cards
        requests = [
            {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "function": {"name": "search_web", "arguments": {"query": "L'Étranger personnages"}}}]}},
            {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c2", "function": {"name": "submit_card", "arguments": {
                    "kind": "novel", "title": "L'Étranger", "zh_title": "局外人", "brief": "加缪的中篇小说，主人公默尔索的故事。",
                    "terms": [
                        {"src": "Meursault", "zh": "默尔索"},
                        {"src": "Marie Cardona", "zh": "玛丽·卡多娜"},
                        {"src": "Raymond", "zh": "雷蒙"},
                        {"src": "Tristan", "zh": "特里斯坦"},
                        {"src": "默尔索", "zh": "默尔索"}
                    ]}}}]}}]
        calls = []
        def fake_request(port, path, payload=None, timeout=60):
            calls.append(payload)
            return requests.pop(0)
        def fake_search(q):
            return {"query": q, "results": [{"title": "L'Étranger personnages", "url": "https://ex.test",
                                              "snippet": "Meursault, Marie Cardona and Raymond are characters."}]}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(auto_cards, "CACHE_DIR", Path(tmp)), \
                 patch.object(auto_cards.ollama_mt, "ensure_polish_server", return_value=None), \
                 patch.object(auto_cards.ollama_mt, "_request", side_effect=fake_request):
                res = auto_cards.generate_for_page(
                    {"title": "L'Étranger 有声书", "url": "https://bilibili.test/v", "desc": ""}, "fr",
                    ["Il parle à Meursault."], idle_check=lambda: True, search_fn=fake_search)
                self.assertEqual(res["status"], "ready")
                nm = res["card"]["name_map"]
                self.assertEqual(nm["Meursault"], "默尔索")
                self.assertIn("Marie Cardona", nm)
                self.assertNotIn("Tristan", nm)
                self.assertNotIn("默尔索", nm)
                cached = auto_cards.load_cached(res["card"]["id"], "fr")
                self.assertEqual(cached["name_map"], nm)
                self.assertIsNone(auto_cards.load_cached(res["card"]["id"], "en"))

            other_msgs = [
                {"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "s1", "function": {"name": "search_web", "arguments": {"query": "Je vous redis parce qu'il a fallu que"}}}]}},
                {"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "o1", "function": {"name": "submit_card", "arguments": {"kind": "other"}}}]}},
            ]
            seen_queries = []
            with tempfile.TemporaryDirectory() as tmp:
                with patch.object(auto_cards, "CACHE_DIR", Path(tmp)), \
                     patch.object(auto_cards.ollama_mt, "ensure_polish_server", return_value=None), \
                     patch.object(auto_cards.ollama_mt, "_request", side_effect=lambda *a, **k: other_msgs.pop(0)):
                    res = auto_cards.generate_for_page(
                        {"title": "日常", "url": "https://bilibili.test/v2", "desc": ""}, "fr",
                        ["Je vous redis parce qu'il a fallu que je monte hier"],
                        idle_check=lambda: True,
                        search_fn=lambda q: seen_queries.append(q) or {"results": []})
                    self.assertEqual(res["status"], "other")
                    self.assertEqual(seen_queries, [])
                    self.assertEqual(list(Path(tmp).iterdir()), [])
                    with patch.object(auto_cards.ollama_mt, "_request", side_effect=AssertionError("should not call model")):
                        with self.assertRaises(auto_cards.NotIdleError):
                            auto_cards.generate_for_page({"title": "x"}, "fr", idle_check=lambda: False)


    def test_fetch_page_tool_and_url_guard(self):
        import auto_cards
        allowed = {"https://ex.test/plot", "http://127.0.0.1:11434/x"}
        self.assertTrue(auto_cards._safe_result_url("https://ex.test/plot", allowed))
        self.assertFalse(auto_cards._safe_result_url("https://other.test/", allowed))
        self.assertFalse(auto_cards._safe_result_url("http://127.0.0.1:11434/x", allowed))
        self.assertFalse(auto_cards._safe_result_url("file:///C:/x", allowed))

        requests = [
            {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "s1", "function": {"name": "search_web", "arguments": {"query": "小王子 人物"}}}]}},
            {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "f1", "function": {"name": "fetch_page", "arguments": {"url": "https://ex.test/plot"}}}]}},
            {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "function": {"name": "submit_card", "arguments": {
                    "kind": "novel", "title": "Le Petit Prince", "zh_title": "小王子", "brief": "圣埃克苏佩里童话。",
                    "terms": [{"src": "Baobab", "zh": "猴面包树"}, {"src": "Renard", "zh": "狐狸"}, {"src": "Rose", "zh": "玫瑰"}, {"src": "Meursault", "zh": "默尔索"}]}}}]}}]
        seen_urls = []

        def fake_fetch(url, lang="fr", allowed_urls=()):
            seen_urls.append((url, set(allowed_urls)))
            return {"url": url, "text": "Le Petit Prince rencontre le Renard et les Baobab."}

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(auto_cards, "CACHE_DIR", Path(tmp)), \
                 patch.object(auto_cards.ollama_mt, "ensure_polish_server", return_value=None), \
                 patch.object(auto_cards, "fetch_page", side_effect=fake_fetch), \
                 patch.object(auto_cards.ollama_mt, "_request", side_effect=lambda *a, **k: requests.pop(0)):
                res = auto_cards.generate_for_page(
                    {"title": "Le Petit Prince", "url": "https://bilibili.test/v3", "desc": ""}, "fr",
                    [], idle_check=lambda: True,
                    search_fn=lambda q: {"results": [{"title": "小王子", "url": "https://ex.test/plot", "snippet": "Rose"}]})
                self.assertEqual(res["status"], "ready")
                nm = res["card"]["name_map"]
                self.assertEqual(nm.get("Baobab"), "猴面包树")
                self.assertEqual(nm.get("Renard"), "狐狸")
                self.assertNotIn("Meursault", nm)
                self.assertEqual(seen_urls[0][0], "https://ex.test/plot")


    def test_auto_card_context_compaction_before_overflow(self):
        import auto_cards
        payloads = []

        def fake_request(port, path, payload=None, timeout=60):
            import copy
            payloads.append(copy.deepcopy(payload))
            if "tools" not in payload:
                return {"message": {"role": "assistant", "content": "已核实：Baobab → 猴面包树；Rose → 玫瑰；Renard → 狐狸"}}
            if len(payloads) == 1:
                return {"prompt_eval_count": int(auto_cards.ollama_mt.POLISH_CTX * 0.8), "message": {
                    "role": "assistant", "content": "", "tool_calls": [
                        {"id": "s1", "function": {"name": "search_web", "arguments": {"query": "Le Petit Prince"}}}]}}
            return {"prompt_eval_count": 2000, "message": {
                "role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "function": {"name": "submit_card", "arguments": {
                        "kind": "novel", "title": "Le Petit Prince", "zh_title": "小王子", "brief": "圣埃克苏佩里经典童话小说作品。",
                        "terms": [{"src": "Baobab", "zh": "猴面包树"}, {"src": "Rose", "zh": "玫瑰"}, {"src": "Renard", "zh": "狐狸"}]}}}]}}

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(auto_cards, "CACHE_DIR", Path(tmp)), \
                 patch.object(auto_cards.ollama_mt, "ensure_polish_server", return_value=None), \
                 patch.object(auto_cards.ollama_mt, "_request", side_effect=fake_request):
                res = auto_cards.generate_for_page(
                    {"title": "Le Petit Prince", "url": "https://bilibili.test/v4", "desc": ""}, "fr",
                    [], idle_check=lambda: True,
                    search_fn=lambda q: {"results": [
                        {"title": "Le Petit Prince", "url": "https://ex.test/1", "snippet": "Baobab Rose Renard"}]})
                self.assertEqual(res["status"], "ready")
                self.assertEqual(res["card"]["name_map"].get("Baobab"), "猴面包树")
                self.assertEqual(res["peak_prompt_tokens"], int(auto_cards.ollama_mt.POLISH_CTX * 0.8))
                self.assertEqual(payloads[0]["options"]["num_ctx"], 32768)
                compact_call = payloads[1]
                self.assertNotIn("tools", compact_call)
                loop_call = payloads[2]
                roles = [m["role"] for m in loop_call["messages"]]
                self.assertEqual(roles, ["system", "user"])
                self.assertIn("压缩摘要", loop_call["messages"][1]["content"])


if __name__ == "__main__":
    unittest.main()
