from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

from repo_code.models import ToolCall
from repo_code.providers import ScriptedProvider
from repo_code.service import RepoCode
from repo_code.util import RepoError
from repo_code.web_search import search_web


@pytest.mark.asyncio
async def test_search_registration_and_receipt(tmp_path):
    workspace = tmp_path / 'work'
    workspace.mkdir()
    app = RepoCode(tmp_path / 'state', ScriptedProvider(), 'local')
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
        app.broker.web_search_client = Obj(responses=Obj(create=api))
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
