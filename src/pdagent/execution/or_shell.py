"""Checkpoint-bound persistent OpenROAD Tcl inspection shell for pdagent v0.9."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import time
import uuid
from typing import Any

from pdagent.checkpoints.ledger import CheckpointRecord
from pdagent.execution.orfs_backend import sha256_file
from pdagent.execution.stage_catalog import OPENROAD_BIN

VALID_MODES = frozenset({"READ_ONLY", "SANDBOX", "EXPERT_RAW_TCL"})

# Strict command allowlist for READ_ONLY interactive inspection queries.
# Commands must either be explicitly listed here or match _READ_ONLY_CMD_RE (report_*, get_*, all_*).
READ_ONLY_COMMANDS: frozenset[str] = frozenset({
    "report_wns",
    "report_tns",
    "report_worst_slack",
    "report_checks",
    "report_design_area",
    "report_power",
    "report_clock_skew",
    "report_clock_min_period",
    "report_floating_nets",
    "all_clocks",
    "all_inputs",
    "all_outputs",
    "all_registers",
    "check_placement",
    "ord::openroad_version",
})

_READ_ONLY_CMD_RE = re.compile(r"^(?:report|get|all)_[a-z][a-z0-9_]*$")
_FORBIDDEN_META_RE = re.compile(r"[><|;$\[\]`\n\r\\\"\x00{}]")
_FORBIDDEN_KEYWORDS: frozenset[str] = frozenset({
    "eval",
    "uplevel",
    "puts",
    "exec",
    "source",
    "file",
    "open",
    "close",
    "socket",
    "load",
    "interp",
    "rename",
    "proc",
    "set",
    "unset",
    "write_db",
    "write_def",
    "write_sdc",
    "exit",
})
_SAFE_ARG_RE = re.compile(r"^[A-Za-z0-9_.:/*+-]+$")


def validate_readonly_query(cmd: str) -> str:
    """Ensure a user/agent READ_ONLY console query is a single allowlisted inspection command."""
    if not isinstance(cmd, str):
        raise ValueError("Tcl query must be a string.")
    stripped = cmd.strip()
    if not stripped:
        raise ValueError("Empty Tcl query.")
    if _FORBIDDEN_META_RE.search(stripped):
        raise PermissionError(f"Blocked forbidden Tcl metacharacter/redirection in READ_ONLY mode: {stripped!r}")

    tokens = stripped.split()
    head = tokens[0]
    if head in _FORBIDDEN_KEYWORDS:
        raise PermissionError(f"Blocked forbidden Tcl command {head!r} in READ_ONLY mode.")
    if head not in READ_ONLY_COMMANDS and not _READ_ONLY_CMD_RE.match(head):
        raise PermissionError(
            f"Command {head!r} is not allowed in READ_ONLY mode. Allowed: report_*, get_*, all_*, or {sorted(READ_ONLY_COMMANDS)}"
        )

    for tok in tokens[1:]:
        if tok in _FORBIDDEN_KEYWORDS:
            raise PermissionError(f"Blocked forbidden Tcl keyword {tok!r} in READ_ONLY mode.")
        if not _SAFE_ARG_RE.match(tok):
            raise PermissionError(f"Blocked unsafe Tcl argument token {tok!r} in READ_ONLY mode.")

    return stripped


@dataclass(frozen=True)
class ShellResult:
    ok: bool
    command: str
    stdout: str
    error: str | None
    duration_s: float
    checkpoint_id: str | None
    checkpoint_sha256: str | None
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class OpenROADShell:
    """Persistent `openroad -no_init` inspector bound to an immutable checkpoint."""

    def __init__(
        self,
        *,
        openroad_bin: Path = OPENROAD_BIN,
        access_mode: str = "READ_ONLY",
        allow_expert_raw_tcl: bool = False,
        max_output_bytes: int = 256_000,
    ) -> None:
        if access_mode not in VALID_MODES:
            raise ValueError(f"Invalid access_mode: {access_mode!r}")
        if access_mode == "EXPERT_RAW_TCL" and not allow_expert_raw_tcl:
            raise PermissionError("EXPERT_RAW_TCL mode is disabled by default and requires explicit authorization.")
        self.openroad_bin = Path(openroad_bin)
        self.access_mode = access_mode
        self.allow_expert_raw_tcl = allow_expert_raw_tcl
        self.max_output_bytes = max_output_bytes

        self.shell_id = f"shell_{uuid.uuid4().hex[:8]}"
        self.loaded_checkpoint_id: str | None = None
        self.loaded_checkpoint_sha256: str | None = None
        self.is_stale: bool = False
        self._proc: subprocess.Popen[str] | None = None

    def status(self) -> dict[str, Any]:
        return {
            "shell_id": self.shell_id,
            "alive": self.is_alive(),
            "loaded_checkpoint_id": self.loaded_checkpoint_id,
            "loaded_checkpoint_sha256": self.loaded_checkpoint_sha256,
            "access_mode": self.access_mode,
            "is_stale": self.is_stale,
        }

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        if self.is_alive():
            return
        if not self.openroad_bin.is_file():
            raise FileNotFoundError(f"OpenROAD binary not found: {self.openroad_bin}")
        self._proc = subprocess.Popen(
            [str(self.openroad_bin), "-no_init"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            shell=False,
            start_new_session=True,
        )

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        self.loaded_checkpoint_id = None
        self.loaded_checkpoint_sha256 = None
        self.is_stale = False
        if proc is None:
            return
        try:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=3)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        finally:
            if proc.stdin:
                proc.stdin.close()
            if proc.stdout:
                proc.stdout.close()

    def mark_stale_if_changed(self, checkpoint_id: str | None, odb_sha256: str | None) -> bool:
        """Mark shell stale if canonical checkpoint no longer matches loaded snapshot."""
        if self.loaded_checkpoint_id is None:
            return False
        if self.loaded_checkpoint_id != checkpoint_id or self.loaded_checkpoint_sha256 != odb_sha256:
            self.is_stale = True
        return self.is_stale

    def _exec_internal(self, tcl_body: str, *, timeout_s: float = 15.0) -> ShellResult:
        self.start()
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        token = f"__PD_DONE_{uuid.uuid4().hex[:10]}__"
        err_prefix = "__PD_ERR__"
        wrapped = (
            f"if {{[catch {{\n{tcl_body}\n}} __pd_err]}} {{ puts \"{err_prefix}$__pd_err\" }}\n"
            f"puts \"{token}\"\nflush stdout\n"
        )
        t0 = time.monotonic()
        try:
            self._proc.stdin.write(wrapped)
            self._proc.stdin.flush()
        except BrokenPipeError:
            self.close()
            return ShellResult(False, tcl_body, "", "OpenROAD process pipe closed.", 0.0, self.loaded_checkpoint_id, self.loaded_checkpoint_sha256)

        lines: list[str] = []
        total_bytes = 0
        truncated = False
        tcl_error: str | None = None
        fd = self._proc.stdout.fileno()
        deadline = t0 + timeout_s

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.close()
                return ShellResult(
                    False, tcl_body, "".join(lines), f"OpenROAD shell timed out after {timeout_s}s (process restarted).",
                    round(time.monotonic() - t0, 3), self.loaded_checkpoint_id, self.loaded_checkpoint_sha256, truncated
                )
            ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
            if not ready:
                if self._proc.poll() is not None:
                    self.close()
                    return ShellResult(
                        False, tcl_body, "".join(lines), "OpenROAD shell exited unexpectedly.",
                        round(time.monotonic() - t0, 3), self.loaded_checkpoint_id, self.loaded_checkpoint_sha256, truncated
                    )
                continue
            line = self._proc.stdout.readline()
            if not line:
                self.close()
                return ShellResult(
                    False, tcl_body, "".join(lines), "OpenROAD shell reached EOF before sentinel.",
                    round(time.monotonic() - t0, 3), self.loaded_checkpoint_id, self.loaded_checkpoint_sha256, truncated
                )
            if line.strip() == token:
                break
            if line.startswith(err_prefix):
                tcl_error = line[len(err_prefix):].strip()
                continue
            if total_bytes < self.max_output_bytes:
                lines.append(line)
                total_bytes += len(line.encode("utf-8"))
            else:
                truncated = True

        return ShellResult(
            ok=(tcl_error is None),
            command=tcl_body,
            stdout="".join(lines).strip(),
            error=tcl_error,
            duration_s=round(time.monotonic() - t0, 3),
            checkpoint_id=self.loaded_checkpoint_id,
            checkpoint_sha256=self.loaded_checkpoint_sha256,
            truncated=truncated,
        )

    def load_checkpoint(self, checkpoint: CheckpointRecord, *, timeout_s: float = 30.0) -> ShellResult:
        """Verify checkpoint SHA256 on disk, restart cleanly, and load ODB + matching SDC."""
        actual_sha = sha256_file(Path(checkpoint.odb_path))
        if actual_sha != checkpoint.odb_sha256:
            raise ValueError(f"Checkpoint {checkpoint.checkpoint_id} ODB hash mismatch on disk.")
        self.close()
        self.start()
        tcl_lines: list[str] = []
        lib_dir = Path("/OpenROAD-flow-scripts/flow/platforms") / checkpoint.platform / "lib"
        if lib_dir.is_dir():
            from pdagent.metrics import ordered_liberty_files
            for lib_file in ordered_liberty_files(lib_dir):
                tcl_lines.append(f"read_liberty {{{lib_file}}}")
        tcl_lines.append(f"read_db {{{checkpoint.odb_path}}}")
        if checkpoint.sdc_path and Path(checkpoint.sdc_path).is_file():
            tcl_lines.append(f"read_sdc {{{checkpoint.sdc_path}}}")
        res = self._exec_internal("\n".join(tcl_lines), timeout_s=timeout_s)
        if res.ok:
            self.loaded_checkpoint_id = checkpoint.checkpoint_id
            self.loaded_checkpoint_sha256 = checkpoint.odb_sha256
            self.is_stale = False
            return ShellResult(
                True, res.command, res.stdout, None, res.duration_s,
                self.loaded_checkpoint_id, self.loaded_checkpoint_sha256, res.truncated
            )
        return res

    def query(self, command: str, *, timeout_s: float = 15.0) -> ShellResult:
        """Execute a validated READ_ONLY inspection command against the loaded checkpoint."""
        if self.is_stale:
            raise RuntimeError(
                f"Shell {self.shell_id} is stale (loaded {self.loaded_checkpoint_id}); reload current checkpoint first."
            )
        if self.access_mode == "READ_ONLY":
            safe_cmd = validate_readonly_query(command)
            return self._exec_internal(safe_cmd, timeout_s=timeout_s)
        if self.access_mode == "EXPERT_RAW_TCL" and self.allow_expert_raw_tcl:
            return self._exec_internal(command, timeout_s=timeout_s)
        raise PermissionError(f"Unsupported query in access_mode={self.access_mode!r}")

    def inspect_timing_summary(self) -> ShellResult:
        """Verified internal read-only timing report helper."""
        if self.is_stale:
            raise RuntimeError(f"Shell {self.shell_id} is stale; reload checkpoint first.")
        return self._exec_internal("report_wns\nreport_tns\nreport_design_area", timeout_s=15.0)
