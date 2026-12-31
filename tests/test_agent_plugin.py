"""The agent plugins in plugins/: manifests that load, and skills that name real MACE tools."""

import json
import re
from pathlib import Path

from mace import __version__
from mace.mcp_server import build_mcp

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "mace"
MESSAGES = ROOT / "plugins" / "mace-messages"
MANIFESTS = [
    ROOT / ".claude-plugin" / "marketplace.json",
    ROOT / ".agents" / "plugins" / "marketplace.json",
    PLUGIN / ".claude-plugin" / "plugin.json",
    PLUGIN / ".codex-plugin" / "plugin.json",
]


def test_manifests_parse_and_carry_the_release_version():
    data = {path.name + str(path.parent.name): json.loads(path.read_text()) for path in MANIFESTS}
    claude = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    codex = json.loads((PLUGIN / ".codex-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert len(data) == len(MANIFESTS)
    # A release bumps these with the package, or installed plugins never see an update.
    assert claude["version"] == codex["version"] == __version__
    assert market["metadata"]["version"] == __version__
    assert [(p["name"], p["version"]) for p in market["plugins"]] == [
        ("mace", __version__),
        ("mace-messages", __version__),
    ]
    for client in ("claude", "codex"):
        assert (
            json.loads((MESSAGES / f".{client}-plugin" / "plugin.json").read_text())["version"] == __version__
        )
    # Generic: the address is the user's, asked at install, with the local default.
    assert claude["mcpServers"]["mace"]["url"] == "${user_config.mace_url}"
    assert claude["userConfig"]["mace_url"]["default"] == "http://127.0.0.1:7820/mcp"


def test_skills_have_front_matter_and_name_only_real_tools():
    tools = {tool.name for tool in build_mcp(service=None)._tool_manager.list_tools()}
    skills = sorted([*PLUGIN.glob("skills/*/SKILL.md"), *MESSAGES.glob("skills/*/SKILL.md")])
    assert len(skills) >= 5
    for path in skills:
        text = path.read_text()
        head = re.match(r"---\nname: (\S+)\ndescription: (.+)\n---\n", text)
        assert head, path
        assert head.group(1) == path.parent.name
        assert len(head.group(2)) <= 1024
        # Every `snake_case` name followed by nothing but a backtick is meant as a tool.
        named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", text))
        not_tools = {
            "upload_url",
            "include_inactive",
            "idempotency_key",
            "expected_revision",
            "last_actor",
            "user_config",
            "needs_review",
            # patch_page operations and read_page parameters
            "max_tokens",
            "outline_only",
            "old_text",
            "insert_before",
            "insert_after",
            "replace_section",
            "set_front_matter",
            # propose_page_deprecate and search/get_context results
            "replaced_by",
            "out_of_date",
            # open_inbox
            "wake_url",
        }
        assert named - not_tools <= tools, (path.name, sorted(named - not_tools - tools))
