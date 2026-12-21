"""``aither model`` → Local models runs the desktop's Local Models setup in the terminal."""

from __future__ import annotations

import pytest


def _picker_keys(config: dict) -> list[str]:
    from aither_cli.main_provider_setup import _build_provider_picker_rows

    return [key for key, _, _ in _build_provider_picker_rows(config, "", {}, {})[0]]


def test_local_models_row_follows_the_engine_pin_and_exclusions():
    from aither_cli.local_runtime import binaries

    assert ("llamacpp" in _picker_keys({})) == (binaries.unavailable_reason("cpu") is None)
    assert "llamacpp" not in _picker_keys({"model_catalog": {"excluded_providers": ["llama.cpp"]}})


@pytest.mark.parametrize("outcome", ["done", "error"])
def test_picked_model_runs_the_quickstart_job_and_reports_how_it_ended(monkeypatch, capsys, outcome):
    """The CLI starts the same quickstart job the desktop's button does and reports that job's
    terminal state; only a finished job claims the default changed."""
    import aither_cli.main_provider_setup as provider_setup
    from aither_cli import setup
    from aither_cli.model_setup_flows_local import _model_flow_local
    from aither_cli.web_routers import local_models as lm

    row = {"id": "tiny", "display_name": "Tiny", "fits": True, "needs_engine": False, "recommended": True,
           "downloaded": False, "size_label": "1.0 GB", "fit_summary": "runs fully on your GPU"}
    monkeypatch.setattr(lm, "local_models_hardware", lambda: {"gpu_name": "GPU", "vram_label": "8.0 GB"})
    monkeypatch.setattr(lm, "local_models_status", lambda: {
        "runtime_installed": True, "tag": "b1", "runtime_backend": "cpu", "models": [], "active_model_id": None})
    monkeypatch.setattr(lm, "local_models_catalog", lambda: {"models": [row]})
    started = []

    def quickstart(body):
        started.append(body.model_id)
        job = lm._job("quickstart", "Tiny", model_id=body.model_id)

        def run():
            lm._step(job, "downloading", "Downloading Tiny")
            if outcome == "error":
                raise RuntimeError("disk full")
            lm._finish(job, "Tiny is ready — new chats use it")

        lm._spawn_job(job, "test-quickstart", run, resumable=True)
        return {"job_id": job["job_id"]}

    monkeypatch.setattr(lm, "local_models_quickstart", quickstart)
    monkeypatch.setattr(provider_setup, "_prompt_provider_choice", lambda labels, default=0, title="": default)
    monkeypatch.setattr(setup, "prompt_yes_no", lambda question, default=True: True)

    _model_flow_local({}, "")

    out = capsys.readouterr().out
    assert started == ["tiny"]
    if outcome == "done":
        assert "✓ Tiny is ready" in out and "Default model set to: Tiny" in out
    else:
        assert "✗ disk full" in out and "Default model set to" not in out


# ---------------------------------------------------------------------------
# awzeal-first local setup (zero llama.cpp trap for Aither 5-family models)
# ---------------------------------------------------------------------------


