#!/usr/bin/env python3
"""
Local batch PDF OCR pipeline for Google Drive OCR workflows.

Features:
- Pure local execution (no external network / cloud OCR calls)
- Per-page text-layer inspection via pypdfium2
  - Full usable text layer  -> skipped (status: skipped_has_text)
  - Mixed / scanned PDFs    -> OCR with --skip-text
- Automatic language detection per PDF (eng / chi_tra+eng / chi_sim+eng / chi_tra+chi_sim+eng)
  using a fast sample TSV probe comparing Traditional vs Simplified OCR confidence & unique chars
- Resumable state tracking (logs/state.json)
- Per-file error isolation (encrypted/corrupt PDFs logged, batch continues)
- Output validation (file exists, readable, page count matches)
- Summary report generation (logs/report.csv and logs/report.md)
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium


# Curated high-frequency characters that strongly distinguish Traditional vs Simplified Chinese.
TRAD_ONLY_CHARS = set(
    "萬與專業叢東絲兩嚴喪個豐臨為麗舉麼義烏樂喬習鄉書買亂爭於虧雲亞產親億僅從崙倉儀們價眾優夥會伂傘偉傳傷倫偽佇體餘佛作傭併俠偵側僑"
    "係保信倆倉個倍倒候倚借倫值假偉偏做停健側偶偷償傑備傢僅傾像僑僕偽價億儉儒儘償優儲允元充兇先光克免兒兔黨入全兩八公六蘭共關興兵"
    "具典養兼獸冀內岡冊再寫軍農況冷准凋涼凌減湊凜幾鳳憑凱擊函鑿刀分切刊刑劃列劉則剛創初判別利刪刮到制刷券刺刻劑剃削前剋剩剪副割創"
    "剽剿劃劇劈力功加務劣動助努劫勵勞勢勤勸勿勻包匆化北匙匠匣匯區醫十千升午半華協卑卒卓協南博占卡盧衛印危即卻卷廠廳歷厲壓厭厙廁原"
    "廂去縣參又叉及友雙反發叔取受變敘叛疊口古句另只叫召叮可台叱史右葉號司嘆叼吃各合吉吊同名後吏吐向嚇呂嗎君吝吞吟吠否吧含聽啟吳吵吸"
    "吹吻吼吾呀呂呆呈告員嗚呢周味呵響命和咖咬咱咳咸哀品哄哆哇哈員響哥哨哩哪哭哲哺哼哢唆唇唉唐唑唔喚唧唪售唯唱唾啃啄商啊問啟啕啞啡啤"
    "啦啪責啥喀喂喃善喇喉喊喋喔喘喙喚喜喝喧喪喬單喱喻喪喫喬單嗎嗆嗇嗦嗎嗚嗅嗆嗑嗓嗔嗜嗚嗦嗡嗣嗤嗚嗨嗚嗯嘔嘗嘛嘜嘞嘟嘵嘩嘮嘯嘲嘴嘸"
    "嘿噁噝噓嘛噠噥噦噲噳噴噸噹嚀嚇嚌嚐嚕響嚦嚥嚳嚴嚶嚷嚼囀囁囂囅囉囊囑團園國圖圍圓圈團"
    "實學點總經對這來過說後機體開門關間頭長車馬魚鳥龍風飛電點齊齒齡龜"
)

SIMP_ONLY_CHARS = set(
    "万与专业丛东丝两严丧个丰临为丽举么义乌乐乔习乡书买乱争于亏云亚产亲亿仅从仑仓仪们价众优伙会伞伟传伤伦伪伫体余佛作佣并侠侦侧侨"
    "系保信俩倍倒候倚借伦值假伟偏做停健侧偶偷偿杰备家仅倾像侨仆伪价亿俭儒尽偿优储允元充凶先光克免儿兔党入全两八公六兰共关兴兵"
    "具典养兼兽冀内冈册再写军农况冷准凋凉凌减凑凛几凤凭凯击函凿刀分切刊刑划列刘则刚创初判别利删刮到制刷券刺刻剂剃削前克剩剪副割"
    "剽剿剧劈力功加务劣动助努劫励劳势勤劝勿匀包匆化北匙匠匣汇区医十千升午半华协卑卒卓南博占卡卢卫印危即却卷厂厅历厉压厌库厕原"
    "厢去县参又叉及友双反发叔取受变叙叛叠口古句另只叫召叮可台叱史右叶号司叹叼吃各合吉吊同名后吏吐向吓吕吗君吝吞吟吠否吧含听启吴吵吸"
    "吹吻吼吾呀呆呈告员呜呢周味呵响命和咖咬咱咳咸哀品哄哆哇哈哥哨哩哪哭哲哺哼哢唆唇唉唐唑唔唤唧唪售唯唱唾啃啄商啊问启啕哑啡啤"
    "啦啪责啥喀喂喃善喇喉喊喋喔喘喙欢喜喝喧丧乔单哩喻吃呛啬嗦呜嗅嗑嗓嗔嗜嗡嗣嗤嗨嗯呕尝嘛唛嘞嘟哓哗唠啸嘲嘴呒"
    "嘿恶咝嘘哒哝哕哙喷吨当咛吓哜尝噜响呖咽喾严嘤嚷嚼转嗫嚣冁啰囊嘱团园国图围圆圈"
    "实学点总经对这来过说后机体开门关间头长车马鱼鸟龙风飞电齐齿龄龟"
)

# Remove any overlap just in case
_OVERLAP = TRAD_ONLY_CHARS & SIMP_ONLY_CHARS
TRAD_ONLY_CHARS -= _OVERLAP
SIMP_ONLY_CHARS -= _OVERLAP

CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
ALNUM_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff\u3400-\u4dbf]")


def ensure_tool_env() -> dict[str, str]:
    """Ensure Tesseract, Ghostscript, Python Scripts, and TESSDATA_PREFIX are present."""
    env = os.environ.copy()
    local_app = os.environ.get("LOCALAPPDATA", "")
    extra_paths = [
        str(Path(local_app) / "ocr-tools"),
        str(Path(local_app) / "Programs" / "Python" / "Python312"),
        str(Path(local_app) / "Programs" / "Python" / "Python312" / "Scripts"),
        r"C:\Program Files\Tesseract-OCR",
        r"C:\Program Files\gs\gs10.08.1\bin",
    ]
    current_path = env.get("PATH", "")
    for p in reversed(extra_paths):
        if Path(p).exists() and p.lower() not in current_path.lower():
            current_path = p + os.pathsep + current_path
    env["PATH"] = current_path

    user_tessdata = Path(local_app) / "Tesseract-OCR" / "tessdata"
    if user_tessdata.exists() and not env.get("TESSDATA_PREFIX"):
        env["TESSDATA_PREFIX"] = str(user_tessdata)
    return env


def inspect_text_layer(pdf_path: Path, min_chars_per_page: int = 30) -> dict[str, Any]:
    """Inspect a PDF's embedded text layer page-by-page using pypdfium2."""
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        page_count = len(doc)
        pages_with_text = 0
        pages_without_text = 0
        sample_text_parts: list[str] = []
        scan_page_indices: list[int] = []

        for i in range(page_count):
            page = doc[i]
            textpage = page.get_textpage()
            raw_text = textpage.get_text_range() or ""
            textpage.close()
            page.close()

            alnum_count = len(ALNUM_RE.findall(raw_text))
            if alnum_count >= min_chars_per_page:
                pages_with_text += 1
                if len(sample_text_parts) < 5:
                    sample_text_parts.append(raw_text[:1000])
            else:
                pages_without_text += 1
                if len(scan_page_indices) < 5:
                    scan_page_indices.append(i)

        has_full_text = page_count > 0 and pages_without_text == 0
        return {
            "page_count": page_count,
            "pages_with_text": pages_with_text,
            "pages_without_text": pages_without_text,
            "has_full_text": has_full_text,
            "scan_page_indices": scan_page_indices,
            "existing_text_sample": "\n".join(sample_text_parts),
        }
    finally:
        doc.close()


