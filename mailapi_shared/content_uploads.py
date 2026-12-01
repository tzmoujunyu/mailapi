"""Convert editor PDF uploads into private image blocks without retaining the PDF."""
from pathlib import Path
import os
import subprocess
import tempfile

from .codex_tip_content import IMAGE_PREFIX, MAX_IMAGE_BYTES, save_image
from .finance_previews import attachment_preview
from .site_accounts import SiteAccountError


def save_content_upload(raw, directory, prefix=IMAGE_PREFIX):
    if not raw.lstrip().startswith(b'%PDF-'):
        return {'success': 1, 'file': save_image(raw, directory, prefix)}
    if len(raw) > MAX_IMAGE_BYTES:
        raise SiteAccountError('PDF 单文件最多 8 MB', 413)
    directory = Path(directory)
    directory.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The renderer runs in a time-limited child process and checks the five-page limit.
    # Stage beside the destination so publishing remains atomic on a separate data disk.
    with tempfile.TemporaryDirectory(prefix='.pdf-upload-', dir=directory.parent) as temporary:
        root = Path(temporary)
        source = root / 'upload.pdf'
        source.write_bytes(raw)
        source.chmod(0o600)
        try:
            rendered, pages = attachment_preview(source, root / 'rendered', 'pages')
        except (subprocess.SubprocessError, OSError, ValueError):
            raise SiteAccountError('PDF 无法转换，请上传未加密且不超过 5 页的有效 PDF') from None
        assets = root / 'assets'
        files = [save_image((rendered / f'{index + 1}.png').read_bytes(), assets, prefix)
                 for index in range(len(pages))]
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        published = []
        try:
            for path in assets.iterdir():
                target = directory / path.name
                os.replace(path, target)
                published.append(target)
        except OSError:
            for path in published:
                path.unlink(missing_ok=True)
            raise
        return {'success': 1, 'file': files[0], 'files': files}