def test_model_flow_local_awzeal_first_live_10000_and_on_disk_never_downloads_llamacpp(
    monkeypatch, capsys, tmp_path
):
    """When native awzeal is running on :10000 / on-disk Aither GGUFs exist:
    - prints Engine: awzeal (native · aitherkvcache tq2), NEVER llama.cpp b12969
    - stars AitherZeal-35B-v2-128E on 12 GiB GPU
    - activates [on disk] Aither model via ensure_local_model_loaded with ZERO download prompt
    - persists Local awzeal-d (:10000) as default."""
    import aither_cli.main_provider_setup as provider_setup
    import aither_cli.model_setup_flows_local as mfl
    from aither_cli import setup
    from aither_cli.aither_model_roster import LocalActivationResult

    gguf_128e = tmp_path / "AitherZeal-35B-v2-128E-PTQ1_0-MoTE.gguf"
    gguf_bits = tmp_path / "AitherBits-4B-v3-Hadamard-PTQ2_A32.gguf"
    gguf_128e.write_bytes(b"GGUF" + b"\0" * 64)
    gguf_bits.write_bytes(b"GGUF" + b"\0" * 64)

    live_health = {
        "status": "ok",
        "engine": "awzeal-qwen4-v2",
        "model": "aitherzeal-35b-5070",
        "gguf": gguf_128e.name,
        "vision": True,
        "max_ctx": 1048576,
        "kv_quant": "tq2",
        "ple_mode": "ssd-lru",
        "gpu_name": "NVIDIA GeForce RTX 5070 Laptop GPU",
    }
    monkeypatch.setattr(
        mfl,
        "probe_local_awzeal_environment",
        lambda **_kw: {
            "detected": True,
            "health": live_health,
            "on_disk_map": {
                "aitherzeal-35b-128e": gguf_128e,
                "aitherbits-4b-v3-omni": gguf_bits,
            },
            "extra_ggufs": [],
            "units": ["awzeal-v2-5070.service"],
            "native_libs": ["/opt/awzeal/out-bonsai/libawzeal_qwen4_v2.so"],
            "binaries": ["/usr/local/bin/adk"],
            "api_url": "http://127.0.0.1:10000/v1",
        },
    )
    monkeypatch.setattr(
        "aither_cli.aither_model_roster.probe_host_memory_mb",
        lambda: (12231, 30720, "NVIDIA GeForce RTX 5070 Laptop GPU"),
    )
    monkeypatch.setattr(mfl, "local_models_available", lambda: True)

    seen_labels: list[str] = []

    def _pick(labels, default=0, title=""):
        seen_labels.extend(labels)
        # Pick the [on disk] AitherBits-4B-v3-Omni row
        return next(i for i, lbl in enumerate(labels) if "AitherBits-4B-v3-Omni" in lbl)

    monkeypatch.setattr(provider_setup, "_prompt_provider_choice", _pick)
    monkeypatch.setattr(
        setup,
        "prompt_yes_no",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Must not prompt to download an on-disk Aither model")),
    )

    loaded_calls: list[tuple[str, str, bool]] = []

    def _fake_ensure(model_id, *, base_url="", allow_pull=True, **_kw):
        loaded_calls.append((model_id, base_url, allow_pull))
        return LocalActivationResult(
            ok=True,
            model_id="aitherbits-4b-v3-omni",
            base_url="http://127.0.0.1:10000/v1",
            context_length=262144,
            kv_quant="tq2",
            aitherkvcache=True,
            backend_badge="GPU (RTX 5070)",
            status_message="Loaded aitherbits-4b-v3-omni on :10000 via awzeal-local-gpu.service (GPU)",
        )

    monkeypatch.setattr("aither_cli.aither_model_roster.ensure_local_model_loaded", _fake_ensure)
    saved_cfgs: list[dict] = []
    monkeypatch.setattr("aither_cli.config.save_config", lambda cfg: saved_cfgs.append(dict(cfg)))

    cfg: dict = {}
    mfl._model_flow_local(cfg, "")

    out = capsys.readouterr().out
    assert "Engine:   awzeal (native · aitherkvcache tq2)" in out
    assert "1M ctx" in out
    assert "llama.cpp b12969" not in out
    assert "Default model set to: AitherBits-4B-v3-Omni (via Local awzeal-d (:10000))" in out
    assert "Backend: GPU (RTX 5070)" in out

    # Top row is starred AitherZeal-35B-v2-128E [loaded · 1M tq2 · GPU · NVMe KV · vision]
    assert seen_labels[0].startswith("★ AitherZeal-35B-v2-128E")
    assert "[loaded · 1M tq2 · GPU · NVMe KV · vision]" in seen_labels[0]
    assert any("AitherBits-4B-v3-Omni" in lbl and "[on disk" in lbl for lbl in seen_labels)
    assert mfl._THIRD_PARTY_OPTION in seen_labels
    assert seen_labels.index(mfl._THIRD_PARTY_OPTION) == len(seen_labels) - 2

    # Activated with allow_pull=False and persisted Local awzeal-d (:10000)
    assert loaded_calls == [("aitherbits-4b-v3-omni", "http://127.0.0.1:10000/v1", False)]
    assert cfg["model"]["default"] == "aitherbits-4b-v3-omni"
    assert cfg["model"]["base_url"] == "http://127.0.0.1:10000/v1"
    assert saved_cfgs


def test_model_flow_local_cpu_recommends_aitherbits_and_installable_uses_adk_not_llamacpp(
    monkeypatch, capsys
):
    """On CPU/low-VRAM hosts, AitherBits-4B-v3-Omni is recommended and installing an Aither
    model uses install_local_aither_model() (ADK + awzeal), NEVER llama.cpp."""
    import aither_cli.main_provider_setup as provider_setup
    import aither_cli.model_setup_flows_local as mfl
    from aither_cli import setup
    from aither_cli.aither_model_roster import LocalActivationResult

    monkeypatch.setattr(
        mfl,
        "probe_local_awzeal_environment",
        lambda **_kw: {
            "detected": True,
            "health": None,
            "on_disk_map": {},
            "extra_ggufs": [],
            "units": [],
            "native_libs": [],
            "binaries": ["/usr/local/bin/adk"],
            "api_url": "http://127.0.0.1:10000/v1",
        },
    )
    monkeypatch.setattr("aither_cli.aither_model_roster.probe_host_memory_mb", lambda: (0, 16384, ""))
    monkeypatch.setattr(mfl, "local_models_available", lambda: True)

    seen_labels: list[str] = []
    seen_prompts: list[str] = []

    def _pick(labels, default=0, title=""):
        seen_labels.extend(labels)
        return default

    monkeypatch.setattr(provider_setup, "_prompt_provider_choice", _pick)
    monkeypatch.setattr(setup, "prompt_yes_no", lambda q, default=True: seen_prompts.append(q) or True)

    installed: list[str] = []

    def _fake_install(model_id, *, base_url="", **_kw):
        installed.append(model_id)
        return LocalActivationResult(
            ok=True,
            model_id=model_id,
            base_url="http://127.0.0.1:10000/v1",
            context_length=262144,
            kv_quant="tq2",
            aitherkvcache=True,
            pulled=True,
            backend_badge="CPU (6 threads · 0 MiB VRAM)",
        )

    monkeypatch.setattr("aither_cli.aither_model_roster.install_local_aither_model", _fake_install)
    monkeypatch.setattr("aither_cli.config.save_config", lambda cfg: None)

    cfg: dict = {}
    mfl._model_flow_local(cfg, "")

    out = capsys.readouterr().out
    assert "Engine:   awzeal (native · aitherkvcache tq2)" in out
    assert seen_labels[0].startswith("★ AitherBits-4B-v3-Omni")
    assert "[installable" in seen_labels[0]
    assert installed == ["aitherbits-4b-v3-omni"]
    assert seen_prompts and "Aither ADK / awzeal" in seen_prompts[0]
    assert "llama.cpp" not in seen_prompts[0].lower()


