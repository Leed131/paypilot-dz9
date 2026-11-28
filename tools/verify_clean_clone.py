"""Run the required L10 Docker calibration once from a clean clone and retain proof."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
MODEL = "ollama:qwen2.5:7b"
DIGEST = "845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e"
SET_SHA = "dd685f9722b0159230822dadc4e3d169aa9690e7eb758f466303645df99fbf8f"
COMMAND = ["docker", "compose", "run", "--rm", "--entrypoint", "python", "eval",
           "tools/calibrate_run.py", "l09_labels"]
PENDING = "**Статус chain-ready: PENDING — потрібен реальний запуск на чистому клоні Mac.**"
RECOMMENDATION_PENDING = "**Chain-ready: PENDING**, чистый клон ещё не проверен. Требуется 150 вызовов, `reports/calibration-l09_labels-*.json`, поле `judge_model`:"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode().strip()


def dump(path, data):
    with path.open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.write("\n")


def target_from_origin(origin):
    if origin.startswith("git@github.com:"):
        path = origin[len("git@github.com:"):]
    else:
        parsed = urlsplit(origin)
        if parsed.hostname != "github.com" or parsed.scheme not in ("https", "ssh"):
            raise ValueError("The clone origin must be the homework GitHub repository.")
        path = parsed.path.lstrip("/")
    return path.removesuffix(".git") if hasattr(path, "removesuffix") else (path[:-4] if path.endswith(".git") else path)


def preflight_documents():
    proof_path = ROOT / "reports/l10-chain-ready-check.json"
    if proof_path.exists() or proof_path.is_symlink():
        raise ValueError("A clean-clone proof already exists; do not repeat 150 calls through this verifier.")
    for name in ("README.md", "README.local.md"):
        if (ROOT / name).read_text(encoding="utf-8").count(PENDING) != 1:
            raise ValueError("Unexpected pending marker in " + name)
    if (ROOT / "model-selection-recommendation.md").read_text(encoding="utf-8").count(RECOMMENDATION_PENDING) != 1:
        raise ValueError("Unexpected readiness marker in the recommendation.")
    readiness = json.loads((ROOT / "reports/l10-homework-readiness.json").read_text())
    expected = readiness.get("target_repository")
    origin = target_from_origin(git("config", "--get", "remote.origin.url"))
    if not expected or origin.lower() != expected.lower():
        raise ValueError("Clone the separate homework repository before running this proof.")
    return readiness


def validate(report, journal):
    data = json.loads(report.read_text())
    rows = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()]
    if (data.get("status") != "completed" or data.get("evaluations_completed") != 150
            or data.get("attempted_calls") != 150 or data.get("runs") != 5
            or data.get("set") != "l09_labels" or data.get("cases_completed") != 30
            or data.get("set_sha256") != SET_SHA or data.get("judge_model") != MODEL
            or data.get("temperature") != 0 or data.get("judge_format") != "schema"
            or data.get("invalid_evaluation_count") != 0):
        raise ValueError("The completed report does not satisfy the measured configuration.")
    installed = data["runtime"]["installed_model"]
    if (installed.get("digest") != DIGEST or installed.get("remote_host")
            or installed.get("remote_model") or not 0 < installed.get("size", 0) <= 6_000_000_000):
        raise ValueError("Local model identity or file-size contract differs.")
    frozen = (ROOT / "sets/l09_labels.jsonl").read_bytes()
    if hashlib.sha256(frozen).hexdigest() != SET_SHA:
        raise ValueError("The frozen input changed during the clean-clone run.")
    cases = [json.loads(line) for line in frozen.splitlines() if line.strip()]
    by_id = {case["id"]: case for case in cases}
    expected_pairs = {(case["id"], run) for case in cases for run in range(1, 6)}
    if (len(rows) != 150 or {(row["id"], row["run"]) for row in rows} != expected_pairs
            or any(row["status"] != "completed" or row["data_quality_errors"] for row in rows)):
        raise ValueError("Incomplete or invalid raw evaluation journal.")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "tools"))
    from judge import parse_output, SYSTEM_SHA256
    from calibrate_run import validate_case_trigger, summarize
    for row in rows:
        case = by_id[row["id"]]
        parsed, errors = parse_output(row["raw_model_response"], case["answer_under_test"])
        result = dict(parsed, data_quality_errors=errors)
        if row.get("backend_metadata", {}).get("done") is not True:
            result["data_quality_errors"].append("backend_response_not_done")
        validate_case_trigger(result, case["additional_metadata"]["criterion_id"])
        if (result["data_quality_errors"] != row["data_quality_errors"]
                or any(row[key] != value for key, value in parsed.items())
                or row.get("judge_model") != MODEL or row.get("judge_format") != "schema"
                or row.get("system_prompt_sha256") != SYSTEM_SHA256):
            raise ValueError("Raw output or evaluation identity differs in " + row["id"])
    computed = summarize(cases, rows)
    for key, value in computed.items():
        if data.get(key) != value:
            raise ValueError("Stored calibration summary differs from the raw journal: " + key)
    for source in (report, journal):
        mirror = ROOT / "evals/reports" / source.name
        if not mirror.is_file() or mirror.read_bytes() != source.read_bytes():
            raise ValueError("The evals/reports mirror differs from its original.")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="Commit and push only the successful proof and its documentation.")
    args = parser.parse_args()
    try:
        if git("status", "--porcelain", "--untracked-files=all"):
            raise ValueError("Start this check from a fresh, clean clone.")
        if Path(git("rev-parse", "--show-toplevel")).resolve() != ROOT.resolve():
            raise ValueError("The verification directory must be the clone root.")
        if args.publish and git("branch", "--show-current") != "main":
            raise ValueError("Publish the proof only from the homework main branch.")
        if (ROOT / ".env").exists() or (ROOT / ".env").is_symlink():
            raise ValueError("The clean-clone check must work without a personal .env.")
        readiness = preflight_documents()
        if sha(ROOT / "sets/l09_labels.jsonl") != SET_SHA:
            raise ValueError("Canonical calibration inputs differ.")
        before = set((ROOT / "reports").glob("calibration-l09_labels-*.json"))
        source_commit = git("rev-parse", "HEAD")
        env = dict(os.environ, JUDGE_MODEL=MODEL)
        for key in ("COMPOSE_FILE", "COMPOSE_ENV_FILES", "COMPOSE_PROFILES"):
            env.pop(key, None)
        # Build output must not be mixed with the preflight's single JSON object.
        print("Building the Git-capable eval image before metadata preflight.", flush=True)
        subprocess.run(["docker", "compose", "build", "eval"], cwd=ROOT, env=env, check=True)
        started_at = datetime.now(timezone.utc).isoformat()
        wall_start = time.perf_counter()
        # This metadata-only command performs zero generations and proves routing first.
        metadata = subprocess.run(COMMAND + ["--check-only"], cwd=ROOT, env=env,
                                  capture_output=True, text=True, check=True)
        ready = json.loads(metadata.stdout)
        installed = ready["runtime"]["installed_model"]
        if (ready.get("status") != "ready" or installed.get("digest") != DIGEST
                or installed.get("remote_host") or installed.get("remote_model")):
            raise ValueError("Docker preflight did not confirm the measured local model.")
        print("Running once: JUDGE_MODEL=" + MODEL + " " + " ".join(COMMAND), flush=True)
        result = subprocess.run(COMMAND, cwd=ROOT, env=env)
        if result.returncode:
            raise ValueError("Calibration stopped; preserve the new raw/partial files and report the error. Exit " + str(result.returncode))
        generated = set((ROOT / "reports").glob("calibration-l09_labels-*.json")) - before
        if len(generated) != 1:
            raise ValueError("Expected exactly one new canonical report.")
        report = generated.pop()
        journal = report.with_suffix(".evaluations.jsonl")
        data = validate(report, journal)
        if data.get("git_head") != source_commit:
            raise ValueError("The Docker calibration did not use the clean clone's recorded commit.")
        primary = json.loads((ROOT / "evals/reports/calibration-l09_labels_kit_v1-20261128T085923719424Z.json").read_text())
        key = lambda r: {c["id"]: (c["majority"], c["evidence_valid_majority"], c["stable"]) for c in r["cases"]}
        same = key(data) == key(primary)
        proof = {"status": "passed", "checked_at": datetime.now(timezone.utc).isoformat(),
                 "started_at": started_at, "clean_clone_before_generation": True,
                 "personal_env_present": False, "source_commit": source_commit,
                 "command": "JUDGE_MODEL=" + MODEL + " " + " ".join(COMMAND),
                 "model_generations": 150, "judge_model": MODEL, "model_digest": DIGEST,
                 "set_sha256": SET_SHA, "runs": 5, "report": report.relative_to(ROOT).as_posix(),
                 "report_sha256": sha(report), "journal_sha256": sha(journal),
                 "report_mirrors_identical": True, "agreement": data["agreement"],
                 "self_consistency": data["self_consistency"],
                 "calibration_elapsed_seconds": data["elapsed_seconds"],
                 "verification_wall_seconds_including_preflight": time.perf_counter()-wall_start,
                 "case_results_match_primary_native_measurement": same,
                 "full_live_agent_gate_measured": False}
        proof_path = ROOT / "reports/l10-chain-ready-check.json"
        dump(proof_path, proof)
        if not same:
            print("Clean-clone command passed, but case results differ from the native measurement. Raw proof preserved; review before publication.")
            return 3
        passed = "**Статус chain-ready: PASSED.** Чистий клон завершив 150 локальних оцінок; [доказ](reports/l10-chain-ready-check.json). Первинні вимірювання збережено."
        changed = []
        for name in ("README.md", "README.local.md"):
            path = ROOT / name
            text = path.read_text()
            if text.count(PENDING) != 1:
                raise ValueError("Unexpected pending marker in " + name)
            path.write_text(text.replace(PENDING, passed))
            changed.append(name)
        recommendation = ROOT / "model-selection-recommendation.md"
        text = recommendation.read_text()
        marker = RECOMMENDATION_PENDING
        if text.count(marker) != 1:
            raise ValueError("Unexpected readiness marker in the recommendation.")
        recommendation.write_text(text.replace(marker, "**Chain-ready: PASSED.** Чистый клон: 150 локальных оценок, `judge_model` заполнен; [доказ](reports/l10-chain-ready-check.json). Команда:"))
        changed.append("model-selection-recommendation.md")
        readiness_path = ROOT / "reports/l10-homework-readiness.json"
        readiness.update(status="homework_evidence_complete", real_clean_clone_chain_ready=True,
                         chain_ready_proof=proof_path.relative_to(ROOT).as_posix())
        readiness_path.write_text(json.dumps(readiness, ensure_ascii=False, indent=2) + "\n")
        changed.append(readiness_path.relative_to(ROOT).as_posix())
        selected = changed + [proof_path.relative_to(ROOT).as_posix(), report.relative_to(ROOT).as_posix(),
                              journal.relative_to(ROOT).as_posix(), "evals/reports/" + report.name,
                              "evals/reports/" + journal.name]
        if args.publish:
            subprocess.run(["git", "add", "--", *selected], cwd=ROOT, check=True)
            subprocess.run(["git", "commit", "-m", "Verify L10 chain-ready calibration on a clean clone"], cwd=ROOT, check=True)
            subprocess.run(["git", "push", "origin", "main"], cwd=ROOT, check=True)
        print(json.dumps({"status": "passed", "model_calls": 150, "proof": str(proof_path), "published": args.publish}, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        print("Stopped: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
