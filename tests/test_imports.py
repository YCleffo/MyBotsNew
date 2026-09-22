def test_package_imports() -> None:
    import mybots  # noqa: F401
    from mybots.config import load_settings  # noqa: F401
