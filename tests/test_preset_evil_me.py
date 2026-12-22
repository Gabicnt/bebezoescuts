import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class EvilMePresetTest(unittest.TestCase):
    def test_static_square_cover_no_caption_no_motion(self) -> None:
        from scripts.config import QUALITY_PRESETS
        from scripts.extras import load_style_presets
        from scripts.ffmpeg_builder import _build_effects_chain

        preset = load_style_presets(ROOT / "presets")["evil-me"]
        params = preset["params"]
        self.assertEqual(params["preset_key"], "1_1_final")
        self.assertEqual(QUALITY_PRESETS["1_1_final"]["width"], 1080)
        self.assertEqual(QUALITY_PRESETS["1_1_final"]["height"], 1080)
        self.assertEqual(params["subtitle_mode"], "none")
        self.assertEqual(params["fps"], 25)
        self.assertEqual(params["vignette_strength"], 0.65)
        eff = params["effects"]
        self.assertEqual(eff["soft_lowres"], 3)
        self.assertEqual(eff["noise"], 18.0)
        self.assertFalse(eff.get("zoom"))
        self.assertFalse(eff.get("flash_beat"))
        self.assertFalse(eff.get("beat_boom"))
        self.assertFalse(eff.get("jump_cut"))

        chain = _build_effects_chain(eff, [], [10.0], 1080, 1080, 10.0)
        self.assertIn("scale=360:360:flags=bilinear", chain)
        self.assertIn("noise=alls=18", chain)
        self.assertNotIn("eval=frame", chain)


if __name__ == "__main__":
    unittest.main()
