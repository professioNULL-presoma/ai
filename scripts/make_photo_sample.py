"""가상 계약서 PDF를 '휴대폰으로 찍은 사진'처럼 망가뜨린 JPG로 만든다 (OCR 비교용).

깨끗한 PDF로만 평가하면 실제 촬영본 성능을 알 수 없어서, 흔한 촬영 문제를 흉내 낸다:
기울기, 원근 왜곡, 한쪽 그림자, 초점 흐림, 센서 노이즈, JPEG 압축.

사용: python scripts/make_photo_sample.py [원본 PDF] (기본: samples/sample_contract.pdf)
결과: samples/<이름>_photo_p<쪽>.jpg 와 같은 이름의 .gt.txt (원본 정답에서 그 쪽만)
"""

import sys
from pathlib import Path

import cv2
import numpy as np
import pymupdf as fitz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.evaluation.ocr_metrics import PAGE_SEPARATOR  # noqa: E402

SEED = 7  # 매번 같은 사진이 나오도록 고정


def degrade(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    h, w = img.shape[:2]
    # 1) 책상 위에 놓인 종이처럼 여백(회갈색 배경) 추가
    pad = int(0.06 * max(h, w))
    canvas = np.full((h + 2 * pad, w + 2 * pad, 3), (120, 130, 140), np.uint8)
    canvas[pad:pad + h, pad:pad + w] = img
    H, W = canvas.shape[:2]
    # 2) 원근 왜곡 + 약간의 회전 (비스듬히 찍음)
    src = np.float32([[0, 0], [W, 0], [W, H], [0, H]])
    j = lambda s: rng.uniform(-s, s)  # noqa: E731
    dst = np.float32([[j(0.03) * W, j(0.02) * H], [W + j(0.03) * W, j(0.02) * H],
                      [W - 0.04 * W + j(0.02) * W, H + j(0.02) * H], [0.04 * W + j(0.02) * W, H + j(0.02) * H]])
    M = cv2.getPerspectiveTransform(src, dst)
    canvas = cv2.warpPerspective(canvas, M, (W, H), borderValue=(110, 120, 130))
    R = cv2.getRotationMatrix2D((W / 2, H / 2), rng.uniform(-2.5, 2.5), 1.0)
    canvas = cv2.warpAffine(canvas, R, (W, H), borderValue=(110, 120, 130))
    # 3) 한쪽이 어두운 조명 (손·휴대폰 그림자)
    xs = np.linspace(0, 1, W)[None, :, None]
    ys = np.linspace(0, 1, H)[:, None, None]
    light = 1.0 - 0.45 * np.clip(1.2 - xs - 0.6 * ys, 0, 1) ** 2
    canvas = (canvas.astype(np.float32) * light).clip(0, 255)
    # 4) 초점 흐림 + 노이즈
    canvas = cv2.GaussianBlur(canvas, (0, 0), 1.3)
    canvas = (canvas + rng.normal(0, 7, canvas.shape)).clip(0, 255).astype(np.uint8)
    # 5) 휴대폰 해상도(긴 변 약 2000px)로 줄이고 JPEG 압축
    scale = 2000 / max(H, W)
    canvas = cv2.resize(canvas, (int(W * scale), int(H * scale)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", canvas, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def main(pdf: Path) -> None:
    rng = np.random.default_rng(SEED)
    gt_pages = pdf.with_name(pdf.stem + ".gt.txt").read_text(encoding="utf-8").split(f"\n{PAGE_SEPARATOR}\n")
    with fitz.open(pdf) as doc:
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=250, colorspace=fitz.csRGB, alpha=False)
            img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)[:, :, ::-1].copy()
            out = pdf.with_name(f"{pdf.stem}_photo_p{i + 1}.jpg")
            cv2.imwrite(str(out), degrade(img, rng), [cv2.IMWRITE_JPEG_QUALITY, 95])
            out.with_suffix("").with_suffix(".gt.txt").write_text(gt_pages[i].strip() + "\n", encoding="utf-8")
            print(f"저장: {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("samples/sample_contract.pdf"))
