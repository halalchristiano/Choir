import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import evan_client

class ClientErrors(unittest.TestCase):
    def test_http_error_survives_uninitialized_wav_cleanup(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'audio.wav'
            with patch.object(evan_client,'events',side_effect=RuntimeError('Invalid take')):
                with self.assertRaisesRegex(RuntimeError,'Invalid take'):
                    evan_client.render('http://localhost',{'take':2531},path)
            self.assertFalse(path.exists())
            self.assertEqual(list(Path(d).iterdir()),[])
    def test_prefetch_cli_does_not_require_wav_output(self):
        with tempfile.TemporaryDirectory() as d:
            text=Path(d)/'text.txt';text.write_text('Next passage.')
            with patch('sys.argv',['evan_client','--text-file',str(text),'--prefetch']),patch.object(evan_client,'prefetch',return_value={'queued':True}) as call:
                evan_client.main()
            call.assert_called_once()
if __name__=='__main__':unittest.main()
