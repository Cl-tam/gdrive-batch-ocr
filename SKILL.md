---
name: gdrive-batch-ocr
description: >-
  Batch OCR PDFs in a Google Drive folder locally using OCRmyPDF and Tesseract,
  automatically skipping PDFs that already have a usable text layer (leaving
  them untouched), auto-detecting Traditional Chinese / Simplified Chinese /
  English per PDF, backing up each original scanned PDF into a new backup
  subfolder inside the original Drive folder, and replacing the original file
  in place with the searchable PDF/A output (preserving file ID, link, and
  permissions). Use when the user gives a Google Drive folder link and wants
  scanned PDFs converted into searchable PDFs locally with original backups.
---

# Google Drive Batch Local PDF OCR

End-to-end local OCR pipeline for Google Drive folders:
1. List PDFs in a Google Drive folder (`readonly`).
2. Download PDFs to a local working folder.
3. Inspect each PDF page-by-page (`pypdfium2`): skip files with a full text layer (leave untouched); OCR only scan/mixed PDFs (`--skip-text`).
4. Auto-detect language per PDF (`eng`, `chi_tra+eng`, `chi_sim+eng`, or `chi_tra+chi_sim+eng`) via a fast Tesseract TSV confidence & character-set probe.
5. Run `ocrmypdf` locally (`--deskew --rotate-pages --skip-text --optimize 3 --output-type pdfa`) with resumable state and per-file error isolation.
6. Verify output PDFs (readable, page count matches, sample searchable text).
7. For each PDF that **was OCR'd**: back up the original file into a new subfolder (`Original_Backup_YYYYMMDD`) inside the source Drive folder, verify the backup, then **replace the original file in place** with the searchable PDF (`gdrive mutate update`, preserving file ID, link, and permissions). Upload `report.md` / `report.csv` into the backup subfolder. Files that did **not** need OCR remain completely untouched.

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

## Workflow

### 1. List and confirm folder contents (readonly)

Extract `<FOLDER_ID>` from the Google Drive URL (`.../folders/<FOLDER_ID>`), then list contents:

```powershell
gdrive readonly tree <FOLDER_ID>
gdrive readonly ls <FOLDER_ID> --json
```

Confirm PDF filenames, sizes, and whether subfolders exist.

### 2. Download PDFs locally

Create a per-folder workspace under `C:\Users\timta\.gemini\antigravity\scratch\gdrive-ocr\`:

```powershell
$base = "C:\Users\timta\.gemini\antigravity\scratch\gdrive-ocr"
$inDir = "$base\input\<FOLDER_NAME>"
New-Item -ItemType Directory -Force $inDir | Out-Null
gdrive readonly download <FILE_ID> --out "$inDir\<FILE_NAME>"
```

If Google Drive returns a transient HTTP 403 `rateLimitExceeded` error, wait ~30 seconds and retry.

### 3. Run local auto-detect OCR pipeline

Use the bundled script `scripts/analyze_and_ocr.py` (relative to this skill directory):

```powershell
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$script = "<SKILL_DIR>\scripts\analyze_and_ocr.py"
$base = "C:\Users\timta\.gemini\antigravity\scratch\gdrive-ocr"

# Optional preview first (text layer + language detection only)
& $py $script --input "$base\input\<FOLDER_NAME>" --output "$base\output\<FOLDER_NAME>" --logs "$base\logs\<FOLDER_NAME>" --dry-run

# Full run (resumable via logs/state.json)
& $py $script --input "$base\input\<FOLDER_NAME>" --output "$base\output\<FOLDER_NAME>" --logs "$base\logs\<FOLDER_NAME>"
```

Key flags:
- `--min-chars 30`: minimum alphanumeric/CJK chars per page to count as a usable text layer.
- `--probe-dpi 150`: DPI used for fast `chi_tra+eng` vs `chi_sim+eng` language detection.
- `--optimize 0|1|2|3`: OCRmyPDF compression level (defaults to `3`; uses `pngquant` + `jbig2enc` for 2/3, fallback to `1` if not installed).
- `--output-type pdfa|pdf|auto`: defaults to `pdfa`.
- `--jobs N`: OCRmyPDF worker count (`0` = auto).
- `--dry-run`: analyze only, no OCR writes.
- `--force-rerun`: ignore `logs/state.json` and reprocess all files.

### 4. Verify outputs

Read `<logs>\report.md` and sample searchable text from each OCR'd output PDF:

```powershell
& $py -c "import pypdfium2 as p; d=p.PdfDocument(r'<OUT_PDF>'); hits=sum(1 for i in range(len(d)) if len((d[i].get_textpage().get_text_range() or '').strip())>20); print(f'{hits}/{len(d)} pages have text')"
```

Confirm:
- Output page count equals source page count.
- OCR'd pages contain readable searchable text.
- Any PDFs that already had a full text layer were skipped (`skipped_has_text`).

### 5. Back up originals and replace OCR'd files in place

- **PDFs that did NOT need OCR (`skipped_has_text`)**: leave them completely untouched (do not copy, move, or update them).
- **PDFs that succeeded OCR (`ocr_ok`)**:
  1. Create a new backup subfolder inside the original `<FOLDER_ID>`:

     ```powershell
     $backupName = "Original_Backup_$(Get-Date -Format 'yyyyMMdd')"
     gdrive mutate mkdir $backupName --parent <FOLDER_ID> --json
     ```

     (On the first `mutate` call, grant the required permission via `ask_custom_permission` if prompted.)

  2. **Back up the original file FIRST** (copy keeps the original in place with its ID/link/permissions, and creates a verified copy in the backup folder):

     ```powershell
     gdrive mutate cp <ORIG_FILE_ID> "<ORIG_FILE_NAME>" --parent <BACKUP_SUBFOLDER_ID>
     gdrive readonly ls <BACKUP_SUBFOLDER_ID> --json
     ```

     Verify the backup copy exists and its byte size matches the original **before** replacing anything.

  3. **Replace the original file in place** with the searchable PDF/A output (preserves file ID, share URL, and permissions):

     ```powershell
     gdrive mutate update <ORIG_FILE_ID> "$base\output\<FOLDER_NAME>\<FILE_NAME>"
     ```

  4. Upload `report.md` and `report.csv` into `<BACKUP_SUBFOLDER_ID>`:

     ```powershell
     gdrive mutate upload "$base\logs\<FOLDER_NAME>\report.md" --parent <BACKUP_SUBFOLDER_ID>
     gdrive mutate upload "$base\logs\<FOLDER_NAME>\report.csv" --parent <BACKUP_SUBFOLDER_ID>
     ```

  5. Verify the replaced file's byte size matches the local OCR output (`gdrive readonly info <ORIG_FILE_ID>`), then report:
     - Backup subfolder URL
     - Replaced files (original ID preserved, size before -> after)
     - Untouched skipped files (`skipped_has_text`)
     - Any failed files (untouched, not backed up or replaced)
