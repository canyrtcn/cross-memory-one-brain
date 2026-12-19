"""Read and edit the inference settings of the selected vault's archive job."""
from __future__ import annotations

from dataclasses import dataclass
from argparse import ArgumentTypeError
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import Queue, ReviewError, filesafe, read_private, replace_private
from . import setup_cli as setup
from .desktop.clients import Client
from .desktop.connections import Configuration, locate_connection
from .guarded_review import GuardedReview


ROOT = Path(__file__).resolve().parents[1]
CAPABILITY = "distribution/archive-reader/maintenance-model.json"
PREFERENCE = "scripts/n15recur-model.json"
AGY_MODEL = re.compile(r"gemini-[a-z0-9]+(?:-[a-z0-9]+)*-(high|xhigh)\Z")


@dataclass(frozen=True)
class ArchiveModel:
    backend: str
    model: str = ""
    provider: str = ""
    effort: str = ""
    revision: str = ""
    job_id: str = ""
    options: tuple[str, ...] = ()


def _identifier(value: str) -> str:
    if not value:
        return ""
    try:
        return setup.parse_inference_choice(value)
    except ArgumentTypeError as error:
        raise ReviewError("Use a valid provider or model identifier.") from error


def _guarded_settings(vault: Path, profile: Path, root: Path) -> ArchiveModel | None:
    guard = GuardedReview(Queue(vault), profile)
    binding = guard.binding()
    if binding is None:
        return None
    raw = read_private(root / CAPABILITY)
    if raw is None:
        return ArchiveModel("unsupported")
    manifest = json.loads(read_private(root / "distribution/manifest.json") or b"{}")
    if manifest.get("files", {}).get(CAPABILITY) != sha256(raw).hexdigest():
        raise ReviewError("The archive model settings need a verified provider update.")
    cap = json.loads(raw)
    approved = json.loads(read_private(profile / GuardedReview.MANIFEST) or b"{}")
    launch = json.loads(read_private(profile / GuardedReview.LAUNCH) or b"{}")
    requirements = cap.get("requires")
    if (cap.get("protocol") != "cm1b.guarded-maintenance-model.v1" or not isinstance(requirements, dict)
            or not requirements or any(approved.get("code_sha256", {}).get(name) != digest
                                       for name, digest in requirements.items())):
        return ArchiveModel("unsupported")
    carrier = Path(launch["launcher"]).parent.parent
    for name, digest in requirements.items():
        path = filesafe(carrier / name)
        if not path.is_relative_to(carrier) or sha256(read_private(path) or b"").hexdigest() != digest:
            raise ReviewError("The archive model settings need a verified provider update.")
    default = cap.get("default")
    if not isinstance(default, str) or not AGY_MODEL.fullmatch(default):
        raise ReviewError("The archive model settings need a verified provider update.")
    options = tuple(model for model in cap.get("models", ()) if isinstance(model, str) and AGY_MODEL.fullmatch(model))
    preference = read_private(profile / PREFERENCE)
    model = default
    if preference and len(preference) <= 4096:
        try:
            value = json.loads(preference)
            candidate = value.get("model", "")
            match = AGY_MODEL.fullmatch(candidate) if isinstance(candidate, str) else None
            if (value.keys() == {"version", "model", "effort"} and type(value["version"]) is int and value["version"] == 1
                    and match and value["effort"] == match.group(1)):
                model = candidate
        except (ValueError, TypeError, AttributeError):
            pass  # The provider uses its verified default for an unreadable preference.
    return ArchiveModel("guarded", model, "agy", AGY_MODEL.fullmatch(model).group(1),
                        sha256((binding[0] + sha256(preference or b"").hexdigest()).encode()).hexdigest(),
                        options=tuple(dict.fromkeys((model, *options))))


def _native_job(vault: Path, profile: Path) -> dict | None:
    client = Client("hermes", "Hermes", "Local profile", profile / "config.yaml", True)
    if not client.config.is_file():
        return None
    _, connection = locate_connection(client, Configuration(client), None)
    if connection is None or not connection.enabled or connection.vault != vault:
        return None
    name, _, kind, payload = setup.CRON_JOBS[0]
    matches = setup.matching_cron_jobs(setup.cron_jobs(profile), name)
    if not matches:
        return None
    if len(matches) != 1:
        raise ReviewError("More than one archive job is present. Choose one in Hermes before editing.")
    soul = setup.read_existing(profile / "SOUL.md") or b""
    valid, _ = setup.cron_job_matches(profile, matches[0], kind, payload, has_soul=setup.MARK_BEGIN.encode() in soul)
    if not valid:
        raise ReviewError("The archive job needs attention in Hermes before editing.")
    return matches[0]


