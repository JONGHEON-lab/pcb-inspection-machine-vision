"""PCB 모서리 검출 및 카메라 설정."""

import cv2
import numpy as np

BOARD_W, BOARD_H = 800, 640
DESTINATION = np.float32([[80, 80], [719, 80], [719, 559], [80, 559]])


def order_points(points):
    """화면 기준 좌상/우상/우하/좌하 정렬. 180도 방향은 검사 단계에서 판별."""
    points = np.asarray(points, dtype=np.float32)
    sums = points.sum(axis=1)
    diffs = np.diff(points, axis=1).ravel()
    return np.float32([
        points[np.argmin(sums)],
        points[np.argmin(diffs)],
        points[np.argmax(sums)],
        points[np.argmax(diffs)],
    ])


def detect_pcb(frame):
    """검은색 무광 배경에서 갈색 PCB의 네 모서리를 검출한다."""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (2, 35, 50), (35, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((19, 19), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    frame_h, frame_w = frame.shape[:2]

    for contour in sorted(contours, key=cv2.contourArea, reverse=True):
        if cv2.contourArea(contour) < 15000:
            continue
        rect = cv2.minAreaRect(cv2.convexHull(contour))
        (_, _), (w, h), _ = rect
        if min(w, h) < 80:
            continue
        ratio = max(w, h) / min(w, h)
        if not 1.15 <= ratio <= 1.9:
            continue
        box = cv2.boxPoints(rect)
        if (np.any(box[:, 0] < 0) or np.any(box[:, 0] >= frame_w)
                or np.any(box[:, 1] < 0) or np.any(box[:, 1] >= frame_h)):
            continue
        return order_points(box)
    return None


def open_camera():
    """V4L2 카메라를 MJPEG 1280×720으로 연다."""
    cap = cv2.VideoCapture(0, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    return cap
