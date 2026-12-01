import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from mailapi_shared.content_uploads import save_content_upload
from mailapi_shared.codex_tip_content import MAX_IMAGE_BYTES, validate_blocks
from mailapi_shared.site_accounts import SiteAccountError


class ContentUploadTests(unittest.TestCase):
    def pdf(self, pages=2):
        images = [Image.new('RGB', (600, 400), color) for color in ('red', 'blue')]
        output = io.BytesIO()
        images[0].save(output, 'PDF', save_all=True, append_images=[images[i % 2] for i in range(1, pages)])
        return output.getvalue()

    def test_pdf_pages_keep_order_are_private_and_leave_no_original(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'images'
            result = save_content_upload(self.pdf(), root)
            self.assertEqual(result['file'], result['files'][0])
            self.assertEqual(len(result['files']), 2)
            self.assertEqual(len(list(root.iterdir())), 4)
            for index, file in enumerate(result['files']):
                path = root / file['url'].split('/')[-1]
                with Image.open(path) as image:
                    self.assertEqual(image.size, (1800, 1200))
                    pixel = image.getpixel((500, 500))
                    self.assertGreater(pixel[index * 2], 240)
                    self.assertLess(pixel[2 - index * 2], 10)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                clean, _ = validate_blocks([{'type': 'image', 'data': {'file': file}}], root)
                self.assertEqual(clean[0]['data']['file'], file)

    def test_invalid_excess_pages_oversize_and_timeout_leave_no_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'images'
            for raw in (b'%PDF-broken', self.pdf(6), b'%PDF-' + b'x' * MAX_IMAGE_BYTES):
                with self.assertRaises(SiteAccountError):
                    save_content_upload(raw, root)
                self.assertFalse(root.exists())
            with patch('mailapi_shared.content_uploads.attachment_preview', side_effect=subprocess.TimeoutExpired('render', 20)):
                with self.assertRaises(SiteAccountError):
                    save_content_upload(self.pdf(), root)
                self.assertFalse(root.exists())

    def test_images_retain_the_existing_single_file_response(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw = io.BytesIO(); Image.new('RGB', (10, 20)).save(raw, 'PNG')
            result = save_content_upload(raw.getvalue(), Path(temporary))
            self.assertNotIn('files', result)
            self.assertEqual((result['file']['width'], result['file']['height']), (10, 20))
