"""Generate systemd --user timer & cron templates for incremental local updates."""

from __future__ import annotations

from pathlib import Path
import shutil


def render_systemd_units(vault_dir: Path, knowme_bin: str | None = None) -> dict[str, str]:
    """Return `knowme-forge.service` and `knowme-forge.timer` unit file contents."""
    exe = knowme_bin or shutil.which("knowme") or "%h/.local/bin/knowme"

    service = f"""[Unit]
Description=KnowMe Forge weekly incremental WeChat ingest, scrub, stats & batch refresh
After=default.target

[Service]
Type=oneshot
Environment=KNOWME_VAULT_DIR={vault_dir}
ExecStart=/bin/bash -lc '"{exe}" ingest --source wxkit && "{exe}" scrub && "{exe}" stats && "{exe}" batch'
UMask=0077
"""

    timer = """[Unit]
Description=Run KnowMe Forge incremental refresh every Sunday at 21:00

[Timer]
OnCalendar=Sun *-*-* 21:00:00
Persistent=true
RandomizedDelaySec=10m

[Install]
WantedBy=timers.target
"""

    cron = (
        f"0 21 * * 0 KNOWME_VAULT_DIR=\"{vault_dir}\" "
        f"\"{exe}\" ingest --source wxkit && \"{exe}\" scrub && \"{exe}\" stats && \"{exe}\" batch"
    )
    return {"service": service, "timer": timer, "cron": cron}