def count_script_signals(text: str) -> dict[str, int]:
    cjk = len(CJK_RE.findall(text))
    trad = sum(1 for ch in text if ch in TRAD_ONLY_CHARS)
    simp = sum(1 for ch in text if ch in SIMP_ONLY_CHARS)
    return {"cjk": cjk, "trad": trad, "simp": simp}


def run_tesseract_tsv(image_path: Path, lang: str, env: dict[str, str], timeout_s: int = 60) -> dict[str, Any]:
    """Run Tesseract TSV output on a single sample image and compute confidence + script metrics."""
    tesseract_exe = shutil.which("tesseract", path=env.get("PATH")) or "tesseract"
    cmd = [
        tesseract_exe,
        str(image_path),
        "stdout",
        "-l",
        lang,
        "--psm",
        "3",
        "tsv",
    ]
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )
    if proc.returncode != 0:
        return {"ok": False, "error": proc.stderr.strip(), "mean_conf": 0.0, "text": "", "cjk": 0, "trad": 0, "simp": 0, "words": 0}

    confs: list[float] = []
    words: list[str] = []
    reader = csv.DictReader(io.StringIO(proc.stdout), delimiter="\t")
    for row in reader:
        txt = (row.get("text") or "").strip()
        conf_str = (row.get("conf") or "").strip()
        if not txt:
            continue
        try:
            conf = float(conf_str)
        except ValueError:
            continue
        if conf >= 0:
            confs.append(conf)
            words.append(txt)

    joined = " ".join(words)
    sig = count_script_signals(joined)
    mean_conf = (sum(confs) / len(confs)) if confs else 0.0
    return {
        "ok": True,
        "mean_conf": round(mean_conf, 2),
        "words": len(words),
        "text": joined,
        **sig,
    }


