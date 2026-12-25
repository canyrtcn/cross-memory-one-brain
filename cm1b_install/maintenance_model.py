"""Read and edit the inference settings of the selected vault's archive job."""
from __future__ import annotations

from dataclasses import dataclass
from argparse import ArgumentTypeError
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import Queue, ReviewError, filesafe, read_private, replace_private
from . import maintenance as maint
from . import setup_cli as setup
from .desktop.clients import Client
from .desktop.connections import Configuration, locate_connection
from .guarded_review import GuardedReview
from .maintenance_providers import (AGY_VARIANT, API_PROVIDERS, PROVIDERS, ProviderError, ProviderSelection,
                                    discovered_providers, model_catalog)


ROOT = Path(__file__).resolve().parents[1]
CAPABILITY = "distribution/archive-reader/maintenance-model.json"
PREFERENCE = "scripts/n15recur-model.json"
AGY_MODEL = AGY_VARIANT


@dataclass(frozen=True)
class ArchiveModel:
    backend: str
    model: str = ""
    provider: str = ""
    effort: str = ""
    revision: str = ""
    job_id: str = ""
    options: tuple[str, ...] = ()
    providers: tuple[str, ...] = ()
    base_url: str = ""
    key_env: str = ""
    hermes_profile: str = "default"
    hermes_profiles: tuple[str, ...] = ("default", "all")
    source_client: str = "hermes"
    source_clients: tuple[str, ...] = maint.SOURCE_CLIENTS
    selected_sources: tuple[str, ...] = ("hermes",)
    detected_sources: tuple[tuple[str, bool, int], ...] = ()
    window_days: int = maint.DEFAULT_WINDOW_DAYS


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
        return None
    manifest = json.loads(read_private(root / "distribution/manifest.json") or b"{}")
    if manifest.get("files", {}).get(CAPABILITY) != sha256(raw).hexdigest():
        raise ReviewError("The archive model settings need a verified provider update.")
    cap = json.loads(raw)
    approved = json.loads(read_private(profile / GuardedReview.MANIFEST) or b"{}")
    launch = json.loads(read_private(profile / GuardedReview.LAUNCH) or b"{}")
    requirements = cap.get("requires")
    protocol = cap.get("protocol")
    if (protocol not in ("cm1b.guarded-maintenance-model.v1", "cm1b.guarded-maintenance-model.v2")
            or not isinstance(requirements, dict)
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
    providers = ("agy",) if protocol.endswith(".v1") else tuple(dict.fromkeys(("agy", *discovered_providers())))
    preference = read_private(profile / PREFERENCE)
    selection = ProviderSelection("agy", default, AGY_MODEL.fullmatch(default)[2])
    if preference and len(preference) <= 4096:
        try:
            value = json.loads(preference)
            if value.keys() == {"version", "model", "effort"} and type(value["version"]) is int and value["version"] == 1:
                selection = ProviderSelection("agy", value["model"], value["effort"]).checked()
            elif (protocol.endswith(".v2") and value.keys() == {"version", "provider", "model", "effort", "base_url", "key_env"}
                  and type(value["version"]) is int and value["version"] == 2):
                selection = ProviderSelection(value["provider"], value["model"], value["effort"],
                                              value["base_url"], value["key_env"]).checked()
        except (ValueError, TypeError, AttributeError):
            pass  # The provider uses its verified default for an unreadable preference.
    return ArchiveModel("guarded", selection.model, selection.provider, selection.effort,
                        sha256((binding[0] + sha256(preference or b"").hexdigest()).encode()).hexdigest(),
                        options=options, providers=tuple(dict.fromkeys((selection.provider, *providers))),
                        base_url=selection.base_url, key_env=selection.key_env)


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


def _portable_settings(vault: Path, profile: Path | None = None, *, home: Path | None = None) -> ArchiveModel:
    """Vault-scoped CM1B archive model settings available to every user without n15recur."""
    path = maint.archive_model_path(vault)
    raw = read_private(path)
    loaded = maint.read_archive_full_config(vault)
    detected = discovered_providers()
    avail_profiles = maint.hermes_profiles(profile)
    detected_map = maint.detect_archive_sources(home=home, hermes_home_dir=profile)
    detected_summary = tuple(
        (key, bool(detected_map[key]["detected"]), int(detected_map[key]["profiles"]))
        for key in maint.INDIVIDUAL_SOURCE_CLIENTS
    )
    if loaded is None:
        default_provider = detected[0] if detected else "go-api"
        providers = detected if detected else tuple(PROVIDERS)
        if detected_map["hermes"]["detected"]:
            default_selected: tuple[str, ...] = ("hermes",)
        else:
            found_others = tuple(k for k in maint.INDIVIDUAL_SOURCE_CLIENTS if detected_map[k]["detected"])
            default_selected = found_others or maint.INDIVIDUAL_SOURCE_CLIENTS
        default_source = maint.legacy_source_client(default_selected)
        rev = sha256(b"cm1b-portable:empty").hexdigest()
        return ArchiveModel("cm1b", "", default_provider, "", rev, providers=providers,
                            hermes_profile="default", hermes_profiles=avail_profiles,
                            source_client=default_source, source_clients=maint.SOURCE_CLIENTS,
                            selected_sources=default_selected, detected_sources=detected_summary,
                            window_days=maint.DEFAULT_WINDOW_DAYS)
    selection, hermes_profile, source_client = loaded
    selected_sources = maint.read_archive_source_clients(vault)
    source_client = maint.legacy_source_client(selected_sources)
    window_days = maint.read_archive_window_days(vault)
    providers = tuple(dict.fromkeys((selection.provider, *detected)))
    profile_choices = tuple(dict.fromkeys((hermes_profile, *avail_profiles)))
    rev = sha256(b"cm1b-portable:" + (raw or b"")).hexdigest()
    return ArchiveModel(
        "cm1b",
        selection.model,
        selection.provider,
        selection.effort,
        rev,
        providers=providers,
        base_url=selection.base_url,
        key_env=selection.key_env,
        hermes_profile=hermes_profile,
        hermes_profiles=profile_choices,
        source_client=source_client,
        source_clients=maint.SOURCE_CLIENTS,
        selected_sources=selected_sources,
        detected_sources=detected_summary,
        window_days=window_days,
    )


def model_settings(vault: Path, profile: Path, *, root: Path = ROOT) -> ArchiveModel:
    vault, profile = vault.resolve(strict=True), profile.resolve()
    guarded = _guarded_settings(vault, profile, root)
    if guarded is not None and guarded.backend == "guarded":
        return guarded
    if maint.read_archive_config(vault) is not None:
        return _portable_settings(vault, profile)
    native = _native_job(vault, profile)
    if native is not None:
        return _native_state(native)
    return _portable_settings(vault, profile)


def native_inference_catalog(profile: Path, provider: str):
    """Read the model IDs exposed by this Hermes profile and its configured provider."""
    from .maintenance_providers import EFFORTS, MODEL_ID, ModelOption, native_cli

    config = Configuration(Client("hermes", "Hermes", "Local profile", profile / "config.yaml", True)).value
    known = config.get("providers")
    known = known if isinstance(known, dict) else {}
    primary = config.get("model")
    primary = primary if isinstance(primary, dict) else {"default": primary}
    if primary.get("provider"):
        known = {primary["provider"]: primary, **known}
    providers = {key for key in known if isinstance(key, str) and MODEL_ID.fullmatch(key)}
    providers.add("opencode-go")
    if native_cli("codex-cli"):
        providers.add("openai-codex")
    for key in discovered_providers():
        providers.add(key)
    details = known.get(provider or primary.get("provider"), {})
    details = details if isinstance(details, dict) else {}
    names = details.get("models")
    names = list(names) if isinstance(names, (list, dict)) else []
    default = details.get("model") or details.get("default")
    choices = tuple(ModelOption(name, name, EFFORTS) for name in dict.fromkeys(
        name for name in [default, *names] if isinstance(name, str) and MODEL_ID.fullmatch(name)))
    if provider == "opencode-go":
        choices = model_catalog("go-api")
    elif provider == "openai-codex" and native_cli("codex-cli"):
        choices = model_catalog("codex-cli")
    elif provider in ("agy", "codex-cli", "opencode-cli", "ollama", "go-api"):
        choices = model_catalog(provider)
    return tuple(sorted(providers)), choices


def save_model_settings(vault: Path, profile: Path, prior: ArchiveModel, model: str, provider: str, effort: str,
                        *, base_url="", key_env="", hermes_profile: str = "default",
                        source_client: str = "hermes", source_clients: tuple[str, ...] | list[str] | None = None,
                        window_days: int = maint.DEFAULT_WINDOW_DAYS,
                        root: Path = ROOT) -> ArchiveModel:
    vault, profile = vault.resolve(strict=True), profile.resolve()
    model, provider = _identifier(model), _identifier(provider)
    if effort and effort not in setup.REASONING_EFFORTS:
        raise ReviewError("Choose a supported reasoning effort.")
    if prior.backend == "cm1b" or (prior.backend == "hermes" and provider in PROVIDERS and provider != "ollama"):
        if provider not in PROVIDERS:
            raise ReviewError("Choose a supported maintenance provider.")
        try:
            chosen_profile = maint.normalize_hermes_profile(hermes_profile)
            if source_clients is not None:
                chosen_sources = maint.normalize_source_clients(source_clients, fallback=None)
            else:
                chosen_sources = maint.normalize_source_clients(source_client)
            chosen_source = maint.legacy_source_client(chosen_sources)
            chosen_window = maint.parse_window_days(window_days)
        except ValueError as error:
            raise ReviewError(str(error)) from None
        try:
            selection = ProviderSelection(provider, model, effort, base_url, key_env).checked()
            catalog = model_catalog(provider, base_url=base_url, key_env=key_env)
            if not any(entry.id == model and effort in entry.efforts for entry in catalog):
                raise ProviderError("This model or reasoning effort is unavailable. Refresh the model list.")
            if provider in API_PROVIDERS:
                from .maintenance_providers import api_key
                api_key(selection, required=True)
        except ProviderError as error:
            raise ReviewError(str(error)) from None
        path = filesafe(maint.archive_model_path(vault))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with file_lock(filesafe(path.parent / "archive-model.lock"), timeout=2):
            current = model_settings(vault, profile, root=root)
            if current.backend != prior.backend or current.revision != prior.revision:
                raise ReviewError("The archive settings changed. Refresh before saving.")
            old = read_private(path)
            value = {
                "version": 1,
                "provider": provider,
                "model": model,
                "effort": effort,
                "base_url": base_url,
                "key_env": key_env,
                "hermes_profile": chosen_profile,
                "source_client": chosen_source,
                "source_clients": list(chosen_sources),
                "window_days": chosen_window,
            }
            content = (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")
            if old != content:
                if old is not None:
                    replace_private(path.with_suffix(".previous.json"), old)
                replace_private(path, content)
            result = _portable_settings(vault, profile)
            if (result.model, result.provider, result.effort, result.base_url, result.key_env,
                    result.hermes_profile, result.source_client, result.selected_sources, result.window_days) != (
                    model, provider, effort, base_url, key_env, chosen_profile, chosen_source,
                    chosen_sources, chosen_window):
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    replace_private(path, old)
                raise ReviewError("Archive preference verification failed.")
            return result
    if prior.backend == "guarded":
        if provider not in prior.providers:
            raise ReviewError("Choose a provider supported by this archive.")
        try:
            selection = ProviderSelection(provider, model, effort, base_url, key_env).checked()
            catalog = model_catalog(provider, base_url=base_url, key_env=key_env)
            if not any(entry.id == model and effort in entry.efforts for entry in catalog):
                raise ProviderError("This model or reasoning effort is unavailable. Refresh the model list.")
            if provider in API_PROVIDERS:
                from .maintenance_providers import api_key
                api_key(selection, required=True)
        except ProviderError as error:
            raise ReviewError(str(error)) from None
        guard = GuardedReview(Queue(vault), profile)
        with file_lock(filesafe(profile / guard.LIFECYCLE), timeout=1):
            current = model_settings(vault, profile, root=root)
            if current.backend != prior.backend or current.revision != prior.revision or provider not in current.providers:
                raise ReviewError("The archive settings changed. Refresh before saving.")
            path = filesafe(profile / PREFERENCE)
            old = read_private(path)
            if provider == "agy":
                value = {"version": 1, "model": model, "effort": effort}
            else:
                value = {"version": 2, "provider": provider, "model": model, "effort": effort,
                         "base_url": base_url, "key_env": key_env}
            content = (json.dumps(value) + "\n").encode()
            if old != content:
                if old is not None:
                    replace_private(path.with_suffix(".previous.json"), old)
                replace_private(path, content)
            try:
                result = model_settings(vault, profile, root=root)
                if (result.model, result.provider, result.effort, result.base_url, result.key_env) != (
                        model, provider, effort, base_url, key_env):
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
