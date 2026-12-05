"""Interactive onboarding for custom model endpoints."""
import getpass
import ipaddress
from urllib.parse import urlsplit

from copy import copy

from .cli import provider
from .util import RepoError


def endpoint(value):
    url = urlsplit(value)
    host = url.hostname
    if not host or url.username is not None or url.password is not None or url.query or url.fragment:
        raise ValueError
    if any(c.isspace() or not c.isprintable() or c == '\\' for c in value) or url.port == 0:
        raise ValueError
    if url.scheme != 'https':
        if url.scheme != 'http' or (host != 'localhost' and not ipaddress.ip_address(host).is_loopback):
            raise ValueError
    return value.rstrip('/')


async def connect(args):
    try:
        from openai import AsyncOpenAI
    except ImportError:
        raise RepoError('SDK_MISSING', '请安装 RepoHarness[models]。') from None
    print('配置模型服务。验证会发送一次简短的模型请求，可能产生费用。Ctrl+C 可退出。')
    while True:
        try:
            base = endpoint(input('Base URL（例如 https://api.example.com/v1）：').strip())
        except ValueError:
            print('请输入 HTTPS API 根地址；本机服务也可使用 HTTP。地址不能包含账号、密码、查询参数或片段。')
            continue
        protocol = args.openai_api
        while not protocol:
            choice = input('协议：1. Chat Completions（默认）  2. Responses  3. Anthropic Messages：').strip().lower()
            if choice in {'', '1', 'chat-completions'}:
                protocol = 'chat-completions'
            elif choice in {'2', 'responses'}:
                protocol = 'responses'
            elif choice in {'3', 'anthropic-messages'}:
                protocol = 'anthropic-messages'
            else:
                print('请输入 1、2 或 3。')
        key = getpass.getpass('API Key（隐藏输入，仅用于本次会话）：').strip()
        if not key:
            print('API Key 不能为空。')
            continue
        if protocol == 'anthropic-messages':
            from anthropic import AsyncAnthropic
            # The Anthropic SDK adds /v1 to both catalog and message requests.
            base = base.removesuffix('/v1')
            client = AsyncAnthropic(api_key=key, auth_token='', base_url=base, timeout=30, max_retries=0)
            client.auth_token = None  # Send only the key entered for this endpoint.
            provider_name, openai_api = 'anthropic', None
        else:
            client = AsyncOpenAI(api_key=key, base_url=base, timeout=30, max_retries=0,
                                 default_headers={'Accept-Encoding': 'identity'})
            provider_name, openai_api = 'openai', protocol
        connected = False
        try:
            model = args.model
            if not model:
                try:
                    page = await client.models.list()
                    ids = [item.id for item in page.data if isinstance(item.id, str) and item.id.isprintable()]
                except Exception:
                    ids = []
                if ids:
                    print('可用模型：' + '、'.join(ids[:20]))
                default = ids[0] if len(ids) == 1 else ''
                model = input(f'模型 ID [{default}]：' if default else '请输入模型 ID：').strip() or default
            if not model:
                print('验证需要模型 ID。')
                continue
            candidate = copy(args)
            candidate.provider, candidate.openai_api = provider_name, openai_api
            candidate.model, candidate.base_url, candidate.setup_client = model, base, client
            probe = provider(candidate)
            reply = await probe.complete('Reply with OK.', [{'role':'user','content':'OK?'}], [])
            if not reply.text.strip():
                print('验证失败：服务未返回文本。')
                continue
            args.provider, args.openai_api = provider_name, openai_api
            args.base_url, args.model, args.setup_client = base, model, client
            connected = True
            print('连接成功，进入 RepoHarness。')
            return
        except RepoError as exc:
            status = getattr(exc, 'provider_details', {}).get('status_code')
            print(f'连接验证失败（{status or exc.code}），请检查地址、密钥、模型 ID 和流式协议。')
        finally:
            if not connected:
                await client.close()
