import json
import os

import pytest

from cmprp.fetch import fetch_page

pytestmark = pytest.mark.live


@pytest.mark.skipif(os.environ.get("CMPRP_LIVE") != "1", reason="set CMPRP_LIVE=1")
def test_live_fetch(tmp_path) -> None:
    url = os.environ.get("CMPRP_LIVE_URL", "https://www.cms.gov/")
    r = fetch_page(url, snapshot_dir=tmp_path)
    print(
        json.dumps({"method": r.method, "chars": len(r.text), "final_url": r.final_url})
    )
    assert len(r.text) >= 200
