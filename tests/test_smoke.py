import importlib


def test_package_imports():
    # Given the installed incident_rag package
    # When it and its sources subpackage are imported
    package = importlib.import_module("incident_rag")
    sources = importlib.import_module("incident_rag.sources")

    # Then both load and expose the expected names
    assert package.__version__
    assert hasattr(sources, "Source")
