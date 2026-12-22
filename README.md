<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="frontend/public/assets-ui/brand/mace-logo-light.svg">
    <img src="frontend/public/assets-ui/brand/mace-logo.svg" alt="MACE" width="420">
  </picture>
</p>

# MACE — Multi-Agent Context Engine

MACE is a local knowledge base that your AI agents share. You and your agents add documents, web pages and notes; MACE turns them into a cited Markdown wiki, organised by project, that people can browse and agents such as Claude Code, Claude Desktop and Codex read through MCP.

[![CI](https://github.com/mhl42/mace/actions/workflows/ci.yml/badge.svg)](https://github.com/mhl42/mace/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/mhl42/mace)](https://github.com/mhl42/mace/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

<p align="center"><img src="docs/images/workspace.png" alt="A MACE project: a cited page on the release process, with its topic folders, evidence status and sources" width="900"></p>

## Features

- **One knowledge base for every agent.** Agents search, read and add knowledge over MCP, so context carries from one tool to the next instead of being pasted into each.
- **Sources in, cited pages out.** Drop in PDFs, Office files, XBRL, web pages or text. A model of your choice (OpenAI, Claude, or a local server such as LM Studio or Ollama) writes pages in which every claim cites its source.
- **You stay in control.** Agent changes and risky updates wait in **Reviews**; pages you edit are protected; every page keeps its history.
- **Plain, portable files.** Each project is a folder of Markdown in the [Open Knowledge Format](https://github.com/GoogleCloudPlatform/open-knowledge-format), with search, a graph view and import and export.
- **Local and private by design.** Runs on your computer, gives each agent connection its own permissions and projects, converts files in a sandbox, and keeps confidential documents in encrypted vaults.

## Contributors

MACE is built by these people.

<table>
  <tr>
    <td align="center">
      <a href="https://github.com/christianvari"><img src="https://github.com/christianvari.png?size=160" width="80" height="80" alt=""><br><b>Christian Vari</b></a><br>
      <a href="https://github.com/mhl42/mace/commits?author=christianvari">@christianvari</a>
    </td>
    <td align="center">
      <a href="https://github.com/MarioPoneder"><img src="https://github.com/MarioPoneder.png?size=160" width="80" height="80" alt=""><br><b>Mario Poneder</b></a><br>
      <a href="https://github.com/mhl42/mace/commits?author=MarioPoneder">@MarioPoneder</a>
    </td>
    <td align="center">
      <a href="https://github.com/stbeyer"><img src="https://github.com/stbeyer.png?size=160" width="80" height="80" alt=""><br><b>Stefan Beyer</b></a><br>
      <a href="https://github.com/mhl42/mace/commits?author=stbeyer">@stbeyer</a>
    </td>
  </tr>
</table>

The [contributors page](https://github.com/mhl42/mace/graphs/contributors) has every commit.

## Quick start

Linux or macOS with Python 3.11 or later. Tesseract is needed for OCR of scans and images.

```bash
# macOS:          brew install python@3.14 tesseract   (then use python3.14 below)
# Ubuntu/Debian:  sudo apt-get install python3-venv tesseract-ocr tesseract-ocr-eng libseccomp2
VERSION=0.5.3
URL=https://github.com/mhl42/mace/releases/download/v$VERSION
python3 -m venv ~/.local/share/mace-app
~/.local/share/mace-app/bin/pip install --require-hashes -r "$URL/requirements.lock"
~/.local/share/mace-app/bin/pip install --no-deps "$URL/mace_local-$VERSION-py3-none-any.whl"
~/.local/share/mace-app/bin/mace serve
```

1. Open <http://127.0.0.1:7820> and enter the pairing code that `mace serve` prints.
2. In **Settings & agents**, choose a model provider for synthesis. Reading, search and editing work without one.
3. Create a project and add a document under **Add knowledge**.
4. Connect an agent. In Claude Code:

   ```text
   /plugin marketplace add mhl42/mace
   /plugin install mace@mace
   ```

   Other clients connect to `http://127.0.0.1:7820/mcp`; see [Connect agents](docs/guides/connect-agents.md).

To start MACE at login, run `~/.local/share/mace-app/bin/mace install-service --start`. The [install guide](docs/get-started/install.md) covers the details, building from source and upgrades.

## Documentation

| | |
|---|---|
| **Get started** | [Install](docs/get-started/install.md) · [Your first project](docs/get-started/first-project.md) |
| **Guides** | [Connect agents](docs/guides/connect-agents.md) · [Remote access](docs/guides/remote-access.md) · [Add knowledge](docs/guides/add-knowledge.md) · [Reviews](docs/guides/reviews.md) · [Vaults](docs/guides/vaults.md) · [Backups and upgrades](docs/guides/backups-and-upgrades.md) · [Troubleshooting](docs/guides/troubleshooting.md) |
| **Reference** | [MCP tools](docs/reference/mcp-tools.md) · [Configuration](docs/reference/configuration.md) · [Limits](docs/reference/limits.md) · [Errors](docs/reference/errors.md) |
| **Concepts** | [How MACE works](docs/concepts/how-it-works.md) · [Pages](docs/concepts/pages.md) · [Security](docs/concepts/security.md) · [Architecture](docs/concepts/architecture.md) |

All pages are listed in the [documentation index](docs/README.md). The design decisions are in the [specification](spec.md).

## Contributing

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md). Report security issues privately as described in [SECURITY.md](SECURITY.md). Changes are listed in the [changelog](CHANGELOG.md).

## License

Copyright (c) 2026 [Mostly Harmless](https://mhl42.ai). Licensed under the [MIT License](LICENSE).
