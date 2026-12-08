"""OpenAI Agents SDK executor for one saved dot.

Codex CLI stays the default in ``dotlet.py``. A dot opts into this module with
``executor: "agents"``. The SDK import is attempted at load time and ignored
when the package is absent, so a Codex-only install still starts.

The wiring matches openai-agents 0.26.2: ``Agent``, ``Runner.run_sync``,
``RunConfig`` (``model``, ``model_provider``, ``tracing_disabled``) and
``OpenAIProvider(api_key=..., use_responses=True)``.
"""
import os
from pathlib import Path
import shlex
import subprocess

# Do this before the SDK import so the default exporter does not start.
os.environ.setdefault('OPENAI_AGENTS_DISABLE_TRACING', '1')

try:
    import agents as agents_sdk
    from agents.models.openai_provider import OpenAIProvider
except ImportError:
    agents_sdk = None
    OpenAIProvider = None

try:
    import keyring
except ImportError:
    keyring = None

# Same default as macOS DotletCore.OpenAIDefaults.model.
DEFAULT_MODEL = 'gpt-5.4-mini'
KEYCHAIN_SERVICE = 'com.heysalad.opendotlet.openai'
KEYCHAIN_ACCOUNT = 'api-key'
EXECUTORS = ('codex', 'agents')
TOOL_NAMES = ('read', 'shell', 'write')
READ_BYTES = 80_000
WRITE_CHARS = 100_000
SHELL_TIMEOUT = 20
SECRET_ENV = ('OPENAI_API_KEY', 'CODEX_API_KEY', 'CODEX_THREAD_ID')


def sdk_installed():
    return agents_sdk is not None and OpenAIProvider is not None


def redact(text, secret):
    if not isinstance(text, str):
        text = '' if text is None else str(text)
    if secret:
        text = text.replace(secret, '[redacted]')
    return text


def public_error(error):
    text = str(error).strip() or 'Agents SDK run failed.'
    return text[:2000]


def _token(value):
    return isinstance(value, str) and bool(value) and not any(char.isspace() for char in value)


def read_keychain():
    """Return the saved API key, or None. Never raises and never logs the value."""
    if keyring is None:
        return None
    try:
        value = keyring.get_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
    except Exception:
        return None
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not _token(value):
        return None
    return value


def resolve_api_key(environ=None, keychain=None):
    """Prefer OPENAI_API_KEY, then the OS keychain item the Mac app writes."""
    environ = os.environ if environ is None else environ
    raw = environ.get('OPENAI_API_KEY')
    if raw not in (None, ''):
        if not _token(raw):
            raise ValueError('OPENAI_API_KEY must be a single token with no spaces.')
        return raw
    found = read_keychain() if keychain is None else keychain()
    if not found:
        raise ValueError(
            'No OpenAI API key. Set OPENAI_API_KEY, or save a key in the OS keychain '
            f'(service {KEYCHAIN_SERVICE}, account {KEYCHAIN_ACCOUNT}). '
            'The Mac app stores it in that Keychain item. The key is never printed.')
    if not _token(found):
        raise ValueError('The OS keychain item is not a single API key token.')
    return found


def resolve_model(dot, environ=None):
    environ = os.environ if environ is None else environ
    if dot.get('model') not in (None, ''):
        chosen = dot.get('model')
    else:
        chosen = environ.get('OPEN_DOTLET_MODEL') or DEFAULT_MODEL
    if not isinstance(chosen, str):
        raise ValueError('Enter a valid model name.')
    model = chosen.strip()
    if not model or any(char.isspace() for char in model) or len(model) > 100:
        raise ValueError('Enter a valid model name.')
    return model


def tool_selection(dot):
    """Default to read-only project tools. Shell and write are opt-in."""
    if 'tools' not in dot or dot['tools'] is None:
        return ('read',)
    tools = dot['tools']
    if not isinstance(tools, list) or not all(isinstance(item, str) for item in tools):
        raise ValueError('tools must be a list of names: read, shell, write.')
    if len(set(tools)) != len(tools) or any(item not in TOOL_NAMES for item in tools):
        raise ValueError('tools must list read, shell, or write at most once.')
    return tuple(tools)


def turn_limit(dot):
    if 'max_turns' not in dot or dot['max_turns'] is None:
        return 8
    value = dot['max_turns']
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 16:
        raise ValueError('max_turns must be an integer from 1 to 16.')
    return value


def validate_dot(dot):
    executor = dot.get('executor', 'codex')
    if executor not in EXECUTORS:
        raise ValueError('executor must be codex or agents.')
    if dot.get('model'):
        resolve_model(dot, environ={})
    if 'tools' in dot and dot['tools'] is not None:
        tool_selection(dot)
    if 'max_turns' in dot and dot['max_turns'] is not None:
        turn_limit(dot)


def contained_path(workspace, relative):
    if not isinstance(relative, str) or '\x00' in relative:
        raise ValueError('Use a relative path inside the project folder.')
    raw = relative.strip() or '.'
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ValueError('Use a relative path inside the project folder.')
    root = Path(workspace).resolve()
    current = root
    for part in candidate.parts:
        if part == '.':
            continue
        if part == '..':
            raise ValueError('Path leaves the project folder.')
        current = current / part
        if current.is_symlink():
            raise ValueError('Refusing to follow a symlink.')
    resolved = current.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError('Path leaves the project folder.')
    return resolved


def read_project_file(workspace, relative):
    path = contained_path(workspace, relative)
    if path.is_symlink() or not path.is_file():
        raise ValueError('Not a file in the project folder.')
    flags = os.O_RDONLY
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise ValueError('Could not read that file.') from None
    try:
        with os.fdopen(descriptor, 'rb') as handle:
            data = handle.read(READ_BYTES + 1)
    except OSError:
        raise ValueError('Could not read that file.') from None
    text = data[:READ_BYTES].decode('utf-8', errors='replace')
    if len(data) > READ_BYTES:
        text += '\n[truncated]'
    return text


