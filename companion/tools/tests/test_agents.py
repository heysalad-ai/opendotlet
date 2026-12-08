"""Agents SDK executor tests. The SDK is imported; Runner.run_sync is mocked."""
import inspect
import json
from pathlib import Path
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dotlet_agents
from dotlet import Host


SECRET = 'sk-test-fixture-key'


def hidden(secret, *blobs):
    for blob in blobs:
        if secret and secret in str(blob):
            raise AssertionError('secret appeared in output')


def project(tmp_path):
    folder = tmp_path / 'project'
    folder.mkdir()
    (folder / 'README.md').write_text('A clean example project.')
    return folder


def dot(folder, **extra):
    body = {
        'id': 'project-summary',
        'name': 'Project summary',
        'prompt': 'Summarise the project',
        'workspace': str(folder),
        'executor': 'agents',
    }
    body.update(extra)
    return body


def test_installed_sdk_surface_matches_executor():
    from agents import Agent, RunConfig, Runner
    from agents.models.openai_provider import OpenAIProvider
    signature = inspect.signature(OpenAIProvider.__init__).parameters
    assert 'api_key' in signature
    assert 'use_responses' in signature
    assert 'tracing_disabled' in RunConfig.__dataclass_fields__
    assert 'model' in RunConfig.__dataclass_fields__
    assert 'model_provider' in RunConfig.__dataclass_fields__
    assert 'max_turns' in inspect.signature(Runner.run_sync).parameters
    agent = Agent(name='Dotlet', instructions='Stay read-only.', tools=[])
    assert agent.tools == []
    assert agent.model is None


def test_default_model_literal_is_centralised():
    root = Path(__file__).resolve().parents[2]
    allowed = {
        root / 'tools' / 'dotlet_agents.py',
        root / 'macOS' / 'Sources' / 'DotletCore' / 'OpenAIDefaults.swift',
    }
    needle = 'gpt-' + '5.4-mini'
    hits = []
    for path in root.rglob('*'):
        if not path.is_file() or path.suffix not in {'.py', '.swift', '.js', '.html', '.css'}:
            continue
        text = path.read_text(encoding='utf-8', errors='ignore')
        if needle in text:
            hits.append(path)
    assert set(hits) == allowed


def test_model_resolution_uses_one_default(monkeypatch):
    assert dotlet_agents.resolve_model({}, {}) == dotlet_agents.DEFAULT_MODEL
    assert dotlet_agents.resolve_model({}, {'OPEN_DOTLET_MODEL': 'gpt-env'}) == 'gpt-env'
    assert dotlet_agents.resolve_model({'model': 'gpt-dot'}, {'OPEN_DOTLET_MODEL': 'gpt-env'}) == 'gpt-dot'
    with pytest.raises(ValueError):
        dotlet_agents.resolve_model({'model': 'two words'}, {})


def test_api_key_env_beats_keychain_and_is_not_echoed():
    seen = {'called': False}

    def keychain():
        seen['called'] = True
        return 'sk-from-keychain'

    assert dotlet_agents.resolve_api_key({'OPENAI_API_KEY': SECRET}, keychain) == SECRET
    assert seen['called'] is False
    with pytest.raises(ValueError) as missing:
        dotlet_agents.resolve_api_key({}, lambda: None)
    hidden(SECRET, str(missing.value))
    assert 'OPENAI_API_KEY' in str(missing.value)
    assert 'com.heysalad.opendotlet.openai' in str(missing.value)
    with pytest.raises(ValueError) as spaced:
        dotlet_agents.resolve_api_key({'OPENAI_API_KEY': SECRET + ' tail'}, keychain)
    hidden(SECRET, str(spaced.value))
    assert seen['called'] is False


def test_keychain_is_used_when_env_is_absent():
    assert dotlet_agents.resolve_api_key({}, lambda: SECRET) == SECRET


