import pytest

from infrastructure.persistence.row_mapping import row_to_dict


def test_row_to_dict_preserves_none_and_exact_column_mapping():
    assert row_to_dict(("code", "name"), None) is None
    assert row_to_dict(("code", "name"), ("123001", "甲转债")) == {
        "code": "123001", "name": "甲转债",
    }


def test_row_to_dict_rejects_column_count_mismatch_instead_of_truncating():
    with pytest.raises(ValueError, match="列名数"):
        row_to_dict(("code", "name"), ("123001",))
