"""Configuration management and vault isolation guards.

Key security invariant:
- The private vault directory (raw exports, scrubbed text, alias map, facts)
  MUST reside outside any Git repository by default and have 0o700 permissions.
- All files written to the vault use 0o600 permissions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import secrets
import stat
import tomllib
from typing import Any

DEFAULT_PRIVACY_PROFILE = "strict"
VALID_PRIVACY_PROFILES = ("strict", "balanced", "payment-only")


class VaultSecurityError(RuntimeError):
    """Raised when a vault path violates isolation or permission invariants."""


@dataclass
class KnowMeConfig:
    """Runtime configuration stored in <vault_dir>/config.toml (never in git!)."""

    vault_dir: Path
    skill_dir: Path
    privacy_profile: str = DEFAULT_PRIVACY_PROFILE
    auto_approve_public: bool = True
    require_review_personal: bool = True
    block_sensitive_render: bool = True  # Hard invariant; always enforced
    wxkit_bin: str = "wxkit"
    wxid: str = ""
    include_groups: bool = True
    include_moments: bool = True
    include_favorites: bool = True
    include_articles: bool = True
    self_only_in_batches: bool = False
    excluded_chats: list[str] = field(default_factory=list)
    stale_after_days: int = 180
    archive_after_days: int = 365
    alias_salt: str = ""
    allow_inside_git: bool = False

    @property
    def raw_dir(self) -> Path:
        return self.vault_dir / "raw"

    @property
    def scrubbed_dir(self) -> Path:
        return self.vault_dir / "scrubbed"

    @property
    def batches_dir(self) -> Path:
        return self.vault_dir / "batches"

    @property
    def backups_dir(self) -> Path:
        return self.vault_dir / "backups"

    @property
    def config_path(self) -> Path:
        return self.vault_dir / "config.toml"

    @property
    def cursor_path(self) -> Path:
        return self.vault_dir / "cursor.json"

    @property
    def alias_map_path(self) -> Path:
        return self.vault_dir / "alias_map.json"

    @property
    def facts_path(self) -> Path:
        return self.vault_dir / "facts.jsonl"

    @property
    def review_path(self) -> Path:
        return self.vault_dir / "review.md"

    @property
    def stats_path(self) -> Path:
        return self.vault_dir / "stats.json"

    @property
    def scrub_report_path(self) -> Path:
        return self.vault_dir / "scrub_report.json"

    @property
    def changelog_path(self) -> Path:
        return self.vault_dir / "changelog.md"

    @property
    def entity_map_path(self) -> Path:
        return self.vault_dir / "entity_map.json"

    @property
    def relationships_path(self) -> Path:
        return self.vault_dir / "relationships.jsonl"

    @property
    def relationships_stats_path(self) -> Path:
        return self.vault_dir / "relationships_stats.json"

    @property
    def browser_dir(self) -> Path:
        return self.vault_dir / "browser"

    @property
    def bookmarks_clean_path(self) -> Path:
        return self.browser_dir / "bookmarks_clean.json"

    @property
    def account_directory_path(self) -> Path:
        return self.browser_dir / "account_directory.json"

    @property
    def hygiene_report_path(self) -> Path:
        return self.browser_dir / "hygiene_report.json"

    @property
    def session_inventory_path(self) -> Path:
        return self.browser_dir / "session_inventory.json"


def default_vault_dir() -> Path:
    env_override = os.environ.get("KNOWME_VAULT_DIR") or os.environ.get("KNOWME_HOME")
    if env_override:
        return Path(env_override).expanduser().resolve()
    xdg_data = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")
    return (base / "knowme-forge").resolve()


def default_skill_dir() -> Path:
    env_override = os.environ.get("KNOWME_SKILL_DIR")
    if env_override:
        return Path(env_override).expanduser().resolve()
    return (Path.home() / ".agents" / "skills" / "know-me").resolve()


def find_enclosing_git_root(path: Path) -> Path | None:
    """Return the enclosing Git repository root if `path` is inside one, else None."""
    current = path.expanduser().resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def assert_vault_safe(vault_dir: Path, allow_inside_git: bool = False) -> None:
    """Refuse to place private WeChat vault inside a Git repository."""
    if not allow_inside_git:
        git_root = find_enclosing_git_root(vault_dir)
        if git_root is not None:
            raise VaultSecurityError(
                f"Refusing to place private vault '{vault_dir}' inside Git repository '{git_root}'. "
                "Store private chat data outside Git repos (e.g. ~/.local/share/knowme-forge) "
                "to guarantee zero accidental leaks. Pass --allow-inside-git only for isolated tests."
            )


def ensure_private_dir(path: Path) -> None:
    """Create directory with owner-only 0o700 permissions on POSIX."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, 0o700)