def detect_language(
    pdf_path: Path,
    scan_page_indices: list[int],
    env: dict[str, str],
    dpi: int = 150,
    max_probe_pages: int = 2,
) -> dict[str, Any]:
    """Detect optimal Tesseract language pack for a scanned/mixed PDF."""
    indices = scan_page_indices[:max_probe_pages]
    if not indices:
        return {"lang": "chi_tra+chi_sim+eng", "reason": "no_scan_pages_fallback", "confidence": 0.0}

    doc = pdfium.PdfDocument(str(pdf_path))
    tra_scores: list[dict[str, Any]] = []
    sim_scores: list[dict[str, Any]] = []

    try:
        scale = dpi / 72.0
        with tempfile.TemporaryDirectory(prefix="ocr_probe_") as tmpdir:
            for idx in indices:
                page = doc[idx]
                bitmap = page.render(scale=scale)
                pil_img = bitmap.to_pil()
                page.close()

                img_path = Path(tmpdir) / f"p_{idx}.png"
                pil_img.save(str(img_path))

                tra_scores.append(run_tesseract_tsv(img_path, "chi_tra+eng", env))
                sim_scores.append(run_tesseract_tsv(img_path, "chi_sim+eng", env))
    finally:
        doc.close()

    def agg(scores: list[dict[str, Any]]) -> dict[str, float]:
        ok = [s for s in scores if s.get("ok")]
        if not ok:
            return {"mean_conf": 0.0, "cjk": 0.0, "trad": 0.0, "simp": 0.0, "words": 0.0}
        return {
            "mean_conf": sum(s["mean_conf"] for s in ok) / len(ok),
            "cjk": sum(s["cjk"] for s in ok),
            "trad": sum(s["trad"] for s in ok),
            "simp": sum(s["simp"] for s in ok),
            "words": sum(s["words"] for s in ok),
        }

    tra = agg(tra_scores)
    sim = agg(sim_scores)
    total_cjk = max(tra["cjk"], sim["cjk"])
    total_words = max(tra["words"], sim["words"])

    # Mostly English / non-CJK
    if total_words > 0 and total_cjk < 5:
        return {
            "lang": "eng",
            "reason": f"low_cjk(cjk={int(total_cjk)},words={int(total_words)})",
            "confidence": round(max(tra["mean_conf"], sim["mean_conf"]), 2),
        }

    # Combine unique Traditional/Simplified character evidence + confidence delta
    trad_evidence = tra["trad"] - tra["simp"]
    simp_evidence = sim["simp"] - sim["trad"]
    conf_delta = tra["mean_conf"] - sim["mean_conf"]  # positive favors chi_tra

    if total_cjk == 0:
        return {"lang": "chi_tra+chi_sim+eng", "reason": "no_text_detected_fallback", "confidence": 0.0}

    # Strong Traditional signal
    if (trad_evidence >= 3 and trad_evidence >= simp_evidence + 2) or (conf_delta >= 6.0 and trad_evidence >= 0):
        return {
            "lang": "chi_tra+eng",
            "reason": f"trad_win(tra_ev={int(trad_evidence)},sim_ev={int(simp_evidence)},conf={tra['mean_conf']:.1f}/{sim['mean_conf']:.1f})",
            "confidence": round(tra["mean_conf"], 2),
        }

    # Strong Simplified signal
    if (simp_evidence >= 3 and simp_evidence >= trad_evidence + 2) or (conf_delta <= -6.0 and simp_evidence >= 0):
        return {
            "lang": "chi_sim+eng",
            "reason": f"simp_win(tra_ev={int(trad_evidence)},sim_ev={int(simp_evidence)},conf={tra['mean_conf']:.1f}/{sim['mean_conf']:.1f})",
            "confidence": round(sim["mean_conf"], 2),
        }

    # Ambiguous or genuinely mixed document
    return {
        "lang": "chi_tra+chi_sim+eng",
        "reason": f"mixed_or_close(tra_ev={int(trad_evidence)},sim_ev={int(simp_evidence)},conf={tra['mean_conf']:.1f}/{sim['mean_conf']:.1f})",
        "confidence": round(max(tra["mean_conf"], sim["mean_conf"]), 2),
    }


