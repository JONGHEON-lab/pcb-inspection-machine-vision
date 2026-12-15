"""기준 이미지와의 템플릿 매칭으로 부품 장착 여부를 검사한다."""

from pathlib import Path

import cv2

BASE_DIR = Path(__file__).resolve().parent
REFERENCE_NAME = "pcb_aligned_normal.jpg"
BLUE_LOWER = (85, 40, 60)
BLUE_UPPER = (125, 255, 255)
BLUE_THRESHOLD = 0.04  # 검은색 무광 배경에서 시험한 초기값. 여러 조건에서 재검증 필요.

# 좌표는 800x640 보정 이미지 기준. 현재 검증에 사용한 값 유지.
PARTS = {
    "7SEG": {"template": (128, 373, 238, 536), "search": (40, 300, 320, 600), "threshold": 0.65},
    "OLED": {"template": (500, 345, 680, 531), "search": (452, 304, 726, 578), "threshold": 0.55},
    "BUZZER": {"template": (95, 50, 205, 166), "search": (25, 90, 300, 320), "threshold": 0.55},
    "RESISTOR": {"template": (615, 100, 705, 145), "search": (400, 0, 800, 230), "threshold": 0.55},
}

_templates = None


def get_templates():
    """기준 이미지에서 템플릿을 한 번만 읽는다 (기준 이미지 갱신 후 재시작)."""
    global _templates
    if _templates is None:
        reference = cv2.imread(str(BASE_DIR / REFERENCE_NAME))
        if reference is None or reference.shape[:2] != (640, 800):
            raise RuntimeError("pcb_aligned_normal.jpg (800x640) 기준 이미지가 필요합니다.")
        _templates = {}
        for name, cfg in PARTS.items():
            x1, y1, x2, y2 = cfg["template"]
            _templates[name] = cv2.cvtColor(reference[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    return _templates


def inspect_part(image, name, cfg=None):
    """부품 하나의 (PASS/FAIL, 템플릿 점수, 표시 영역, 파란색 비율) 반환."""
    if cfg is None:
        cfg = PARTS[name]
    tx1, ty1, tx2, ty2 = cfg["template"]
    sx1, sy1, sx2, sy2 = cfg["search"]
    roi = cv2.cvtColor(image[sy1:sy2, sx1:sx2], cv2.COLOR_BGR2GRAY)
    matched = cv2.matchTemplate(roi, get_templates()[name], cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(matched)
    x, y = sx1 + loc[0], sy1 + loc[1]
    w, h = tx2 - tx1, ty2 - ty1

    passed = score >= cfg["threshold"]
    blue_ratio = None
    if name == "RESISTOR":
        # 템플릿 점수가 높아도 실제 파란색 저항이 없다면 PASS하지 않음.
        hsv = cv2.cvtColor(image[y:y + h, x:x + w], cv2.COLOR_BGR2HSV)
        blue_mask = cv2.inRange(hsv, BLUE_LOWER, BLUE_UPPER)
        blue_ratio = cv2.countNonZero(blue_mask) / blue_mask.size
        passed = passed and blue_ratio >= BLUE_THRESHOLD

    # 일치도가 낮은 경우 기준 위치를 그려 탐색 실패를 분명히 표시한다.
    rect = (x, y, x + w, y + h) if score >= cfg["threshold"] else cfg["template"]
    return ("PASS" if passed else "FAIL"), float(score), rect, blue_ratio
