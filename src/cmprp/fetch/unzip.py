"""Read one PDF out of a ZIP, in memory."""

import zipfile
from dataclasses import replace
from functools import partial
from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from . import http
from .errors import FetchError

CHUNK_BYTES = 64 * 1024
# zipfile cannot limit how much one read unpacks with the other methods.
METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)


def _find(archive: zipfile.ZipFile, wanted: str) -> zipfile.ZipInfo | None:
    """The only PDF whose file name contains `wanted`, or None."""
    names = [(PurePosixPath(i.filename).name.casefold(), i) for i in archive.infolist()]
    found = [info for name, info in names if wanted in name and name.endswith(".pdf")]
    return found[0] if len(found) == 1 else None


def unzip_pdf(dl: http.Download, url: str) -> http.Download:
    """The PDF that the part of `url` after `#` names, as if it was downloaded itself."""
    wanted = unquote(urlsplit(url).fragment).strip().casefold()
    if not wanted:
        raise FetchError("zip", url)
    try:
        with zipfile.ZipFile(BytesIO(dl.body)) as archive:
            info = _find(archive, wanted)
            if info is None or info.compress_type not in METHODS:
                raise FetchError("zip", url)
            with archive.open(info) as file:
                chunks = iter(partial(file.read, CHUNK_BYTES), b"")
                body = http.read_limited(chunks, http.MAX_PDF_BYTES, url, None)
    except FetchError:
        raise
    except Exception as exc:  # damaged or encrypted: zipfile raises many types
        raise FetchError("zip", url) from exc
    return replace(
        dl, content_type="application/pdf", body=body, is_pdf=True, is_zip=False
    )
