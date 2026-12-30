---
name: gdrive-batch-ocr
description: >-
  Batch OCR PDFs in a Google Drive folder locally using OCRmyPDF and Tesseract,
  processing large sets in batches (max 50 files or 500 MB per batch),
  automatically skipping PDFs that already have a usable text layer (leaving
  them untouched), auto-detecting Traditional Chinese / Simplified Chinese /
  English per PDF, backing up each original scanned PDF into a new backup
  subfolder inside the original Drive folder, replacing the original file in
  place with the searchable PDF/A output (preserving file ID, link, and
  permissions), and deleting local input/output PDFs after each batch completes.
  Use when the user gives a Google Drive folder link and wants scanned PDFs
  converted into searchable PDFs locally with original backups and low disk usage.
---

# Google Drive Batch Local PDF OCR

End-to-end local OCR pipeline for Google Drive folders:
1. List PDFs in a Google Drive folder (`readonly`) and split them into **batches**: **max 50 files OR max 500 MB per batch** (whichever is reached first; a single PDF > 500 MB runs alone in its own batch).
2. Create one backup subfolder (`Original_Backup_YYYYMMDD`) inside the source Drive folder.
3. **For each batch sequentially** (finish Batch 1 completely before starting Batch 2):
   - Download only the current batch's PDFs to a local working folder (`input\batch_N\`).
   - Inspect each PDF page-by-page (`pypdfium2`): skip files with a full text layer (leave untouched on Drive); OCR only scan/mixed PDFs (`--skip-text`).
   - Auto-detect language per PDF (`eng`, `chi_tra+eng`, `chi_sim+eng`, or `chi_tra+chi_sim+eng`) via a fast Tesseract TSV confidence & character-set probe.
   - Run `ocrmypdf` locally (`--deskew --rotate-pages --skip-text --optimize 3 --output-type pdfa`) with resumable state and per-file error isolation.
   - Verify output PDFs (readable, page count matches, sample searchable text).
   - For each PDF that **was OCR'd**: back up the original file into `Original_Backup_YYYYMMDD`, verify the backup size matches, then **replace the original file in place** with the searchable PDF (`gdrive mutate update`, preserving file ID, link, and permissions).
   - **Clean up local PDFs immediately after the batch is verified on Drive**: delete both `input\batch_N\` and `output\batch_N\` PDFs (keep lightweight `logs\` reports/state).
4. After all batches complete, upload the consolidated `report.md` and `report.csv` into `Original_Backup_YYYYMMDD`. Files that did **not** need OCR remain completely untouched.

## Prerequisites (Windows)

- **Google Drive plugin / `gdrive` CLI** signed in (read + create/upload scope).
- **Python 3.11+** with `ocrmypdf` (includes `pypdfium2`, `pillow`).
- **Tesseract OCR 5.x** + **Ghostscript 10.x**.
- **Optional optimizers for `--optimize 3` (recommended)**: `pngquant.exe` and `jbig2.exe` (`jbig2enc`) in `%LOCALAPPDATA%\ocr-tools` (automatically added to `PATH` by `scripts/analyze_and_ocr.py`).
- Language packs in `%LOCALAPPDATA%\Tesseract-OCR\tessdata` (with `configs/` and `tessconfigs/` copied from Tesseract's `tessdata/`):
  - `chi_tra.traineddata`, `chi_tra_vert.traineddata`
  - `chi_sim.traineddata`, `chi_sim_vert.traineddata`
  - `eng.traineddata`, `osd.traineddata`
- User env var `TESSDATA_PREFIX` pointing to that `tessdata` directory.

> **Tip**: On Windows, if `TESSDATA_PREFIX` points to a user folder that lacks `configs/`, Tesseract fails with `read_params_file: Can't open hocr`. Always keep `configs/` and `tessconfigs/` alongside `*.traineddata`.

## Recommended Fast & Token-Minimal Entrypoint

For any folder with more than a few PDFs, **always run the all-in-one orchestrator** `scripts/run_gdrive_batches.py` instead of calling `gdrive` per file. It handles rate-limit backoff, 50-file / 500 MB batching, backup subfolder mirroring, in-place replacement, verification, and per-batch local PDF cleanup automatically in a single command (saving 95%+ LLM tokens):

```powershell
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$runner = "<SKILL_DIR>\scripts\run_gdrive_batches.py"

# 1. Read-only inventory & batch plan (zero downloads, zero Drive writes)
& $py $runner --folder "<FOLDER_URL_OR_ID>" --name "<FOLDER_NAME>" --inventory-only

# 2. Full automated run (reuses manifest.json, runs batches sequentially, cleans local PDFs per batch)
& $py $runner --folder "<FOLDER_URL_OR_ID>" --name "<FOLDER_NAME>" --reuse-manifest
```

*(Users can also run step 2 directly in their own PowerShell terminal for 0 LLM tokens.)*

---

## Manual Step-by-Step Workflow

### 1. List and confirm folder contents (readonly)

Extract `<FOLDER_ID>` from the Google Drive URL (`.../folders/<FOLDER_ID>`), then list contents:

```powershell
gdrive readonly tree <FOLDER_ID>
gdrive readonly ls <FOLDER_ID> --json
```

Confirm PDF filenames, sizes, and whether subfolders exist.

### 2. Plan batches and create backup folder

Group all discovered PDFs into sequential batches using **both** limits:
- **Max 50 files per batch**
- **Max 500 MB (524,288,000 bytes) total source size per batch**
- If a single PDF exceeds 500 MB, place it alone in its own 1-file batch.

