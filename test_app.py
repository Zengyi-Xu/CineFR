import os
import unittest
from threading import Event, Timer
from time import monotonic
import numpy as np

from engine import Models, SpeechGate, clean_transcript, remove_overlap, read_sample
from session import srt, stamp
import sound
from french import Dialogue, SYSTEM, glossary, normalize_idiom, plausible, review


class Checks(unittest.TestCase):
    def test_noise_never_reaches_whisper(self):
        from unittest.mock import Mock
        model = Models.__new__(Models)
        model.actual = "GPU"
        model.gate = SpeechGate()
        model.speech = Mock()
        t = np.arange(14400)/16000
        bell = (.06*np.exp(-3*t)*(np.sin(2*np.pi*670*t)+np.sin(2*np.pi*1005*t))).astype('f')
        noise = np.random.default_rng(77).normal(0,.02,len(t)).astype('f')
        for clip in (bell, noise, np.zeros_like(noise)):
            self.assertEqual(model.recognize(clip,("Je suis ici.",)),"")
        model.speech.generate.assert_not_called()
        mixed = read_sample().copy()
        mixed[12000:12000+len(bell)] += bell
        model.speech.generate.return_value.texts = ["Bonjour !"]
        self.assertEqual(model.recognize(mixed),"Bonjour !")
        model.speech.generate.return_value.texts = [" Sous-titrage Société Radio-Canada"]
        self.assertEqual(model.recognize(mixed),"")
        self.assertEqual(model.recognize(mixed,second=True),"")
        model.mt = Mock()
        self.assertEqual(model.translate("Sous-titrage Société Radio-Canada"),"")
        model.mt.translate.assert_not_called()

    def test_credit_filter(self):
        for caption in (
            "Sous-titrage Société Radio-Canada",
            "« SOUS‑TITRAGE : SOCIÉTÉ RADIO‑CANADA. »",
            "Sous titrage de la Socie\u0301te\u0301 Radio Canada",
            "Sous-titrage Radio-Canada",
            "Sous-titrage :",
            "Sous-titres réalisés par la communauté d'Amara.org",
            "Sous-titres : Société Radio-Canada",
            "Sous-titrage Société Radio-Canada Sous-titrage Société Radio-Canada",
        ):
            with self.subTest(caption=caption):
                self.assertEqual(clean_transcript(caption),"")
        for text in ("J'écoute Radio-Canada.", "Le sous-titrage est mauvais.",
                     "Sous-titres ou doublage ?", "La Société Radio-Canada recrute.",
                     "Tu travailles au sous-titrage ?"):
            self.assertEqual(clean_transcript(text),text)
        self.assertEqual(clean_transcript("Viens ici ! Sous-titrage Société Radio-Canada"),"Viens ici !")
        self.assertEqual(clean_transcript("Sous-titrage Société Radio-Canada.\nOn y va ?"),"On y va ?")

    def test_review_guards(self):
        self.assertEqual(normalize_idiom("Mais voilà notre nouvelle tête de truc !"),
                         "Mais voilà notre nouvelle tête de Turc !")
        self.assertEqual(normalize_idiom("Une tête de truc bizarre"),"Une tête de truc bizarre")
        self.assertIn(("tête de Turc","受气包"),glossary("Notre nouvelle tête de Turc !"))
        self.assertFalse(plausible("Tu viens ce soir ?", "Tu ne viens pas ce soir ?"))
        self.assertFalse(plausible("Deux billets", "Trois billets"))
        self.assertFalse(plausible("T'as bien serré nos bols", "T'as bien ciré nos bottes"))
        self.assertFalse(plausible("Bonjour.", "Une autre phrase inventée."))
        self.assertTrue(plausible("Il m'a posé un la pin !","Il m'a posé un lapin !"))
        self.assertTrue(plausible("La goûte d'eau", "La goutte d'eau"))

    def test_review_uses_chat_protocol(self):
        class ChatReviewer:
            def __init__(self):
                self.seen = None

            def complete(self, messages, max_tokens):
                self.seen = (messages, max_tokens)
                return "T'as bien ciré nos bottes, toi.\nCommentaire ignoré"

        reviewer = ChatReviewer()
        raw = "T'as bien serré nos bols, toi."
        alternative = "T'as bien ciré nos bottes, toi."
        context = ("On parle de chaussures.",)
        self.assertEqual(review(reviewer, raw, alternative, context), alternative)
        messages, limit = reviewer.seen
        self.assertEqual([message["role"] for message in messages], ["system", "user"])
        self.assertEqual(messages[0]["content"], SYSTEM)
        self.assertIn(context[0], messages[1]["content"])
        self.assertIn(alternative, messages[1]["content"])
        self.assertIn(raw, messages[1]["content"])
        self.assertEqual(limit, min(85, 18 + len(raw) // 2))
        reviewer.complete = lambda messages, max_tokens: "Une autre phrase entièrement inventée."
        self.assertEqual(review(reviewer, raw, alternative, ()), raw)

    def test_review_uses_story_context_and_models_pass_it(self):
        from engine import Models
        class Reviewer:
            def __init__(self):
                self.seen = None
            def complete(self, messages, max_tokens):
                self.seen = messages
                return "T'as bien ciré nos bottes, toi."
        reviewer = Reviewer()
        raw, alternative = "T'as bien serré nos bols, toi.", "T'as bien ciré nos bottes, toi."
        story = "Personnages : Tobie Lolness → 托比·罗尔奈斯."
        self.assertEqual(review(reviewer, raw, alternative, (), story), alternative)
        self.assertIn(story, reviewer.seen[1]["content"])
        self.assertIn("contexte de l'œuvre", reviewer.seen[1]["content"].lower())
        model = Models.__new__(Models)
        model.corrector, model.story_text = reviewer, story
        reviewer.seen = None
        self.assertEqual(model.correct(raw, alternative, ()), alternative)
        self.assertIn(story, reviewer.seen[1]["content"])

    def test_qwen_story_context_is_explicitly_opt_in(self):
        from unittest.mock import patch
        from engine import configured_story_text
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(configured_story_text(), "")
        with patch.dict(os.environ, {"CINEFR_STORY": "off"}):
            self.assertEqual(configured_story_text(), "")
        with patch.dict(os.environ, {"CINEFR_STORY": "tobie_lolness"}):
            self.assertIn("托比·罗尔奈斯", configured_story_text())
        with patch.dict(os.environ, {"CINEFR_STORY": "missing"}):
            self.assertEqual(configured_story_text(), "")

    def test_strata_client_request(self):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from strata_review import StrataReview

        seen = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                seen["path"] = self.path
                seen["auth"] = self.headers.get("Authorization")
                seen["body"] = json.loads(self.rfile.read(length))
                body = json.dumps({"choices": [{"message": {"role": "assistant",
                                                          "content": "  Bonjour.\nSuite  "}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = StrataReview.__new__(StrataReview)
            client.port = server.server_port
            client.token = "secret"
            client.model_id = "qwen4-review"
            client.timeout = 5
            self.assertEqual(client.complete([{"role": "user", "content": "Salut"}], 12),
                             "Bonjour.\nSuite")
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual(seen["path"], "/v1/chat/completions")
        self.assertEqual(seen["auth"], "Bearer secret")
        self.assertEqual(seen["body"]["model"], "qwen4-review")
        self.assertEqual(seen["body"]["max_tokens"], 12)
        self.assertEqual(seen["body"]["temperature"], 0)
        self.assertEqual(seen["body"]["reasoning_effort"], "off")
        self.assertFalse(seen["body"]["stream"])

    def test_strata_vram_reserve(self):
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from strata_review import StrataReview

        seen = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                seen["path"] = self.path
                seen["body"] = json.loads(self.rfile.read(length))
                body = json.dumps({"status": "ok", "vram_free_mib": 2505}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = StrataReview.__new__(StrataReview)
            client.port = server.server_port
            client.token = "secret"
            client.timeout = 5
            result = client.reserve_vram(2500)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual(seen["path"], "/v1/vram")
        self.assertEqual(seen["body"], {"reserve_mib": 2500})
        self.assertEqual(result["vram_free_mib"], 2505)

    def test_review_prefers_qwen4_on_cuda(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        model = Models.__new__(Models)
        model.actual = "CUDA"
        model.ov_device = "GPU"
        model.corrector = None
        model.corrector_name = ""
        model.review_error = ""
        model.review_window = 3.0

        class FakeStrata:
            def __init__(self):
                self.closed = False
                self.events = []

            def complete(self, messages, max_tokens):
                self.events.append("complete")
                return "Bonsoir, comment allez-vous ?"

            def reserve_vram(self):
                self.events.append("reserve_vram")

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as temp:
            model.cache = Path(temp)
            with patch("strata_review.StrataReview", FakeStrata):
                model._load_review()
        self.assertIsInstance(model.corrector, FakeStrata)
        self.assertEqual(model.corrector_name, "Qwen4-35B-A3B IQ3_XXS")
        self.assertGreater(model.review_window, 3.0)
        self.assertEqual(model.corrector.events, ["complete", "reserve_vram"])

    def test_qwen4_loads_after_large_whisper(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        events = []
        model = Models.__new__(Models)
        model.actual = "CUDA"
        model.ov_device = "GPU"
        model.corrector = None
        model.corrector_name = ""
        model.review_error = ""
        model.review_window = 3.0

        class FakeLarge:
            def result(self):
                events.append("large_ready")

        class FakeStrata:
            def __init__(self):
                events.append("strata_start")

            def complete(self, messages, max_tokens):
                events.append("complete")
                return "Bonsoir, comment allez-vous ?"

            def reserve_vram(self):
                events.append("reserve_vram")

            def close(self):
                events.append("close")

        model.large_load = FakeLarge()
        with tempfile.TemporaryDirectory() as temp:
            model.cache = Path(temp)
            with patch("strata_review.StrataReview", FakeStrata):
                model._load_review()
        self.assertEqual(events, ["large_ready", "strata_start", "complete", "reserve_vram"])

    def test_story_card_listing_and_translation_prompt(self):
        from story_cards import list_cards, load_card, prompt_text
        from translation import HyMT

        cards = {card["id"]: card for card in list_cards()}
        self.assertTrue({"anne_of_green_gables", "tobie_lolness"}.issubset(cards))
        self.assertIn("Tobie Lolness", cards["tobie_lolness"]["name"])
        card = load_card("tobie_lolness")
        names = card["name_map"]
        self.assertEqual(names["Tobie Lolness"], "托比·罗尔奈斯")
        self.assertEqual(names["Sim"], "桑")
        self.assertEqual(names["Elisha Lee"], "爱丽莎·李")
        self.assertEqual(names["Jo Mitch"], "乔·密西")
        self.assertEqual(names["major Krolo"], "克罗洛少校")
        self.assertEqual(names["Patate"], "地瓜")
        self.assertEqual(names["Tigre"], "老虎")
        self.assertEqual(names["Balaïna"], "巴拉伊娜")
        text = prompt_text(card)
        self.assertIn("托比·罗尔奈斯", text)
        self.assertIn("乔·密西", text)
        self.assertIn("l'Arbre", text)
        self.assertLessEqual(len(text), 2200)
        self.assertLess(text.find("Tobie Lolness → 托比·罗尔奈斯"), 1500)
        self.assertIn("固定译名", text)
        anne_card = load_card("anne_of_green_gables")
        self.assertIsNotNone(anne_card)
        anne_text = prompt_text(anne_card)
        self.assertLessEqual(len(anne_text), 2200)
        for key in ("Anne Shirley", "Marilla Cuthbert", "Matthew Cuthbert", "Gilbert Blythe", "Green Gables"):
            self.assertIn(key, anne_card["name_map"])
            self.assertIn(anne_card["name_map"][key], anne_text)
        self.assertIsNone(load_card("tobie_lolness_1"))
        self.assertIsNone(load_card("tobie_lolness_2"))
        self.assertIsNone(load_card("../outside"))
        self.assertIsNone(load_card(""))

        mt = HyMT.__new__(HyMT)
        prompts = []
        mt.complete = lambda prompt: prompts.append(prompt) or "夜晚，他吓唬附近的农夫。"
        result = mt.translate("La nuit, il va faire peur au fermier du coin.", "", text)
        self.assertEqual(result, "夜晚，他吓唬附近的农夫。")
        self.assertEqual(len(prompts), 1)
        self.assertIn("【作品背景", prompts[0])
        self.assertIn("Tobie", prompts[0])
        self.assertIn("【待翻译文本】", prompts[0])
        self.assertEqual(mt.translate("Bonjour.", ""), "夜晚，他吓唬附近的农夫。")
        self.assertNotIn("【作品背景", prompts[1])

    def test_milmm_raw_prompt_and_cleaning(self):
        from unittest.mock import patch
        import ollama_mt
        calls = []
        def fake_request(port, path, payload=None, timeout=60):
            calls.append((port, path, payload))
            return {"response": "Chinese (Simplified):\n几个月前，他失去了他的叔叔。"}
        with patch.object(ollama_mt, "_request", side_effect=fake_request):
            tr = ollama_mt.MiLMMTranslator.__new__(ollama_mt.MiLMMTranslator)
            tr.port, tr.model = 11434, "hf.co/mradermacher/MiLMMT-46-12B-v1.0-GGUF:Q4_K_M"
            out = tr.translate("Il a perdu son oncle il y a quelques mois.", "前文不应混入", "卡片也不混入", lang="fr")
            self.assertEqual(out, "几个月前，他失去了他的叔叔。")
        port, path, payload = calls[0]
        self.assertEqual(path, "/api/generate")
        self.assertTrue(payload["raw"])
        self.assertEqual(payload["prompt"],
                         "Translate this from French to Chinese (Simplified):\n"
                         "French: Il a perdu son oncle il y a quelques mois.\nChinese (Simplified):")
        self.assertNotIn("前文", payload["prompt"])
        self.assertNotIn("卡片", payload["prompt"])
        self.assertEqual(payload["options"]["num_ctx"], 2048)

        for lang, src in (("en","English"),("es","Spanish"),("pt","Portuguese"),("it","Italian"),
                          ("ru","Russian"),("ja","Japanese"),("ko","Korean")):
            with patch.object(ollama_mt, "_request", return_value={"response": "译文"}) as req:
                tr.translate("text", lang=lang)
                self.assertIn(f"Translate this from {src} to Chinese (Simplified):", req.call_args[0][2]["prompt"])

    def test_qwen_polish_fallback_and_term_prompt(self):
        from unittest.mock import patch
        import ollama_mt
        pol = ollama_mt.QwenPolisher.__new__(ollama_mt.QwenPolisher)
        pol.port, pol.model = 11435, "qwen3.5:4b"
        card_story = ("《局外人》背景。\n固定译名（同一原文名一律使用右侧译法）：\n"
                      "Meursault → 默尔索；Emmanuel → 艾玛纽埃尔；Raymond → 雷蒙")
        with patch.object(ollama_mt, "_request",
                          return_value={"message": {"content": "他查阅了一份档案，告诉我默尔索夫人来过。"}}) as req:
            out = pol.polish("Il a dit que Madame Meursault était venue.", "他查文件说莫尔索来过。", story=card_story)
            self.assertEqual(out, "他查阅了一份档案，告诉我默尔索夫人来过。")
            payload = req.call_args[0][2]
            self.assertFalse(payload["think"])
            self.assertEqual(payload["model"], "qwen3.5:4b")
            self.assertIn("Meursault → 默尔索", payload["messages"][1]["content"])
            self.assertNotIn("艾玛纽埃尔", payload["messages"][1]["content"])
            self.assertNotIn("雷蒙", payload["messages"][1]["content"])
        for bad in ("", "解释：这句意思是……" * 10, "第一行\n第二行"):
            with patch.object(ollama_mt, "_request", return_value={"message": {"content": bad}}):
                self.assertEqual(pol.polish("Source text here", "初译稿"), "初译稿")
        with patch.object(ollama_mt, "_request", side_effect=RuntimeError("Ollama down")):
            self.assertEqual(pol.polish("Source text here", "初译稿"), "初译稿")
        cases = [
            ("他对我说：“默尔索夫人来了”", "他对我说：“默尔索夫人来了”"),
            ("他对我说：“默尔索夫人来了。", "他对我说：“默尔索夫人来了。”"),
            ("“猴面包树嫩芽吗？是的！”", "猴面包树嫩芽吗？是的！"),
        ]
        for raw, expected in cases:
            with patch.object(ollama_mt, "_request", return_value={"message": {"content": raw}}):
                self.assertEqual(pol.polish("Il m'a dit que Madame Meursault est venue.", "他跟我说默尔索夫人来了"), expected)
        self.assertIsInstance(ollama_mt.POLISH_MODEL, str)
        self.assertTrue(ollama_mt.POLISH_MODEL)

    def test_models_translate_uses_milmm_then_polish(self):
        model = Models.__new__(Models)
        model.mt_load = None
        model.mt = type("M", (), {"translate": lambda self, text, previous, story, lang="fr": "初译"})()
        class P:
            def polish(self, text, draft, previous="", story="", lang="fr", history_pairs=None):
                self.seen_story = story
                self.seen_pairs = history_pairs
                return draft + "(润)"
        p = P()
        model.polisher = p
        self.assertEqual(model.translate("Bonjour tout le monde", ["précédent"], "背景", lang="fr",
                                         history_pairs=[("Bonjour", "你好")]), "初译(润)")
        self.assertEqual(p.seen_story, "背景")
        self.assertEqual(p.seen_pairs, [("Bonjour", "你好")])
        model.polisher = None
        self.assertEqual(model.translate("Bonjour", [], lang="en"), "初译")

    def test_relevant_story_word_boundaries_and_fr_oral_rule(self):
        from ollama_mt import relevant_story, QwenPolisher
        from unittest.mock import patch
        import ollama_mt
        story = "背景。\n固定译名（同一原文名一律使用右侧译法）：\nSim → 桑；Meursault → 默尔索；Baobab → 猴面包树"
        picked = relevant_story(story, "C'est trop simple et Meursault le sait.", lang="fr")
        self.assertIn("Meursault → 默尔索", picked)
        self.assertNotIn("Sim → 桑", picked)
        picked_sim = relevant_story(story, "Sim est parti.", lang="fr")
        self.assertIn("Sim → 桑", picked_sim)

        pol = QwenPolisher.__new__(QwenPolisher)
        pol.port, pol.model = 11435, "qwen3.5:4b"
        with patch.object(ollama_mt, "_request", return_value={"message": {"content": "是猴面包树吗？"}}) as req:
            out = pol.polish("De Baobab ?", "来自巴博布？", story=story, lang="fr",
                             history_pairs=[("Il voulait manger les pousses de Baobab.", "他想要吃掉猴面包树的嫩芽。")])
            self.assertEqual(out, "是猴面包树吗？")
            payload = req.call_args[0][2]
            self.assertIn("ben、bah、bon", payload["messages"][0]["content"])
            user_msg = payload["messages"][1]["content"]
            self.assertIn("译：他想要吃掉猴面包树的嫩芽。", user_msg)
            self.assertIn("Baobab → 猴面包树", user_msg)

    def test_scene_history(self):
        history = Dialogue()
        for i in range(8):
            history.remember(i,str(i))
        self.assertEqual(history.before(8),("2","3","4","5","6","7"))
        history.revise(7,"Bonjour")
        self.assertEqual(history.before(9)[-1],"Bonjour")
        self.assertEqual(history.before(16),())

    def test_segmentation(self):
        v = sound.Phrases()
        silence = np.zeros(480, dtype="f")
        for i in range(300):
            self.assertIsNone(v.push(silence))
        audio = np.pad(read_sample(),(0,480*30))
        chunks = []
        for i in range(0,len(audio)-479,480):
            result = v.push(audio[i:i+480])
            if result:
                chunks.append(result)
        self.assertTrue(chunks)
        self.assertGreater(sum(len(a) for a,_ in chunks), 2*16000)
        self.assertTrue(all(len(a)<=480*160 for a,_ in chunks))

    def test_srt(self):
        self.assertEqual(stamp(3753.562), "01:02:33,562")
        self.assertIn("00:00:00,400 --> 00:00:01,510\nSalut\n你好\n\n2\n",
                      srt([(.4,1.68,"Salut","你好"),(1.51,3.5,"Au revoir","再见")]))
        self.assertEqual(remove_overlap("On va à Paris.", "à Paris, demain ?"), "demain ?")
        self.assertEqual(remove_overlap("Oui.", "Oui, bien sûr."), "Oui, bien sûr.")
        sentence = "La nuit, il va faire peur au fermier du coin."
        self.assertEqual(clean_transcript(sentence+" "+sentence), sentence)
        self.assertEqual(clean_transcript("Non, non !"), "Non, non !")

    def test_live_deadlines(self):
        from session import Session
        s = Session()
        s.zero = monotonic()-10
        s.last_fr_end = 9.6
        self.assertFalse(s.obsolete(9.6))
        self.assertTrue(s.obsolete(9.2))
        s.last_fr_end = 4.0
        self.assertTrue(s.obsolete(4.0))
        self.assertTrue(s.obsolete(6.0))
        self.assertFalse(s.obsolete(6.0, after=12.0))

    def test_continuous_speech(self):
        v = sound.Phrases(3.0)
        class Speaking:
            def is_speech(self,*args):
                return True
        v.vad = Speaking()
        frame = np.full(480,.05,dtype="f")
        out = [r for _ in range(240) if (r:=v.push(frame))]
        self.assertEqual([len(r[0]) for r in out],[56640,56640])
        self.assertEqual([r[1] for r in out],[False,True])

    def test_preview_uses_longer_audio_for_final(self):
        previews=[]
        detector = sound.Phrases(2.1,lambda audio,_:previews.append(len(audio)))
        audio=np.pad(read_sample(),(480*10,480*25))
        results=[]
        for i in range(0,len(audio)-479,480):
            r=detector.push(audio[i:i+480])
            if r:
                results.append(len(r[0]))
        self.assertAlmostEqual(previews[0]/16000,1.14)
        self.assertGreater(results[0]/16000,2.7)
        self.assertLess(previews[1],results[0])
        self.assertEqual(len(results),2)

    def test_ui(self):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        from main import QApplication, Control, Qt
        app = QApplication.instance() or QApplication([])
        window = Control()
        window.show()
        window.preview.click()
        app.processEvents()
        self.assertTrue(window.overlay.isVisible())
        self.assertTrue(window.overlay.windowFlags() & Qt.WindowTransparentForInput)
        self.assertEqual(len(window.overlay.lines),2)
        window.add_line(0.,2.,"On va à Paris ?", "我们去巴黎吗？",.5)
        self.assertIn("巴黎",window.log.toPlainText())
        self.assertTrue(window.save.isEnabled())
        window.add_line(2.,4.,"On y va !","出发！",.4)
        window.revise(2.,"On part à Paris ?","我们去巴黎吧？",.7)
        self.assertIn("出发！",window.log.toPlainText())
        self.assertIn("我们去巴黎吧？",window.log.toPlainText())
        self.assertNotIn("我们去巴黎吗？",window.log.toPlainText())
        self.assertIn("On y va !",[line[1] for line in window.overlay.lines])
        window.revise(4.,"Allez !","走吧！",.6)
        self.assertIn("走吧！",[line[1] for line in window.overlay.lines])
        self.assertEqual(len(window.rows),2)
        self.assertIn("走吧！",srt(window.rows))
        from main import display_time
        from PySide6.QtTest import QTest
        self.assertLess(display_time("Oui.","好。"),1600)
        self.assertLessEqual(display_time("a"*150,"长句"*36),3800)
        window.show_line("Oui.","好。")
        app.processEvents()
        clean = window.overlay.grab().toImage()
        for _ in range(4):
            window.show_line("La nuit, il va faire peur au fermier du coin. Pour ça, il a fait un trou dans le mur.",
                             "夜里，他会吓到附近的农夫。为此，他在墙上挖了个洞。")
            app.processEvents()
            window.show_line("Oui.","好。")
            app.processEvents()
            self.assertEqual(window.overlay.grab().toImage(), clean)
        window.show_line("Oui.","好。",duration=45)
        QTest.qWait(100)
        self.assertFalse(window.overlay.isVisible())
        self.assertFalse(window.overlay.lines)
        window.preview.click()
        if os.environ.get("CINEFR_CAPTURE"):
            app.processEvents()
            window.grab().save("control.png")
            window.overlay.grab().save("overlay.png")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QFileDialog
        from unittest.mock import patch
        import tempfile
        from pathlib import Path
        window.dirty = True
        QTimer.singleShot(30,lambda: app.activeModalWidget().reject())
        self.assertFalse(window.close())
        self.assertTrue(window.dirty)
        with tempfile.TemporaryDirectory() as temp:
            filename = Path(temp)/"captions.srt"
            with patch.object(QFileDialog, "getSaveFileName",return_value=(str(filename),"")):
                QTimer.singleShot(30,lambda: app.activeModalWidget().defaultButton().click())
                self.assertTrue(window.confirm_history())
            self.assertEqual(filename.read_text(encoding="utf-8-sig"),srt(window.rows))
            self.assertFalse(window.dirty)
        window.close()

    @unittest.skipUnless(os.environ.get("CINEFR_LOOPBACK"), "requires WASAPI")
    def test_audio_device(self):
        outputs = sound.devices()
        self.assertTrue(outputs)
        print("Outputs:", outputs)
        stop = Event()
        opened = Event()
        timer = Timer(1.5,stop.set)
        timer.start()
        try:
            sound.listen(outputs[0][0], 4.8, stop, opened.set, lambda _: None, lambda *_: None)
        finally:
            timer.cancel()
        self.assertTrue(opened.is_set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
