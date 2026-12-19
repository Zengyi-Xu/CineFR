import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import hw_profile
import ollama_mt
import runtime_fix


class ProfileTests(unittest.TestCase):
    def setUp(self):
        hw_profile._cached_profile = None
        hw_profile._cached_vram = None

    def tearDown(self):
        hw_profile._cached_profile = None
        hw_profile._cached_vram = None

    def test_tier_from_vram_thresholds(self):
        self.assertEqual(hw_profile.tier_from_vram(12.0), "12g")
        self.assertEqual(hw_profile.tier_from_vram(16.0), "12g")
        self.assertEqual(hw_profile.tier_from_vram(8.0), "8g")
        self.assertEqual(hw_profile.tier_from_vram(7.95), "8g")
        self.assertEqual(hw_profile.tier_from_vram(6.0), "6g")
        self.assertEqual(hw_profile.tier_from_vram(4.0), "cpu")
        self.assertEqual(hw_profile.tier_from_vram(0.0), "cpu")

    def test_profile_presets_and_env_overrides(self):
        with patch.object(hw_profile, "CONFIG_PATH", Path("nonexistent_cinefr_profile_test.json")), \
             patch.object(hw_profile, "detect_nvidia_vram_gb", return_value=8.0):
            with patch.dict(os.environ, {"CINEFR_GPU_PROFILE": "auto"}, clear=False):
                os.environ.pop("CINEFR_GPU_PROFILE", None)
                os.environ.pop("CINEFR_OLLAMA_MODEL", None)
                p = hw_profile.get_profile(refresh=True)
                self.assertEqual(p.tier, "8g")
                self.assertEqual(p.asr_variant, "turbo")
                self.assertEqual(p.asr_compute_type, "float16")
                self.assertEqual(p.mt_model, "translategemma:4b")
                self.assertFalse(p.prefer_large)
        hw_profile._cached_profile = None
        with patch.object(hw_profile, "CONFIG_PATH", Path("nonexistent_cinefr_profile_test.json")), \
             patch.object(hw_profile, "detect_nvidia_vram_gb", return_value=6.0), \
             patch.dict(os.environ, {"CINEFR_GPU_PROFILE": "auto", "CINEFR_MT_NUM_GPU": "12"}):
            os.environ.pop("CINEFR_OLLAMA_MODEL", None)
            p = hw_profile.get_profile(refresh=True)
            self.assertEqual(p.tier, "6g")
            self.assertEqual(p.asr_compute_type, "int8_float16")
            self.assertEqual(p.mt_num_gpu, 12)

    def test_config_file_persisted_profile_and_mt_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cinefr_profile.json"
            with patch.object(hw_profile, "CONFIG_PATH", cfg), \
                 patch.dict(os.environ, {"CINEFR_GPU_PROFILE": ""}):
                os.environ.pop("CINEFR_GPU_PROFILE", None)
                hw_profile.write_config(gpu_profile="6g", polish_model="gemma4:e4b", mt_model="custom:1b")
                with patch.object(hw_profile, "detect_nvidia_vram_gb", return_value=12.0):
                    p = hw_profile.get_profile(refresh=True)
                    self.assertEqual(p.tier, "6g")
                    self.assertEqual(p.mt_model, "custom:1b")
                hw_profile._cached_profile = None
                hw_profile.write_config(_clear_keys=("mt_model",), gpu_profile="12g")
                with patch.object(hw_profile, "detect_nvidia_vram_gb", return_value=12.0):
                    p2 = hw_profile.get_profile(refresh=True)
                    self.assertEqual(p2.tier, "12g")
                    self.assertEqual(p2.mt_model, hw_profile.MILMMT_MODEL)


