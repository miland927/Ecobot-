from __future__ import annotations

import stat
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from echobot.app.services.web_console.live2d.archive import import_live2d_archive
from echobot.app.services.web_console.live2d.service import Live2DService
from echobot.app.services.web_console.live2d.constants import (
    MAX_LIVE2D_ARCHIVE_FILES,
    MAX_LIVE2D_ARCHIVE_TOTAL_BYTES,
)
from echobot.app.services.web_console.live2d.models import Live2DUploadFile
from echobot.app.services.web_console.live2d.uploads import Live2DUploadManager


def make_zip(entries: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
    output = BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return output.getvalue()


MODEL = b'{"Version":3,"FileReferences":{"Moc":"model.moc3","Textures":["textures/a.png"]}}'
FILES = [("avatar.model3.json", MODEL), ("model.moc3", b"moc"), ("textures/a.png", b"png")]


class Live2DArchiveTests(unittest.TestCase):
    def test_rar_filename_is_rejected_with_supported_format_guidance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir, self.assertRaisesRegex(ValueError, "暂不支持 RAR 或 7z"):
            import_live2d_archive(Path(temp_dir), "model.rar", b"not-a-rar-parser")

    def test_root_model_import_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = import_live2d_archive(Path(temp_dir), "avatar.zip", make_zip(FILES))
            self.assertTrue((target / "avatar.model3.json").is_file())
            self.assertTrue((target / "textures" / "a.png").is_file())

    def test_single_outer_directory_is_removed_without_changing_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            archive = make_zip([(f"wrapper/{name}", data) for name, data in FILES])
            target = import_live2d_archive(Path(temp_dir), "download.zip", archive)
            self.assertEqual("wrapper", target.name)
            self.assertTrue((target / "avatar.model3.json").is_file())
            self.assertTrue((target / "textures" / "a.png").is_file())

    def test_missing_model_is_rejected_and_temp_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with self.assertRaisesRegex(ValueError, "未找到"):
                import_live2d_archive(root, "bad.zip", make_zip([("readme.txt", b"x")]))
            self.assertEqual([], list(root.iterdir()))

    def test_invalid_model_json_is_rejected_without_residue(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with self.assertRaisesRegex(ValueError, "有效的 UTF-8 JSON"):
                import_live2d_archive(root, "bad.zip", make_zip([("bad.model3.json", b"private-invalid-content")]))
            self.assertEqual([], list(root.iterdir()))

    def test_multiple_models_are_rejected_with_safe_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, r"a/a.model3.json.*b/b.model3.json") as error:
                import_live2d_archive(
                    Path(temp_dir), "bad.zip",
                    make_zip([("a/a.model3.json", MODEL), ("b/b.model3.json", MODEL)]),
                )
            self.assertNotIn(temp_dir, str(error.exception))

    def test_traversal_absolute_drive_and_backslash_paths_are_rejected(self) -> None:
        bad_names = [
            "../escape.model3.json",
            "/absolute.model3.json",
            "C:/drive.model3.json",
            "C:\\drive.model3.json",
            "\\rooted.model3.json",
            "safe\\..\\escape.model3.json",
        ]
        for name in bad_names:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                outside = root.parent / "escape.model3.json"
                outside.unlink(missing_ok=True)
                with self.assertRaises(ValueError):
                    import_live2d_archive(root, "bad.zip", make_zip([(name, MODEL)]))
                self.assertFalse(outside.exists())
                self.assertEqual([], list(root.iterdir()))

    def test_symlink_is_rejected(self) -> None:
        info = zipfile.ZipInfo("link.model3.json")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with tempfile.TemporaryDirectory() as temp_dir, self.assertRaisesRegex(ValueError, "特殊文件"):
            import_live2d_archive(Path(temp_dir), "bad.zip", make_zip([(info, b"target")]))

    def test_windows_reparse_entry_is_rejected(self) -> None:
        info = zipfile.ZipInfo("junction.model3.json")
        info.create_system = 0
        info.external_attr = 0x0400
        with tempfile.TemporaryDirectory() as temp_dir, self.assertRaisesRegex(ValueError, "reparse"):
            import_live2d_archive(Path(temp_dir), "bad.zip", make_zip([(info, MODEL)]))

    def test_common_windows_file_and_directory_entries_are_accepted(self) -> None:
        directory = zipfile.ZipInfo("textures/")
        directory.create_system = 0
        directory.external_attr = 0x10
        model = zipfile.ZipInfo("avatar.model3.json")
        model.create_system = 0
        model.external_attr = 0x20
        moc = zipfile.ZipInfo("model.moc3")
        moc.create_system = 0
        moc.external_attr = 0x20
        texture = zipfile.ZipInfo("textures/a.png")
        texture.create_system = 0
        texture.external_attr = 0x20
        with tempfile.TemporaryDirectory() as temp_dir:
            target = import_live2d_archive(
                Path(temp_dir),
                "windows.zip",
                make_zip([(directory, b""), (model, MODEL), (moc, b"moc"), (texture, b"png")]),
            )
            self.assertTrue((target / "textures" / "a.png").is_file())

    def test_file_count_limit_is_enforced(self) -> None:
        entries = [(f"f-{index}.txt", b"x") for index in range(MAX_LIVE2D_ARCHIVE_FILES + 1)]
        with tempfile.TemporaryDirectory() as temp_dir, self.assertRaisesRegex(ValueError, "文件数量"):
            import_live2d_archive(Path(temp_dir), "bad.zip", make_zip(entries))

    def test_total_size_limit_is_enforced(self) -> None:
        infos = []
        size = MAX_LIVE2D_ARCHIVE_TOTAL_BYTES // 3 + 1
        for index in range(3):
            info = zipfile.ZipInfo(f"large-{index}.bin")
            info.file_size = size
            info.compress_size = size
            infos.append(info)
        with tempfile.TemporaryDirectory() as temp_dir, patch("zipfile.ZipFile.infolist", return_value=infos):
            with self.assertRaisesRegex(ValueError, "总大小"):
                import_live2d_archive(Path(temp_dir), "bad.zip", make_zip([("x", b"x")]))

    def test_publish_race_uses_next_name_without_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            real_mkdir = Path.mkdir
            raced = False

            def racing_mkdir(path: Path, *args, **kwargs):
                nonlocal raced
                if path == root / "avatar" and not raced:
                    raced = True
                    real_mkdir(path, parents=False, exist_ok=False)
                    (path / "owner.txt").write_text("keep", encoding="utf-8")
                    raise FileExistsError(path)
                return real_mkdir(path, *args, **kwargs)

            with patch.object(Path, "mkdir", autospec=True, side_effect=racing_mkdir):
                target = import_live2d_archive(root, "avatar.zip", make_zip(FILES))
            self.assertEqual("avatar-2", target.name)
            self.assertEqual("keep", (root / "avatar" / "owner.txt").read_text(encoding="utf-8"))

    def test_archive_response_selects_the_imported_model(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            existing = root / "existing"
            existing.mkdir()
            (existing / "existing.model3.json").write_bytes(MODEL)
            service = Live2DService(root, root / "builtin")
            payload = service._import_archive_sync("avatar.zip", make_zip(FILES))
            self.assertEqual("workspace:avatar/avatar.model3.json", payload["selection_key"])
            self.assertTrue(any(item["selection_key"] == payload["selection_key"] for item in payload["models"]))

    def test_duplicate_name_does_not_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = import_live2d_archive(root, "avatar.zip", make_zip(FILES))
            marker = first / "marker.txt"
            marker.write_text("keep", encoding="utf-8")
            second = import_live2d_archive(root, "avatar.zip", make_zip(FILES))
            self.assertEqual("avatar", first.name)
            self.assertEqual("avatar-2", second.name)
            self.assertEqual("keep", marker.read_text(encoding="utf-8"))

    def test_folder_upload_still_works(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Live2DUploadManager(Path(temp_dir)).save_directory([
                Live2DUploadFile("folder/avatar.model3.json", MODEL),
                Live2DUploadFile("folder/model.moc3", b"moc"),
            ])
            self.assertTrue((target / "avatar.model3.json").is_file())


if __name__ == "__main__":
    unittest.main()
