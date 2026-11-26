"""Validate all Kubernetes YAML manifests against Assignment 03 & check_platform.py invariants."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
K8S_DIR = ROOT / "k8s"


def _load_all_manifests() -> list[tuple[Path, dict]]:
    docs: list[tuple[Path, dict]] = []
    for path in sorted(K8S_DIR.rglob("*.yaml")):
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            if isinstance(doc, dict) and doc.get("kind"):
                docs.append((path, doc))
    return docs


def test_k8s_manifests_valid_yaml_unique_names_and_security_invariants() -> None:
    docs = _load_all_manifests()
    assert len(docs) >= 20

    # Ensure no accidental duplicate (kind, name) inside base/
    base_keys: set[tuple[str, str]] = set()
    for path, doc in docs:
        kind = doc["kind"]
        meta = doc.get("metadata", {})
        name = meta.get("name", "")
        if "base" in path.parts and kind not in {"Kustomization"}:
            key = (kind, name)
            assert key not in base_keys, f"Duplicate {key} in {path}"
            base_keys.add(key)

        if kind in {"Namespace", "Kustomization"} or path.name == "secret-placeholder.yaml":
            continue
        assert meta.get("namespace") == "rahbar", f"{path} {kind}/{name} missing namespace rahbar"
        assert kind != "Secret", f"Real Secret must never be committed in {path}"

        if kind in {"Deployment", "StatefulSet", "Job", "CronJob"}:
            spec = doc["spec"]["jobTemplate"]["spec"] if kind == "CronJob" else doc["spec"]
            pod = spec["template"]["spec"]
            assert pod.get("automountServiceAccountToken") is False, f"{path} {name} must disable token mount"
            assert pod.get("serviceAccountName"), f"{path} {name} missing serviceAccountName"
            assert pod.get("securityContext", {}).get("runAsNonRoot") is True, f"{path} {name} must set runAsNonRoot"
            for container in pod.get("containers", []) + pod.get("initContainers", []):
                sc = container.get("securityContext", {})
                assert sc.get("readOnlyRootFilesystem") is True, f"{path} {container['name']} must be readOnlyRootFilesystem"
                assert sc.get("allowPrivilegeEscalation") is False
                assert sc.get("capabilities", {}).get("drop") == ["ALL"]
                res = container.get("resources", {})
                for bound in ("requests", "limits"):
                    assert res.get(bound, {}).get("cpu") and res.get(bound, {}).get("memory"), (
                        f"{path} {container['name']} missing {bound}"
                    )


def test_deploy_py_networkpolicy_indices_preserved() -> None:
    docs = list(yaml.safe_load_all((K8S_DIR / "base" / "networkpolicy.yaml").read_text(encoding="utf-8")))
    by_name = {d["metadata"]["name"]: d for d in docs}
    # scripts/deploy.py patches /spec/egress/1/to/0/ipBlock/cidr on these two policies
    for np_name in ("allow-api-egress", "allow-indexer-egress"):
        egress = by_name[np_name]["spec"]["egress"]
        assert "ipBlock" in egress[1]["to"][0] and egress[1]["ports"][0]["port"] == 11434


def test_gate_configmap_and_eval_job_syntax() -> None:
    gate_cm = yaml.safe_load((K8S_DIR / "base" / "gate-configmap.yaml").read_text(encoding="utf-8"))
    for key in ("MAX_RECALL5_DROP", "MIN_FAITHFULNESS", "MAX_P95_LATENCY_MS", "MIN_ABSTENTION_CORRECTNESS", "MIN_CITATION_VALIDITY"):
        assert key in gate_cm["data"]

    runner_cm = yaml.safe_load((K8S_DIR / "base" / "eval-runner-configmap.yaml").read_text(encoding="utf-8"))
    compile(runner_cm["data"]["run_eval_job.py"], "run_eval_job.py", "exec")

    eval_job = yaml.safe_load((K8S_DIR / "eval-job.yaml").read_text(encoding="utf-8"))
    assert eval_job["kind"] == "Job"
    assert eval_job["spec"]["backoffLimit"] == 0
    assert eval_job["spec"]["template"]["spec"]["restartPolicy"] == "Never"
