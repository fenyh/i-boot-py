import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from pydantic import ValidationError

from iboot.generate import merge_business, project, release
from iboot.modules.business import read_specs


def test_business_upgrade(tmp_path: Path) -> None:
    target = tmp_path / "app"
    project(target, False)
    versions = target / "migrations/versions"
    old = versions / "order.py"
    old.write_text('revision="order"\ndown_revision="0202"\n')
    original = old.read_bytes()
    scripts = ScriptDirectory(str(target / "migrations"))
    assert set(scripts.get_heads()) == {"0300", "order"}
    merge_business(target)
    merge_business(target)
    assert old.read_bytes() == original
    assert len(ScriptDirectory(str(target / "migrations")).get_heads()) == 1
    release(tmp_path / "release")
    digest, name = (tmp_path / "release/SHA256SUMS").read_text().split()
    archive = tmp_path / "release" / name
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    with zipfile.ZipFile(archive) as bundle:
        assert "iboot/static/api.js" in bundle.namelist()
        assert ".env" not in bundle.namelist()


def test_legacy_detail_requires_explicit_fields(tmp_path: Path) -> None:
    (tmp_path / "shop.json").write_text(
        json.dumps({"id": "biz_shop", "title": "shop", "fields": {}, "detail": "biz_item.shop_id"})
    )
    with pytest.raises(ValidationError, match="detail_fields"):
        read_specs(tmp_path)
