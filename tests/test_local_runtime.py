"""Engine homes are explicit; source code and inference remain app-owned."""
from __future__ import annotations

import hashlib
import ctypes
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, call, patch
from types import SimpleNamespace

from ab_ocr import local_engines, ocr, runtime


class LocalRuntimeTests(unittest.TestCase):
    def test_selected_home_is_authoritative_and_not_path_fallback(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True), \
                patch("ab_ocr.ocr.shutil.which", return_value="unrelated/tesseract.exe") as which:
            self.assertIsNone(ocr.find_tesseract(engine_root=folder))
            which.assert_not_called()
            self.assertEqual(runtime.default_engine_root(folder), Path(folder).resolve())

    def test_explicit_user_choice_precedes_environment_and_environment_precedes_discovery(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "YEONE_OCR_ENGINE_ROOT": str(Path(folder) / "chosen"),
                "AB_OCR_ENGINE_ROOT": str(Path(folder) / "legacy")}, clear=True):
            self.assertEqual(runtime.default_engine_root(Path(folder) / "saved"),
                             (Path(folder) / "saved").resolve())
            self.assertEqual(runtime.default_engine_root(), (Path(folder) / "chosen").resolve())
            del os.environ["YEONE_OCR_ENGINE_ROOT"]
            self.assertEqual(runtime.default_engine_root(), (Path(folder) / "legacy").resolve())
            self.assertEqual(runtime.default_engine_root(Path(folder) / "saved"),
                             (Path(folder) / "saved").resolve())

    def test_default_development_home_and_frozen_user_home(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            local = Path(folder) / "YeonE_OCR"
            sibling = Path(folder) / "AB_OCR"
            engine = sibling / "tools/easyocr"
            engine.mkdir(parents=True)
            (engine / "installation.json").write_text("{}", encoding="utf-8")
            per_user = Path(folder) / "user-engines"
            with patch.object(runtime, "application_root", return_value=local), \
                    patch.object(runtime, "user_engine_root", return_value=per_user), \
                    patch.object(runtime.sys, "frozen", False, create=True):
                self.assertEqual(runtime.default_engine_root(), sibling.resolve())
            with patch.object(runtime, "application_root", return_value=local), \
                    patch.object(runtime, "user_engine_root", return_value=per_user), \
                    patch.object(runtime.sys, "frozen", True, create=True):
                self.assertEqual(runtime.default_engine_root(), per_user)

    def test_frozen_worker_comes_from_application_resources(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(runtime.sys, "frozen", True, create=True), \
                patch.object(runtime.sys, "_MEIPASS", folder, create=True):
            self.assertEqual(runtime.worker_path("easyocr"),
                             Path(folder).resolve() / "ab_ocr/easyocr_worker.py")

    def test_model_home_reuse_keeps_vendored_worker_and_detects_changed_model(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            root = Path(folder)
            installation = root / "tools/easyocr"
            executable = installation / "venv/Scripts/python.exe"
            executable.parent.mkdir(parents=True)
            executable.write_bytes(b"not executed during inspection")
            model = installation / "models/test.pth"
            model.parent.mkdir()
            model.write_bytes(b"public synthetic test weights")
            manifest = {"engine": "easyocr", "models": [{"filename": model.name,
                        "sha256": hashlib.sha256(model.read_bytes()).hexdigest()}],
                        "language_models": {"chi_tra": [model.name]}}
            (installation / "installation.json").write_text(json.dumps(manifest), encoding="utf-8")
            result = ocr.doctor(engine="easyocr", engine_root=root)
            self.assertTrue(result["available"], result)
            self.assertEqual(result["languages"], ["chi_tra"])
            self.assertEqual(Path(result["worker"]), runtime.worker_path("easyocr"))
            self.assertNotEqual(Path(result["worker"]).parent.parent, root)
            model.write_bytes(b"changed model bytes")
            result = ocr.doctor(engine="easyocr", engine_root=root)
            self.assertFalse(result["available"])
            self.assertIn("변경", result["message"])

    def test_engine_root_is_forwarded_without_environment_mutation(self):
        before = dict(os.environ)
        with patch.object(local_engines, "recognize_local_file", return_value="result") as recognize:
            self.assertEqual(ocr.recognize_file("not opened", engine="easyocr", languages="chi_tra",
                                              engine_root="chosen-home"), "result")
        self.assertEqual(recognize.call_args.kwargs["engine_root"], "chosen-home")
        self.assertEqual(dict(os.environ), before)

    def test_easyocr_vertical_requires_verified_auxiliary_before_starting_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/'source.png'
            source.write_bytes(b'not rendered when required model is missing')
            info={'available':True,'engine':'easyocr','languages':['chi_tra'],'models':{},'installation':{},
                  'language_models':{'chi_tra':[]}}
            with patch.object(local_engines,'inspect_engine',return_value=info), \
                 patch.object(ocr,'_run') as run, self.assertRaisesRegex(ocr.OCRError,'보조 인식 모델'):
                ocr.recognize_file(source,engine='easyocr',languages='chi_tra',direction='vertical')
            run.assert_not_called()

    def test_subprocess_environment_disables_telemetry_without_mutating_parent(self):
        with patch.dict(os.environ, {"PYTHONPATH": "unrelated-source", "PYTHONHOME": "unrelated-runtime",
                                     "PATH": "native-dll-search"}, clear=True):
            before = dict(os.environ)
            environment = runtime.subprocess_environment()
            self.assertNotIn("PYTHONPATH", environment)
            self.assertNotIn("PYTHONHOME", environment)
            self.assertEqual(environment["PATH"], "native-dll-search")
            self.assertEqual(environment["HF_HUB_OFFLINE"], "1")
            self.assertEqual(dict(os.environ), before)

    def test_frozen_external_dll_search_is_restored_on_failure(self):
        kernel = Mock()
        def get_directory(_length, buffer):
            if buffer is not None:
                buffer.value = "C:\\app-bundle"
            return len("C:\\app-bundle")
        kernel.GetDllDirectoryW.side_effect = get_directory
        with patch.object(runtime.sys, "frozen", True, create=True), \
                patch.object(runtime.sys, "platform", "win32"), \
                patch.object(ctypes, "windll", SimpleNamespace(kernel32=kernel), create=True):
            with self.assertRaisesRegex(OSError, "spawn failed"):
                with runtime.external_process_search():
                    raise OSError("spawn failed")
        self.assertEqual(kernel.SetDllDirectoryW.call_args_list,
                         [call(None), call("C:\\app-bundle")])

    def test_child_omp_threads_are_bounded_and_respect_a_smaller_user_limit(self):
        with patch.object(runtime.os, "cpu_count", return_value=64), \
                patch.dict(os.environ, {"OMP_THREAD_LIMIT": "64"}, clear=True):
            self.assertEqual(runtime.subprocess_environment()["OMP_THREAD_LIMIT"], "8")
            self.assertEqual(os.environ["OMP_THREAD_LIMIT"], "64")
            os.environ["OMP_THREAD_LIMIT"] = "2"
            self.assertEqual(runtime.subprocess_environment()["OMP_THREAD_LIMIT"], "2")


if __name__ == "__main__":
    unittest.main()


class TesseractDoctorCache(unittest.TestCase):
    def test_version_and_languages_are_read_once_per_installation_state(self):
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "tesseract.exe"
            program.write_bytes(b"fake")
            data = Path(folder) / "tessdata"
            data.mkdir()
            outputs = {"--version": "tesseract 5.5.0\n", "--list-langs": "List of available languages (2):\nkor\nchi_tra\n"}
            run = Mock(side_effect=lambda argv, **_: outputs[argv[1]])
            with patch.dict(os.environ, {"YEONE_OCR_TESSERACT": str(program)}), patch.object(ocr, "_run", run):
                ocr._DOCTOR_CACHE.clear()
                first = ocr.doctor()
                first["languages"].append("changed by caller")
                second = ocr.doctor()
                self.assertEqual(run.call_count, 2)                     # served from the cache
                self.assertEqual(second["languages"], ["chi_tra", "kor"])
                (data / "jpn.traineddata").write_bytes(b"model")     # a language file added
                os.utime(data, ns=(data.stat().st_atime_ns, data.stat().st_mtime_ns + 10**9))
                outputs["--list-langs"] = "List of available languages (3):\nkor\nchi_tra\njpn\n"
                self.assertIn("jpn", ocr.doctor()["languages"])
                self.assertEqual(run.call_count, 4)
                ocr._DOCTOR_CACHE.clear()


class PageImageReuse(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.rgb = self.root / "page.png"
        Image.new("RGB", (60, 40), (250, 240, 230)).save(self.rgb)
        self.gray = self.root / "gray.png"
        Image.new("L", (60, 40), 128).save(self.gray)

    def test_saved_page_png_has_the_render_page_pixels_and_says_whether_it_is_the_render_itself(self):
        from PIL import Image
        for source in (self.rgb, self.gray):                 # the renderer returns grayscale pages as RGB too
            target = self.root / f"out-{source.stem}.png"
            result = ocr.render_page_png(source, 1, 300, target)
            self.assertTrue(result["exact"])
            with ocr.render_page(source, 1, 300) as expected, Image.open(target) as saved:
                self.assertEqual(saved.mode, "RGB")
                self.assertEqual(saved.tobytes(), expected.tobytes())

    def test_a_remembered_page_file_is_copied_instead_of_rendered_again_until_it_changes(self):
        renders = []
        original = ocr._render_uncached
        def counting(*args, **kwargs):
            renders.append(1)
            return original(*args, **kwargs)
        with patch.object(ocr, "_render_uncached", counting), ocr.render_cache(pages=3):
            kept = self.root / "work-page.png"
            result = ocr.render_page_png(self.rgb, 1, 300, kept)
            ocr.remember_render(self.rgb, 1, 300, kept, result["size"], result["details"])
            ocr._RENDER_CACHE["items"].clear()                    # as if evicted while the AI lagged behind
            with ocr.render_page(self.rgb, 1, 300):
                pass
            self.assertEqual(len(renders), 1)
            kept.write_bytes(b"changed")                         # a changed file is never served
            with ocr.render_page(self.rgb, 1, 300):
                pass
            self.assertEqual(len(renders), 2)

    def test_a_locked_temporary_file_does_not_fail_the_page(self):
        real_unlink = os.unlink
        def locked(path, *args, **kwargs):                       # rmtree passes bare names with dir_fd
            if Path(str(path)).name == "page.png":
                raise PermissionError(13, "file in use (WinError 32)")
            return real_unlink(path, *args, **kwargs)
        with patch("os.unlink", locked):
            with ocr.render_page(self.rgb, 1, 300) as image:
                self.assertEqual(image.size, (60, 40))


class InspectReuse(unittest.TestCase):
    def test_selection_reuses_a_recent_check_of_an_unchanged_install_and_explicit_checks_never_do(self):
        calls = []
        def uncached(engine, *, should_stop=None, engine_root=None):
            calls.append(engine)
            return {"available": True, "engine": engine, "languages": ["chi_tra"]}
        with tempfile.TemporaryDirectory() as folder, patch.object(local_engines, "_inspect_engine_uncached", uncached):
            manifest = Path(folder) / "tools" / "rapidocr" / "installation.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text("{}", encoding="utf-8")
            local_engines._INSPECT_CACHE.clear()
            for _ in range(3):
                result = local_engines.inspect_engine("rapidocr", engine_root=folder, reuse=True)
            result["languages"].append("caller change")                  # callers get their own copy
            self.assertEqual(len(calls), 1)
            self.assertEqual(local_engines.inspect_engine("rapidocr", engine_root=folder, reuse=True)["languages"], ["chi_tra"])
            local_engines.inspect_engine("rapidocr", engine_root=folder)  # explicit check: always fresh
            self.assertEqual(len(calls), 2)
            manifest.write_text('{"changed": true}', encoding="utf-8")   # a changed manifest is seen at once
            local_engines.inspect_engine("rapidocr", engine_root=folder, reuse=True)
            self.assertEqual(len(calls), 3)
            with patch.object(local_engines.time, "monotonic", return_value=time.monotonic() + 60):
                local_engines.inspect_engine("rapidocr", engine_root=folder, reuse=True)   # older than the window
            self.assertEqual(len(calls), 4)
            local_engines._INSPECT_CACHE.clear()
