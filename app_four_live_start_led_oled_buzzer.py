"""PCB 실시간 검사, START 검사 기록 및 GPIO 출력 통합 앱."""

from copy import deepcopy
from threading import Condition, Event, Lock, Thread
import textwrap
import time

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template

from four_parts_check import PARTS, inspect_part
from inspection_db import get_history, init_db, save_inspection
from pcb_alignment import BOARD_H, BOARD_W, DESTINATION, detect_pcb, open_camera


STABLE_FRAMES = 3
START_TIMEOUT = 5.0
FRAME_INTERVAL = 0.12
RESULT_COLORS = {"PASS": (0, 255, 0), "FAIL": (0, 0, 255)}

app = Flask(__name__)
lock = Lock()
frames = {"original": None, "aligned": None}
state = {
    "camera": "CONNECTING", "final": "CHECKING", "error": "", "parts": {},
    "inspection_status": "IDLE", "inspection_final": "-",
    "inspection_id": None, "inspection_message": "START 버튼을 눌러 검사하세요.",
    "inspection_parts": {},
}
start_request = {"pending": False, "pressed_at": 0.0}
start_button = None
green_led = None
red_led = None
buzzer = None
stop_event = Event()
alarm_cond = Condition()
alarm_state = {"seq": 0, "pending": False}


def state_snapshot():
    """작업 스레드가 갱신하는 상태를 잠금 안에서 복사한다."""
    with lock:
        return deepcopy(state)


def cancel_alarm():
    """울리고 있거나 재생 대기 중인 부저를 중단하도록 요청."""
    with alarm_cond:
        alarm_state["seq"] += 1
        alarm_state["pending"] = False
        alarm_cond.notify_all()


def request_fail_alarm():
    """이번 START 검사에서 FAIL이 확정된 경우에만 경고음 한 번 요청."""
    with alarm_cond:
        alarm_state["seq"] += 1
        alarm_state["pending"] = True
        alarm_cond.notify_all()


def alarm_interrupted(seq, duration):
    """정해진 시간 동안 대기하면서 새 START/종료 시 즉시 중지한다."""
    with alarm_cond:
        alarm_cond.wait_for(
            lambda: alarm_state["seq"] != seq or stop_event.is_set(),
            timeout=duration,
        )
        return alarm_state["seq"] != seq or stop_event.is_set()


def alarm_worker():
    """GPIO22의 TonalBuzzer로 440Hz 경고음을 0.3초씩 3회 출력."""
    from gpiozero.tones import Tone
    tone = Tone(440)
    try:
        while not stop_event.is_set():
            with alarm_cond:
                alarm_cond.wait_for(
                    lambda: alarm_state["pending"] or stop_event.is_set(),
                    timeout=0.2,
                )
                if stop_event.is_set():
                    break
                if not alarm_state["pending"]:
                    continue
                alarm_state["pending"] = False
                seq = alarm_state["seq"]

            try:
                for _ in range(3):
                    with alarm_cond:
                        if alarm_state["seq"] != seq or stop_event.is_set():
                            break
                        buzzer.play(tone)
                    if alarm_interrupted(seq, 0.30):
                        break
                    buzzer.stop()
                    if alarm_interrupted(seq, 0.30):
                        break
            finally:
                buzzer.stop()
    except Exception as exc:
        print(f"[부저 오류] {exc}", flush=True)
    finally:
        if buzzer is not None:
            buzzer.stop()


def set_result_leds(result=None):
    """LED에는 START 버튼으로 확정된 검사 결과만 표시한다."""
    if green_led is None or red_led is None:
        return
    green_led.off()
    red_led.off()
    if result == "PASS":
        green_led.on()
    elif result == "FAIL":
        red_led.on()


def start_pressed():
    """버튼 콜백: 검사 요청만 남기고, 영상/DB 처리는 카메라 스레드에서 진행."""
    with lock:
        if state["camera"] == "ERROR":
            state.update(inspection_status="ERROR",
                         inspection_message="카메라 오류: 프로그램을 다시 시작해 주세요.")
            return
        if state["inspection_status"] in ("WAITING", "SAVING"):
            return  # 처리 중 중복 입력 무시
        start_request["pending"] = True
        start_request["pressed_at"] = time.monotonic()
        state.update(
            inspection_status="WAITING", inspection_final="-", inspection_id=None,
            inspection_message="안정적인 PCB 판정 대기 중 (최대 5초)",
            inspection_parts={},
        )
    cancel_alarm()
    print("[START] 검사 요청 수신", flush=True)