def _native_state(job) -> ArchiveModel:
    if job is None:
        return ArchiveModel("none")
    model, provider, effort = (job.get(field) or "" for field in ("model", "provider", "reasoning_effort"))
    identity = [job["id"], job.get("name"), job.get("prompt"), job.get("schedule"), model, provider, effort]
    rev = sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return ArchiveModel("hermes", model, provider, effort, rev, job["id"])


def model_settings(vault: Path, profile: Path, *, root: Path = ROOT) -> ArchiveModel:
    vault, profile = vault.resolve(strict=True), profile.resolve()
    guarded = _guarded_settings(vault, profile, root)
    return guarded if guarded is not None else _native_state(_native_job(vault, profile))


def _agy_models(profile: Path) -> set[str]:
    cli = shutil.which("agy") or shutil.which("agy", path=str(profile.parent / "agy/bin"))
    if cli is None:
        raise ReviewError("Antigravity CLI is unavailable. Refresh after checking its installation.")
    result = subprocess.run([cli, "models"], stdin=subprocess.DEVNULL, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=15,
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode:
        raise ReviewError("Antigravity could not list the available models. Try again.")
    return {line.split("\t", 1)[0].strip() for line in result.stdout.splitlines()}


def save_model_settings(vault: Path, profile: Path, prior: ArchiveModel, model: str, provider: str, effort: str,
                        *, root: Path = ROOT) -> ArchiveModel:
    vault, profile = vault.resolve(strict=True), profile.resolve()
    model, provider = _identifier(model), _identifier(provider)
    if effort and effort not in setup.REASONING_EFFORTS:
        raise ReviewError("Choose a supported reasoning effort.")
    if prior.backend == "guarded":
        match = AGY_MODEL.fullmatch(model)
        if not match or provider != "agy" or effort != match.group(1):
            raise ReviewError("Choose an Antigravity High or XHigh model for this archive.")
        if model not in _agy_models(profile):
            raise ReviewError("This model is not available in Antigravity. Choose another model.")
        guard = GuardedReview(Queue(vault), profile)
        with file_lock(filesafe(profile / guard.LIFECYCLE), timeout=1):
            if model_settings(vault, profile, root=root) != prior:
                raise ReviewError("The archive settings changed. Refresh before saving.")
            path = filesafe(profile / PREFERENCE)
            old = read_private(path)
            content = (json.dumps({"version": 1, "model": model, "effort": effort}) + "\n").encode()
            if old != content:
                if old is not None:
                    replace_private(path.with_suffix(".previous.json"), old)
                replace_private(path, content)
            try:
                result = model_settings(vault, profile, root=root)
                if (result.model, result.provider, result.effort) != (model, provider, effort):
                    raise ReviewError("Archive preference verification failed.")
            except Exception:
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    replace_private(path, old)
                raise ReviewError("The new archive model could not be verified. The previous setting was restored.") from None
            return result
    if prior.backend != "hermes" or model_settings(vault, profile, root=root) != prior:
        raise ReviewError("The archive settings changed. Refresh before saving.")
    args = []
    if (prior.model and not model) or (prior.provider and not provider):
        args.append("--unpin")
    if model:
        args.extend(["--model", model])
    if provider:
        args.extend(["--provider", provider])
    if effort != prior.effort or effort:
        args.append(f"--reasoning-effort={effort}")
    if (prior.model, prior.provider, prior.effort) == (model, provider, effort):
        return prior
    required = {arg.split("=", 1)[0] for arg in args if arg.startswith("--")}
    cli = None
    with TemporaryDirectory(prefix="cm1b-model-probe-", ignore_cleanup_errors=True) as temp:
        for candidate in setup.hermes_cli(profile, None):
            try:
                check = setup.command_output([candidate, "cron", "edit", "--help"], Path(temp))
                if not check.returncode and required <= set(re.findall(r"(?<![\w-])--[\w-]+", check.stdout + check.stderr)):
                    cli = candidate
                    break
            except (OSError, subprocess.SubprocessError):
                continue
    if cli is None:
        raise ReviewError("This Hermes CLI cannot edit archive inference settings. Update Hermes and refresh.")
    before = _native_job(vault, profile)
    if _native_state(before) != prior:
        raise ReviewError("The archive settings changed. Refresh before saving.")
    outcome = setup.command_output([cli, "cron", "edit", prior.job_id, *args], profile)
    after = _native_job(vault, profile)
    result = _native_state(after)
    if (outcome.returncode or after is None or any(after.get(key) != before.get(key)
            for key in ("id", "name", "schedule", "prompt", "enabled", "deliver", "no_agent"))
            or (result.model, result.provider, result.effort) != (model, provider, effort)):
        raise ReviewError("Hermes did not confirm the requested job settings. Refresh and check the saved model.")
    return result