def test_model_flow_local_third_party_submenu_strictly_excludes_aither_models(monkeypatch):
    """Picking 'More third-party GGUF models (llama.cpp)...' must NEVER offer llama.cpp to run
    any AitherZeal/AitherCore/AitherBits/AitherGale/AitherApex model."""
    import aither_cli.main_provider_setup as provider_setup
    import aither_cli.model_setup_flows_local as mfl
    from aither_cli.web_routers import local_models as lm

    monkeypatch.setattr(lm, "local_models_hardware", lambda: {"gpu_name": "RTX 5070", "vram_label": "12.0 GB"})
    monkeypatch.setattr(
        lm,
        "local_models_status",
        lambda: {
            "runtime_installed": False,
            "configured_tag": "b12969",
            "models": [{"id": "AitherZeal-35B-v2-PTQ1_0-MoTE", "size_label": "21.9 GB"}],
            "active_model_id": None,
        },
    )
    monkeypatch.setattr(
        lm,
        "local_models_catalog",
        lambda: {
            "models": [
                {
                    "id": "aitherzeal-35b-orchestrator",
                    "family": "AitherZeal",
                    "display_name": "AitherZeal 35B Orchestrator",
                    "fits": True,
                    "needs_engine": False,
                    "recommended": False,
                    "downloaded": False,
                    "size_label": "21.9 GB",
                    "fit_summary": "spilled",
                },
                {
                    "id": "aithercore-14b-mixed",
                    "family": "AitherCore",
                    "display_name": "AitherCore 14B Mixed",
                    "fits": True,
                    "needs_engine": False,
                    "recommended": False,
                    "downloaded": False,
                    "size_label": "6.0 GB",
                    "fit_summary": "gpu",
                },
                {
                    "id": "qwen3.5-9b",
                    "family": "Qwen",
                    "display_name": "Qwen3.5 9B",
                    "fits": True,
                    "needs_engine": False,
                    "recommended": True,
                    "downloaded": False,
                    "size_label": "5.5 GB",
                    "fit_summary": "fits GPU",
                },
            ]
        },
    )
    seen_third_party: list[str] = []

    def _pick(labels, default=0, title=""):
        seen_third_party.extend(labels)
        return len(labels) - 1  # Leave unchanged

    monkeypatch.setattr(provider_setup, "_prompt_provider_choice", _pick)

    mfl._model_flow_local_llamacpp({}, exclude_aither=True)

    joined = "\n".join(seen_third_party)
    assert "Qwen3.5 9B" in joined
    assert "AitherZeal" not in joined
    assert "AitherCore" not in joined


def test_aither_connect_mode_pick_2_routes_to_awzeal_local_flow(monkeypatch):
    """Connect Aither option 3 (mode_pick == 2) launches _model_flow_local whenever awzeal is
    detected, even if PM has no llama.cpp binary pin."""
    import aither_cli.aither_connect as ac
    import aither_cli.model_setup_flows_local as mfl
    from aither_cli import setup

    monkeypatch.setattr(ac, "check_adk_harness_health", lambda: False)
    monkeypatch.setattr(setup, "prompt_choice", lambda *a, **kw: 2)
    monkeypatch.setattr(mfl, "awzeal_local_available", lambda: True)
    monkeypatch.setattr(mfl, "local_models_available", lambda: False)

    called: list[dict] = []
    monkeypatch.setattr(mfl, "_model_flow_local", lambda cfg, *_a, **_kw: called.append(cfg))

    cfg: dict = {}
    ac.setup_aither_connect(cfg)
    assert len(called) == 1