def verify_output_pdf(src_pages: int, out_path: Path) -> tuple[bool, str]:
    if not out_path.exists() or out_path.stat().st_size == 0:
        return False, "output_missing_or_empty"
    try:
        doc = pdfium.PdfDocument(str(out_path))
        out_pages = len(doc)
        doc.close()
    except Exception as e:
        return False, f"output_unreadable: {e}"
    if out_pages != src_pages:
        return False, f"page_count_mismatch({out_pages}!={src_pages})"
    return True, "ok"


def load_state(state_path: Path) -> dict[str, Any]:
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"files": {}}


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def write_reports(logs_dir: Path, rows: list[dict[str, Any]]) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    csv_path = logs_dir / "report.csv"
    md_path = logs_dir / "report.md"

    fieldnames = [
        "rel_path",
        "status",
        "pages",
        "pages_with_text",
        "pages_without_text",
        "detected_lang",
        "detect_reason",
        "confidence",
        "src_size_kb",
        "out_size_kb",
        "elapsed_s",
        "note",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in fieldnames})

    total = len(rows)
    ok_cnt = sum(1 for r in rows if r["status"] == "ocr_ok")
    skip_cnt = sum(1 for r in rows if r["status"] == "skipped_has_text")
    fail_cnt = sum(1 for r in rows if r["status"] == "failed")
    dry_cnt = sum(1 for r in rows if r["status"] == "planned_ocr")

    lines = [
        f"# Batch PDF OCR Report",
        f"",
        f"- Generated: `{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}`",
        f"- Total PDFs: **{total}**",
        f"- OCR succeeded: **{ok_cnt}**",
        f"- Skipped (already has text layer): **{skip_cnt}**",
        f"- Failed: **{fail_cnt}**",
    ]
    if dry_cnt:
        lines.append(f"- Planned OCR (dry-run): **{dry_cnt}**")
    lines += [
        "",
        "| File | Status | Pages (text/scan) | Language | Confidence | Size KB (in -> out) | Time (s) | Note |",
        "|---|---|---:|---|---:|---|---:|---|",
    ]
    for r in rows:
        lines.append(
            f"| `{r['rel_path']}` | `{r['status']}` | {r['pages']} ({r['pages_with_text']}/{r['pages_without_text']}) "
            f"| `{r['detected_lang']}` | {r['confidence']} | {r['src_size_kb']} -> {r['out_size_kb']} "
            f"| {r['elapsed_s']} | {r['note']} |"
        )
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch local PDF OCR with text-layer skip and auto language detection.")
    parser.add_argument("--input", type=Path, required=True, help="Input directory containing PDFs.")
    parser.add_argument("--output", type=Path, required=True, help="Output directory for searchable PDFs.")
    parser.add_argument("--logs", type=Path, default=None, help="Logs directory (default: <output>/../logs).")
    parser.add_argument("--min-chars", type=int, default=30, help="Min alnum/CJK chars per page to count as text layer.")
    parser.add_argument("--probe-dpi", type=int, default=150, help="DPI for fast language probe.")
    parser.add_argument("--jobs", type=int, default=0, help="OCRmyPDF --jobs (0 = auto).")
    parser.add_argument("--optimize", type=int, default=3, choices=[0, 1, 2, 3], help="OCRmyPDF optimization level (default: 3; requires pngquant/jbig2enc for 2/3).")
    parser.add_argument("--output-type", default="pdfa", choices=["pdfa", "pdf", "auto"], help="OCRmyPDF output type.")
    parser.add_argument("--dry-run", action="store_true", help="Analyze text layer and language only, do not run OCR.")
    parser.add_argument("--force-rerun", action="store_true", help="Ignore resumable state.json and reprocess files.")
    args = parser.parse_args()

    in_dir = args.input.resolve()
    out_dir = args.output.resolve()
    logs_dir = (args.logs or (out_dir.parent / "logs")).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    env = ensure_tool_env()
    state_path = logs_dir / "state.json"
    state = load_state(state_path) if not args.force_rerun else {"files": {}}

    pdf_files = sorted(in_dir.rglob("*.pdf"), key=lambda p: str(p).lower())
    if not pdf_files:
        print(f"No PDF files found in: {in_dir}")
        write_reports(logs_dir, [])
        return 0

    rows: list[dict[str, Any]] = []
    for idx, src in enumerate(pdf_files, start=1):
        rel = src.relative_to(in_dir)
        rel_str = str(rel).replace("\\", "/")
        dst = out_dir / rel
        src_kb = round(src.stat().st_size / 1024, 1)

        prev = state["files"].get(rel_str)
        if prev and not args.dry_run and not args.force_rerun:
            if prev.get("status") == "skipped_has_text":
                print(f"[{idx}/{len(pdf_files)}] RESUME SKIP (has text): {rel_str}")
                rows.append(prev)
                continue
            if prev.get("status") == "ocr_ok" and dst.exists():
                print(f"[{idx}/{len(pdf_files)}] RESUME SKIP (done): {rel_str}")
                rows.append(prev)
                continue

        t0 = time.time()
        print(f"[{idx}/{len(pdf_files)}] Analyzing: {rel_str}")
        try:
            info = inspect_text_layer(src, min_chars_per_page=args.min_chars)
        except Exception as e:
            row = {
                "rel_path": rel_str,
                "status": "failed",
                "pages": 0,
                "pages_with_text": 0,
                "pages_without_text": 0,
                "detected_lang": "",
                "detect_reason": "",
                "confidence": 0.0,
                "src_size_kb": src_kb,
                "out_size_kb": 0.0,
                "elapsed_s": round(time.time() - t0, 2),
                "note": f"inspect_error: {e}",
            }
            print(f"    FAILED (inspect): {e}")
            rows.append(row)
            state["files"][rel_str] = row
            save_state(state_path, state)
            continue

        if info["has_full_text"]:
            row = {
                "rel_path": rel_str,
                "status": "skipped_has_text",
                "pages": info["page_count"],
                "pages_with_text": info["pages_with_text"],
                "pages_without_text": info["pages_without_text"],
                "detected_lang": "",
                "detect_reason": "existing_text_layer",
                "confidence": "",
                "src_size_kb": src_kb,
                "out_size_kb": "",
                "elapsed_s": round(time.time() - t0, 2),
                "note": "skipped",
            }
            print(f"    SKIP (already has full text layer, {info['page_count']} pages)")
            rows.append(row)
            state["files"][rel_str] = row
            save_state(state_path, state)
            continue

        lang_info = detect_language(src, info["scan_page_indices"], env, dpi=args.probe_dpi)
        lang = lang_info["lang"]
        print(f"    Detected lang: {lang} ({lang_info['reason']})")

        if args.dry_run:
            row = {
                "rel_path": rel_str,
                "status": "planned_ocr",
                "pages": info["page_count"],
                "pages_with_text": info["pages_with_text"],
                "pages_without_text": info["pages_without_text"],
                "detected_lang": lang,
                "detect_reason": lang_info["reason"],
                "confidence": lang_info["confidence"],
                "src_size_kb": src_kb,
                "out_size_kb": "",
                "elapsed_s": round(time.time() - t0, 2),
                "note": "dry-run",
            }
            rows.append(row)
            continue

        dst.parent.mkdir(parents=True, exist_ok=True)
        ocrmypdf_exe = shutil.which("ocrmypdf", path=env.get("PATH")) or "ocrmypdf"
        cmd = [
            ocrmypdf_exe,
            "-l",
            lang,
            "--deskew",
            "--rotate-pages",
            "--skip-text",
            "--optimize",
            str(args.optimize),
            "--output-type",
            args.output_type,
        ]
        if args.jobs > 0:
            cmd += ["--jobs", str(args.jobs)]
        cmd += [str(src), str(dst)]

        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        elapsed = round(time.time() - t0, 2)

        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()
            short_err = err_tail[-1] if err_tail else f"exit_code_{proc.returncode}"
            row = {
                "rel_path": rel_str,
                "status": "failed",
                "pages": info["page_count"],
                "pages_with_text": info["pages_with_text"],
                "pages_without_text": info["pages_without_text"],
                "detected_lang": lang,
                "detect_reason": lang_info["reason"],
                "confidence": lang_info["confidence"],
                "src_size_kb": src_kb,
                "out_size_kb": 0.0,
                "elapsed_s": elapsed,
                "note": short_err[:200],
            }
            print(f"    FAILED (ocrmypdf exit {proc.returncode}): {short_err}")
            rows.append(row)
            state["files"][rel_str] = row
            save_state(state_path, state)
            continue

        ok, vnote = verify_output_pdf(info["page_count"], dst)
        out_kb = round(dst.stat().st_size / 1024, 1) if dst.exists() else 0.0
        row = {
            "rel_path": rel_str,
            "status": "ocr_ok" if ok else "failed",
            "pages": info["page_count"],
            "pages_with_text": info["pages_with_text"],
            "pages_without_text": info["pages_without_text"],
            "detected_lang": lang,
            "detect_reason": lang_info["reason"],
            "confidence": lang_info["confidence"],
            "src_size_kb": src_kb,
            "out_size_kb": out_kb,
            "elapsed_s": elapsed,
            "note": vnote,
        }
        print(f"    {'OK' if ok else 'VERIFY FAILED'}: {out_kb} KB in {elapsed}s")
        rows.append(row)
        state["files"][rel_str] = row
        save_state(state_path, state)

    write_reports(logs_dir, rows)
    print(f"\nDone. Reports written to: {logs_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
