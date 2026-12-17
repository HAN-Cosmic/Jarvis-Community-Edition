import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.models import MODELS, _safe_extract, missing_paths


class ModelInstallerTests(unittest.TestCase):
    def test_manifest_names_are_unique(self):
        self.assertEqual(len(MODELS), len({model.name for model in MODELS}))

    def test_missing_paths_reports_only_absent_files(self):
        model = MODELS[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / model.required_paths[0]
            first.parent.mkdir(parents=True)
            first.touch()
            self.assertEqual(
                missing_paths(root, model),
                [root / path for path in model.required_paths[1:]],
            )

    def test_zip_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("../escaped.txt", "no")
            with self.assertRaisesRegex(ValueError, "unsafe archive member"):
                _safe_extract(archive, root / "models")


if __name__ == "__main__":
    unittest.main()
