# OpenDotlet architecture

## Running today: offline gallery

```mermaid
flowchart LR
    Sources[Source PNG atlases] --> Export[Python exporter and validation]
    Export --> Data[RGB565 frames and LVGL descriptors]
    Data --> Build[ESP-IDF firmware build]
    Build --> Device[ESP32-S3 round display]
    Touch[Touch and USB serial] --> Device
```

The exporter prepares 28 full-screen 412 × 412 frames. ESP-IDF embeds them in the application. LVGL renders the selected frame and the matching Waveshare drivers handle display, touch and power control. The board needs no network or API credential for this mode.

## Companion: one sticker, one saved task

The keypad companion in `companion/` binds each sticker to a saved prompt and a project folder. A press runs that one task. The dot’s `executor` chooses the runner:

- `codex`, also used when `executor` is omitted, runs the local Codex CLI with `--sandbox read-only`. The child process does not receive `OPENAI_API_KEY` or `CODEX_API_KEY`.
- `agents` builds one agent with the OpenAI Agents SDK and runs it with `Runner.run_sync`. The model comes from the dot, otherwise `OPEN_DOTLET_MODEL`, otherwise `DEFAULT_MODEL` in `companion/tools/dotlet_agents.py`. That constant matches `OpenAIDefaults.model` in the Mac app. The API key comes from `OPENAI_API_KEY` or the OS keychain item `com.heysalad.opendotlet.openai` / `api-key`. It is passed into the SDK client and is not written to logs, the UI, or run history.

By default the agent can list and read files inside the saved project folder, and it does not follow symlinks out of that folder. Shell and write tools are added only when that dot’s `tools` list includes `shell` or `write`. Tracing for the run is disabled. The signed 0.6.0-alpha.2 downloads are the Codex path only.

This is an independent HeySalad project. Using the published SDK with your own API key is not an OpenAI affiliation or endorsement.

## Planned: broader physical agent interface

The following components remain a design plan. They are not what the companion runs today:

```mermaid
flowchart TD
    UI[Setup UI: devices, profiles, previews and usage] --> Gateway[Trusted companion or gateway]
    Device[Dotlet: display, touch and validated audio] <-->|Device-scoped state, audio and artwork| Gateway
    Gateway --> Live[OpenAI GPT-Live]
    Live --> Decisions[Decisions: bounded actions and reactions]
    Gateway --> Images[Images: appearance generation and editing]
    Gateway --> Tools[Responses and explicitly authorized tools]
    Gateway --> Records[Device, session, task and asset records]
```

The three required integration tracks are **live voice, Decisions and Images**. The companion owns the long-lived OpenAI project credential, pairing, authorization and session routing. A Dotlet receives its own scoped identity. Physical devices, logical agent profiles, conversations and background tasks remain separate objects.

The first proposed end-to-end interaction is a spoken appearance request, a bounded decision, generated artwork, a reviewed/exported asset and a confirmed physical display. Ordinary reactions use cached assets. Model-selected expression is distinct from observed microphone/playback/network state.

No backend framework, hosting vendor or database has been selected for implementation here. A local companion is the proposed first path. A multi-user hosted service would require separate design and testing.

## Cookbook direction

The proposed contribution is a focused, reproducible guide/reference implementation built around current OpenAI APIs, physical behavior and measurements. OpenDotlet has not been accepted into the Cookbook. [ElatoAI's accepted ESP32 guide](https://github.com/openai/openai-cookbook/pull/1808) is prior art; its broader application remains independently maintained.

See the [roadmap](ROADMAP.md) for milestones and the [current contribution process](https://github.com/openai/openai-cookbook/blob/main/CONTRIBUTING.md) before preparing a submission.
