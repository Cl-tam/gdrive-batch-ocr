---
name: gdrive-batch-ocr
description: >-
  Batch OCR PDFs in a Google Drive folder locally using OCRmyPDF and Tesseract,
  automatically skipping PDFs that already have a usable text layer,
  auto-detecting Traditional Chinese / Simplified Chinese / English per PDF,
  and uploading searchable PDF/A outputs plus summary reports into a new
  subfolder inside the original Google Drive folder. Use when the user gives a
  Google Drive folder link and wants all scanned PDFs converted into searchable
  PDFs locally without modifying original files.
---

# Google Drive Batch Local PDF OCR

End-to-end local OCR pipeline for Google Drive folders:
1. List PDFs in a Google Drive folder (`readonly`).
2. Download PDFs to a local working folder (never modify originals).
3. Inspect each PDF page-by-page (`pypdfium2`): skip files with a full text layer; OCR only scan/mixed PDFs (`--skip-text`).
4. Auto-detect language per PDF (`eng`, `chi_tra+eng`, `chi_sim+eng`, or `chi_tra+chi_sim+eng`) via a fast Tesseract TSV confidence & character-set probe.
5. Run `ocrmypdf` locally (`--deskew --rotate-pages --skip-text --output-type pdfa`) with resumable state and per-file error isolation.
6. Verify output PDFs (readable, page count matches, sample searchable text).
7. Create a new subfolder (`OCR_Output_YYYYMMDD`) inside the source Drive folder and upload searchable PDFs plus `report.md` / `report.csv`.

## Prerequisites (Windows)

- **Google Drive plugin / `gdrive` CLI** signed in (read + create/upload scope).
- **Python 3.11+** with `ocrmypdf` (includes `pypdfium2`, `pillow`).
- **Tesseract OCR 5.x** + **Ghostscript 10.x**.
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

### 5. Upload results to a new subfolder in Drive

Never overwrite or delete original files. Create a new subfolder inside the original `<FOLDER_ID>`:

```powershell
$subName = "OCR_Output_$(Get-Date -Format 'yyyyMMdd')"
gdrive mutate mkdir $subName --parent <FOLDER_ID> --json
```

(On the first `mutate` call, grant `gdrive.create` permission via `ask_custom_permission` if prompted.)

Upload each OCR'd PDF (do **not** re-upload skipped originals unless requested) plus `report.md` and `report.csv`:

```powershell
gdrive mutate upload "$base\output\<FOLDER_NAME>\<FILE_NAME>" --parent <NEW_SUBFOLDER_ID>
gdrive mutate upload "$base\logs\<FOLDER_NAME>\report.md" --parent <NEW_SUBFOLDER_ID>
gdrive mutate upload "$base\logs\<FOLDER_NAME>\report.csv" --parent <NEW_SUBFOLDER_ID>
gdrive readonly ls <NEW_SUBFOLDER_ID> --json
```

Verify uploaded byte sizes match local outputs, then share the new subfolder URL and summary table with the user.
