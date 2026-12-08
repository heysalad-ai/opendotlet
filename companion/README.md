# Open.Dotlet companion alpha

Standalone saved-task companion for Mac and Windows. See [setup and release limits](docs/releases/ALPHA-README.md). The existing gallery and firmware history at the repository root is preserved.

Build on the target platform: `python -m pip install -r requirements-build.txt`, then `python scripts/package-alpha.py --output /path/to/fresh/output`. macOS also needs Xcode Command Line Tools; pass `--identity` for a Developer ID build.

Run `python -m pip install -r requirements-test.txt` and `python -m pytest tools/tests -q`. On Mac also run `swift test --package-path macOS`.

## Codex task or Agents SDK agent

Each sticker keeps its face. The saved dot decides what a press runs.

- Omit `executor`, or set it to `codex`, and the host runs `codex exec --sandbox read-only`. That child process does not receive `OPENAI_API_KEY` or `CODEX_API_KEY`. This is the default, and it is what the 0.6.0-alpha.2 downloads do.
- Set `executor` to `agents` and the host builds one agent with the official `openai-agents` SDK (`Agent`, `Runner.run_sync`, `OpenAIProvider`). Install that stack with `python -m pip install -r requirements.txt`.

The API key is `OPENAI_API_KEY` if that variable is a single token, otherwise the OS keychain item `com.heysalad.opendotlet.openai` / `api-key` (the same item the Mac app saves). The key is passed to the SDK client and is not printed, logged, or stored in run history. Tracing for the run is disabled.

The model is the dot’s `model`, otherwise `OPEN_DOTLET_MODEL`, otherwise `DEFAULT_MODEL` in `tools/dotlet_agents.py` (kept aligned with `OpenAIDefaults.model`). The current default is `gpt-5.4-mini`.

Default tools list and read files inside the saved project folder and refuse paths that leave it or follow a symlink. `tools` may include `shell` or `write` to add those tools. They are off unless listed. A configured shell runs as the local user with the API key variables removed; it is not a sandbox.

In the local window, choose **OpenAI Agents SDK** on a sticker and save. Existing configs with no `executor` field stay on Codex.

This uses OpenAI’s published SDK with your own API account. Open.Dotlet is an independent HeySalad project and is not endorsed by OpenAI.