def test_keychain_errors_do_not_surface_exception_text(monkeypatch):
    class FakeKeyring:
        @staticmethod
        def get_password(*_args):
            raise RuntimeError('backend said ' + SECRET)

    monkeypatch.setattr(dotlet_agents, 'keyring', FakeKeyring)
    with pytest.raises(ValueError) as error:
        dotlet_agents.resolve_api_key({})
    hidden(SECRET, str(error.value))


def test_read_only_tools_are_the_default_and_shell_write_are_opt_in(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('OPENAI_API_KEY', SECRET)
    folder = project(tmp_path)
    seen = {}

    def provider_factory(**kwargs):
        seen['provider'] = kwargs
        return object()

    def runner(agent, prompt, max_turns, run_config):
        seen['tools'] = [tool.name for tool in agent.tools]
        seen['model'] = run_config.model
        seen['tracing_disabled'] = run_config.tracing_disabled
        seen['sensitive'] = run_config.trace_include_sensitive_data
        seen['turns'] = max_turns
        seen['prompt'] = prompt
        return type('Result', (), {'final_output': 'Summary ' + SECRET})()

    text = dotlet_agents.run_saved_task(
        dot(folder), runner=runner, provider_factory=provider_factory)
    captured = capsys.readouterr()
    hidden(SECRET, text, captured.out, captured.err)
    assert text == 'Summary [redacted]'
    assert seen['tools'] == ['list_workspace', 'read_workspace_file']
    assert seen['model'] == dotlet_agents.DEFAULT_MODEL
    assert seen['tracing_disabled'] is True
    assert seen['sensitive'] is False
    assert seen['turns'] == 8
    assert seen['prompt'] == 'Summarise the project'
    assert seen['provider']['use_responses'] is True
    assert seen['provider']['api_key'] == SECRET

    def collect(agent, prompt, max_turns, run_config):
        seen['explicit'] = [tool.name for tool in agent.tools]
        seen['explicit_model'] = run_config.model
        seen['explicit_turns'] = max_turns
        return type('Result', (), {'final_output': 'ok'})()

    dotlet_agents.run_saved_task(
        dot(folder, tools=['read', 'shell', 'write'], model='gpt-dot', max_turns=3),
        runner=collect, provider_factory=provider_factory)
    assert seen['explicit'] == ['list_workspace', 'read_workspace_file', 'run_shell', 'write_file']
    assert seen['explicit_model'] == 'gpt-dot'
    assert seen['explicit_turns'] == 3
    recorded = {}

    def collect_model(agent, prompt, max_turns, run_config):
        recorded['model'] = run_config.model
        recorded['tools'] = [tool.name for tool in agent.tools]
        recorded['turns'] = max_turns
        return type('Result', (), {'final_output': 'ok'})()

    dotlet_agents.run_saved_task(
        dot(folder, tools=[], model='gpt-dot', max_turns=3),
        runner=collect_model, provider_factory=provider_factory)
    assert recorded['tools'] == []
    assert recorded['model'] == 'gpt-dot'
    assert recorded['turns'] == 3


def test_runner_errors_are_redacted(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('OPENAI_API_KEY', SECRET)
    folder = project(tmp_path)

    def runner(*_args, **_kwargs):
        raise RuntimeError('provider rejected ' + SECRET)

    with pytest.raises(ValueError) as error:
        dotlet_agents.run_saved_task(
            dot(folder), runner=runner, provider_factory=lambda **_kwargs: object())
    captured = capsys.readouterr()
    hidden(SECRET, str(error.value), captured.out, captured.err)
    assert '[redacted]' in str(error.value)


def test_read_and_write_stay_inside_the_project(tmp_path):
    folder = project(tmp_path)
    outside = tmp_path / 'secret.txt'
    outside.write_text(SECRET)
    (folder / 'leak').symlink_to(outside)
    assert dotlet_agents.read_project_file(folder, 'README.md') == 'A clean example project.'
    for relative in ('../secret.txt', str(outside), 'leak', '/etc/passwd'):
        with pytest.raises(ValueError):
            dotlet_agents.read_project_file(folder, relative)
    assert dotlet_agents.write_project_file(folder, 'notes/a.txt', 'hi') == 'Wrote notes/a.txt'
    assert (folder / 'notes' / 'a.txt').read_text() == 'hi'
    with pytest.raises(ValueError):
        dotlet_agents.write_project_file(folder, '../escaped.txt', 'no')
    assert not (tmp_path / 'escaped.txt').exists()


def test_shell_helper_strips_api_key_from_the_child(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', SECRET)
    monkeypatch.setenv('CODEX_API_KEY', 'sk-codex-fixture')
    folder = project(tmp_path)
    script = folder / 'check_env.py'
    script.write_text(
        'import os\n'
        'print(os.environ.get("OPENAI_API_KEY", "absent"))\n'
        'print(os.environ.get("CODEX_API_KEY", "absent"))\n')
    output = dotlet_agents.run_project_command(folder, f'{sys.executable} check_env.py')
    hidden(SECRET, output)
    assert 'sk-codex-fixture' not in output
    assert output.count('absent') == 2


def test_unknown_executor_and_tools_are_rejected(tmp_path):
    folder = project(tmp_path)
    host = Host(tmp_path / 'data', folder)
    copied = json.loads(json.dumps(host.config))
    copied['dots'][0]['executor'] = 'shell'
    with pytest.raises(ValueError, match='executor'):
        host.save(copied)
    copied['dots'][0]['executor'] = 'agents'
    copied['dots'][0]['tools'] = ['network']
    with pytest.raises(ValueError, match='tools'):
        host.save(copied)
    assert 'executor' not in host.config['dots'][0]


def test_existing_config_stays_on_codex_and_strips_api_keys(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', SECRET)
    monkeypatch.setenv('CODEX_API_KEY', 'sk-codex-fixture')
    folder = project(tmp_path)
    root = tmp_path / 'data'
    host = Host(root, folder)
    assert 'executor' not in host.config['dots'][0]
    script = root / 'codex.py'
    script.write_text(
        'import os, sys\n'
        'assert "OPENAI_API_KEY" not in os.environ\n'
        'assert "CODEX_API_KEY" not in os.environ\n'
        'sys.stdin.read()\n'
        'print("{\\"type\\":\\"item.completed\\",\\"item\\":{\\"type\\":\\"agent_message\\",\\"text\\":\\"codex ok\\"}}")\n'
        'print("{\\"type\\":\\"turn.completed\\"}")\n')
    host.executable = [sys.executable, str(script)]
    host.run('project-summary')
    deadline = time.monotonic() + 5
    while host.job['status'] == 'running' and time.monotonic() < deadline:
        time.sleep(0.01)
    assert host.job['status'] == 'completed'
    assert host.job['result'] == 'codex ok'
    assert host.job['executor'] == 'codex'
    hidden(SECRET, json.dumps(host.job))


def test_agents_dot_does_not_launch_codex_and_redacts_persisted_output(tmp_path, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', SECRET)
    folder = project(tmp_path)
    root = tmp_path / 'data'
    host = Host(root, folder)
    host.executable = [sys.executable, '-c', 'raise SystemExit("codex should not run")']
    saved = json.loads(json.dumps(host.config))
    saved['dots'][0]['executor'] = 'agents'
    host.save(saved)

    def runner(agent, prompt, max_turns, run_config):
        assert [tool.name for tool in agent.tools] == ['list_workspace', 'read_workspace_file']
        assert run_config.tracing_disabled is True
        return type('Result', (), {'final_output': 'done ' + SECRET})()

    original = dotlet_agents.run_saved_task

    def wrapped(task, cancelled=None):
        return original(task, cancelled=cancelled, runner=runner, provider_factory=lambda **_kwargs: object())

    monkeypatch.setattr(dotlet_agents, 'run_saved_task', wrapped)
    host.run('project-summary')
    deadline = time.monotonic() + 5
    while host.job['status'] == 'running' and time.monotonic() < deadline:
        time.sleep(0.01)
    assert host.job['status'] == 'completed'
    assert host.job['executor'] == 'agents'
    hidden(SECRET, host.job['result'], host.job['error'], (root / 'runs.json').read_text())
    assert host.job['result'] == 'done [redacted]'


def test_cancel_discards_an_agents_result(tmp_path, monkeypatch):
    folder = project(tmp_path)
    host = Host(tmp_path / 'data', folder)
    saved = json.loads(json.dumps(host.config))
    saved['dots'][0]['executor'] = 'agents'
    host.save(saved)
    started = threading.Event()
    release = threading.Event()

    def slow(dot, cancelled=None):
        started.set()
        assert release.wait(2)
        return 'should not stick'

    monkeypatch.setattr(dotlet_agents, 'run_saved_task', slow)
    host.run('project-summary')
    assert started.wait(2)
    host.cancel()
    assert host.job['status'] == 'cancelling'
    with pytest.raises(ValueError, match='running or stopping'):
        host.run('project-summary')
    release.set()
    deadline = time.monotonic() + 5
    while host.job['status'] in ('running', 'cancelling') and time.monotonic() < deadline:
        time.sleep(0.01)
    assert host.job['status'] == 'cancelled'
    assert host.job['result'] != 'should not stick'


def test_cancelled_write_tool_does_not_create_a_file(tmp_path):
    folder = project(tmp_path)
    tools = dotlet_agents.build_tools(
        dot(folder, tools=['write']), lambda fn: fn, SECRET, cancelled=lambda: True)
    assert tools[0]('note.txt', 'nope') == 'Cancelled.'
    assert not (folder / 'note.txt').exists()


def test_host_starts_when_a_saved_workspace_is_missing(tmp_path):
    folder = project(tmp_path)
    root = tmp_path / 'data'
    host = Host(root, folder)
    missing = tmp_path / 'unplugged'
    config = json.loads(json.dumps(host.config))
    config['dots'][0]['workspace'] = str(missing)
    (root / 'dots.json').write_text(json.dumps(config))
    restored = Host(root, folder)
    assert restored.config['dots'][0]['workspace'] == str(missing)
    with pytest.raises(ValueError, match='Workspace'):
        restored.run('project-summary')
    with pytest.raises(ValueError, match='Workspace'):
        host.save(config)


def test_missing_agents_key_fails_without_invoking_codex(tmp_path, monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setattr(dotlet_agents, 'read_keychain', lambda: None)
    folder = project(tmp_path)
    host = Host(tmp_path / 'data', folder)
    host.executable = [sys.executable, '-c', 'raise SystemExit("codex should not run")']
    saved = json.loads(json.dumps(host.config))
    saved['dots'][0]['executor'] = 'agents'
    host.save(saved)
    host.run('project-summary')
    deadline = time.monotonic() + 5
    while host.job['status'] == 'running' and time.monotonic() < deadline:
        time.sleep(0.01)
    assert host.job['status'] == 'failed'
    assert 'API key' in host.job['error']
    assert 'codex should not run' not in host.job['error']


def test_companion_ui_can_select_an_executor():
    ui = Path(__file__).resolve().parents[1] / 'desktop-ui'
    html = (ui / 'index.html').read_text()
    script = (ui / 'app.js').read_text()
    assert 'id="executor"' in html
    assert 'OpenAI Agents SDK' in html
    assert 'value="codex"' in html
    assert 'executor' in script and 'old?.tools' in script
    needle = 'gpt-' + '5.4-mini'
    assert needle not in html and needle not in script
    assert 'Not affiliated with or endorsed by OpenAI' in html