class DraftTranslatorTests(unittest.TestCase):
    def test_translategemma_prompt_and_generate(self):
        tr = ollama_mt.MiLMMTranslator.__new__(ollama_mt.MiLMMTranslator)
        tr.port, tr.model = 11434, "translategemma:4b"
        with patch.object(ollama_mt, "_request",
                          return_value={"response": "猴面包树嫩芽吗？是的！<end_of_turn>", "done_reason": "stop"}) as req:
            out = tr.translate("De Baobab ? Oui !", lang="fr")
            self.assertEqual(out, "猴面包树嫩芽吗？是的！")
            payload = req.call_args[0][2]
            self.assertNotIn("raw", payload)
            self.assertIn("You are a professional French (fr)", payload["prompt"])
            self.assertTrue(payload["prompt"].endswith("\n\n\nDe Baobab ? Oui !"))
            self.assertIn("<end_of_turn>", payload["options"]["stop"])

    def test_done_reason_length_rejected_for_mt_and_polish(self):
        tr = ollama_mt.MiLMMTranslator.__new__(ollama_mt.MiLMMTranslator)
        tr.port, tr.model = 11434, "translategemma:4b"
        with patch.object(ollama_mt, "_request", return_value={"response": "半句", "done_reason": "length"}):
            with self.assertRaises(RuntimeError):
                tr.translate("Source sentence", lang="en")
        pol = ollama_mt.QwenPolisher.__new__(ollama_mt.QwenPolisher)
        pol.port, pol.model = 11435, "gemma4:e4b"
        with patch.object(ollama_mt, "_request",
                          return_value={"message": {"content": "这是一句被截断但比例尚可的中文译"}, "done_reason": "length"}):
            self.assertEqual(pol.polish("Source text here", "初译参考文本"), "初译参考文本")

    def test_milmmt_num_gpu_option_passed(self):
        tr = ollama_mt.MiLMMTranslator.__new__(ollama_mt.MiLMMTranslator)
        tr.port, tr.model = 11434, "custom-milmmt"
        tr.num_ctx, tr.num_gpu = 1024, 20
        with patch.object(ollama_mt, "_request",
                          return_value={"response": "你好世界", "done_reason": "stop"}) as req:
            tr.translate("Bonjour tout le monde", lang="fr")
            opt = req.call_args[0][2]["options"]
            self.assertEqual(opt["num_gpu"], 20)
            self.assertEqual(opt["num_ctx"], 1024)


class RuntimeFixTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows PE version resource only")
    def test_real_system_dll_version_readable(self):
        s32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "msvcp140.dll"
        v = runtime_fix.file_version(s32)
        self.assertGreaterEqual(v[0], 14)
        self.assertGreater(v[2], 0)

    def test_old_dll_replaced_and_new_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys32 = root / "System32"
            lib = root / "ollama" / "lib" / "ollama"
            sys32.mkdir()
            (lib / "vulkan").mkdir(parents=True)
            for n in runtime_fix.DLL_NAMES:
                (sys32 / n).write_bytes(b"new")
            (lib / "msvcp140.dll").write_bytes(b"old")
            (lib / "vulkan" / "msvcp140.dll").write_bytes(b"old")
            vers = {}
            for n in runtime_fix.DLL_NAMES:
                vers[str(sys32 / n)] = (14, 51, 0, 0)
            vers[str(lib / "msvcp140.dll")] = (14, 16, 0, 0)
            vers[str(lib / "vulkan" / "msvcp140.dll")] = (14, 16, 0, 0)
            orig_ver = runtime_fix.file_version
            def fake_ver(p):
                key = str(Path(p))
                if key in vers:
                    return vers[key]
                return orig_ver(p)
            with patch.dict(os.environ, {"CINEFR_OLLAMA_DIR": str(root / "ollama"), "SystemRoot": str(root)}), \
                 patch.object(runtime_fix, "file_version", side_effect=fake_ver):
                res = runtime_fix.ensure_ollama_runtime()
            self.assertTrue(len(res["patched"]) >= 2)
            self.assertEqual((lib / "msvcp140.dll").read_bytes(), b"new")


class EngineFallbackTests(unittest.TestCase):
    def test_models_auto_without_nvidia_uses_openvino_gpu_or_cpu(self):
        import engine
        fake_pipe = type("Pipe", (), {"generate": lambda self, *a, **k: type("R", (), {"texts": ["bonjour"]})()})()
        with patch("cuda_asr.cuda_name", return_value=None), \
             patch.object(engine, "has_ov_gpu", return_value=False), \
             patch("openvino_genai.WhisperPipeline", return_value=fake_pipe) as wp, \
             patch.object(engine.Models, "_load_translation", lambda self: None), \
             patch.object(engine, "SpeechGate", side_effect=RuntimeError("no vad")), \
             patch.object(engine.Models, "recognize", return_value="bonjour"):
            m = engine.Models("AUTO", status=lambda *a: None, enhanced=False, prefer_large=False,
                              profile=hw_profile.get_profile(refresh=True))
            self.assertEqual(m.actual, "CPU")
            self.assertEqual(wp.call_args[0][1], "CPU")
            m.close()


if __name__ == "__main__":
    unittest.main()