Do **not** download Batch 2 until Batch 1 has been OCR'd, verified, backed up, replaced on Drive, and cleaned up locally.

Create one backup subfolder inside the original `<FOLDER_ID>`:

```powershell
$backupName = "Original_Backup_$(Get-Date -Format 'yyyyMMdd')"
gdrive mutate mkdir $backupName --parent <FOLDER_ID> --json
```

(On the first `mutate` call, grant the required permission via `ask_custom_permission` if prompted.)

### 3. Download current batch locally

Create a per-batch workspace under `C:\Users\timta\.gemini\antigravity\scratch\gdrive-ocr\`:

```powershell
$base = "C:\Users\timta\.gemini\antigravity\scratch\gdrive-ocr"
$inDir = "$base\input\<FOLDER_NAME>\batch_<N>"
$outDir = "$base\output\<FOLDER_NAME>\batch_<N>"
$logDir = "$base\logs\<FOLDER_NAME>"
New-Item -ItemType Directory -Force $inDir,$outDir,$logDir | Out-Null
gdrive readonly download <FILE_ID> --out "$inDir\<FILE_NAME>"
```

If Google Drive returns a transient HTTP 403 `rateLimitExceeded` error, wait ~30 seconds and retry.

### 4. Run local auto-detect OCR pipeline on the batch

Use the bundled script `scripts/analyze_and_ocr.py` (relative to this skill directory):

```powershell
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$script = "<SKILL_DIR>\scripts\analyze_and_ocr.py"

# Optional preview first (text layer + language detection only)
& $py $script --input $inDir --output $outDir --logs $logDir --dry-run

# Full run (resumable via logs/state.json)
& $py $script --input $inDir --output $outDir --logs $logDir
```

Key flags:
- `--min-chars 30`: minimum alphanumeric/CJK chars per page to count as a usable text layer.
- `--probe-dpi 150`: DPI used for fast `chi_tra+eng` vs `chi_sim+eng` language detection.
- `--optimize 0|1|2|3`: OCRmyPDF compression level (defaults to `3`; uses `pngquant` + `jbig2enc` for 2/3, fallback to `1` if not installed).
- `--output-type pdfa|pdf|auto`: defaults to `pdfa`.
- `--jobs N`: OCRmyPDF worker count (`0` = auto).
- `--dry-run`: analyze only, no OCR writes.
- `--force-rerun`: ignore `logs/state.json` and reprocess all files.

### 5. Verify batch outputs

Read `$logDir\report.md` and sample searchable text from each OCR'd output PDF:

```powershell
& $py -c "import pypdfium2 as p; d=p.PdfDocument(r'<OUT_PDF>'); hits=sum(1 for i in range(len(d)) if len((d[i].get_textpage().get_text_range() or '').strip())>20); print(f'{hits}/{len(d)} pages have text')"
```

Confirm:
- Output page count equals source page count.
- OCR'd pages contain readable searchable text.
- Any PDFs that already had a full text layer were skipped (`skipped_has_text`).

### 6. Back up originals, replace OCR'd files in place, and delete local batch PDFs

- **PDFs that did NOT need OCR (`skipped_has_text`)**: leave them completely untouched on Drive (do not copy, move, or update them).
- **PDFs that failed OCR (`failed`)**: leave them completely untouched on Drive (log the failure and continue).
- **PDFs that succeeded OCR (`ocr_ok`)**:
  1. **Back up the original file FIRST** (keeps the original in place with its ID/link/permissions, and creates a verified copy in `<BACKUP_SUBFOLDER_ID>`):

     ```powershell
     gdrive mutate cp <ORIG_FILE_ID> "<ORIG_FILE_NAME>" --parent <BACKUP_SUBFOLDER_ID>
     gdrive readonly ls <BACKUP_SUBFOLDER_ID> --json
     ```

     Verify the backup copy exists and its byte size matches the original **before** replacing anything.

  2. **Replace the original file in place** with the searchable PDF/A output (preserves file ID, share URL, and permissions):

     ```powershell
     gdrive mutate update <ORIG_FILE_ID> "$outDir\<FILE_NAME>"
     gdrive readonly info <ORIG_FILE_ID>
     ```

     Verify the replaced file's byte size matches the local OCR output.

- **Delete local PDFs for this batch** immediately after all `ocr_ok` files in the batch are verified on Drive (only delete inside `$inDir` and `$outDir`, never outside the scratch folder):

  ```powershell
  Remove-Item "$inDir" -Recurse -Force -ErrorAction SilentlyContinue
  Remove-Item "$outDir" -Recurse -Force -ErrorAction SilentlyContinue
  ```

  *(Do NOT delete a failed file's local copy until it has been reported if the user may want to inspect it; for normal completed batches, remove both `$inDir` and `$outDir` so disk space stays clean.)*

Repeat **Steps 3–6** for the next batch until all batches are done.

### 7. Upload final reports and summarize

After the final batch finishes, upload `report.md` and `report.csv` into `<BACKUP_SUBFOLDER_ID>`:

```powershell
gdrive mutate upload "$logDir\report.md" --parent <BACKUP_SUBFOLDER_ID>
gdrive mutate upload "$logDir\report.csv" --parent <BACKUP_SUBFOLDER_ID>
```

Report to the user:
- Total batches processed (with file count & MB per batch)
- Backup subfolder URL
- Replaced files (original ID preserved, size before -> after)
- Untouched skipped files (`skipped_has_text`)
- Any failed files (untouched)
- Confirmation that local downloaded/output PDFs have been deleted
