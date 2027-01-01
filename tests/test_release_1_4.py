"""Version 1.4: follow-the-speaker layout, Auto brand kit, background music, Russian speech model,
Vietnamese captions and Cyrillic caption fonts (features studied from ViralMint, PeakCut, OpenShorts,
pocat-api and stream-clipper; see the 1.4 What's-new cards)."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import autostyle, brain, config, discover, fetch_model, jobs, music, render, roman, templates, track


class TrackLayoutTests(unittest.TestCase):
    def test_track_is_a_layout_everywhere_it_counts(self):
        self.assertIn("track", templates.LAYOUTS)
        self.assertIn("track", templates.LAYOUT_NAMES)
        self.assertIn("track", render.LAYOUTS)
        self.assertEqual(jobs.clean_options({"layout": "track"})["layout"], "track")

    def test_clean_look_track_drops_the_cam(self):
        look = templates.clean_look({"layout": "track", "cam": {"x": 0, "y": 0, "w": 50, "h": 30}})
        self.assertEqual(look["layout"], "track")
        self.assertIsNone(look["cam"])          # the tracked frame places the people itself

    def test_standup_builtin_uses_track(self):
        t = next(t for t in templates.BUILTIN if t["id"] == "b-standup")
        self.assertEqual(templates.clean_look(t["look"])["layout"], "track")

    def test_needed_height_treats_track_like_other_fills(self):
        track_h = render.needed_height(templates.clean_look({"layout": "track"}))
        crop_h = render.needed_height(templates.clean_look({"layout": "crop"}))
        self.assertEqual(track_h, crop_h)

    def test_fill_holds_and_interpolates(self):
        self.assertEqual(track._fill({}, 4, 7.0), [7.0] * 4)
        got = track._fill({0: 0.0, 4: 8.0}, 5, 9.0)
        self.assertEqual(got, [0.0, 2.0, 4.0, 6.0, 8.0])

    def test_calm_path_glides_without_jumps(self):
        xs = [100.0] * 20 + [600.0] * 20 + [100.0] * 20
        calmed = track._calm(xs, fps=30, width=1280)
        self.assertEqual(len(calmed), len(xs))
        step = track.SPEED * 1280 / 30
        for a, b in zip(calmed, calmed[1:]):
            self.assertLessEqual(abs(b - a), step * 1.01)

    def test_expr_is_bounded_and_breaks_at_cuts(self):
        plan = {"fps": 30, "frames": 90, "w": 1280, "h": 720, "cw": 404,
                "xs": [100.0] * 44 + [500.0] * 46, "cuts": [44]}
        e = track.expr(plan)
        self.assertIn("clip(", e)
        self.assertIn(",0,876)", e)                     # clamped to w - cw
        self.assertNotIn("nan", e.lower())

    def test_build_plans_a_path_around_the_seen_person(self):
        diffs = [0.0] * 90
        looks = [(n, [(200.0 + n, 100.0, 30.0, 30.0)], [None]) for n in range(0, 90, 3)]
        plan = track.build(diffs, looks, 1280, 720, 480, 30)
        self.assertEqual(len(plan["xs"]), 90)
        self.assertEqual(plan["cw"], 404)               # even(720 * 1080/1920)
        self.assertTrue(all(0.0 <= x <= 1280 - 404 for x in plan["xs"]))
        graph = track.graph(plan)
        self.assertIn("crop=404:720:", graph)
        self.assertIn("scale=1080:1920", graph)

    def test_plan_refuses_a_vertical_video(self):
        try:
            import cv2  # noqa: F401
        except ImportError:
            self.skipTest("opencv not installed")
        self.assertIsNone(track.plan(Path("x.mp4"), 0, 10, 720, 1280))


class AutoStyleTests(unittest.TestCase):
    def test_choices_skip_the_cam_look(self):
        choices = autostyle.choices()
        self.assertNotIn("b-cam", choices)              # needs a cam in the stream
        self.assertIn("b-standup", choices)
        self.assertIn("b-bounce", choices)

    def test_about_covers_every_builtin(self):
        for t in templates.BUILTIN:
            self.assertIn(t["id"], templates.ABOUT)

    def test_pick_takes_the_ais_answer(self):
        with mock.patch.object(brain, "ask_ai", return_value=({"id": "b-hype"}, "m", 1)):
            self.assertEqual(autostyle.pick("Big game", "A Channel"), "b-hype")

    def test_pick_rejects_an_answer_that_is_not_a_look(self):
        with mock.patch.object(brain, "ask_ai", return_value=({"id": "b-nope"}, "m", 1)):
            self.assertIsNone(autostyle.pick("x", "y"))

    def test_pick_swallows_ai_failure(self):
        with mock.patch.object(brain, "ask_ai", side_effect=RuntimeError("down")):
            self.assertIsNone(autostyle.pick("x", "y"))

    def test_grid_makes_one_jpeg_sheet(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow not installed")
        import io
        pics = []
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (64, 36), (i * 60, 10, 10)).save(buf, "JPEG")
            pics.append(buf.getvalue())
        sheet = autostyle._grid(pics)
        self.assertTrue(sheet.startswith(b"\xff\xd8"))   # JPEG magic


class AutoJobTests(unittest.TestCase):
    def _run(self, picked, auto=True, thumb=True):
        d = Path(tempfile.mkdtemp())
        if thumb:
            (d / "clips").mkdir()
            (d / "clips" / "thumb.jpg").write_bytes(b"x")
        job = {"id": "j1", "creator": None, "title": "T", "uploader": "U", "dir": str(d)}
        o = {"auto_style": auto, "auto_q": True, "quality": 720}
        with mock.patch.object(autostyle, "pick", return_value=picked) as pick, \
             mock.patch.object(jobs, "save", lambda j: None):
            jobs._auto_style(job, o, job["dir"])
        return o, pick

    def test_auto_pick_replaces_the_look_once(self):
        o, pick = self._run("b-hype")
        tid, look = templates.pick("b-hype", None)
        self.assertEqual(o["template"], tid)
        self.assertEqual(o["look"], look)
        self.assertEqual(o["auto_picked"], "b-hype")
        self.assertEqual(o["quality"], render.needed_height(look, None))   # auto_q: as sharp as the look needs
        pick.assert_called_once()

    def test_auto_failure_keeps_the_usual_look(self):
        o, _pick = self._run(None)
        self.assertEqual(o["auto_picked"], "default")
        self.assertNotIn("look", o)

    def test_auto_waits_for_a_picture_before_spending_its_one_pick(self):
        o, pick = self._run("b-hype", thumb=False)          # no thumbnail and no video yet
        pick.assert_not_called()
        self.assertNotIn("auto_picked", o)                  # the downloaded video's frames get the say later

    def test_auto_style_off_never_calls_the_ai(self):
        o, pick = self._run("b-hype", auto=False)
        pick.assert_not_called()

    def test_auto_template_option_is_accepted(self):
        self.assertEqual(jobs.clean_options({"template": templates.AUTO_ID})["template"], "auto")


class MusicTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.job = {"dir": str(self.dir)}
        (self.dir / "clips").mkdir()

    def test_clean_clamps_and_defaults(self):
        got = music.clean({"vol": 500, "duck": -3, "at": "soon", "fade_in": 99})
        self.assertEqual(got, {"vol": 100, "duck": 0, "at": 0.0, "fade_in": 5.0, "fade_out": 1.5})
        self.assertEqual(music.clean(None), music.DEFAULTS)

    def test_library_is_real_and_credits_its_sources(self):
        lib = music.library()["music"]
        self.assertGreaterEqual(len(lib), 10)
        for t in lib:
            self.assertTrue((music.LIB / t["file"]).is_file(), t["file"])
            self.assertEqual(t.get("license"), "CC0")
        self.assertTrue((music.LIB / "CREDITS.md").is_file())

    def test_public_library_hides_file_names(self):
        for t in music.public_library():
            self.assertNotIn("file", t)
            self.assertIn("name", t)

    def test_library_pick_resolves_for_render(self):
        clip = {"id": "clip01"}
        music.update(self.job, clip, {"lib": music.public_library()[0]["id"], "vol": 20})
        self.assertEqual(clip["music"]["vol"], 20)
        got = music.resolve(clip, self.dir / "clips")
        self.assertTrue(Path(got["path"]).is_file())
        self.assertEqual(got["vol"], 20)
        self.assertEqual(got["duck"], 100)

    def test_bad_library_id_is_refused(self):
        with self.assertRaises(ValueError):
            music.update(self.job, {"id": "clip01"}, {"lib": "no-such-track"})

    def test_remove_clears_everything(self):
        clip = {"id": "clip01"}
        music.update(self.job, clip, {"lib": music.public_library()[0]["id"]})
        music.update(self.job, clip, {"remove": True})
        self.assertNotIn("music_lib", clip)
        self.assertIsNone(music.resolve(clip, self.dir / "clips"))

    def test_uploaded_song_resolves_and_drops(self):
        clip = {"id": "clip01", "music_file": "clip01.music.mp3", "music": {"vol": 10}}
        self.assertIsNone(music.resolve(clip, self.dir / "clips"))            # not there yet
        (self.dir / "clips" / "clip01.music.mp3").write_bytes(b"x")
        self.assertEqual(music.resolve(clip, self.dir / "clips")["vol"], 10)
        music.drop(self.job, clip)
        self.assertFalse((self.dir / "clips" / "clip01.music.mp3").exists())

    def test_put_file_needs_a_real_song(self):
        if not shutil.which("ffprobe"):
            self.skipTest("ffprobe not installed")
        clip = {"id": "clip01"}
        bad = self.dir / "bad.mp3"
        bad.write_bytes(b"not audio")
        with self.assertRaises(ValueError):
            music.put_file(self.job, clip, bad, "bad.mp3")

    def test_public_hides_the_upload_path(self):
        job = {"id": "j1", "dir": str(self.dir), "source": {}, "status": "done",
               "clips": [{"id": "clip01", "status": "done", "music_file": "clip01.music.mp3",
                          "music": {"vol": 35}, "music_name": "My Song"}]}
        item = jobs.public(job)["clips"][0]
        self.assertNotIn("music_file", item)
        self.assertFalse(item["has_music"])                 # the file is not there: nothing to play
        (self.dir / "clips" / "clip01.music.mp3").write_bytes(b"x")
        self.assertTrue(jobs.public(job)["clips"][0]["has_music"])

    def test_edit_render_carries_the_uploaded_song_along(self):
        from studio import editing
        job = {"dir": str(self.dir)}
        clip = {"id": "clip01", "music_file": "clip01.music.mp3"}
        (self.dir / "clips" / "clip01.music.mp3").write_bytes(b"song")
        folder = self.dir / "work"
        folder.mkdir()
        editing._carry_music(job, clip, folder)
        self.assertTrue((folder / "clip01.music.mp3").is_file())
        editing._carry_music(job, {"id": "clip02"}, folder)             # no music: no-op, no error
        editing._carry_music(job, {"id": "clip03", "music_file": "clip03.music.mp3"}, folder)


class LanguageTests(unittest.TestCase):
    def test_russian_model_is_registered(self):
        self.assertTrue(fetch_model.known("ru"))
        self.assertEqual(len(fetch_model.MODELS["ru"]), 6)        # no kind tag: the transducer path, like English
        self.assertNotEqual(fetch_model.kind("ru"), "whisper")
        self.assertEqual(len(config.ASR_MODEL_RU_SHA256), 64)
        self.assertEqual(len(fetch_model.MODELS["ru"][5]), 64)    # its fingerprint
        self.assertEqual(jobs.clean_options({"lang": "ru"})["lang"], "ru")

    def test_caption_languages_offer_russian_and_vietnamese(self):
        self.assertEqual(brain.CAP_LANGS["ru"], "Russian")
        self.assertEqual(brain.CAP_LANGS["vi"], "Vietnamese")
        self.assertIn("Cyrillic", brain.SCRIPT_NOTE["ru"])
        self.assertEqual(jobs.clean_options({"cap_lang": "vi"})["cap_lang"], "vi")
        self.assertEqual(jobs.clean_options({"cap_lang": "ru"})["cap_lang"], "ru")
        self.assertEqual(discover.LANGS["vi"], "Vietnamese")

    def test_russian_words_are_kept_not_romanised(self):
        self.assertTrue(roman.has_cyrillic("Привет"))
        self.assertEqual(roman.to_roman("Привет, мир!"), "Привет, мир!")
        self.assertFalse(roman.needs_roman("Привет"))
        self.assertTrue(roman.drawable("Привет"))
        words = roman.words([{"w": "Привет", "s": 0.0, "e": 0.5}])
        self.assertEqual(words[0]["w"], "Привет")

    def test_other_cyrillic_is_still_romanised(self):
        # Kazakh letters are not among those kept: they are spelled in Latin letters, as captions always were.
        self.assertNotEqual(roman.to_roman("қазақ"), "қазақ")
        self.assertTrue(roman.needs_roman("қазақ"))

    def test_cyrillic_font_stand_ins(self):
        self.assertEqual(render.cyrillic_font("Poppins ExtraBold", "Привет"), "Montserrat ExtraBold")
        self.assertEqual(render.cyrillic_font("Anton", "Привет"), "Oswald Bold")
        self.assertEqual(render.cyrillic_font("Bangers", "Привет"), "Russo One")
        self.assertEqual(render.cyrillic_font("Some Unknown Font", "Привет"), "Montserrat Black")
        self.assertEqual(render.cyrillic_font("Montserrat Black", "Привет"), "Montserrat Black")   # already has them
        self.assertEqual(render.cyrillic_font("Poppins ExtraBold", "hello"), "Poppins ExtraBold")  # no Cyrillic here

    def test_cyrillic_font_files_are_bundled(self):
        for name in ("Montserrat ExtraBold", "Montserrat Black", "Oswald Bold", "Russo One", "Be Vietnam Pro Bold"):
            f = render.FONT_FILES[name]
            self.assertTrue((Path(render.__file__).parent / "fonts" / f).is_file(), f)

    def test_vietnamese_script_detection(self):
        self.assertTrue(render._in_script("Cảm ơn bạn nhiều", "vi"))
        self.assertFalse(render._in_script("plain english words", "vi"))
        self.assertIn("vi", render.SCRIPT_FONTS)

    def test_cyrillic_captions_drawn_with_stand_in_font(self):
        words = [{"w": w, "s": i * 0.4, "e": i * 0.4 + 0.3} for i, w in enumerate(["Привет", "мир", "это", "тест"])]
        ass = render.build_ass(words, 0, 4, "Заголовок", "bounce", [], 200, 1200)
        self.assertIn("Montserrat ExtraBold", ass)                # Bounce's Poppins has no Cyrillic
        latin = render.build_ass([{"w": "hello", "s": 0.0, "e": 0.4}], 0, 4, "Headline", "bounce", [], 200, 1200)
        self.assertNotIn("Montserrat ExtraBold", latin)

    def test_vietnamese_captions_use_the_vietnamese_font(self):
        words = [{"w": w, "s": i * 0.4, "e": i * 0.4 + 0.3} for i, w in enumerate(["Cảm", "ơn", "bạn"])]
        ass = render.build_ass(words, 0, 4, "Tiêu đề", "bounce", [], 200, 1200, script="vi")
        self.assertIn("Be Vietnam Pro Bold", ass)


class DiscoverFollowTests(unittest.TestCase):
    """POST /api/discover/follow used a name that was never defined (only_add): every Follow click 500'd."""

    def _follow(self, body):
        from studio import creators, live, profiles, server
        made = {}

        def fake_create(data):
            made.update(data)
            return {"id": "c1", "name": data.get("name", "")}

        with mock.patch.object(server, "_throttle", lambda *a, **k: None), \
             mock.patch.object(server.ctx, "uid", return_value="u1"), \
             mock.patch.object(server, "_channel_ok", lambda c: None), \
             mock.patch.object(creators, "channel_link", lambda u: u), \
             mock.patch.object(creators, "all_creators", return_value=[]), \
             mock.patch.object(creators, "create", fake_create), \
             mock.patch.object(creators, "log", lambda *a, **k: None), \
             mock.patch.object(profiles, "refresh", lambda *a, **k: None), \
             mock.patch.object(live, "active_for", return_value=None), \
             mock.patch.object(live, "check_now") as check_now:
            out = server.discover_follow(body)
        return out, made, check_now

    def test_record_false_only_adds(self):
        out, made, check_now = self._follow({"name": "Some Streamer", "record": False,
                                              "channels": {"youtube": "https://youtube.com/@someone"}})
        self.assertFalse(made["auto_watch"])                    # added, but nothing starts watching
        check_now.assert_not_called()
        self.assertEqual(out["waiting_for"], "")
        self.assertFalse(out["recording"])

    def test_record_by_default_starts_watching(self):
        out, made, check_now = self._follow({"name": "Some Streamer",
                                              "channels": {"youtube": "https://youtube.com/@someone"}})
        self.assertTrue(made["auto_watch"])                     # clipped 24/7 whenever they go live
        check_now.assert_called_once()


