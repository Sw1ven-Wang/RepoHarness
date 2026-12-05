import json

import httpx
import openai
import pytest

from RepoHarness.cli import parser, provider
from RepoHarness.provider_setup import connect, endpoint


@pytest.mark.parametrize('url', ['http://example.com/v1', 'https://key@example.com/v1',
                                 'https://example.com/v1?key=bad', 'https://localhost:invalid'])
def test_invalid_endpoint(url):
    with pytest.raises(ValueError):
        endpoint(url)


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol,choice,path', [
    ('chat-completions', '', '/v1/chat/completions'),
    ('responses', '2', '/v1/responses'),
    ('responses', None, '/v1/responses'),
])
async def test_setup_retries_then_reuses_verified_client(monkeypatch, capsys, protocol, choice, path):
    options = ['--openai-api', protocol] if choice is None else []
    args = parser().parse_args([*options, 'tui'])
    answers = [] if choice is None else [choice]
    prompts = iter(['http://localhost:8000/v1', *answers, 'test-model'] * 2)
    keys = iter(['rejected-secret', 'accepted-secret'])
    monkeypatch.setattr('builtins.input', lambda _: next(prompts))
    monkeypatch.setattr('getpass.getpass', lambda _: next(keys))
    clients = []
    sdk = openai.AsyncOpenAI

    def handle(request):
        if request.url.path == '/v1/models':
            return httpx.Response(404)
        assert request.url.path == path
        if request.headers['authorization'] == 'Bearer rejected-secret':
            return httpx.Response(401, json={'error': {'message': 'rejected-secret'}})
        assert request.headers['authorization'] == 'Bearer accepted-secret'
        payload = json.loads(request.content)
        assert payload['model'] == 'test-model' and payload['stream']
        data = {'choices': [{'index': 0, 'delta': {'content': 'OK'}, 'finish_reason': 'stop'}]}
        if protocol == 'responses':
            assert payload['input'] and payload['store'] is False
            message = {'type':'message','role':'assistant','content':[{'type':'output_text','text':'OK'}]}
            data = {'type':'response.completed','response':{'id':'resp_test','status':'completed','output':[message]}}
        return httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                              text='data: '+json.dumps(data)+'\n\ndata: [DONE]\n\n')

    def factory(**kwargs):
        client = sdk(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        clients.append(client)
        return client

    monkeypatch.setattr(openai, 'AsyncOpenAI', factory)
    await connect(args)
    try:
        assert clients[0].is_closed()
        assert provider(args).client is clients[1]
        assert args.model == 'test-model' and args.openai_api == protocol
        output = capsys.readouterr().out
        assert '401' in output and 'secret' not in output
    finally:
        await args.setup_client.close()


@pytest.mark.parametrize(('argv', 'wizard'), [(['repocode'], True), (['RepoHarness', 'tui'], True),
                                              (['RepoHarness', '--provider', 'scripted', 'tui'], False)])
def test_interactive_startup(monkeypatch, argv, wizard):
    from RepoHarness import cli
    seen = []

    async def capture(args):
        seen.append((args.command, args.setup_provider))
        return 0

    monkeypatch.setattr(cli.sys, 'argv', argv)
    monkeypatch.setattr(cli.sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli.sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'dispatch', capture)
    with pytest.raises(SystemExit) as result:
        cli.interactive_main()
    assert result.value.code == 0 and seen == [('tui', wizard)]
