"""Unified Aither + OpenCopilot + awsh + awdk Default Runtime & Workflow Plugin Loader for ``awsh``.

Ensures launching ``awsh`` defaults cleanly to the unified **Aither + OpenCopilot +
awsh + awdk** runtime backed by ``aither-fusion`` and ``AitherCore-14B-Spine-v2.1``,
with **Coding** (``coding``) as the always-unlocked ``$0`` Free Default workflow,
and supports ``--workflow <id>`` (plus ``awsh copilot status|workflows|use|install``)
to switch to any installed and entitled multi-agent task-engineering plugin
(``deep-research``, ``business-ops``, ``creative-studio``, ``security-soc``).

Shares the exact canonical ``CopilotWorkflowSpec`` schema and on-disk state
(``~/.aither/copilot_runtime.json``, ``~/.aither/copilot_workflows/``,
``~/.aither/entitlements.json``) with ``awdk.adk.copilot_workflows`` and
Genesis ``/v1/copilot/workflows``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Literal, Mapping, MutableMapping, Optional, Sequence, Tuple

WorkflowTier = Literal["free", "pro", "enterprise"]
FusionPreset = Literal["sovereign", "balanced", "max"]

DEFAULT_RUNTIME_STACK = "Aither + OpenCopilot + awsh + awdk"
DEFAULT_FUSION_ENGINE = "aither-fusion"
DEFAULT_MODEL = "AitherCore-14B-Spine-v2.1"
DEFAULT_WORKFLOW_ID = "coding"

SHOP_BASE_URL = "https://shop.aitherium.com/shop"
ALL_ACCESS_SKU = "copilot_all_access_pass"
ALL_ACCESS_URL = f"{SHOP_BASE_URL}/{ALL_ACCESS_SKU}"
UPRIZEOS_ENTERPRISE_SKU = "uprizeos_enterprise"
PAID_BUNDLE_SKUS: Tuple[str, ...] = (ALL_ACCESS_SKU,)

VALID_TIERS: Tuple[WorkflowTier, ...] = ("free", "pro", "enterprise")
VALID_FUSION_PRESETS: Tuple[FusionPreset, ...] = ("sovereign", "balanced", "max")

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MANIFEST_SUFFIXES: Tuple[str, ...] = (".workflow.yaml", ".workflow.yml", ".workflow.json")


class WorkflowNotFoundError(KeyError):
    """Raised when an unknown Copilot workflow ID is requested."""


@dataclass(frozen=True)
class CopilotWorkflowSpec:
    """Canonical typed specification for a Copilot Multi-Agent Workflow Plugin."""

    id: str
    name: str
    tagline: str
    description: str
    category: str
    task_domain: str
    tier: WorkflowTier
    shop_sku: str
    agents: Tuple[str, ...]
    fusion_preset: FusionPreset
    fusion_mode: str
    lora_cartridge: str
    required_packs: Tuple[str, ...]
    notebook_template: str
    anb_output_type: str
    version: str = "1.0.0"
    is_default: bool = False
    bundle_skus: Tuple[str, ...] = ()
    entitlement_key: str = ""
    price_label: str = ""
    upgrade_url: str = ""
    runtime_stack: str = DEFAULT_RUNTIME_STACK
    default_model: str = DEFAULT_MODEL
    highlights: Tuple[str, ...] = ()
    cli_use_cmd: str = ""
    awsh_cmd: str = ""

    def __post_init__(self) -> None:
        norm_id = (self.id or "").strip().lower()
        if not _SLUG_RE.match(norm_id):
            raise ValueError(f"Invalid workflow id {self.id!r}: must match {_SLUG_RE.pattern}")
        object.__setattr__(self, "id", norm_id)

        if not (self.name or "").strip():
            raise ValueError(f"Workflow {norm_id!r} requires a non-empty name")
        if self.tier not in VALID_TIERS:
            raise ValueError(f"Workflow {norm_id!r} has invalid tier {self.tier!r}")
        if self.fusion_preset not in VALID_FUSION_PRESETS:
            raise ValueError(f"Workflow {norm_id!r} has invalid fusion_preset {self.fusion_preset!r}")

        norm_agents = tuple(a.strip().lower() for a in self.agents if str(a).strip())
        if not norm_agents:
            raise ValueError(f"Workflow {norm_id!r} must declare at least one agent")
        object.__setattr__(self, "agents", norm_agents)

        if not (self.lora_cartridge or "").strip():
            raise ValueError(f"Workflow {norm_id!r} must declare a lora_cartridge")

        if not self.entitlement_key:
            object.__setattr__(self, "entitlement_key", f"copilot.workflow.{norm_id}")
        if not self.cli_use_cmd:
            object.__setattr__(self, "cli_use_cmd", f"adk copilot use {norm_id}")
        if not self.awsh_cmd:
            object.__setattr__(self, "awsh_cmd", f"awsh --workflow {norm_id}")
        if not self.price_label:
            object.__setattr__(self, "price_label", "$0 · Free Default" if self.tier == "free" else "")
        if not self.upgrade_url and self.tier != "free" and self.shop_sku:
            object.__setattr__(self, "upgrade_url", f"{SHOP_BASE_URL}/{self.shop_sku}")
        if not self.bundle_skus and self.tier != "free":
            object.__setattr__(self, "bundle_skus", PAID_BUNDLE_SKUS)
        if not self.runtime_stack:
            object.__setattr__(self, "runtime_stack", DEFAULT_RUNTIME_STACK)
        if not self.default_model:
            object.__setattr__(self, "default_model", DEFAULT_MODEL)

    @property
    def is_free(self) -> bool:
        return self.tier == "free" or self.is_default

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "tagline": self.tagline,
            "description": self.description,
            "category": self.category,
            "task_domain": self.task_domain,
            "tier": self.tier,
            "is_default": self.is_default,
            "shop_sku": self.shop_sku,
            "bundle_skus": list(self.bundle_skus),
            "entitlement_key": self.entitlement_key,
            "price_label": self.price_label,
            "upgrade_url": self.upgrade_url,
            "runtime_stack": self.runtime_stack,
            "default_model": self.default_model,
            "agents": list(self.agents),
            "fusion_preset": self.fusion_preset,
            "fusion_mode": self.fusion_mode,
            "lora_cartridge": self.lora_cartridge,
            "required_packs": list(self.required_packs),
            "notebook_template": self.notebook_template,
            "anb_output_type": self.anb_output_type,
            "highlights": list(self.highlights),
            "cli_use_cmd": self.cli_use_cmd,
            "awsh_cmd": self.awsh_cmd,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "CopilotWorkflowSpec":
        if not isinstance(raw, Mapping):
            raise ValueError("Workflow manifest must be a YAML/JSON mapping")

        def _tuple_str(val: Any) -> Tuple[str, ...]:
            if val is None:
                return ()
            if isinstance(val, str):
                return tuple(item.strip() for item in val.split(",") if item.strip())
            if isinstance(val, Iterable):
                return tuple(str(item).strip() for item in val if str(item).strip())
            return ()

        tier_raw = str(raw.get("tier") or "pro").strip().lower()
        preset_raw = str(raw.get("fusion_preset") or "balanced").strip().lower()
        wf_id = str(raw.get("id") or "").strip().lower()
        name = str(raw.get("name") or wf_id.replace("-", " ").title()).strip()
        task_domain = str(raw.get("task_domain") or raw.get("category") or name).strip()
        category = str(raw.get("category") or task_domain.lower().replace(" ", "_")).strip()
        default_model = str(raw.get("default_model") or raw.get("base_model") or DEFAULT_MODEL).strip()
        cli_use_cmd = str(
            raw.get("cli_use_cmd")
            or raw.get("cli_command")
            or (f"adk copilot use {wf_id}" if wf_id else "")
        ).strip()
        awsh_cmd = str(raw.get("awsh_cmd") or (f"awsh --workflow {wf_id}" if wf_id else "")).strip()
        highlights = _tuple_str(
            raw.get("highlights")
            if raw.get("highlights") is not None
            else raw.get("domain_shift_highlights")
        )
        bundle_skus = _tuple_str(raw.get("bundle_skus"))
        if not bundle_skus and tier_raw != "free":
            bundle_skus = PAID_BUNDLE_SKUS

        return cls(
            id=wf_id,
            version=str(raw.get("version") or "1.0.0").strip(),
            name=name,
            tagline=str(raw.get("tagline") or "").strip(),
            description=str(raw.get("description") or raw.get("tagline") or "").strip(),
            category=category,
            task_domain=task_domain,
            tier=tier_raw,  # type: ignore[arg-type]
            is_default=bool(raw.get("is_default", wf_id == DEFAULT_WORKFLOW_ID and tier_raw == "free")),
            shop_sku=str(raw.get("shop_sku") or (f"copilot_plugin_{wf_id.replace('-', '_')}" if wf_id else "")).strip(),
            bundle_skus=bundle_skus,
            entitlement_key=str(raw.get("entitlement_key") or "").strip(),
            price_label=str(raw.get("price_label") or "").strip(),
            upgrade_url=str(raw.get("upgrade_url") or "").strip(),
            runtime_stack=str(raw.get("runtime_stack") or DEFAULT_RUNTIME_STACK).strip(),
            default_model=default_model,
            agents=_tuple_str(raw.get("agents")),
            fusion_preset=preset_raw,  # type: ignore[arg-type]
            fusion_mode=str(raw.get("fusion_mode") or "code_edit").strip(),
            lora_cartridge=str(raw.get("lora_cartridge") or "").strip(),
            required_packs=_tuple_str(raw.get("required_packs")),
            notebook_template=str(raw.get("notebook_template") or "").strip(),
            anb_output_type=str(raw.get("anb_output_type") or "").strip(),
            highlights=highlights,
            cli_use_cmd=cli_use_cmd,
            awsh_cmd=awsh_cmd,
        )


BUILTIN_WORKFLOW_SPECS: Tuple[CopilotWorkflowSpec, ...] = (
    CopilotWorkflowSpec(
        id="coding",
        version="1.0.0",
        name="Coding",
        tagline="Free default software engineering copilot — Aither + Demiurge + Ignis",
        description=(
            "Out-of-the-box software engineering workflow powered by Aither + OpenCopilot + "
            "awsh + awdk over the balanced aither-fusion coding pipeline, CodeGraph, "
            "Prospector, Headroom, and concurrent-safe awgit."
        ),
        category="software_engineering",
        task_domain="Software Engineering",
        tier="free",
        is_default=True,
        shop_sku="opencopilot_coding_free",
        bundle_skus=(),
        entitlement_key="copilot.workflow.coding",
        price_label="$0 · Free Default",
        upgrade_url="",
        runtime_stack=DEFAULT_RUNTIME_STACK,
        default_model=DEFAULT_MODEL,
        agents=("aither", "demiurge", "ignis"),
        fusion_preset="balanced",
        fusion_mode="code_edit",
        lora_cartridge="aithercore/coding",
        required_packs=("codegraph", "prospector", "headroom", "awgit"),
        notebook_template="code_review.anb",
        anb_output_type="Verified Patch & PR Review (.anb)",
        highlights=(
            "Always unlocked free default ($0) across Aither, OpenCopilot, awsh, and awdk",
            "Multi-agent code engineering crew: Aither (orchestrator) + Demiurge (builder) + Ignis (adversarial verifier)",
            "AitherCore aithercore/coding LoRA cartridge over balanced aither-fusion code_edit pipeline",
            "Native CodeGraph, Prospector, Headroom, and concurrent-safe awgit tooling",
        ),
        cli_use_cmd="adk copilot use coding",
        awsh_cmd="awsh --workflow coding",
    ),
    CopilotWorkflowSpec(
        id="deep-research",
        version="1.0.0",
        name="Deep Research",
        tagline="Multi-source synthesis, LyraWiki ingestion, and cited .anb research dossiers",
        description=(
            "Transforms OpenCopilot from software engineering into autonomous deep research "
            "task engineering: Lyra + Vera + Aither orchestrate keyless multi-engine "
            "AitherSearch sweeps, deep-research knowledge graphs, LyraWiki ingestion, "
            "Fusion QA synthesis, and cited .anb report export."
        ),
        category="research",
        task_domain="Deep Research",
        tier="pro",
        is_default=False,
        shop_sku="copilot_plugin_deep_research",
        bundle_skus=PAID_BUNDLE_SKUS,
        entitlement_key="copilot.workflow.deep-research",
        price_label="$29/mo",
        upgrade_url=f"{SHOP_BASE_URL}/copilot_plugin_deep_research",
        runtime_stack=DEFAULT_RUNTIME_STACK,
        default_model=DEFAULT_MODEL,
        agents=("lyra", "vera", "aither"),
        fusion_preset="balanced",
        fusion_mode="qa",
        lora_cartridge="aithercore/aitheros",
        required_packs=("deep-research", "aither-search", "lyra-wiki"),
        notebook_template="deep_research_report.anb",
        anb_output_type="Cited Research Dossier (.anb)",
        highlights=(
            "Swaps coding crew for Lyra (research lead) + Vera (fact verification) + Aither",
            "Switches aither-fusion into balanced QA synthesis with AitherSearch and deep-research pack",
            "Ingests verified findings into LyraWiki knowledge graphs automatically",
            "Exports auditable, citation-backed .anb research dossiers (Markdown/PDF/DOCX)",
        ),
        cli_use_cmd="adk copilot use deep-research",
        awsh_cmd="awsh --workflow deep-research",
    ),
    CopilotWorkflowSpec(
        id="business-ops",
        version="1.0.0",
        name="Business Ops",
        tagline="Revenue ops, sovereign email, SalesCompel CRM, and executive Decision Cards",
        description=(
            "Turns OpenCopilot into a Business & Revenue Ops task-engineering desk: "
            "Prospero + Hera + Hermes + Aither coordinate aither-mail triage, SalesCompel "
            "CRM deal velocity, awrise scheduling, and structured Decision Cards."
        ),
        category="business_ops",
        task_domain="Business & Revenue Ops",
        tier="pro",
        is_default=False,
        shop_sku="copilot_plugin_business_ops",
        bundle_skus=PAID_BUNDLE_SKUS,
        entitlement_key="copilot.workflow.business-ops",
        price_label="$39/mo",
        upgrade_url=f"{SHOP_BASE_URL}/copilot_plugin_business_ops",
        runtime_stack=DEFAULT_RUNTIME_STACK,
        default_model=DEFAULT_MODEL,
        agents=("prospero", "hera", "hermes", "aither"),
        fusion_preset="balanced",
        fusion_mode="business_ops",
        lora_cartridge="aithercore/business-ops",
        required_packs=("aither-mail", "salescompel", "awrise", "awdecide"),
        notebook_template="business_ops_brief.anb",
        anb_output_type="Executive Ops Brief & Decision Cards (.anb)",
        highlights=(
            "Activates Prospero + Hera + Hermes + Aither for end-to-end revenue and ops workflows",
            "Loads aithercore/business-ops LoRA over balanced aither-fusion business_ops triage",
            "Connects sovereign aither-mail, SalesCompel CRM, awrise schedules, and Decision Cards",
            "Outputs approval-ready executive ops briefs and .anb decision trails",
        ),
        cli_use_cmd="adk copilot use business-ops",
        awsh_cmd="awsh --workflow business-ops",
    ),
    CopilotWorkflowSpec(
        id="creative-studio",
        version="1.0.0",
        name="Creative Studio",
        tagline="Multimodal media pipelines — Eusyra Studio, Media-Forge, Character Forge & Sticker Packs",
        description=(
            "Transforms OpenCopilot into a Creative Production task-engineering studio: "
            "Iris + Saga + Aither direct Eusyra Studio, Media-Forge rendering, Character "
            "Forge asset consistency, and Discord Sticker Packs on the aithercore/multimedia "
            "cartridge."
        ),
        category="creative_studio",
        task_domain="Creative Production",
        tier="pro",
        is_default=False,
        shop_sku="copilot_plugin_creative_studio",
        bundle_skus=PAID_BUNDLE_SKUS,
        entitlement_key="copilot.workflow.creative-studio",
        price_label="$29/mo",
        upgrade_url=f"{SHOP_BASE_URL}/copilot_plugin_creative_studio",
        runtime_stack=DEFAULT_RUNTIME_STACK,
        default_model=DEFAULT_MODEL,
        agents=("iris", "saga", "aither"),
        fusion_preset="balanced",
        fusion_mode="creative",
        lora_cartridge="aithercore/multimedia",
        required_packs=("eusyra-studio", "media-forge", "character-forge", "discord-sticker-packs"),
        notebook_template="auto_video_marketing.anb",
        anb_output_type="Storyboard & Media Production Pack (.anb)",
        highlights=(
            "Switches crew to Iris (art direction & media) + Saga (narrative) + Aither",
            "Loads aithercore/multimedia LoRA cartridge for visual, audio, and 3D pipelines",
            "Drives Eusyra Studio, Media-Forge, Character Forge, and Discord Sticker Packs",
            "Exports reproducible .anb storyboard and multi-asset production manifests",
        ),
        cli_use_cmd="adk copilot use creative-studio",
        awsh_cmd="awsh --workflow creative-studio",
    ),
    CopilotWorkflowSpec(
        id="security-soc",
        version="1.0.0",
        name="Security SOC",
        tagline="Zero-trust defense, AitherMicroSec playbooks, awpatch/awwall & signed awseal evidence",
        description=(
            "Elevates OpenCopilot into an Enterprise Security & Compliance SOC workflow: "
            "Athena + Ignis + Aither orchestrate AitherMicroSec incident response, awpatch "
            "vulnerability remediation, awwall firewall enforcement, ZeroAuthy attestation, "
            "and awseal compliance evidence packs."
        ),
        category="security_soc",
        task_domain="Security & Compliance",
        tier="enterprise",
        is_default=False,
        shop_sku="copilot_plugin_security_soc",
        bundle_skus=PAID_BUNDLE_SKUS,
        entitlement_key="copilot.workflow.security-soc",
        price_label="$199/mo",
        upgrade_url=f"{SHOP_BASE_URL}/copilot_plugin_security_soc",
        runtime_stack=DEFAULT_RUNTIME_STACK,
        default_model=DEFAULT_MODEL,
        agents=("athena", "ignis", "aither"),
        fusion_preset="max",
        fusion_mode="security_soc",
        lora_cartridge="aithercore/engineering",
        required_packs=("aither-microsec", "awpatch", "awwall", "zeroauthy", "awseal"),
        notebook_template="security_audit.anb",
        anb_output_type="Signed Compliance Evidence Pack (.anb)",
        highlights=(
            "Engages Athena (security lead) + Ignis (adversarial red-team verifier) + Aither",
            "Loads aithercore/engineering LoRA with Frontier Max Fusion security_soc pipeline",
            "Orchestrates AitherMicroSec, awpatch, awwall, ZeroAuthy, and cryptographic awseal",
            "Generates tamper-evident .anb compliance and incident-response evidence packs",
        ),
        cli_use_cmd="adk copilot use security-soc",
        awsh_cmd="awsh --workflow security-soc",
    ),
)

BUILTIN_WORKFLOW_MAP: Dict[str, CopilotWorkflowSpec] = {
    spec.id: spec for spec in BUILTIN_WORKFLOW_SPECS
}


@dataclass(frozen=True)
class WorkflowEntitlementDecision:
    workflow_id: str
    entitled: bool
    source: str
    reason: str
    upgrade_hint: str = ""
    shop_sku: str = ""
    upgrade_url: str = ""


class WorkflowEntitlementError(PermissionError):
    """Fail-closed error when an unentitled paid Copilot workflow is requested."""

    def __init__(self, spec: CopilotWorkflowSpec, decision: WorkflowEntitlementDecision) -> None:
        self.spec = spec
        self.decision = decision
        self.payload: Dict[str, Any] = {
            "ok": False,
            "error": "workflow_entitlement_required",
            "message": decision.reason,
            "workflow_id": spec.id,
            "name": spec.name,
            "tier": spec.tier,
            "shop_sku": spec.shop_sku,
            "bundle_skus": list(spec.bundle_skus),
            "entitlement_key": spec.entitlement_key,
            "price_label": spec.price_label,
            "upgrade_url": spec.upgrade_url,
            "all_access_sku": ALL_ACCESS_SKU,
            "all_access_url": ALL_ACCESS_URL,
            "cli_use_cmd": spec.cli_use_cmd,
            "highlights": list(spec.highlights),
        }
        super().__init__(decision.upgrade_hint or decision.reason)


@dataclass(frozen=True)
class ResolvedWorkflowRuntime:
    workflow: CopilotWorkflowSpec
    entitlement: WorkflowEntitlementDecision
    installed: bool
    stack: str = DEFAULT_RUNTIME_STACK
    fusion_engine: str = DEFAULT_FUSION_ENGINE
    fusion_route: str = "aither-fusion/balanced/code_edit"
    aitherflow_pipeline: str = "copilot.coding.default"

    def to_runtime_config(self) -> Dict[str, Any]:
        return {
            "stack": self.stack,
            "fusion_engine": self.fusion_engine,
            "fusion_preset": self.workflow.fusion_preset,
            "fusion_mode": self.workflow.fusion_mode,
            "default_model": self.workflow.default_model,
            "lora_cartridge": self.workflow.lora_cartridge,
            "agents": list(self.workflow.agents),
            "required_packs": list(self.workflow.required_packs),
            "notebook_template": self.workflow.notebook_template,
            "anb_output_type": self.workflow.anb_output_type,
            "aitherflow_pipeline": self.aitherflow_pipeline,
            "fusion_route": self.fusion_route,
        }

    def to_activation_payload(self) -> Dict[str, Any]:
        wf = self.workflow.to_dict()
        wf["entitled"] = self.entitlement.entitled
        wf["installed"] = self.installed
        wf["active"] = True
        wf["entitlement_source"] = self.entitlement.source
        wf["upgrade_hint"] = self.entitlement.upgrade_hint or None
        return {
            "ok": True,
            "activated": True,
            "workflow_id": self.workflow.id,
            "workflow": wf,
            "runtime_config": self.to_runtime_config(),
        }

    def to_env(self) -> Dict[str, str]:
        return {
            "AITHER_COPILOT_RUNTIME_STACK": self.stack,
            "AITHER_COPILOT_WORKFLOW": self.workflow.id,
            "AITHER_FUSION_ENGINE": self.fusion_engine,
            "AITHER_FUSION_PRESET": self.workflow.fusion_preset,
            "AITHER_FUSION_MODE": self.workflow.fusion_mode,
            "AITHER_DEFAULT_MODEL": self.workflow.default_model,
            "AITHER_LORA_CARTRIDGE": self.workflow.lora_cartridge,
            "AITHER_COPILOT_AGENTS": ",".join(self.workflow.agents),
            "AITHER_COPILOT_PACKS": ",".join(self.workflow.required_packs),
            "AITHER_NOTEBOOK_TEMPLATE": self.workflow.notebook_template,
        }


def default_aither_home(aither_home: Optional[Path] = None) -> Path:
    if aither_home is not None:
        return Path(aither_home).expanduser()
    override = (os.environ.get("AITHER_HOME_OVERRIDE") or "").strip()
    if override:
        return Path(override).expanduser() / ".aither"
    env_home = (os.environ.get("AITHER_HOME") or "").strip()
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".aither"


def user_workflows_dir(aither_home: Optional[Path] = None) -> Path:
    return default_aither_home(aither_home) / "copilot_workflows"


def state_file_path(aither_home: Optional[Path] = None) -> Path:
    return default_aither_home(aither_home) / "copilot_runtime.json"


def entitlements_file_path(aither_home: Optional[Path] = None) -> Path:
    override = (os.environ.get("AITHER_ENTITLEMENTS_PATH") or "").strip()
    if override and aither_home is None:
        return Path(override).expanduser()
    return default_aither_home(aither_home) / "entitlements.json"


def _load_structured_file(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        try:
            import yaml  # type: ignore[import-untyped]

            data = yaml.safe_load(text)
        except ImportError:
            try:
                import hermes_yaml as hyaml  # type: ignore[import-not-found]

                data = hyaml.safe_load(text)
            except ImportError:
                data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in workflow manifest {path}")
    return data


def _dump_manifest_file(dest: Path, data: Mapping[str, Any]) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.suffix.lower() == ".json":
        dest.write_text(json.dumps(dict(data), indent=2) + "\n", encoding="utf-8")
        return dest
    try:
        import yaml  # type: ignore[import-untyped]

        dest.write_text(yaml.safe_dump(dict(data), sort_keys=False, allow_unicode=True), encoding="utf-8")
        return dest
    except ImportError:
        json_dest = dest.with_suffix(".json")
        json_dest.write_text(json.dumps(dict(data), indent=2) + "\n", encoding="utf-8")
        return json_dest


def _is_manifest_file(path: Path) -> bool:
    name = path.name.lower()
    return path.is_file() and any(name.endswith(sfx) for sfx in _MANIFEST_SUFFIXES)


def _discover_manifests_in_dir(directory: Path) -> List[CopilotWorkflowSpec]:
    if not directory.is_dir():
        return []
    found: List[CopilotWorkflowSpec] = []
    for entry in sorted(directory.iterdir()):
        if not _is_manifest_file(entry):
            continue
        try:
            found.append(CopilotWorkflowSpec.from_dict(_load_structured_file(entry)))
        except Exception:
            continue
    return found


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode((segment + pad).encode("ascii"))


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def encode_aionyn_token(claims: Mapping[str, Any], *, secret: str, alg: str = "HS256") -> str:
    header = {"alg": alg, "typ": "JWT", "iss": "aionyn"}
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(dict(claims), separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), f"{h_b64}.{p_b64}".encode("ascii"), hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def _normalize_grant_tokens(values: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(values, str):
        values = [v.strip() for v in re.split(r"[,\s]+", values) if v.strip()]
    if not isinstance(values, (list, tuple, set)):
        return out
    for item in values:
        if isinstance(item, str) and item.strip():
            out.add(item.strip().lower())
        elif isinstance(item, Mapping):
            status = str(item.get("status") or "active").strip().lower()
            if status not in ("active", "entitled", "granted", "valid"):
                continue
            exp = item.get("expires_at")
            if exp is not None:
                try:
                    if float(exp) > 0 and time.time() > float(exp):
                        continue
                except (TypeError, ValueError):
                    continue
            for key in ("sku", "shop_sku", "capability", "entitlement_key", "workflow", "workflow_id", "pack", "id"):
                val = item.get(key)
                if isinstance(val, str) and val.strip():
                    out.add(val.strip().lower())
    return out


def _tokens_match_spec(tokens: set[str], spec: CopilotWorkflowSpec) -> bool:
    if not tokens:
        return False
    accepted = {
        spec.id.lower(),
        spec.shop_sku.lower(),
        f"{spec.shop_sku.lower()}_onetime" if spec.shop_sku else "",
        spec.entitlement_key.lower(),
        "copilot.workflow.*",
        "copilot.*",
        ALL_ACCESS_SKU.lower(),
        UPRIZEOS_ENTERPRISE_SKU.lower(),
        *(s.lower() for s in spec.bundle_skus),
    }
    accepted.discard("")
    return bool(tokens & accepted)


def _extract_entitlements_file_grants(path: Path, *, now: float) -> Tuple[set[str], str]:
    if not path.is_file():
        return set(), ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), ""
    if not isinstance(data, dict):
        return set(), ""
    embedded_token = str(data.get("aionyn_token") or data.get("token") or "").strip()
    exp = data.get("expires_at")
    if exp is not None:
        try:
            if float(exp) > 0 and now > float(exp):
                return set(), embedded_token
        except (TypeError, ValueError):
            return set(), embedded_token
    if data.get("revoked") is True:
        return set(), ""
    grants: set[str] = set()
    for field in ("skus", "packs", "capabilities", "workflows", "entitlements", "licenses"):
        grants |= _normalize_grant_tokens(data.get(field))
    return grants, embedded_token


def _verify_aionyn_token(
    token: str,
    *,
    now: float,
    hmac_secret: Optional[str] = None,
    token_verifier: Optional[Callable[[str], Optional[Mapping[str, Any]]]] = None,
) -> Tuple[bool, set[str]]:
    raw = (token or "").strip()
    if not raw:
        return False, set()
    if token_verifier is not None:
        try:
            claims = token_verifier(raw)
        except Exception:
            return False, set()
        if not isinstance(claims, Mapping):
            return False, set()
        return _claims_grants(claims, now=now)

    parts = raw.split(".")
    if len(parts) != 3 or not all(parts):
        return False, set()
    h_b64, p_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(h_b64).decode("utf-8"))
        claims = json.loads(_b64url_decode(p_b64).decode("utf-8"))
    except Exception:
        return False, set()
    if not isinstance(header, dict) or not isinstance(claims, dict):
        return False, set()
    alg = str(header.get("alg") or "").strip().upper()
    if alg != "HS256":
        return False, set()
    secret = hmac_secret if hmac_secret is not None else (os.environ.get("AITHER_AIONYN_SECRET") or "").strip()
    if not secret:
        return False, set()
    expected = hmac.new(secret.encode("utf-8"), f"{h_b64}.{p_b64}".encode("ascii"), hashlib.sha256).digest()
    try:
        provided = _b64url_decode(sig_b64)
    except Exception:
        return False, set()
    if not hmac.compare_digest(expected, provided):
        return False, set()
    return _claims_grants(claims, now=now)


def _claims_grants(claims: Mapping[str, Any], *, now: float) -> Tuple[bool, set[str]]:
    exp = claims.get("exp")
    if exp is not None:
        try:
            if float(exp) <= now:
                return False, set()
        except (TypeError, ValueError):
            return False, set()
    grants: set[str] = set()
    for field in ("entitlements", "skus", "packs", "capabilities", "workflows", "scopes", "scope"):
        grants |= _normalize_grant_tokens(claims.get(field))
    return True, grants


def _read_aionyn_token_from_home(aither_home: Path) -> str:
    env_tok = (os.environ.get("AITHER_AIONYN_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    for fname in ("aionyn.token", "auth.json", "config.json"):
        p = aither_home / fname
        if not p.is_file():
            continue
        try:
            if fname.endswith(".token"):
                tok = p.read_text(encoding="utf-8").strip()
                if tok:
                    return tok
            else:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    tok = str(data.get("aionyn_token") or "").strip()
                    if tok:
                        return tok
        except (OSError, ValueError):
            continue
    return ""


def check_workflow_entitlement(
    spec: CopilotWorkflowSpec,
    *,
    aither_home: Optional[Path] = None,
    entitlements_path: Optional[Path] = None,
    aionyn_token: Optional[str] = None,
    aionyn_secret: Optional[str] = None,
    token_verifier: Optional[Callable[[str], Optional[Mapping[str, Any]]]] = None,
    now: Optional[float] = None,
) -> WorkflowEntitlementDecision:
    if spec.is_free:
        return WorkflowEntitlementDecision(
            workflow_id=spec.id,
            entitled=True,
            source="free_default",
            reason=f"Workflow '{spec.id}' is included free ($0) in the default OpenCopilot runtime.",
            shop_sku=spec.shop_sku,
            upgrade_url="",
        )

    ts = time.time() if now is None else float(now)
    home = default_aither_home(aither_home)
    ent_path = Path(entitlements_path) if entitlements_path is not None else entitlements_file_path(home)
    file_grants, embedded_tok = _extract_entitlements_file_grants(ent_path, now=ts)
    if _tokens_match_spec(file_grants, spec):
        return WorkflowEntitlementDecision(
            workflow_id=spec.id,
            entitled=True,
            source="entitlements_file",
            reason=f"Entitled via {ent_path} for SKU '{spec.shop_sku}'.",
            shop_sku=spec.shop_sku,
            upgrade_url=spec.upgrade_url,
        )

    tok = (aionyn_token or "").strip() or embedded_tok or _read_aionyn_token_from_home(home)
    if tok:
        ok, tok_grants = _verify_aionyn_token(
            tok, now=ts, hmac_secret=aionyn_secret, token_verifier=token_verifier
        )
        if ok and _tokens_match_spec(tok_grants, spec):
            return WorkflowEntitlementDecision(
                workflow_id=spec.id,
                entitled=True,
                source="aionyn_token",
                reason=f"Entitled via verified Aionyn token for '{spec.id}'.",
                shop_sku=spec.shop_sku,
                upgrade_url=spec.upgrade_url,
            )

    tier_label = spec.tier.title()
    price_note = f" ({spec.price_label})" if spec.price_label else ""
    upgrade_hint = (
        f"Workflow '{spec.id}' ({spec.name}) requires a {tier_label} entitlement{price_note}: "
        f"SKU '{spec.shop_sku}' ({spec.upgrade_url}) or All-Access Pass '{ALL_ACCESS_SKU}' "
        f"({ALL_ACCESS_URL}). Free default 'coding' remains unlocked: `awsh --workflow coding`."
    )
    return WorkflowEntitlementDecision(
        workflow_id=spec.id,
        entitled=False,
        source="locked",
        reason=f"Workflow '{spec.id}' requires {tier_label} entitlement ({spec.shop_sku} or {ALL_ACCESS_SKU}).",
        upgrade_hint=upgrade_hint,
        shop_sku=spec.shop_sku,
        upgrade_url=spec.upgrade_url,
    )


class CopilotWorkflowRuntime:
    """Discovers, installs, validates entitlements for, and activates Copilot workflows in ``awsh``."""

    def __init__(
        self,
        *,
        aither_home: Optional[Path] = None,
        extra_plugin_dirs: Sequence[Path] = (),
        entitlements_path: Optional[Path] = None,
        aionyn_token: Optional[str] = None,
        aionyn_secret: Optional[str] = None,
        token_verifier: Optional[Callable[[str], Optional[Mapping[str, Any]]]] = None,
    ) -> None:
        self.aither_home = default_aither_home(aither_home)
        self.extra_plugin_dirs = tuple(Path(p) for p in extra_plugin_dirs)
        self.entitlements_path = Path(entitlements_path) if entitlements_path is not None else None
        self.aionyn_token = aionyn_token
        self.aionyn_secret = aionyn_secret
        self.token_verifier = token_verifier

    def discover(self) -> Tuple[Dict[str, CopilotWorkflowSpec], set[str]]:
        specs: Dict[str, CopilotWorkflowSpec] = {s.id: s for s in BUILTIN_WORKFLOW_SPECS}
        installed_ids: set[str] = {DEFAULT_WORKFLOW_ID}

        env_dir = (os.environ.get("AITHER_COPILOT_WORKFLOWS_DIR") or "").strip()
        if env_dir:
            for spec in _discover_manifests_in_dir(Path(env_dir).expanduser()):
                specs[spec.id] = spec

        for extra_dir in self.extra_plugin_dirs:
            for spec in _discover_manifests_in_dir(extra_dir):
                specs[spec.id] = spec
                installed_ids.add(spec.id)

        for spec in _discover_manifests_in_dir(user_workflows_dir(self.aither_home)):
            specs[spec.id] = spec
            installed_ids.add(spec.id)

        return specs, installed_ids

    def get_spec(self, workflow_id: str) -> Tuple[CopilotWorkflowSpec, bool]:
        norm = (workflow_id or "").strip().lower()
        specs, installed_ids = self.discover()
        if norm not in specs:
            available = ", ".join(sorted(specs))
            raise WorkflowNotFoundError(f"Unknown Copilot workflow '{workflow_id}'. Available: {available}")
        return specs[norm], (norm in installed_ids)

    def check_entitlement(self, spec: CopilotWorkflowSpec, *, now: Optional[float] = None) -> WorkflowEntitlementDecision:
        return check_workflow_entitlement(
            spec,
            aither_home=self.aither_home,
            entitlements_path=self.entitlements_path,
            aionyn_token=self.aionyn_token,
            aionyn_secret=self.aionyn_secret,
            token_verifier=self.token_verifier,
            now=now,
        )

    def _read_persisted_active_id(self) -> str:
        spath = state_file_path(self.aither_home)
        if not spath.is_file():
            return DEFAULT_WORKFLOW_ID
        try:
            data = json.loads(spath.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                wid = str(data.get("active_workflow_id") or "").strip().lower()
                if wid:
                    return wid
        except (OSError, ValueError):
            pass
        return DEFAULT_WORKFLOW_ID

    def _write_persisted_active(self, resolved: ResolvedWorkflowRuntime) -> Path:
        spath = state_file_path(self.aither_home)
        spath.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "active_workflow_id": resolved.workflow.id,
            "updated_at": time.time(),
            "runtime_config": resolved.to_runtime_config(),
        }
        tmp = spath.with_name(spath.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, spath)
        return spath

    def active_workflow_id(self, *, now: Optional[float] = None) -> str:
        persisted = self._read_persisted_active_id()
        specs, _ = self.discover()
        if persisted not in specs:
            return DEFAULT_WORKFLOW_ID
        if not self.check_entitlement(specs[persisted], now=now).entitled:
            return DEFAULT_WORKFLOW_ID
        return persisted

    def resolve(
        self,
        workflow_id: Optional[str] = None,
        *,
        persist: bool = False,
        now: Optional[float] = None,
    ) -> ResolvedWorkflowRuntime:
        target_id = (workflow_id or "").strip().lower() or self.active_workflow_id(now=now)
        spec, is_installed = self.get_spec(target_id)
        decision = self.check_entitlement(spec, now=now)
        if not decision.entitled:
            raise WorkflowEntitlementError(spec, decision)
        resolved = ResolvedWorkflowRuntime(
            workflow=spec,
            entitlement=decision,
            installed=is_installed,
            stack=DEFAULT_RUNTIME_STACK,
            fusion_engine=DEFAULT_FUSION_ENGINE,
            fusion_route=f"{DEFAULT_FUSION_ENGINE}/{spec.fusion_preset}/{spec.fusion_mode}",
            aitherflow_pipeline=f"copilot.{spec.id.replace('-', '_')}.default",
        )
        if persist:
            self._write_persisted_active(resolved)
        return resolved

    def use(self, workflow_id: str, *, now: Optional[float] = None) -> ResolvedWorkflowRuntime:
        return self.resolve(workflow_id, persist=True, now=now)

    def install(self, id_or_path: str, *, now: Optional[float] = None) -> Dict[str, Any]:
        raw_arg = (id_or_path or "").strip()
        if not raw_arg:
            raise ValueError("Provide a workflow plugin ID (e.g. 'deep-research') or manifest path.")
        candidate = Path(raw_arg).expanduser()
        source_kind = "catalog"
        if candidate.is_file():
            spec = CopilotWorkflowSpec.from_dict(_load_structured_file(candidate))
            source_kind = str(candidate.resolve())
        else:
            specs, _ = self.discover()
            norm = raw_arg.lower()
            if norm not in specs:
                raise WorkflowNotFoundError(
                    f"Workflow plugin '{raw_arg}' not found. Available: {', '.join(sorted(specs))}"
                )
            spec = specs[norm]
        dest = _dump_manifest_file(user_workflows_dir(self.aither_home) / f"{spec.id}.workflow.yaml", spec.to_dict())
        decision = self.check_entitlement(spec, now=now)
        wf = spec.to_dict()
        wf["entitled"] = decision.entitled
        wf["installed"] = True
        wf["entitlement_source"] = decision.source
        wf["upgrade_hint"] = decision.upgrade_hint or None
        return {
            "ok": True,
            "installed": True,
            "workflow_id": spec.id,
            "manifest_path": str(dest),
            "source": source_kind,
            "entitled": decision.entitled,
            "upgrade_hint": decision.upgrade_hint or None,
            "workflow": wf,
        }

    def list_workflows_payload(
        self,
        *,
        installed_only: bool = False,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        specs, installed_ids = self.discover()
        active_id = self.active_workflow_id(now=now)
        canonical_order = [s.id for s in BUILTIN_WORKFLOW_SPECS]
        ordered_ids = [wid for wid in canonical_order if wid in specs] + sorted(
            wid for wid in specs if wid not in canonical_order
        )
        rows: List[Dict[str, Any]] = []
        for wid in ordered_ids:
            is_inst = wid in installed_ids
            if installed_only and not is_inst:
                continue
            spec = specs[wid]
            decision = self.check_entitlement(spec, now=now)
            entry = spec.to_dict()
            entry["entitled"] = decision.entitled
            entry["active"] = wid == active_id
            entry["installed"] = is_inst
            entry["entitlement_source"] = decision.source
            entry["upgrade_hint"] = decision.upgrade_hint or None
            rows.append(entry)
        return {
            "ok": True,
            "default_runtime": {
                "stack": DEFAULT_RUNTIME_STACK,
                "fusion_engine": DEFAULT_FUSION_ENGINE,
                "default_model": DEFAULT_MODEL,
                "default_workflow_id": DEFAULT_WORKFLOW_ID,
            },
            "active_workflow_id": active_id,
            "all_access_sku": ALL_ACCESS_SKU,
            "all_access_url": ALL_ACCESS_URL,
            "workflows": rows,
        }

    def status_payload(self, *, now: Optional[float] = None) -> Dict[str, Any]:
        resolved = self.resolve(now=now)
        shelf = self.list_workflows_payload(now=now)
        return {
            "ok": True,
            "default_runtime": shelf["default_runtime"],
            "active_workflow_id": resolved.workflow.id,
            "workflow": {
                **resolved.workflow.to_dict(),
                "entitled": resolved.entitlement.entitled,
                "installed": resolved.installed,
                "active": True,
                "entitlement_source": resolved.entitlement.source,
                "upgrade_hint": resolved.entitlement.upgrade_hint or None,
            },
            "runtime_config": resolved.to_runtime_config(),
            "env": resolved.to_env(),
            "available_workflow_count": len(shelf["workflows"]),
            "all_access_sku": ALL_ACCESS_SKU,
            "all_access_url": ALL_ACCESS_URL,
        }


def apply_startup_workflow(
    workflow_id: Optional[str] = None,
    *,
    aither_home: Optional[Path] = None,
    persist: bool = False,
    env: Optional[MutableMapping[str, str]] = None,
    entitlements_path: Optional[Path] = None,
    aionyn_token: Optional[str] = None,
    aionyn_secret: Optional[str] = None,
) -> ResolvedWorkflowRuntime:
    """Resolve and export the unified Aither + OpenCopilot + ``aither-fusion`` runtime env on ``awsh`` startup.

    Precedence:
      1. Explicit ``workflow_id`` (``--workflow <id>``) — fails closed if locked or unknown.
      2. ``AITHER_COPILOT_WORKFLOW`` environment variable — fails closed if locked or unknown.
      3. Persisted active workflow in ``~/.aither/copilot_runtime.json`` (falls back to free ``coding`` if revoked).
      4. Free default ``coding`` (``Aither + OpenCopilot + awsh + awdk``, ``aither-fusion``, ``AitherCore-14B-Spine-v2.1``).
    """
    target_env: MutableMapping[str, str] = os.environ if env is None else env
    explicit = (workflow_id or "").strip().lower() or None
    if explicit is None:
        env_wf = (target_env.get("AITHER_COPILOT_WORKFLOW") or "").strip().lower()
        if env_wf:
            explicit = env_wf

    runtime = CopilotWorkflowRuntime(
        aither_home=aither_home,
        entitlements_path=entitlements_path,
        aionyn_token=aionyn_token,
        aionyn_secret=aionyn_secret,
    )
    resolved = runtime.resolve(explicit, persist=persist)
    for k, v in resolved.to_env().items():
        target_env[k] = v
    return resolved


def format_runtime_badge(resolved: ResolvedWorkflowRuntime) -> str:
    tier_tag = "Free Default" if resolved.workflow.is_default else resolved.workflow.tier.title()
    return (
        f"{resolved.stack} · {resolved.fusion_engine} "
        f"({resolved.workflow.fusion_preset}/{resolved.workflow.fusion_mode}) · "
        f"{resolved.workflow.name} [{tier_tag}] · {resolved.workflow.lora_cartridge}"
    )


def cmd_copilot(args: Any) -> int:
    """Handler for ``awsh copilot status|workflows|use|install``."""
    subcmd = getattr(args, "copilot_command", None) or "status"
    as_json = bool(getattr(args, "json", False))
    home_raw = str(getattr(args, "aither_home", "") or "").strip()
    runtime = CopilotWorkflowRuntime(aither_home=Path(home_raw) if home_raw else None)

    if subcmd == "status":
        data = runtime.status_payload()
        if as_json:
            print(json.dumps(data, indent=2))
        else:
            rc = data["runtime_config"]
            wf = data["workflow"]
            tier_badge = "FREE DEFAULT" if wf.get("is_default") else str(wf.get("tier", "")).upper()
            print(
                f"OpenCopilot Default Runtime — {rc['stack']}\n"
                f"  Fusion Engine   : {rc['fusion_engine']} ({rc['fusion_preset']}/{rc['fusion_mode']})\n"
                f"  Default Model   : {rc['default_model']}\n"
                f"  Active Workflow : {wf['name']} ({wf['id']}) [{tier_badge}]\n"
                f"  LoRA Cartridge  : {rc['lora_cartridge']}\n"
                f"  Agent Crew      : {', '.join(rc['agents'])}\n"
                f"  Required Packs  : {', '.join(rc['required_packs'])}\n"
                f"  Notebook (.anb) : {rc['notebook_template']} ({rc['anb_output_type']})"
            )
        return 0

    if subcmd in ("workflows", "list", "ls"):
        data = runtime.list_workflows_payload(
            installed_only=bool(getattr(args, "installed_only", False))
        )
        if as_json:
            print(json.dumps(data, indent=2))
        else:
            print(f"Copilot Workflow Plugins — {DEFAULT_RUNTIME_STACK} (active: {data['active_workflow_id']})")
            for wf in data["workflows"]:
                mark = "*" if wf["active"] else " "
                lock = "UNLOCKED" if wf["entitled"] else f"LOCKED ({wf['price_label']})"
                print(
                    f" {mark} {wf['id']:16s} [{lock:18s}] {wf['name']} — "
                    f"{wf['lora_cartridge']} ({wf['fusion_preset']}/{wf['fusion_mode']}) · SKU: {wf['shop_sku']}"
                )
        return 0

    if subcmd == "use":
        wid = str(getattr(args, "workflow_id", "") or "").strip()
        try:
            resolved = runtime.use(wid)
        except WorkflowNotFoundError as exc:
            if as_json:
                print(json.dumps({"ok": False, "error": "workflow_not_found", "message": str(exc)}, indent=2))
            else:
                print(f"Error: {exc}", file=sys.stderr)
            return 2
        except WorkflowEntitlementError as exc:
            if as_json:
                print(json.dumps(exc.payload, indent=2))
            else:
                print(f"Entitlement required: {exc.decision.upgrade_hint}", file=sys.stderr)
            return 2

        payload = resolved.to_activation_payload()
        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Activated: {format_runtime_badge(resolved)}")
        return 0

    if subcmd == "install":
        target = str(getattr(args, "target", "") or "").strip()
        try:
            res = runtime.install(target)
        except (WorkflowNotFoundError, ValueError, OSError) as exc:
            if as_json:
                print(json.dumps({"ok": False, "error": "workflow_install_failed", "message": str(exc)}, indent=2))
            else:
                print(f"Error: {exc}", file=sys.stderr)
            return 2

        if as_json:
            print(json.dumps(res, indent=2))
        else:
            print(f"Installed workflow plugin '{res['workflow_id']}' -> {res['manifest_path']}")
            if not res["entitled"] and res.get("upgrade_hint"):
                print(f"  Note: {res['upgrade_hint']}")
        return 0

    print("Usage: awsh copilot [status|workflows|use <id>|install <id|path>]", file=sys.stderr)
    return 1
