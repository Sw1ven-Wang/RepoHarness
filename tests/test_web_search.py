from functools import partial
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

from RepoHarness.models import ToolCall
from RepoHarness.providers import ScriptedProvider
from RepoHarness.service import RepoHarness
from RepoHarness.util import RepoError
from RepoHarness.web_search import search_web


@pytest.mark.asyncio
async def test_search_registration_and_receipt(tmp_path):
    workspace = tmp_path / 'work'
    workspace.mkdir()
    app = RepoHarness(tmp_path / 'state', ScriptedProvider(), 'local')
    try:
        run = app.new_task('Find documentation', workspace)
        call = ToolCall(id='search', name='web.search', arguments={'query': 'Python Path.cwd docs'})
        assert 'web.search' not in app.broker.available_tools(run)
        with pytest.raises(RepoError, match='WEB_SEARCH_DISABLED'):
            app.broker.register_call(run['id'], 'turn', call)
        url = 'https://docs.python.org/3/library/pathlib.html'
        api = AsyncMock(return_value=Obj(output_text='Current working directory', usage=None, output=[
            Obj(type='web_search_call', status='completed', action=Obj(sources=[Obj(url=url)])),
            Obj(type='message', content=[Obj(annotations=[Obj(type='url_citation', title='pathlib', url=url)])]),
        ]))
        app.broker.web_search_backend = partial(search_web, Obj(responses=Obj(create=api)))
        assert 'web.search' in app.broker.available_tools(run)
        request = app.broker.register_call(run['id'], 'turn', call)
        result = await app.broker.submit(request)
        assert result['status'] == 'SUCCEEDED'
        assert result['result']['sources'] == [{'title': 'pathlib', 'url': url}]
        assert api.await_args.kwargs['input'] == call.arguments['query']
        await app.broker.submit(request)
        api.assert_awaited_once()
        run['data']['benchmark_allocation'] = {'stage': 1}
        assert 'web.search' not in app.broker.available_tools(run)
    finally:
        app.close()


@pytest.mark.asyncio
async def test_uncited_answer_is_not_search_evidence():
    fake = Obj(output_text='An uncited answer', usage=None, output=[
        Obj(type='web_search_call', status='completed', action=Obj(sources=[])),
    ])
    client = Obj(responses=Obj(create=AsyncMock(return_value=fake)))
    with pytest.raises(RepoError) as error:
        await search_web(client, 'test', 5)
    assert error.value.code == 'WEB_SEARCH_NO_SOURCES'


@pytest.mark.asyncio
async def test_brave_search_without_openai(monkeypatch):
    from RepoHarness.web_search import configure_search
    from unittest.mock import MagicMock
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('BRAVE_SEARCH_API_KEY', raising=False)
    with pytest.raises(RepoError, match='BRAVE_SEARCH_API_KEY'):
        configure_search('brave', 'anthropic', object())
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY', 'test-only')
    conn = MagicMock()
    monkeypatch.setattr('RepoHarness.web_search.HTTPSConnection', lambda host, timeout: conn)
    conn.getresponse.return_value.status = 200
    conn.getresponse.return_value.read.return_value = b'{"web":{"results":[{"url":"https://example.org","description":"Found"}]}}'
    search = configure_search('brave', 'anthropic', object())
    result = await search('two words', 5)
    assert result['sources'][0]['snippet'] == 'Found'
    args, kwargs = conn.request.call_args
    assert 'q=two+words' in args[1]
    assert kwargs['headers']['X-Subscription-Token'] == 'test-only'
    conn.getresponse.return_value.status = 429
    with pytest.raises(RepoError, match='429'):
        await search('test', 5)