def setup_gpio():
    """START 버튼 + LED + GPIO22 PWM 부저 설정. OLED는 별도 스레드."""
    from gpiozero import Button, LED, TonalBuzzer
    global green_led, red_led, start_button, buzzer
    try:
        green_led = LED(17)
        red_led = LED(27)
        set_result_leds()
        buzzer = TonalBuzzer(22)
        buzzer.stop()
        start_button = Button(23, pull_up=True, bounce_time=0.1)
        start_button.when_pressed = start_pressed
    except Exception:
        cleanup_gpio()
        raise
    print("[GPIO] START=23 / PASS LED=17 / FAIL LED=27 / BUZZER=22 준비 완료", flush=True)


def cleanup_gpio():
    """앱 종료 시 GPIO 자원 해제."""
    global green_led, red_led, start_button, buzzer
    if start_button is not None:
        start_button.close()
        start_button = None
    if green_led is not None:
        green_led.off()
        green_led.close()
        green_led = None
    if red_led is not None:
        red_led.off()
        red_led.close()
        red_led = None
    if buzzer is not None:
        buzzer.stop()
        buzzer.close()
        buzzer = None


def oled_lines(snapshot):
    """OLED에 표시할 세 줄: 검사 결과는 START로 확정된 기록만 사용."""
    inspection_status = snapshot["inspection_status"]
    inspection_final = snapshot["inspection_final"]
    inspection_parts = snapshot["inspection_parts"]

    if snapshot["camera"] == "ERROR":
        return "CAMERA ERROR", "CHECK CAMERA", "RESTART APP"
    if inspection_status in ("WAITING", "SAVING"):
        return "INSPECTING...", "WAIT FOR RESULT", ""
    if inspection_status == "SAVED" and inspection_final == "PASS":
        return "PASS", "ALL PARTS OK", f"LOG ID: {snapshot['inspection_id']}"
    if inspection_status == "SAVED" and inspection_final == "FAIL":
        failed = [name for name in PARTS
                  if inspection_parts.get(name, {}).get("status") == "FAIL"]
        details = ", ".join(failed) or "UNKNOWN PART"
        lines = textwrap.wrap(details, width=20, break_long_words=False,
                              break_on_hyphens=False)
        return "FAIL", (lines[0] if lines else "UNKNOWN PART"), (lines[1] if len(lines) > 1 else "")
    if inspection_status == "TIMEOUT":
        return "TIMEOUT", "PCB NOT READY", "PRESS START AGAIN"
    if inspection_status == "ERROR":
        return "SYSTEM ERROR", "CHECK TERMINAL", ""
    return "SYSTEM READY", "PRESS START", ""


def oled_worker():
    """별도 스레드: luma.oled I2C 업데이트로 카메라 처리 지연 방지."""
    try:
        from luma.core.interface.serial import i2c
        from luma.core.render import canvas
        from luma.oled.device import ssd1306

        serial = i2c(port=1, address=0x3C)
        device = ssd1306(serial, width=128, height=64)
        print("[OLED] SSD1306 I2C 0x3C 준비 완료", flush=True)
    except Exception as exc:
        print(f"[OLED 오류] 초기화 실패: {exc}", flush=True)
        print("[OLED] 카메라/버튼/LED/DB는 계속 실행합니다.", flush=True)
        return

    last = None
    try:
        while not stop_event.is_set():
            snapshot = state_snapshot()
            current = oled_lines(snapshot)
            if current != last:
                with canvas(device) as draw:
                    draw.text((5, 3), "PCB INSPECTION", fill="white")
                    draw.line((5, 18, 123, 18), fill="white")
                    draw.text((6, 23), current[0][:20], fill="white")
                    draw.text((6, 38), current[1][:20], fill="white")
                    draw.text((6, 52), current[2][:20], fill="white")
                last = current
            stop_event.wait(0.15)
    except Exception as exc:
        print(f"[OLED 오류] 화면 출력 중 오류: {exc}", flush=True)
    finally:
        try:
            device.clear()
        except Exception:
            pass


