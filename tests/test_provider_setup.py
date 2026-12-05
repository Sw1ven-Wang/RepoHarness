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


@pytest.mark.asyncio
async def test_anthropic_messages_setup_and_tool_request(monkeypatch):
    from anthropic import AsyncAnthropic
    import anthropic

    args = parser().parse_args(['tui'])
    answers = iter(['https://gateway.example/proxy/v1', '3', ''])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    monkeypatch.setattr('getpass.getpass', lambda _: 'gateway-key')
    monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'unrelated-account')
    calls = []

    def handle(request):
        assert request.headers['x-api-key'] == 'gateway-key'
        assert 'authorization' not in request.headers
        if request.url.path == '/proxy/v1/models':
            return httpx.Response(200, json={'data':[{'type':'model','id':'demo','display_name':'Demo'}]})
        assert request.url.path == '/proxy/v1/messages'
        body = json.loads(request.content)
        assert body['stream'] and body['model'] == 'demo'
        calls.append(body)
        message = dict(type='message', id='m', model='demo', role='assistant', content=[],
                       stop_reason=None, usage={'input_tokens':1,'output_tokens':0})
        block = {'type':'text','text':'OK'}
        reason = 'end_turn'
        if body.get('tools'):
            name = body['tools'][0]['name']
            assert name == 'file_read'
            block = {'type':'tool_use','id':'call','name':name,'input':{}}
            reason = 'tool_use'
        events = [
            ('message_start', {'message':message}),
            ('content_block_start', {'index':0,'content_block':block}),
            ('content_block_stop', {'index':0}),
            ('message_delta', {'delta':{'stop_reason':reason},'usage':{'output_tokens':1}}),
            ('message_stop', {}),
        ]
        stream = ''.join(f'event: {kind}\ndata: {json.dumps(dict(type=kind, **fields))}\n\n'
                         for kind, fields in events)
        return httpx.Response(200, headers={'content-type':'text/event-stream'}, text=stream)

    def factory(**kwargs):
        return AsyncAnthropic(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))

    monkeypatch.setattr(anthropic, 'AsyncAnthropic', factory)
    await connect(args)
    try:
        assert args.provider == 'anthropic' and args.openai_api is None
        model = provider(args)
        assert model.client is args.setup_client
        reply = await model.complete('test', [{'role':'user','content':'read'}],
                                     [{'name':'file.read','description':'read','parameters':{'type':'object'}}])
        assert reply.tool_calls[0].name == 'file.read' and len(calls) == 2
    finally:
        await args.setup_client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['chat-completions', 'responses'])
async def test_custom_endpoint_tool_result_round_trip(protocol, tmp_path):
    document = tmp_path / 'README.md'
    document.write_text('Install with pip.', encoding='utf-8')
    tool = {'name': 'file.read', 'description': 'Read a file',
            'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}}}
    arguments = json.dumps({'path': document.name})
    history = [{'role': 'user', 'content': 'Read README.md.'}]
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        first = len(requests) == 1
        if protocol == 'chat-completions':
            assert request.url.path == '/v1/chat/completions'
            assert body['tools'][0]['function']['name'] == 'file_read'
            if first:
                function = {'name': 'file_read', 'arguments': arguments}
                delta = {'tool_calls': [{'index': 0, 'id': 'c1', 'type': 'function', 'function': function}]}
            else:
                previous, result = body['messages'][-2:]
                assert previous['tool_calls'][0]['id'] == result['tool_call_id'] == 'c1'
                assert result['role'] == 'tool'
                delta = {'content': result['content']}
            event = {'choices': [{'index': 0, 'delta': delta, 'finish_reason': 'tool_calls' if first else 'stop'}]}
        else:
            assert request.url.path == '/v1/responses'
            assert body['tools'][0]['name'] == 'file_read'
            if first:
                item = {'type': 'function_call', 'name': 'file_read', 'call_id': 'c1', 'arguments': arguments}
            else:
                previous, result = body['input'][-2:]
                assert previous['call_id'] == result['call_id'] == 'c1'
                assert result['type'] == 'function_call_output'
                item = {'type': 'message', 'role': 'assistant',
                        'content': [{'type': 'output_text', 'text': result['output']}]}
            event = {'type': 'response.completed', 'response': {'status': 'completed', 'output': [item]}}
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              text=f'data: {json.dumps(event)}\n\ndata: [DONE]\n\n')

    args = parser().parse_args(['--provider', 'openai', '--base-url', 'https://test.invalid/v1',
                                '--model', 'fixture', '--openai-api', protocol, 'tui'])
    async with openai.AsyncOpenAI(api_key='fixture', base_url=args.base_url, max_retries=0,
                                  http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle))) as client:
        args.setup_client = client
        model = provider(args)
        reply = await model.complete('Use the supplied tool.', history, [tool])
        call, = reply.tool_calls
        assert (call.name, call.arguments) == ('file.read', {'path': document.name})
        history.extend([{'role': 'assistant', 'content': reply.text, 'tool_calls': [call.model_dump()],
                         'native_blocks': reply.native_blocks},
                        {'role': 'tool', 'tool_call_id': call.id,
                         'content': (tmp_path / call.arguments['path']).read_text(encoding='utf-8')}])
        final = await model.complete('Use the supplied tool.', history, [tool])
        assert final.text == 'Install with pip.' and not final.tool_calls
        assert len(requests) == 2
