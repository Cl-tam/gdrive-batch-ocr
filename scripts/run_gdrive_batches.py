#!/usr/bin/env python3
"""
Token-minimal, rate-limit-resilient end-to-end Google Drive batch OCR orchestrator.

Workflow:
1. Recursively inventory PDFs inside a Google Drive folder (skips backup / OCR folders).
2. Split into sequential batches: max 50 files OR max 500 MB per batch (single file > 500 MB runs alone).
3. With --inventory-only: print plan and exit (zero downloads, zero Drive writes).
4. Create (or reuse) one Original_Backup_YYYYMMDD folder inside the source Drive folder.
5. For each batch sequentially:
   - Download only the current batch's PDFs to input/<name>/batch_N/
   - Run scripts/analyze_and_ocr.py on the batch (auto text-layer skip + auto CJK/EN detection + OCRmyPDF --optimize 3)
   - For each ocr_ok PDF: back up original into Original_Backup_YYYYMMDD (preserving subfolder path),
     verify backup byte size, then replace original in place (gdrive mutate update) and verify size
   - Leave skipped_has_text and failed PDFs completely untouched on Drive
   - Immediately delete local input/<name>/batch_N/ and output/<name>/batch_N/ PDFs after verification
6. Upload consolidated report.md and report.csv into Original_Backup_YYYYMMDD.

All Google Drive calls use the official `gdrive` CLI with automatic backoff on HTTP 403 rateLimitExceeded.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


DEFAULT_SKIP_PREFIXES = ("Original_Backup_", "OCR_Output_", "OCR PDF", "OCR Text")


def extract_folder_id(folder_arg: str) -> str:
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", folder_arg)
    return m.group(1) if m else folder_arg.strip()


def run_gdrive(args: list[str], max_retries: int = 8) -> tuple[bool, str, str]:
    """Run a `gdrive` CLI command with automatic backoff on rateLimitExceeded."""
    cmd = ["gdrive"] + args
    for attempt in range(max_retries):
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode == 0:
            return True, proc.stdout, proc.stderr
        combined = (proc.stderr or "") + (proc.stdout or "")
        if "rateLimitExceeded" in combined or "RATE_LIMIT_EXCEEDED" in combined:
            wait = min(60, 8 * (attempt + 1))
            print(f"  [rate limit] waiting {wait}s before retry {attempt + 1}/{max_retries}: {' '.join(args[:4])}", flush=True)
            time.sleep(wait)
            continue
        return False, proc.stdout, proc.stderr
    return False, "", f"Rate limit exceeded after {max_retries} retries"


def gdrive_ls(folder_id: str) -> list[dict[str, Any]]:
    ok, out, err = run_gdrive(["readonly", "ls", folder_id, "--json"])
    if not ok:
        print(f"  [warn] ls failed on {folder_id}: {err.strip()[:200]}", flush=True)
        return []
    raw = out.strip()
    return json.loads(raw) if raw else []


def gdrive_info_size(file_id: str) -> int | None:
    ok, out, _ = run_gdrive(["readonly", "info", file_id])
    if not ok:
        return None
    m = re.search(r"Size:\s+([\d.]+)\s*(B|KB|MB|GB)", out)
    if not m:
        return None
    return -1  # readable confirmation; exact bytes checked via parent ls where needed


def gdrive_parent_file_bytes(parent_id: str, file_id: str) -> int | None:
    items = gdrive_ls(parent_id)
    for it in items:
        if it.get("id") == file_id:
            try:
                return int(it.get("size") or 0)
            except ValueError:
                return None
    return None


def gdrive_mkdir(name: str, parent_id: str) -> str:
    ok, out, err = run_gdrive(["mutate", "mkdir", name, "--parent", parent_id, "--json"])
    if not ok:
        raise RuntimeError(f"Failed to create folder '{name}' in {parent_id}: {err.strip()}")
    # Output format: "Created folder: NAME (ID: xxx)" or JSON
    m = re.search(r"\(ID:\s*([A-Za-z0-9_-]+)\)", out)
    if m:
        return m.group(1)
    try:
        data = json.loads(out)
        if isinstance(data, dict) and data.get("id"):
            return str(data["id"])
    except Exception:
        pass
    raise RuntimeError(f"Could not parse created folder ID from: {out.strip()}")


def inventory_folder(root_id: str, skip_prefixes: tuple[str, ...]) -> dict[str, Any]:
    pdfs: list[dict[str, Any]] = []
    skipped_folders: list[str] = []
    queue: list[tuple[str, str]] = [(root_id, "")]
    visited = 0

    while queue:
        fid, prefix = queue.pop(0)
        visited += 1
        items = gdrive_ls(fid)
        for it in items:
            name = it.get("name", "")
            mime = it.get("mimeType", "")
            item_id = it.get("id", "")
            rel = f"{prefix}/{name}" if prefix else name
            if mime == "application/vnd.google-apps.folder":
                if any(name.startswith(p) for p in skip_prefixes):
                    skipped_folders.append(rel)
                    continue
                queue.append((item_id, rel))
            elif name.lower().endswith(".pdf") or mime == "application/pdf":
                pdfs.append({
                    "id": item_id,
                    "name": name,
                    "rel_path": rel,
                    "parent_id": fid,
                    "size": int(it.get("size") or 0),
                    "modifiedTime": it.get("modifiedTime", ""),
                })
        time.sleep(0.15)

    pdfs.sort(key=lambda x: x["rel_path"].lower())
    total_bytes = sum(p["size"] for p in pdfs)
    return {
        "root_id": root_id,
        "folders_scanned": visited,
        "skipped_folders": skipped_folders,
        "pdf_count": len(pdfs),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "pdfs": pdfs,
    }


def plan_batches(pdfs: list[dict[str, Any]], max_files: int, max_bytes: int) -> list[list[dict[str, Any]]]:
    batches: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_bytes = 0

    for p in pdfs:
        sz = int(p.get("size") or 0)
        if sz > max_bytes:
            if cur:
                batches.append(cur)
                cur, cur_bytes = [], 0
            batches.append([p])
            continue
        if cur and (len(cur) >= max_files or cur_bytes + sz > max_bytes):
            batches.append(cur)
            cur, cur_bytes = [], 0
        cur.append(p)
        cur_bytes += sz

    if cur:
        batches.append(cur)
    return batches


def ensure_backup_subfolder(
    backup_root_id: str,
    rel_dir: str,
    folder_cache: dict[str, str],
) -> str:
    """Create nested folders inside backup_root_id matching rel_dir (e.g. 'Sub/A')."""
    if not rel_dir or rel_dir == ".":
        return backup_root_id
    cur_id = backup_root_id
    cur_path = ""
    for part in rel_dir.replace("\\", "/").split("/"):
        if not part:
            continue
        cur_path = f"{cur_path}/{part}" if cur_path else part
        if cur_path in folder_cache:
            cur_id = folder_cache[cur_path]
            continue
        # Check if already exists
        existing = [
            it for it in gdrive_ls(cur_id)
            if it.get("mimeType") == "application/vnd.google-apps.folder" and it.get("name") == part
        ]
        if existing:
            cur_id = existing[0]["id"]
        else:
            cur_id = gdrive_mkdir(part, cur_id)
        folder_cache[cur_path] = cur_id
    return cur_id


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="All-in-one Google Drive batch local PDF OCR orchestrator.")
    parser.add_argument("--folder", required=True, help="Google Drive folder ID or URL.")
    parser.add_argument("--name", required=True, help="Short local workspace name for this folder (e.g. iDB).")
    parser.add_argument("--base", type=Path, default=Path(r"C:\Users\timta\.gemini\antigravity\scratch\gdrive-ocr"))
    parser.add_argument("--max-files", type=int, default=50, help="Max PDFs per batch (default: 50).")
    parser.add_argument("--max-mb", type=int, default=500, help="Max total MB per batch (default: 500).")
    parser.add_argument("--optimize", type=int, default=3, choices=[0, 1, 2, 3], help="OCRmyPDF optimize level (default: 3).")
    parser.add_argument("--output-type", default="pdfa", choices=["pdfa", "pdf", "auto"])
    parser.add_argument("--skip-folders", default=",".join(DEFAULT_SKIP_PREFIXES), help="Comma-separated folder name prefixes to skip.")
    parser.add_argument("--reuse-manifest", action="store_true", help="Reuse existing logs/<name>/manifest.json if present.")
    parser.add_argument("--inventory-only", action="store_true", help="Only scan Drive and write manifest + batch plan.")
    parser.add_argument("--dry-run", action="store_true", help="Run inventory + download + analyze dry-run without replacing on Drive.")
    parser.add_argument("--keep-local", action="store_true", help="Do not delete local batch PDFs after completion.")
    args = parser.parse_args()

    root_id = extract_folder_id(args.folder)
    skip_prefixes = tuple(s.strip() for s in args.skip_folders.split(",") if s.strip())
    log_dir = args.base / "logs" / args.name
    log_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = log_dir / "manifest.json"
    plan_path = log_dir / "batch_plan.json"
    run_state_path = log_dir / "run_state.json"

    if args.reuse_manifest and manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        print(f"Reusing manifest: {manifest['pdf_count']} PDFs ({manifest['total_mb']} MB)", flush=True)
    else:
        print(f"Scanning Drive folder {root_id} ...", flush=True)
        manifest = inventory_folder(root_id, skip_prefixes)
        save_json(manifest_path, manifest)
        print(f"Inventory done: {manifest['folders_scanned']} folders, {manifest['pdf_count']} PDFs ({manifest['total_mb']} MB), skipped {len(manifest['skipped_folders'])} folders", flush=True)

    max_bytes = args.max_mb * 1024 * 1024
    batches = plan_batches(manifest["pdfs"], args.max_files, max_bytes)
    plan_summary = [
        {
            "batch": i + 1,
            "files": len(b),
            "size_mb": round(sum(x["size"] for x in b) / (1024 * 1024), 2),
        }
        for i, b in enumerate(batches)
    ]
    save_json(plan_path, {"max_files": args.max_files, "max_mb": args.max_mb, "batches": plan_summary})

    print(f"Planned {len(batches)} batch(es):", flush=True)
    for s in plan_summary:
        print(f"  Batch {s['batch']}: {s['files']} files, {s['size_mb']} MB", flush=True)

    if args.inventory_only or not batches:
        return 0

    run_state = load_json(run_state_path, {"backup_root_id": "", "folder_cache": {}, "replaced": [], "skipped": [], "failed": []})
    if not args.dry_run and not run_state.get("backup_root_id"):
        backup_name = f"Original_Backup_{dt.datetime.now().strftime('%Y%m%d')}"
        existing = [
            it for it in gdrive_ls(root_id)
            if it.get("mimeType") == "application/vnd.google-apps.folder" and it.get("name") == backup_name
        ]
        backup_root_id = existing[0]["id"] if existing else gdrive_mkdir(backup_name, root_id)
        run_state["backup_root_id"] = backup_root_id
        run_state["backup_name"] = backup_name
        save_json(run_state_path, run_state)
        print(f"Backup folder: {backup_name} (ID: {backup_root_id})", flush=True)

    ocr_script = Path(__file__).resolve().parent / "analyze_and_ocr.py"

    for b_idx, batch in enumerate(batches, start=1):
        print(f"\n=== Batch {b_idx}/{len(batches)} ({len(batch)} files, {plan_summary[b_idx-1]['size_mb']} MB) ===", flush=True)
        in_dir = args.base / "input" / args.name / f"batch_{b_idx}"
        out_dir = args.base / "output" / args.name / f"batch_{b_idx}"
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        # Download batch PDFs
        downloaded: dict[str, dict[str, Any]] = {}
        for p in batch:
            rel = p["rel_path"]
            if rel in run_state["replaced"] or rel in run_state["skipped"]:
                continue
            local_in = in_dir / Path(rel.replace("/", "\\"))
            local_in.parent.mkdir(parents=True, exist_ok=True)
            ok, _, err = run_gdrive(["readonly", "download", p["id"], "--out", str(local_in)])
            if not ok or not local_in.exists():
                print(f"  [download failed] {rel}: {err.strip()[:160]}", flush=True)
                run_state["failed"].append({"rel_path": rel, "stage": "download", "error": err.strip()[:200]})
                save_json(run_state_path, run_state)
                continue
            downloaded[rel] = p

        if not downloaded:
            print("  No files left to process in this batch.", flush=True)
            continue

        # Run local analyze_and_ocr.py
        cmd = [
            sys.executable,
            str(ocr_script),
            "--input", str(in_dir),
            "--output", str(out_dir),
            "--logs", str(log_dir),
            "--optimize", str(args.optimize),
            "--output-type", args.output_type,
        ]
        if args.dry_run:
            cmd.append("--dry-run")
        proc = subprocess.run(cmd)
        if proc.returncode != 0:
            print(f"  [warn] analyze_and_ocr.py exited with {proc.returncode}", flush=True)

        if args.dry_run:
            if not args.keep_local:
                shutil.rmtree(in_dir, ignore_errors=True)
                shutil.rmtree(out_dir, ignore_errors=True)
            continue

        # Load state.json written by analyze_and_ocr.py
        ocr_state = load_json(log_dir / "state.json", {"files": {}})
        files_state = ocr_state.get("files", {})
        all_batch_ok = True

        for rel, meta in downloaded.items():
            st = files_state.get(rel, {})
            status = st.get("status", "failed")
            if status == "skipped_has_text":
                if rel not in run_state["skipped"]:
                    run_state["skipped"].append(rel)
                continue
            if status != "ocr_ok":
                all_batch_ok = False
                run_state["failed"].append({"rel_path": rel, "stage": "ocr", "error": st.get("note", "unknown")})
                continue

            local_out = out_dir / Path(rel.replace("/", "\\"))
            if not local_out.exists():
                all_batch_ok = False
                run_state["failed"].append({"rel_path": rel, "stage": "verify", "error": "output_missing"})
                continue

            # Back up original into matching subfolder inside Original_Backup_YYYYMMDD
            rel_dir = str(Path(rel).parent).replace("\\", "/")
            backup_parent_id = ensure_backup_subfolder(run_state["backup_root_id"], rel_dir, run_state["folder_cache"])
            save_json(run_state_path, run_state)

            ok_cp, out_cp, err_cp = run_gdrive(["mutate", "cp", meta["id"], meta["name"], "--parent", backup_parent_id])
            if not ok_cp:
                all_batch_ok = False
                run_state["failed"].append({"rel_path": rel, "stage": "backup_cp", "error": err_cp.strip()[:200]})
                continue
            m_cp = re.search(r"\(ID:\s*([A-Za-z0-9_-]+)\)", out_cp)
            cp_id = m_cp.group(1) if m_cp else ""
            if cp_id:
                cp_bytes = gdrive_parent_file_bytes(backup_parent_id, cp_id)
                if cp_bytes is not None and meta["size"] > 0 and cp_bytes != meta["size"]:
                    all_batch_ok = False
                    run_state["failed"].append({"rel_path": rel, "stage": "backup_verify", "error": f"{cp_bytes}!={meta['size']}"})
                    continue

            # Replace original in place
            ok_up, _, err_up = run_gdrive(["mutate", "update", meta["id"], str(local_out)])
            if not ok_up:
                all_batch_ok = False
                run_state["failed"].append({"rel_path": rel, "stage": "update", "error": err_up.strip()[:200]})
                continue

            local_out_bytes = local_out.stat().st_size
            remote_bytes = gdrive_parent_file_bytes(meta["parent_id"], meta["id"])
            if remote_bytes is not None and remote_bytes != local_out_bytes:
                all_batch_ok = False
                run_state["failed"].append({"rel_path": rel, "stage": "update_verify", "error": f"{remote_bytes}!={local_out_bytes}"})
                continue

            run_state["replaced"].append(rel)
            save_json(run_state_path, run_state)
            print(f"  [replaced] {rel} ({meta['size']/1024/1024:.2f} -> {local_out_bytes/1024/1024:.2f} MB)", flush=True)

        save_json(run_state_path, run_state)

        # Clean up local PDFs for this batch
        if not args.keep_local and all_batch_ok:
            shutil.rmtree(in_dir, ignore_errors=True)
            shutil.rmtree(out_dir, ignore_errors=True)
            print(f"  [cleaned] removed local PDFs for batch {b_idx}", flush=True)
        elif not args.keep_local:
            print(f"  [kept] batch {b_idx} had failures; local files kept for inspection", flush=True)

    # Upload consolidated reports
    if not args.dry_run and run_state.get("backup_root_id"):
        for rname in ("report.md", "report.csv"):
            rpath = log_dir / rname
            if rpath.exists():
                run_gdrive(["mutate", "upload", str(rpath), "--parent", run_state["backup_root_id"]])

    print(
        f"\nALL DONE | replaced={len(run_state['replaced'])} "
        f"skipped={len(run_state['skipped'])} failed={len(run_state['failed'])}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