class VersionTests(unittest.TestCase):
    def test_every_version_string_agrees(self):
        import studio
        from studio import config as cfg
        version_file = (Path(__file__).parent.parent / "VERSION").read_text().strip()
        self.assertEqual(version_file, "1.4.5")
        self.assertEqual(cfg.RELEASE, "1.4.5")
        self.assertEqual(studio.__version__, "1.4.5")
        html = (Path(__file__).parent.parent / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('const WN_VER = "1.4.5"', html)
        for title in ("A layout that follows the speaker", "Auto style: the AI picks the look",
                      "Music under your clips", "Russian speech and Vietnamese captions"):
            self.assertIn(f'v: "1.4", t: "{title}"', html)
        for title in ("YouTube cookies save themselves", "Follow, Auto style and Studio fixes"):
            self.assertIn(f'v: "1.4.1", t: "{title}"', html)
        self.assertIn('v: "1.4.2", t: "The cookies box refuses page HTML"', html)
        self.assertIn('v: "1.4.3", t: "Refreshing a page keeps you on it"', html)
        self.assertIn('v: "1.4.4", t: "Cookies box: click clears the hint, writing saves itself"', html)
        self.assertIn('v: "1.4.5", t: "Instagram posts go out again"', html)
        self.assertIn('v: "1.4.5", t: "Jobs no longer say the AI is not set up"', html)
        self.assertIn('v: "1.4.5", t: "Long videos download their audio once"', html)


if __name__ == "__main__":
    unittest.main()
