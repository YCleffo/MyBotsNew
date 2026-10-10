from importlib import import_module


def test_package_imports() -> None:
    assert import_module("mybots").__name__ == "mybots"
    assert callable(import_module("mybots.config").load_settings)