def list_project(workspace, relative):
    path = contained_path(workspace, relative)
    if path.is_symlink() or not path.is_dir():
        raise ValueError('Not a folder in the project.')
    lines = []
    for child in sorted(path.iterdir(), key=lambda item: item.name)[:200]:
        if child.is_symlink():
            kind = 'symlink'
        elif child.is_dir():
            kind = 'dir'
        else:
            kind = 'file'
        lines.append(f'{kind} {child.name}')
    return '\n'.join(lines) if lines else '(empty)'


def write_project_file(workspace, relative, content):
    if not isinstance(content, str) or len(content) > WRITE_CHARS:
        raise ValueError('Refusing to write that content.')
    path = contained_path(workspace, relative)
    root = Path(workspace).resolve()
    if path == root or path.is_dir():
        raise ValueError('Choose a file inside the project folder.')
    if path.is_symlink():
        raise ValueError('Refusing to follow a symlink.')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return f'Wrote {relative}'


def run_project_command(workspace, command):
    if not isinstance(command, str) or not command.strip():
        return 'Command is empty.'
    try:
        argv = shlex.split(command)
    except ValueError:
        return 'Could not parse the command.'
    if not argv:
        return 'Command is empty.'
    env = os.environ.copy()
    for name in SECRET_ENV:
        env.pop(name, None)
    try:
        completed = subprocess.run(
            argv, cwd=Path(workspace).resolve(), shell=False, env=env,
            capture_output=True, text=True, timeout=SHELL_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return 'Command timed out.'
    except OSError:
        return 'Command failed to start.'
    output = (completed.stdout or '') + (completed.stderr or '')
    if not output:
        return f'(no output, exit {completed.returncode})'
    return output[-20000:]


def instructions_for(dot):
    folder = str(Path(dot['workspace']).resolve())
    selected = ', '.join(tool_selection(dot)) or 'none'
    return (
        'You are an Open.Dotlet agent for one sticker on a 30-key prompting tablet. '
        'Carry out the saved task. Stay inside the project folder. '
        'Tools that write files or run commands are unavailable unless this run lists them. '
        f'Enabled tools: {selected}. Project folder: {folder}. '
        'Do not reveal API keys, tokens, or other credentials. '
        'If a file cannot be read, say so. Do not claim you changed the computer '
        'unless a write or shell tool on this run actually did.'
    )


def agent_name(dot):
    raw = dot.get('name')
    if not isinstance(raw, str):
        return 'Dotlet'
    cleaned = ''.join(char if char.isprintable() else ' ' for char in raw).strip()
    return (cleaned or 'Dotlet')[:64]


def build_tools(dot, tool_factory, secret):
    workspace = str(Path(dot['workspace']).resolve())
    selected = tool_selection(dot)

    def scrub(text):
        try:
            rendered = text if isinstance(text, str) else str(text)
        except Exception:
            rendered = 'Tool failed.'
        return redact(rendered, secret)

    tools = []
    if 'read' in selected:
        def list_workspace(relative_path: str) -> str:
            """List names in a project folder. Read-only. Pass . for the project root."""
            try:
                return scrub(list_project(workspace, relative_path))
            except ValueError as error:
                return scrub(str(error))

        def read_workspace_file(relative_path: str) -> str:
            """Read a text file inside the project folder. Read-only. Does not follow symlinks."""
            try:
                return scrub(read_project_file(workspace, relative_path))
            except ValueError as error:
                return scrub(str(error))

        tools.append(tool_factory(list_workspace))
        tools.append(tool_factory(read_workspace_file))
    if 'shell' in selected:
        def run_shell(command: str) -> str:
            """Run one command in the project folder. Present only when this dot lists shell."""
            return scrub(run_project_command(workspace, command))

        tools.append(tool_factory(run_shell))
    if 'write' in selected:
        def write_file(relative_path: str, content: str) -> str:
            """Write a text file inside the project folder. Present only when this dot lists write."""
            try:
                return scrub(write_project_file(workspace, relative_path, content))
            except ValueError as error:
                return scrub(str(error))

        tools.append(tool_factory(write_file))
    return tools


def run_saved_task(dot, *, cancelled=None, runner=None, provider_factory=None):
    """Run one dot through the Agents SDK. The API key is not returned or logged."""
    secret = None
    try:
        if cancelled and cancelled():
            return ''
        secret = resolve_api_key()
        model = resolve_model(dot)
        turns = turn_limit(dot)
        if not sdk_installed():
            raise ValueError(
                'Agents mode needs the openai-agents package. From the companion directory run: '
                'python -m pip install -r requirements.txt')
        tools = build_tools(dot, agents_sdk.function_tool, secret)
        agent = agents_sdk.Agent(
            name=agent_name(dot),
            instructions=instructions_for(dot),
            tools=tools,
        )
        factory = provider_factory or OpenAIProvider
        provider = factory(api_key=secret, use_responses=True)
        run = runner or agents_sdk.Runner.run_sync
        if cancelled and cancelled():
            return ''
        result = run(
            agent,
            dot['prompt'],
            max_turns=turns,
            run_config=agents_sdk.RunConfig(
                model=model,
                model_provider=provider,
                tracing_disabled=True,
                trace_include_sensitive_data=False,
                workflow_name='Open.Dotlet',
            ),
        )
        if cancelled and cancelled():
            return ''
        output = getattr(result, 'final_output', '')
        if not isinstance(output, str):
            output = '' if output is None else str(output)
        return redact(output.strip(), secret)
    except Exception as error:
        raise ValueError(redact(public_error(error), secret)) from None
