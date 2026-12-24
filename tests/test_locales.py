from app.locales import available_locales
from app.main import WEB_DIR


def test_available_locales_lists_the_locale_files_without_the_index():
    assert available_locales(WEB_DIR) == ("en", "es")


def test_available_locales_of_a_missing_folder_is_empty(tmp_path):
    assert available_locales(tmp_path / "nope") == ()