def choose_orientation(frame, board_points):
    """0,90도,180도, 270도 후보를 모두 검사해 방향과 이미 계산한 검사 결과를 반환."""
    candidates = []
    for direction in range(4):
        source = np.roll(board_points, -direction, axis=0).astype(np.float32)
        H = cv2.getPerspectiveTransform(source, DESTINATION)
        aligned = cv2.warpPerspective(frame, H, (BOARD_W, BOARD_H))
        checks = {name: inspect_part(aligned, name, cfg) for name, cfg in PARTS.items()}
        score_sum, pass_count = 0.0, 0
        for name, (status, score, _, _) in checks.items():
            if status == "PASS":
                pass_count += 1
                threshold = PARTS[name]["threshold"]
                score_sum += max(0.0, (score - threshold) / (1.0 - threshold))
        candidates.append({"direction": direction, "source": source, "aligned": aligned,
                           "checks": checks, "score": score_sum, "pass_count": pass_count})
    candidates.sort(key=lambda item: item["score"], reverse=True)
    best, second = candidates[:2]
    difference = best["score"] - second["score"]
    reliable = best["score"] >= 0.6 and best["pass_count"] >= 2 and difference >= 0.15
    return best, reliable


def process_start_request(final, camera_status, captured_at, direction, results):
    """START 이후 확정된 결과를 한 번 저장하거나 대기 시간을 만료시킨다."""
    with lock:
        if not start_request["pending"]:
            return
        pressed_at = start_request["pressed_at"]

    set_result_leds()
    ready = (captured_at >= pressed_at and final in ("PASS", "FAIL")
             and camera_status == "TRACKING")
    if ready:
        with lock:
            if not start_request["pending"]:
                return
            start_request["pending"] = False
            state["inspection_status"] = "SAVING"
        save_result(final, direction, results)
    elif time.monotonic() - pressed_at >= START_TIMEOUT:
        with lock:
            if not start_request["pending"]:
                return
            start_request["pending"] = False
            state.update(
                inspection_status="TIMEOUT", inspection_final="-", inspection_id=None,
                inspection_message="PCB 추적/방향/검사 결과가 안정적이지 않아 저장 안 함",
                inspection_parts={},
            )
        print("[START] 검사 시간 초과: DB에 저장하지 않음", flush=True)


def save_result(final, direction, results):
    """저장이 성공한 검사 결과만 LED·부저·OLED에 반영한다."""
    captured_parts = deepcopy(results)
    try:
        record_id = save_inspection(final, direction, captured_parts)
    except Exception as exc:
        set_result_leds()
        with lock:
            state.update(
                inspection_status="ERROR", inspection_final="-", inspection_id=None,
                inspection_message=f"DB 저장 실패: {exc}", inspection_parts={},
            )
        print(f"[DB 오류] {exc}", flush=True)
        return

    set_result_leds(final)
    if final == "FAIL":
        request_fail_alarm()
    else:
        cancel_alarm()
    with lock:
        state.update(
            inspection_status="SAVED", inspection_final=final, inspection_id=record_id,
            inspection_message=f"검사 1건 저장 완료 (ID={record_id})",
            inspection_parts=captured_parts,
        )
    print(f"[검사 완료] ID={record_id}, 결과={final}, 방향={direction}", flush=True)