def write_private_text(path: Path, text: str) -> None:
    """Atomically write a file with owner-only 0o600 permissions."""
    ensure_private_dir(path.parent)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    mode = 0o600 if os.name == "posix" else 0o666
    fd = os.open(tmp_path, flags, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    if os.name == "posix":
        os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)


def check_dir_mode_private(path: Path) -> bool:
    """Return True if POSIX directory has no group/other permissions (0o700)."""
    if os.name != "posix" or not path.exists():
        return True
    mode = stat.S_IMODE(path.stat().st_mode)
    return (mode & 0o077) == 0


def _toml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _toml_list(items: list[str]) -> str:
    return "[" + ", ".join(_toml_quote(x) for x in items) + "]"


def save_config(cfg: KnowMeConfig) -> Path:
    """Write KnowMeConfig to `<vault_dir>/config.toml` with 0o600 permissions."""
    assert_vault_safe(cfg.vault_dir, allow_inside_git=cfg.allow_inside_git)
    ensure_private_dir(cfg.vault_dir)
    if not cfg.alias_salt:
        cfg.alias_salt = secrets.token_hex(16)

    content = f"""# KnowMe Forge local private configuration (mode 0600, NEVER commit to Git)
[paths]
skill_dir = {_toml_quote(str(cfg.skill_dir))}

[privacy]
# Supported profiles: "strict" | "balanced" | "payment-only"
profile = {_toml_quote(cfg.privacy_profile)}
auto_approve_public = {"true" if cfg.auto_approve_public else "false"}
require_review_personal = {"true" if cfg.require_review_personal else "false"}
# Sensitive facts are ALWAYS blocked from rendering into the KnowMe skill.
block_sensitive_render = true
self_only_in_batches = {"true" if cfg.self_only_in_batches else "false"}
excluded_chats = {_toml_list(cfg.excluded_chats)}
alias_salt = {_toml_quote(cfg.alias_salt)}

[source]
wxkit_bin = {_toml_quote(cfg.wxkit_bin)}
wxid = {_toml_quote(cfg.wxid)}
include_groups = {"true" if cfg.include_groups else "false"}
include_moments = {"true" if cfg.include_moments else "false"}
include_favorites = {"true" if cfg.include_favorites else "false"}
include_articles = {"true" if cfg.include_articles else "false"}

[lifecycle]
stale_after_days = {cfg.stale_after_days}
archive_after_days = {cfg.archive_after_days}
"""
    write_private_text(cfg.config_path, content)
    return cfg.config_path


def load_config(
    vault_dir: Path | None = None,
    *,
    allow_inside_git: bool = False,
) -> KnowMeConfig:
    """Load config from `<vault_dir>/config.toml`, falling back to safe defaults."""
    resolved_vault = (vault_dir or default_vault_dir()).expanduser().resolve()
    assert_vault_safe(resolved_vault, allow_inside_git=allow_inside_git)
    cfg_path = resolved_vault / "config.toml"

    if not cfg_path.exists():
        return KnowMeConfig(
            vault_dir=resolved_vault,
            skill_dir=default_skill_dir(),
            allow_inside_git=allow_inside_git,
        )

    raw: dict[str, Any] = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    paths = raw.get("paths", {})
    privacy = raw.get("privacy", {})
    source = raw.get("source", {})
    lifecycle = raw.get("lifecycle", {})

    profile = str(privacy.get("profile", DEFAULT_PRIVACY_PROFILE))
    if profile not in VALID_PRIVACY_PROFILES:
        raise ValueError(
            f"Unsupported privacy.profile '{profile}'; expected one of {VALID_PRIVACY_PROFILES}"
        )

    skill_dir_str = paths.get("skill_dir")
    skill_dir = (
        Path(skill_dir_str).expanduser().resolve() if skill_dir_str else default_skill_dir()
    )

    return KnowMeConfig(
        vault_dir=resolved_vault,
        skill_dir=skill_dir,
        privacy_profile=profile,
        auto_approve_public=bool(privacy.get("auto_approve_public", True)),
        require_review_personal=bool(privacy.get("require_review_personal", True)),
        block_sensitive_render=True,  # Hard-enforced regardless of config file edits
        wxkit_bin=str(source.get("wxkit_bin", "wxkit")),
        wxid=str(source.get("wxid", "")),
        include_groups=bool(source.get("include_groups", True)),
        include_moments=bool(source.get("include_moments", True)),
        include_favorites=bool(source.get("include_favorites", True)),
        include_articles=bool(source.get("include_articles", True)),
        self_only_in_batches=bool(privacy.get("self_only_in_batches", False)),
        excluded_chats=[str(x) for x in privacy.get("excluded_chats", [])],
        stale_after_days=int(lifecycle.get("stale_after_days", 180)),
        archive_after_days=int(lifecycle.get("archive_after_days", 365)),
        alias_salt=str(privacy.get("alias_salt", "")),
        allow_inside_git=allow_inside_git,
    )
