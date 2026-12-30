# gdrive-batch-ocr

An Agent Skill (`SKILL.md`) for batch-processing PDFs inside a **Google Drive** folder into **searchable PDF/A** files completely locally using **OCRmyPDF** and **Tesseract**.

## Features

- **100% Local OCR**: PDFs are processed on your machine with OCRmyPDF + Tesseract (never sent to third-party OCR APIs).
- **Skip Existing Text Layers**: Per-page check via `pypdfium2`; digital PDFs are skipped (`skipped_has_text`), mixed PDFs only OCR scanned pages (`--skip-text`).
- **Auto Language Detection**: Fast sample TSV probe distinguishes `eng`, `chi_tra+eng` (Traditional Chinese), `chi_sim+eng` (Simplified Chinese), and `chi_tra+chi_sim+eng` (mixed).
- **Resumable & Fault-Tolerant**: Tracks progress in `logs/state.json` and isolates single-file errors (encrypted/corrupt PDFs).
- **Non-Destructive Upload**: Creates a new subfolder (`OCR_Output_YYYYMMDD`) inside the source Drive folder and uploads searchable PDFs plus `report.md` and `report.csv`.

## Structure

```text
gdrive-batch-ocr/
├── SKILL.md
├── README.md
├── .gitignore
└── scripts/
    └── analyze_and_ocr.py
```

## Windows Prerequisites

1. Python 3.11+ with `ocrmypdf` (`pip install ocrmypdf`)
2. Tesseract OCR 5.x & Ghostscript 10.x
3. Tesseract traineddata in `%LOCALAPPDATA%\Tesseract-OCR\tessdata` (with `configs/` and `tessconfigs/`): `chi_tra`, `chi_tra_vert`, `chi_sim`, `chi_sim_vert`, `eng`, `osd`
4. User environment variable `TESSDATA_PREFIX` pointing to that `tessdata` folder
5. Google Drive CLI (`gdrive`) authenticated via the Antigravity Google Drive plugin

## Direct Script Usage

```powershell
py scripts\analyze_and_ocr.py --input .\input --output .\output --logs .\logs --dry-run
py scripts\analyze_and_ocr.py --input .\input --output .\output --logs .\logs
```

## License

MIT
