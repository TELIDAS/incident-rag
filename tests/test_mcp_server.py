import pytest

from incident_rag import mcp_server


class FakeSearcher:
    packages = {"django/django": {"django"}}

    def __init__(self, conn, embedder, reranker):
        pass


@pytest.fixture
def logged(monkeypatch):
    calls = []
    monkeypatch.setattr(mcp_server, "Searcher", FakeSearcher)
    monkeypatch.setattr(mcp_server, "log_search", lambda conn, **kw: calls.append(kw))
    return calls


def test_unknown_repo_is_rejected_and_logged(logged):
    # Given a repo that is not in the index
    # When the tool is called with it
    with pytest.raises(ValueError, match="django/django"):
        mcp_server.run_search(None, None, None, "KeyError: 'a'", repo="no/such")

    # Then the failed call is logged with its error
    assert len(logged) == 1
    assert logged[0]["results"] == []
    assert "unknown repo" in logged[0]["error"]


@pytest.mark.parametrize(("text", "top_k"), [("  ", 5), ("KeyError", 0), ("KeyError", 21)])
def test_bad_arguments_are_rejected_and_logged(logged, text, top_k):
    # Given an empty text or an out-of-range top_k
    # When the tool is called
    with pytest.raises(ValueError):
        mcp_server.run_search(None, None, None, text, top_k=top_k)

    # Then the call still reaches the log
    assert len(logged) == 1