def camera_worker():
    cap = open_camera()
    if not cap.isOpened():
        with lock:
            start_request["pending"] = False
            state.update(camera="ERROR", final="ERROR", error="카메라 연결 실패",
                         inspection_status="ERROR", inspection_message="카메라 연결 실패")
        cap.release()
        return

    candidates = {name: None for name in PARTS}
    counts = {name: 0 for name in PARTS}
    stable = {name: None for name in PARTS}
    last_direction = None

    def reset_stability():
        for name in PARTS:
            candidates[name], counts[name], stable[name] = None, 0, None

    print("4개 부품 실시간 검사 시작")
    try:
        while not stop_event.is_set():
            ok, frame = cap.read()
            captured_at = time.monotonic()
            if not ok:
                raise RuntimeError("카메라 프레임 읽기 실패")
            original = frame.copy()
            board_points = detect_pcb(frame)
            results = {}
            direction = None

            if board_points is None:
                reset_stability()
                last_direction = None
                aligned_view = np.zeros((BOARD_H, BOARD_W, 3), dtype=np.uint8)
                final, camera_status = "TRACKING LOST", "LOST"
            else:
                best, orientation_ok = choose_orientation(frame, board_points)
                direction = best["direction"]
                aligned_view = best["aligned"].copy()
                inverse_H = cv2.getPerspectiveTransform(DESTINATION, best["source"])
                cv2.polylines(original, [board_points.astype(np.int32)], True, (255, 255, 0), 3)
                cv2.putText(aligned_view, f"ORIENTATION: {direction}", (20, 75),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)

                if not orientation_ok or (last_direction is not None and direction != last_direction):
                    reset_stability()
                last_direction = direction if orientation_ok else None

                for name, (current, score, rect, blue_ratio) in best["checks"].items():
                    if orientation_ok:
                        if candidates[name] == current:
                            counts[name] += 1
                        else:
                            candidates[name], counts[name] = current, 1
                        if counts[name] >= STABLE_FRAMES:
                            stable[name] = current
                    status = stable[name] if orientation_ok and stable[name] else "CHECKING"
                    results[name] = {"status": status, "score": round(score, 3)}
                    if blue_ratio is not None:
                        results[name]["blue"] = round(blue_ratio, 3)
                    color = RESULT_COLORS.get(status, (0, 255, 255))
                    x1, y1, x2, y2 = rect
                    cv2.rectangle(aligned_view, (x1, y1), (x2, y2), color, 3)
                    cv2.putText(aligned_view, f"{name}: {status} ({score:.2f})",
                                (x1, max(25, y1 - 12)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
                    corners = np.float32([[x1, y1], [x2, y1], [x2, y2], [x1, y2]]).reshape(-1, 1, 2)
                    projected = cv2.perspectiveTransform(corners, inverse_H)
                    cv2.polylines(original, [projected.astype(np.int32)], True, color, 3)

                statuses = [item["status"] for item in results.values()]
                if not orientation_ok:
                    final = "ORIENTATION UNKNOWN"
                elif "CHECKING" in statuses:
                    final = "CHECKING"
                elif all(status == "PASS" for status in statuses):
                    final = "PASS"
                else:
                    final = "FAIL"
                camera_status = "TRACKING"

            process_start_request(final, camera_status, captured_at, direction, results)

            final_color = RESULT_COLORS.get(final, (0, 255, 255))
            cv2.putText(original, f"FINAL: {final}", (30, 60),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.1, final_color, 3)
            cv2.putText(aligned_view, f"FINAL: {final}", (20, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, final_color, 2)
            ok_original, jpg_original = cv2.imencode(".jpg", original)
            ok_aligned, jpg_aligned = cv2.imencode(".jpg", aligned_view)
            with lock:
                state.update(camera=camera_status, final=final, error="", parts=results)
                if ok_original:
                    frames["original"] = jpg_original.tobytes()
                if ok_aligned:
                    frames["aligned"] = jpg_aligned.tobytes()
            stop_event.wait(FRAME_INTERVAL)
    except Exception as exc:
        set_result_leds()
        cancel_alarm()
        with lock:
            start_request["pending"] = False
            state.update(camera="ERROR", final="ERROR", error=str(exc),
                         inspection_status="ERROR", inspection_message=f"카메라 오류: {exc}")
        print("실시간 검사 오류:", exc)
    finally:
        cap.release()


def stream(kind):
    while not stop_event.is_set():
        with lock:
            data = frames[kind]
        if data is not None:
            yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + data + b"\r\n"
        stop_event.wait(FRAME_INTERVAL)


@app.route("/")
def home():
    return render_template("index.html")


@app.route("/video/<kind>")
def video(kind):
    if kind not in frames:
        return "잘못된 영상 요청", 404
    return Response(stream(kind), mimetype="multipart/x-mixed-replace; boundary=frame")


@app.route("/api/status")
def api_status():
    return jsonify(state_snapshot())


@app.route("/history")
def history_page():
    rows, stats = get_history(limit=30)
    return render_template("history.html", rows=rows, **stats)


def main():
    init_db()
    workers = []
    try:
        setup_gpio()
        for target in (alarm_worker, oled_worker, camera_worker):
            worker = Thread(target=target, name=target.__name__, daemon=True)
            worker.start()
            workers.append(worker)
        app.run(host="0.0.0.0", port=5000, debug=False,
                use_reloader=False, threaded=True)
    finally:
        stop_event.set()
        cancel_alarm()
        for worker in workers:
            worker.join()
        cleanup_gpio()


if __name__ == "__main__":
    main()
