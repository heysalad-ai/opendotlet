"""OpenAI Agents SDK executor for one saved dot.

Codex CLI stays the default in ``dotlet.py``. A dot opts into this module with
``executor: "agents"``. The SDK import is attempted at load time and ignored
when the package is absent, so a Codex-only install still starts.

The wiring matches openai-agents 0.26.2: ``Agent``, ``Runner.run_sync``,
``RunConfig`` (``model``, ``model_provider``, ``tracing_disabled``) and
``OpenAIProvider(api_key=..., use_responses=True)``.
"""
import collections
import os
from pathlib import Path
import shlex
import stat
import subprocess
import threading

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
SHELL_OUTPUT = 20_000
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


def _relative_parts(relative):
    if not isinstance(relative, str) or '\x00' in relative:
        raise ValueError('Use a relative path inside the project folder.')
    raw = relative.strip() or '.'
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ValueError('Use a relative path inside the project folder.')
    parts = []
    for part in candidate.parts:
        if part in ('', '.'):
            continue
        if part == '..':
            raise ValueError('Path leaves the project folder.')
        parts.append(part)
    return parts


def _root_fd(workspace):
    """Open the project directory itself. Later I/O uses this descriptor, not a path."""
    if os.open not in getattr(os, 'supports_dir_fd', ()) or not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_DIRECTORY'):
        raise ValueError('File tools are unavailable because this system cannot pin the project folder.')
    root = Path(workspace).resolve()
    try:
        return os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ValueError('Workspace folder does not exist.') from None


def _open_parent(root_fd, directory_parts, create):
    """Walk directory_parts from root_fd. Returns (fd, close_fd)."""
    current = root_fd
    opened = False
    for part in directory_parts:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            nxt = os.open(part, flags, dir_fd=current)
        except FileNotFoundError:
            if not create:
                raise ValueError('Not a folder in the project.') from None
            try:
                os.mkdir(part, dir_fd=current)
                nxt = os.open(part, flags, dir_fd=current)
            except OSError:
                raise ValueError('Could not create that folder.') from None
        except OSError:
            raise ValueError('Refusing to follow a symlink.') from None
        if opened:
            os.close(current)
        current = nxt
        opened = True
    return current, opened


def _entry_kind(parent_fd, name):
    info = os.lstat(name, dir_fd=parent_fd)
    if stat.S_ISLNK(info.st_mode):
        return 'symlink'
    if stat.S_ISDIR(info.st_mode):
        return 'dir'
    return 'file'


def read_project_file(workspace, relative):
    parts = _relative_parts(relative)
    if not parts:
        raise ValueError('Not a file in the project folder.')
    root_fd = _root_fd(workspace)
    try:
        parent, close_parent = _open_parent(root_fd, parts[:-1], create=False)
        try:
            try:
                file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent)
            except OSError:
                raise ValueError('Not a file in the project folder.') from None
            try:
                with os.fdopen(file_fd, 'rb') as handle:
                    data = handle.read(READ_BYTES + 1)
            except OSError:
                raise ValueError('Could not read that file.') from None
        finally:
            if close_parent:
                os.close(parent)
    finally:
        os.close(root_fd)
    text = data[:READ_BYTES].decode('utf-8', errors='replace')
    if len(data) > READ_BYTES:
        text += '\n[truncated]'
    return text


def list_project(workspace, relative):
    parts = _relative_parts(relative)
    root_fd = _root_fd(workspace)
    try:
        parent, close_parent = _open_parent(root_fd, parts, create=False)
        try:
            names = sorted(name for name in os.listdir(parent) if name not in ('.', '..'))[:200]
            lines = [f'{_entry_kind(parent, name)} {name}' for name in names]
        finally:
            if close_parent:
                os.close(parent)
    finally:
        os.close(root_fd)
    return '\n'.join(lines) if lines else '(empty)'


