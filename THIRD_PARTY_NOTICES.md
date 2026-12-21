# Third-Party Notices

Track every bundled, vendored, or downloaded third-party component.

| Component | License | Source URL | Commit/Version | Usage Mode | Notes |
| --- | --- | --- | --- | --- | --- |
| Handy | MIT | https://github.com/cjpais/Handy | TBD | fork | Upstream remote: `cjpais/Handy` |
| Fazm Accessibility code | MIT | https://github.com/mediar-ai/fazm | TBD | vendor | Vendor only selected Accessibility-side helper code |
| Terminator | MIT | https://github.com/mediar-ai/terminator | TBD | dependency | `terminator-rs` on Windows path |
| llama.cpp | MIT | https://github.com/ggerganov/llama.cpp | TBD | dependency | Through Rust crate bridge |
| transcribe-rs | MIT | https://github.com/cjpais/transcribe-rs | TBD | dependency | SPDX MIT, verified against repo LICENSE and `Cargo.toml` (latest crate 0.3.12) |
| Parakeet TDT 0.6B v3 | CC-BY-4.0 | https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3 | model tag TBD | downloaded model | Credit NVIDIA in About screen |
| Qwen3 GGUF models | Apache-2.0 | model source TBD | model tag TBD | downloaded model | Never commit model weights |
| Ollama | MIT | https://github.com/ollama/ollama | 0.40.23 (Homebrew) | external runtime (Phase 0) | Installed by setup, not bundled; serves Qwen3 over an OpenAI-compatible API |
| Qwen3 4B Instruct 2507 (Ollama `qwen3:4b-instruct`) | Apache-2.0 | https://ollama.com/library/qwen3 | digest 0edcdef34593 | downloaded model (Phase 0) | Downloaded at setup, never committed |
| Handy (unmodified app) | MIT | https://github.com/cjpais/Handy | 0.10.3 | external app (Phase 0) | No fork in Phase 0; integration via its post-processing endpoint and documented transcription hook |
| dateparser | BSD-3-Clause | https://github.com/scrapinghub/dateparser | 1.5.1 | pip dependency (Phase 0) | Natural-language reminder times |
| pytest | MIT | https://github.com/pytest-dev/pytest | 9.2.0 | dev dependency (Phase 0) | Tests only |
| uv | MIT / Apache-2.0 | https://github.com/astral-sh/uv | system | setup tool (Phase 0) | Creates the Python 3.12 environment |
| mac-cua | Apache-2.0 | https://github.com/hyprcat/mac-cua | 362393e312de500597146b13b6f5a428462f6ce2 | bundled binary (`va-mac-cua`, PyInstaller, Python 3.13) | Modified: `third_party/mac-cua/patches/0001-skip-screenshots.patch` (`MAC_CUA_SCREENSHOTS=0` skips screenshots); LICENSE and SOURCE.md in `third_party/mac-cua/`, shipped in `Contents/Resources/licenses/mac-cua/` |

## Update Rules

- For vendored code, include `third_party/<name>/LICENSE`.
- For vendored code, include `third_party/<name>/SOURCE.md` with exact source URL and commit.
- Update this file in same PR that adds/changes third-party usage.
