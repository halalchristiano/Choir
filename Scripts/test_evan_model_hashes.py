import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from evan_cache import file_digest
from evan_model_hashes import ModelHashes


class ModelHashTests(unittest.TestCase):
    def test_reuses_verified_hash_and_invalidates_replaced_same_size_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); model = root/'model'; receipt = root/'hashes.json'
            model.write_bytes(b'first')
            with patch('evan_model_hashes.file_digest', wraps=file_digest) as digest:
                hashes = ModelHashes(receipt)
                first = hashes.digest(model); hashes.save()
                self.assertEqual(ModelHashes(receipt).digest(model), first)
                self.assertEqual(digest.call_count, 1)
                stat = model.stat()
                changed = root/'replacement'; changed.write_bytes(b'other')
                os.utime(changed, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                os.replace(changed, model)
                self.assertNotEqual(ModelHashes(receipt).digest(model), first)
                self.assertEqual(digest.call_count, 2)

    def test_corrupt_receipt_rebuilds_from_real_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); model = root/'model'; receipt = root/'hashes.json'
            model.write_bytes(b'weights')
            for content in ('not json', '[]', '{"schema":1,"entries":[]}'):
                receipt.write_text(content)
                self.assertEqual(ModelHashes(receipt).digest(model), file_digest(model))