def write_project_file(workspace, relative, content):
    if not isinstance(content, str) or len(content) > WRITE_CHARS:
        raise ValueError('Refusing to write that content.')
    parts = _relative_parts(relative)
    if not parts:
        raise ValueError('Choose a file inside the project folder.')
    root_fd = _root_fd(workspace)
    try:
        parent, close_parent = _open_parent(root_fd, parts[:-1], create=True)
        try:
            try:
                file_fd = os.open(
                    parts[-1], os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            except OSError:
                raise ValueError('Refusing to follow a symlink.') from None
            try:
                with os.fdopen(file_fd, 'w', encoding='utf-8') as handle:
                    handle.write(content)
            except OSError:
                raise ValueError('Could not write that file.') from None
        finally:
            if close_parent:
                os.close(parent)
    finally:
        os.close(root_fd)
    return f'Wrote {relative}'


def _drain_tail(pipe, bucket, limit):
    try:
        while True:
            chunk = pipe.read(4096)
            if not chunk:
                break
            bucket.append(chunk)
            size = sum(len(item) for item in bucket)
            while size > limit and len(bucket) > 1:
                size -= len(bucket.popleft())
            if bucket and size > limit:
                bucket[0] = bucket[0][-limit:]
    finally:
        pipe.close()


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
        proc = subprocess.Popen(
            argv, cwd=Path(workspace).resolve(), shell=False, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError:
        return 'Command failed to start.'
    stdout, stderr = collections.deque(), collections.deque()
    stdout_thread = threading.Thread(target=_drain_tail, args=(proc.stdout, stdout, SHELL_OUTPUT), daemon=True)
    stderr_thread = threading.Thread(target=_drain_tail, args=(proc.stderr, stderr, SHELL_OUTPUT), daemon=True)
    stdout_thread.start()
    stderr_thread.start()
    timed_out = False
    try:
        proc.wait(timeout=SHELL_TIMEOUT)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        proc.wait()
    stdout_thread.join(timeout=2)
    stderr_thread.join(timeout=2)
    if timed_out:
        return 'Command timed out.'
    output = ''.join(stdout) + ''.join(stderr)
    if not output:
        return f'(no output, exit {proc.returncode})'
    return output[-SHELL_OUTPUT:]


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


def build_tools(dot, tool_factory, secret, cancelled=None):
    workspace = str(Path(dot['workspace']).resolve())
    selected = tool_selection(dot)

    def scrub(text):
        try:
            rendered = text if isinstance(text, str) else str(text)
        except Exception:
            rendered = 'Tool failed.'
        return redact(rendered, secret)

    def stopped():
        return bool(cancelled and cancelled())

    tools = []
    if 'read' in selected:
        def list_workspace(relative_path: str) -> str:
            """List names in a project folder. Read-only. Pass . for the project root."""
            if stopped():
                return 'Cancelled.'
            try:
                return scrub(list_project(workspace, relative_path))
            except ValueError as error:
                return scrub(str(error))

        def read_workspace_file(relative_path: str) -> str:
            """Read a text file inside the project folder. Read-only. Does not follow symlinks."""
            if stopped():
                return 'Cancelled.'
            try:
                return scrub(read_project_file(workspace, relative_path))
            except ValueError as error:
                return scrub(str(error))

        tools.append(tool_factory(list_workspace))
        tools.append(tool_factory(read_workspace_file))
    if 'shell' in selected:
        def run_shell(command: str) -> str:
            """Run one command in the project folder. Present only when this dot lists shell."""
            if stopped():
                return 'Cancelled.'
            return scrub(run_project_command(workspace, command))

        tools.append(tool_factory(run_shell))
    if 'write' in selected:
        def write_file(relative_path: str, content: str) -> str:
            """Write a text file inside the project folder. Present only when this dot lists write."""
            if stopped():
                return 'Cancelled.'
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
        tools = build_tools(dot, agents_sdk.function_tool, secret, cancelled)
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
