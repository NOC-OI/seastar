import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from seastartool.jobs.ifcb_to_ecotaxa import job


class OutputPathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    def export(self, output, table_only=False):
        options = {
            "input_files": ["example.hdr"],
            "output_file": output,
            "table_only": table_only,
            "operator_name": "Example Operator",
        }
        reader = SimpleNamespace(rows=[], rois=[])
        with patch.object(job.libifcb, "ROIReader", return_value=reader):
            job.MainJob(options, log_function=lambda text: None).execute()

    def test_zip_in_current_directory(self):
        self.export("out.zip")
        self.assertTrue(zipfile.is_zipfile("out.zip"))

    def test_table_in_current_directory(self):
        self.export("out.tsv", table_only=True)
        self.assertIn("object_id", Path("out.tsv").read_text(encoding="utf-8"))

    def test_creates_missing_parent_directories(self):
        self.export("new/subdir/out.zip")
        self.assertTrue(zipfile.is_zipfile("new/subdir/out.zip"))

    def test_existing_parent_directory(self):
        os.mkdir("existing")
        self.export("existing/out.tsv", table_only=True)
        self.assertTrue(Path("existing/out.tsv").is_file())
